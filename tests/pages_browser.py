"""Optional offline Chrome checks: python -m unittest discover -s tests -p pages_browser.py"""
import json
import os
import unittest

from playwright.sync_api import sync_playwright

from scholar import vault
from scholar.util import ROOT


BASE = "https://studio.test/GeoTest/studio/"
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
PUBLIC = "https://media.springernature.com/img/test.png"
DENIED = "https://arxiv.org/html/test/image.png"


def catalog(password):
    data = {"papers": [{
        "uid": "paper", "title": "Study", "date": "2026-12-29", "digest": {"tldr": "Summary"},
        "pictures": [
            {"key": "inline", "src": "data:image/png;base64," + PNG, "caption": "Fig. 2: Test data"},
            {"key": "cors", "url": DENIED}, {"key": "open", "url": PUBLIC},
            {"key": "unsafe", "url": "https://example.org/other.png"}
        ],
    }]}
    salt = os.urandom(16)
    key = vault._derive(password, salt, vault.ITERATIONS)
    return {"kdf": "PBKDF2-SHA256", "iterations": vault.ITERATIONS, "salt": vault._b64(salt),
            **vault._encrypt(key, data)}


class PagesBrowserTest(unittest.TestCase):
    def setUp(self):
        self.envelope = catalog("fixture")
        self.requests = []
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        browser = pw.chromium.launch(channel="chrome", headless=True)
        self.addCleanup(browser.close)
        self.page = browser.new_page(service_workers="block")
        self.page.route("**/*", self.intercept)
        self.open()

    def intercept(self, route):
        url = route.request.url
        self.requests.append(url)
        if url == BASE + "index.html":
            return route.fulfill(content_type="text/html", body="<html></html>")
        if url in (BASE + "pages.js", BASE + "pages-layout.js"):
            path = ROOT / "studio" / url.rsplit("/", 1)[1]
            return route.fulfill(content_type="application/javascript", body=path.read_bytes())
        if url == BASE + "catalog.json":
            return route.fulfill(content_type="application/json", body=json.dumps(self.envelope))
        if url == PUBLIC:
            return route.fulfill(content_type="image/png", body=vault._unb64(PNG),
                                 headers={"Access-Control-Allow-Origin": "*"})
        return route.abort()

    def js(self, code):
        return self.page.evaluate("async () => {" + code + "}")

    def open(self):
        self.page.goto(BASE + "index.html")
        self.js("""
            window.mod = await import('./pages.js');
            window.api = mod.api;
            window.check = (ok, msg) => { if (!ok) throw new Error(msg) };
            window.rejects = async (promise, msg) => {
              try { await promise } catch { return }
              throw new Error(msg);
            };
            await rejects(api('list'), 'locked');
        """)

    def test_authentication_only_on_demand(self):
        self.assertNotIn(BASE + "catalog.json", self.requests)
        self.js("await rejects(mod.unlock('wrong'), 'invalid password'); await rejects(api('list'), 'locked')")
        self.envelope["iterations"] = 1
        self.js("await rejects(mod.unlock('fixture'), 'invalid envelope')")
        self.envelope = catalog("fixture")
        self.js("await mod.unlock('fixture'); check((await api('list')).papers.length === 1, 'unlocked')")

    def test_images_and_cors_fallback(self):
        self.js("""
            await mod.unlock('fixture');
            check((await api('list')).papers[0].pictures.length === 3, 'source allowlist');
            for (const key of ['inline', 'open']) {
              check((await api('picture',{key})).src.startsWith('blob:'), 'blob preview');
            }
            const pic = await api('picture', {key:'cors'});
            check(pic.src.startsWith('https:') && pic.pictureWarning, 'manual fallback');
            const result = await api('create', {template:'brief', papers:['paper'], picture:'cors'});
            const {id, rev} = result.draft;
            check(result.pictureWarning && !result.draft.assets.length, 'nonblocking create');
            await rejects(api('add-picture', {id, rev, key:'cors'}), 'manual upload reminder');
            const attached = await api('add-picture', {id, rev, key:'inline'});
            const again = await api('add-picture', {id, rev:attached.draft.rev, key:'inline'});
            check(again.added === attached.added && again.draft.assets.length === 1, 'duplicate');
        """)
        self.assertEqual(self.requests.count(DENIED), 1)

    def test_encrypted_revisions_and_key_rotation(self):
        self.js("""
            await mod.unlock('fixture');
            const draft = await api('create', {template:'brief', papers:['paper'], picture:'inline'});
            check(draft.html.includes('src="blob:') && draft.copy.includes('【配图'), 'inline preview');
            const first = draft.draft;
            const saved = await api('save', {...first, author:'test byline', cover:first.assets[0]});
            await rejects(api('save', first), 'stale revision');
            const writes = await Promise.allSettled(['First','Second'].map(title =>
              api('save',{...saved.draft, title})));
            check(writes.filter(x=>x.status==='fulfilled').length === 1, 'atomic save');
            const latest = writes.find(x=>x.status==='fulfilled').value.draft;
            const png = await (await fetch(mod.assetUrl(first.assets[0]))).blob();
            const added = await api('image', latest, png);
            check((await api('export',added.draft)).size > 0, 'ZIP');
            await api('archive',added.draft);
            const db = await new Promise(resolve => {
              const req = indexedDB.open('GeoBrief:team:/GeoTest/studio/');
              req.onsuccess = () => resolve(req.result);
            });
            const read = table => new Promise(resolve => {
              const req = db.transaction(table).objectStore(table).getAll();
              req.onsuccess = () => resolve(req.result);
            });
            const drafts = await read('drafts'), assets = await read('assets');
            db.close();
            check(drafts.length===1 && Object.keys(drafts[0]).sort().join()==='ct,id,iv'
              && drafts[0].ct instanceof ArrayBuffer, 'encrypted text');
            check(assets.length===2 && assets.every(r=>Object.keys(r).sort().join()==='ct,iv'
              && r.ct instanceof ArrayBuffer), 'encrypted assets');
            check(!sessionStorage.length && !localStorage.length, 'no persistent key');
        """)
        self.envelope = catalog("fixture")
        self.js("await mod.refreshCatalog(); check((await api('list')).drafts.length===1, 'fresh salt')")
        self.open()
        self.js("""
            await mod.unlock('fixture');
            const archived = (await api('list')).drafts.find(x=>x.archived);
            window.old = archived.id;
            window.verify = async () => {
              const {draft} = await api('read',{id:old});
              check(draft.author==='test byline' && draft.assets.every(mod.assetUrl), 'restored');
            };
            await verify();
        """)
        self.envelope = catalog("rotated")
        self.js("""
            await mod.unlock('rotated');
            const result = await api('list');
            check(!result.drafts.length && result.settings.unavailableDrafts===1, 'old hidden');
            await rejects(api('read',{id:old}), 'read with wrong key');
            await api('create', {template:'blank'});
        """)
        self.envelope = catalog("fixture")
        self.js("await mod.unlock('fixture'); await verify()")
