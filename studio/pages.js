// Static team edition. The shared catalog is read-only. Drafts and assets never leave IndexedDB.
import {DEFAULT, THEMES, figureCaption, portable, response, template, withFigure} from './pages-layout.js';

const fields = ['title', 'summary', 'body', 'notes', 'cover', 'author', 'sourceUrl', 'color'];
const iterations = 310000;
const imageLimit = 16 * 1024 * 1024;
const stale = '草稿已在其他页面更新，请先复制你的改动，再刷新页面';
const blocked = '图源不允许直接导入或暂时不可用。请从原文保存图片，再通过「素材」上传。';
const encoder = new TextEncoder();
const decoder = new TextDecoder('utf-8', {fatal: true});
const random = size => crypto.getRandomValues(new Uint8Array(size));
const identifier = () => Array.from(random(12), byte => byte.toString(16).padStart(2, '0')).join('');
let session;

function current() {
  if (!session) throw new Error('请先解锁团队工作台');
  return session;
}

function decode64(text) {
  if (typeof text !== 'string' || !text.length) throw new Error('缺少数据');
  if (Uint8Array.fromBase64) return Uint8Array.fromBase64(text);
  const binary = atob(text);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < bytes.length; i++) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

function derive(key, salt) {
  return crypto.subtle.deriveKey(
    {name: 'PBKDF2', hash: 'SHA-256', salt, iterations}, key,
    {name: 'AES-GCM', length: 256}, false, ['encrypt', 'decrypt']
  );
}

async function catalog(team) {
  let envelope;
  try {
    const result = await fetch(new URL('./catalog.json', import.meta.url), {
      cache: 'no-store', mode: 'same-origin', redirect: 'error'
    });
    if (!result.ok) throw new Error();
    envelope = await result.json();
  } catch {
    throw new Error('无法读取团队论文目录，请检查网络或确认已部署 catalog.json');
  }
  let papers;
  try {
    if (envelope.v !== 1 || envelope.kdf !== 'PBKDF2-SHA256' || envelope.iterations !== iterations) {
      throw new Error();
    }
    const salt = decode64(envelope.salt), iv = decode64(envelope.iv), ct = decode64(envelope.ct);
    if (salt.length !== 16 || iv.length !== 12 || ct.length <= 16) throw new Error();
    const key = await derive(team, salt);
    const bytes = await crypto.subtle.decrypt({name: 'AES-GCM', iv}, key, ct);
    papers = JSON.parse(decoder.decode(bytes)).papers;
    if (!Array.isArray(papers) || papers.some(p => !p?.uid || typeof p.uid !== 'string')) throw new Error();
  } catch {
    throw new Error('团队访问密钥不正确或目录已损坏，请重新输入或联系管理员');
  }
  const byId = new Map(), pictures = new Map();
  for (const p of papers) {
    byId.set(p.uid, p);
    p.pictures = (Array.isArray(p.pictures) ? p.pictures : []).filter(item =>
      typeof item?.key === 'string' && /^[a-zA-Z0-9_-]+$/.test(item.key)
      && (embedded(item.src) || allowed(item.url)));
    for (const item of p.pictures) pictures.set(item.key, {paper: p, item});
  }
  return {papers, byId, pictures};
}

function database() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open('GeoBrief:team:' + new URL('.', import.meta.url).pathname, 1);
    req.onupgradeneeded = () => {
      for (const store of ['meta', 'drafts', 'assets']) req.result.createObjectStore(store);
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(new Error('无法打开本机草稿库，请允许浏览器使用 IndexedDB'));
  });
}

// Transactions only issue IDB requests. WebCrypto calls are completed outside their lifetime.
function transaction(db, stores, mode, run) {
  return new Promise((resolve, reject) => {
    const tx = db.transaction(stores, mode);
    let reason;
    tx.onabort = () => reject(reason || new Error(tx.error?.name === 'QuotaExceededError'
      ? '浏览器存储空间不足，草稿未保存' : '读写本机草稿库失败，请检查浏览器存储设置'));
    const request = run(tx, error => { reason = error; tx.abort(); });
    tx.oncomplete = () => resolve(request?.result);
  });
}

async function deviceSalt(db) {
  // Two tabs opening the studio for the first time must use the same device salt.
  const candidate = random(16);
  const saved = await transaction(db, 'meta', 'readwrite', tx => {
    const store = tx.objectStore('meta'), req = store.get('salt-v1');
    req.onsuccess = () => {
      if (req.result === undefined) store.add(candidate, 'salt-v1');
    };
    return req;
  });
  const salt = saved === undefined ? candidate : saved;
  if (!(salt instanceof Uint8Array) || salt.length !== 16) throw new Error('本机草稿库格式无效');
  return salt;
}

function release(map) {
  for (const {url} of map.values()) URL.revokeObjectURL(url);
  map.clear();
}

export async function unlock(password) {
  if (session) {
    session.db.close();
    release(session.assets);
    release(session.previews);
    session = undefined;
  }
  if (!globalThis.crypto?.subtle || !globalThis.indexedDB) {
    throw new Error('请在支持 WebCrypto 和 IndexedDB 的浏览器中通过 HTTPS 打开工作台');
  }
  if (typeof password !== 'string' || !password) throw new Error('请输入团队访问密钥');
  const team = await crypto.subtle.importKey('raw', encoder.encode(password), 'PBKDF2', false, ['deriveKey']);
  const data = await catalog(team);
  const db = await database();
  // This key must not depend on the independently rotating daily catalog salt.
  const key = await derive(team, await deviceSalt(db));
  session = {db, team, key, data, assets: new Map(), previews: new Map(), blocked: new Set()};
}

export async function refreshCatalog() {
  const s = current();
  const data = await catalog(s.team);
  release(s.previews);
  s.blocked.clear();
  s.data = data;
}

async function seal(s, context, bytes) {
  const iv = random(12);
  const ct = await crypto.subtle.encrypt({name: 'AES-GCM', iv, additionalData: encoder.encode(context)}, s.key, bytes);
  return {iv, ct};
}

function unseal(s, context, {iv, ct}) {
  return crypto.subtle.decrypt({name: 'AES-GCM', iv, additionalData: encoder.encode(context)}, s.key, ct);
}

function info(draft) {
  const {id, title, summary, updated, template, papers, archived} = draft;
  return {id, title, summary, updated, template, papers, archived};
}

async function unpack(s, row) {
  try {
    const draft = JSON.parse(decoder.decode(await unseal(s, 'draft:' + row.id, row)));
    if (draft.id !== row.id) throw new Error();
    return draft;
  } catch {
    throw new Error('无法解锁这篇本机草稿。请核对创建草稿时使用的团队密钥。');
  }
}

async function list(s) {
  const rows = await transaction(s.db, 'drafts', 'readonly', tx => tx.objectStore('drafts').getAll());
  const drafts = [];
  for (const row of rows) {
    // Old keys and corrupt records stay untouched; never "repair" them with the current key.
    try { drafts.push(info(await unpack(s, row))); } catch { continue; }
  }
  drafts.sort((a, b) => b.updated.localeCompare(a.updated));
  return {papers: s.data.papers, articles: [], drafts, settings: {
    ai: false, wechat: false, defaultCover: false, pdf: false, miner: false,
    themes: THEMES, unavailableDrafts: rows.length - drafts.length
  }};
}

async function write(s, draft, previous, asset) {
  draft.rev = (draft.rev || 0) + 1;
  draft.updated = new Date().toISOString();
  const {id} = draft;
  const row = {id, ...await seal(s, 'draft:' + id, encoder.encode(JSON.stringify(draft)))};
  const picture = asset && await seal(s, id + ':' + asset.name, await asset.blob.arrayBuffer());
  // Compare the exact revision read before async work, then commit text and image atomically.
  await transaction(s.db, picture ? ['drafts', 'assets'] : ['drafts'], 'readwrite', (tx, abort) => {
    const store = tx.objectStore('drafts'), req = store.get(id);
    req.onsuccess = () => {
      const now = req.result;
      if (previous ? !now || !previous.iv.every((byte, i) => byte === now.iv[i]) : now) {
        abort(new Error(stale));
        return;
      }
      store.put(row, id);
      if (picture) tx.objectStore('assets').add(picture, [id, asset.name]);
    };
  });
}

function embedded(src) {
  return typeof src === 'string' && /^data:image\/(?:jpe?g|png);base64,/i.test(src);
}

function allowed(url) {
  if (typeof url !== 'string' || /[\s\\?#\x00-\x1f]/.test(url)) return false;
  try {
    const u = new URL(url);
    return u.protocol === 'https:' && !u.username && !u.password && !u.port &&
      (u.hostname === 'media.springernature.com' || (u.hostname === 'arxiv.org' && u.pathname.startsWith('/html/'))) &&
      /\.(?:png|jpe?g|gif|webp)$/i.test(u.pathname);
  } catch { return false; }
}

function image(bytes) {
  if (!bytes.length || bytes.length > imageLimit) throw new Error('单张图片大小请控制在 16 MB 以内');
  const sig = String.fromCharCode(...bytes.subarray(0, 12));
  let ext;
  if (sig.startsWith('\x89PNG\r\n\x1a\n')) ext = 'png';
  else if (sig.startsWith('\xff\xd8\xff')) ext = 'jpg';
  else if (sig.startsWith('GIF8')) ext = 'gif';
  else if (sig.startsWith('RIFF') && sig.endsWith('WEBP')) ext = 'webp';
  else throw new Error('请使用 PNG、JPEG、GIF 或 WebP 格式图片');
  return {ext, blob: new Blob([bytes], {type: 'image/' + (ext === 'jpg' ? 'jpeg' : ext)})};
}

async function fetchImage(url) {
  const result = await fetch(url, {
    mode: 'cors', credentials: 'omit', redirect: 'error', referrerPolicy: 'no-referrer',
    signal: AbortSignal.timeout(2800)
  });
  if (!result.ok || Number(result.headers.get('Content-Length')) > imageLimit) throw new Error(blocked);
  const reader = result.body.getReader(), chunks = [];
  let total = 0;
  while (true) {
    const {value, done} = await reader.read();
    if (done) break;
    total += value.length;
    if (total > imageLimit) {
      await reader.cancel();
      throw new Error(blocked);
    }
    chunks.push(value);
  }
  return image(new Uint8Array(await new Blob(chunks).arrayBuffer()));
}

async function picture(s, key) {
  const source = s.data.pictures.get(key);
  if (!source) throw new Error('配图不存在');
  const {item} = source;
  const label = item.label || '原文配图';
  // A card whose source already refused CORS can still be displayed. Avoid retrying
  // the same failing download while the editor waits for the draft to be created.
  if (s.blocked.has(key)) return {src: item.url, label, pictureWarning: blocked};
  if (!s.previews.has(key)) {
    try {
      let loaded;
      if (embedded(item.src)) {
        if (item.src.length > imageLimit * 1.34) throw new Error(blocked);
        loaded = image(decode64(item.src.slice(item.src.indexOf(',') + 1)));
      } else if (allowed(item.url)) {
        loaded = await fetchImage(item.url);
      } else throw new Error(blocked);
      if (s !== session || source !== s.data.pictures.get(key)) throw new Error(blocked);
      if (!s.previews.has(key)) s.previews.set(key, {...loaded, url: URL.createObjectURL(loaded.blob)});
    } catch {
      if (s !== session || source !== s.data.pictures.get(key) || !allowed(item.url)) throw new Error(blocked);
      // Browsers may display a cross-origin image without exposing its bytes to JS.
      s.blocked.add(key);
      return {src: item.url, label, pictureWarning: blocked};
    }
  }
  return {src: s.previews.get(key).url, label};
}

function attach(draft, {ext, blob}, prefix) {
  const name = `figures/${prefix}-${identifier()}.${ext}`;
  draft.assets.push(name);
  return {name, blob};
}

async function addPicture(s, draft, key) {
  const source = s.data.pictures.get(key);
  if (!source || !draft.papers.includes(source.paper.uid)) throw new Error('请选择本稿对应论文的图片');
  const {paper, item} = source;
  const credits = draft.credits ??= {};
  const old = draft.assets.find(name => credits[name]?.key === key);
  if (old) return {added: old};
  const {label, pictureWarning} = await picture(s, key);
  if (pictureWarning) return {pictureWarning};
  const asset = attach(draft, s.previews.get(key), 'paper');
  credits[asset.name] = {key, caption: figureCaption(item, label), label};
  draft.notes += `\n\n配图 ${asset.name} · ${label}\n${paper.title || ''}\n${paper.url || paper.uid}\n${item.caption || ''}\n请核对图注、裁切范围和转载许可。`;
  return {added: asset.name, asset};
}

async function loadAsset(s, id, name) {
  const record = await transaction(s.db, 'assets', 'readonly', tx => tx.objectStore('assets').get([id, name]));
  if (!record) throw new Error('找不到图片，请重新上传');
  return image(new Uint8Array(await unseal(s, id + ':' + name, record))).blob;
}

export function assetUrl(name) {
  return session?.assets.get(name)?.url || '';
}

async function show(s, draft, asset) {
  if (s.open !== draft.id) {
    release(s.assets);
    s.open = draft.id;
  }
  for (const name of draft.assets) {
    if (s.assets.has(name)) continue;
    try {
      const blob = asset?.name === name ? asset.blob : await loadAsset(s, draft.id, name);
      if (s.open === draft.id) s.assets.set(name, {url: URL.createObjectURL(blob)});
    } catch {
      // A missing attachment must not prevent access to the saved article text.
    }
  }
  return response(draft, assetUrl);
}

async function create(s, data) {
  const kind = data.template || 'blank';
  const papers = [...new Set(data.papers || [])];
  const selected = papers.map(uid => s.data.byId.get(uid));
  if (selected.some(p => !p)) throw new Error('论文已更新，请刷新后重新选择');
  const draft = {
    ...Object.fromEntries(fields.map(k => [k, ''])),
    id: identifier(), color: DEFAULT, template: kind, papers, assets: [], ...template(kind, selected)
  };
  let asset, pictureWarning;
  if (data.picture && ['brief', 'feature'].includes(kind)) {
    ({asset, pictureWarning} = await addPicture(s, draft, data.picture));
    if (asset) draft.body = withFigure(draft.body, asset.name, draft.credits[asset.name].caption);
  }
  await write(s, draft, null, asset);
  return {...await show(s, draft, asset), pictureWarning};
}

export async function api(action, data = {}, file) {
  const s = current();
  if (action === 'list') return list(s);
  if (action === 'picture') return picture(s, data.key);
  if (action === 'create') return create(s, data);
  if (!['read', 'save', 'archive', 'export', 'image', 'add-picture'].includes(action)) {
    throw new Error('团队网页版暂不支持此操作');
  }
  const row = await transaction(s.db, 'drafts', 'readonly', tx => tx.objectStore('drafts').get(data.id));
  if (!row) throw new Error('找不到这篇本机草稿');
  const draft = await unpack(s, row);
  if (action === 'read') return show(s, draft);
  if (draft.rev !== data.rev) throw new Error(stale);
  if (action === 'export') return portable(draft, name => loadAsset(s, draft.id, name));
  let asset, added;
  if (action === 'save') {
    for (const key of fields) {
      if (typeof data[key] !== 'string') throw new Error('字段类型不正确');
      draft[key] = data[key];
    }
    if (draft.cover && !draft.assets.includes(draft.cover)) throw new Error('封面不存在');
    if (!Object.values(THEMES).includes(draft.color)) throw new Error('主题颜色不正确');
  } else if (action === 'archive') {
    draft.archived = !draft.archived;
  } else if (action === 'image') {
    if (!file?.size || file.size > imageLimit) throw new Error('单张图片大小请控制在 16 MB 以内');
    asset = attach(draft, image(new Uint8Array(await file.arrayBuffer())), 'img');
    added = asset.name;
  } else if (action === 'add-picture') {
    const result = await addPicture(s, draft, data.key);
    if (result.pictureWarning) throw new Error(result.pictureWarning);
    ({asset, added} = result);
  }
  await write(s, draft, row, asset);
  if (action === 'archive') return info(draft);
  return {...await show(s, draft, asset), added};
}
