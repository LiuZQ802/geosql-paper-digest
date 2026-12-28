"""Optional Chrome checks: python -m unittest discover -s tests -p accounts_browser.py"""

import secrets
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

from scholar.team_server import create_app


class TeamBrowserTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        server = make_server("127.0.0.1", 0, None, threaded=True)
        self.addCleanup(server.server_close)
        self.origin = f"http://127.0.0.1:{server.server_port}"
        self.enterContext(patch("scholar.wechat_writer.available", return_value=True))
        self.enterContext(patch("scholar.wechat_writer.team_models", return_value=["test-model"]))
        server.app = create_app(
            Path(temp.name),
            origin=self.origin,
            catalog_loader=lambda: [
                dict(
                    uid="paper", kind="deep", date="2026-12-28", title="Paper", score=8
                )
            ],
        )
        self.db = server.app.extensions["accounts"]
        self.initial = secrets.token_urlsafe(18)
        self.password = secrets.token_urlsafe(18)
        self.db.bootstrap("admin", self.initial)
        self.db.change_password(1, self.initial, self.password)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        browser = pw.chromium.launch(channel="chrome", headless=True)
        self.addCleanup(browser.close)
        self.page = browser.new_page()
        self.page.set_default_timeout(7000)
        self.errors = []
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))

    def login(self, username, password):
        self.page.fill("#access-username", username)
        self.page.fill("#access-password", password)
        self.page.click("#unlock [type=submit]")

    def test_reader_first_login(self):
        page = self.page
        self.db.create(1, "reader01", self.initial, "viewer")
        page.set_viewport_size(dict(width=375, height=740))
        page.goto(self.origin + "/#users")
        page.click(".reset-help")
        page.click("#popup [data-action=dismiss]")
        page.click(".access-input button")
        self.assertEqual(page.locator("#access-password").get_attribute("type"), "text")
        page.click(".access-input button")
        self.login("reader01", self.initial)
        page.fill("#access-current", self.initial)
        page.fill("#access-password", self.password)
        page.fill("#access-repeat", self.password)
        page.click("#unlock [type=submit]")
        self.login("reader01", self.password)
        page.wait_for_selector("#workspace:visible")
        self.assertEqual(page.url, self.origin + "/")
        self.assertEqual(page.locator("#admin,[data-action=users]").count(), 0)
        self.assertFalse(self.errors)

    def test_remember_device_and_clear_username(self):
        page = self.page
        page.set_viewport_size(dict(width=390, height=844))
        page.goto(self.origin)
        page.check('[name="saveName"]')
        page.check('[name="remember"]')
        self.login("admin", self.password)
        page.wait_for_selector(".top .profile:enabled")
        state = page.context.storage_state()
        self.assertNotIn(self.password, str(state))
        restored = page.context.browser.new_context(storage_state=state)
        self.addCleanup(restored.close)
        other = restored.new_page()
        other.goto(self.origin)
        other.click(".top .profile")
        other.click("#popup [data-action=logout]")
        self.assertEqual(other.input_value("#access-username"), "admin")
        self.assertEqual(other.input_value("#access-password"), "")
        other.uncheck('[name="saveName"]')
        other.reload()
        self.assertEqual(other.input_value("#access-username"), "")

    def test_background_drafting_does_not_block_or_overwrite(self):
        page = self.page
        release = threading.Event()

        def write(*args):
            release.wait(12)
            return dict(title="AI title", summary="Summary", body="Article", notes="")

        self.enterContext(patch("scholar.wechat_writer.generate", side_effect=write))
        self.addCleanup(release.set)
        page.goto(self.origin)
        self.login("admin", self.password)
        page.click("[data-action=write]")
        page.click("[data-action=use][data-id=feature]")
        page.click("[data-action=ai]")
        page.click("[data-action=generate]")
        page.wait_for_selector("#writing-job:visible")
        self.assertFalse(page.is_visible("#busy"))
        self.assertFalse(page.is_visible("#popup"))
        page.fill("#title", "My changes")
        page.click("[data-action=back]")
        release.set()
        page.reload()
        page.click("[data-action=edit]")
        page.click("[data-action=job-review]")
        self.assertIn("起草后你编辑过", page.inner_text("#popup"))
        page.once("dialog", lambda dialog: dialog.dismiss())
        page.click("[data-action=accept]")
        self.assertEqual(page.input_value("#title"), "My changes")
        page.once("dialog", lambda dialog: dialog.accept())
        page.click("[data-action=accept]")
        page.wait_for_selector("#writing-job", state="hidden")
        self.assertEqual(page.input_value("#title"), "AI title")
        self.assertFalse(self.errors)

    def test_administration(self):
        page = self.page
        for n in range(11):
            m = self.db.create(1, f"member-{n}", self.initial, "viewer")
            if n < 2:
                self.db.update(1, m["id"], {"active": False})
        page.goto(self.origin)
        self.login("admin", self.password)
        page.click("footer [data-action=users]")
        page.click("[data-action=create-user]")
        page.fill("#account-edit [name=username]", "editor01")
        page.select_option("#account-edit [name=role]", "editor")
        page.fill("#account-edit [name=password]", self.initial)
        page.fill("#account-edit [name=repeat]", self.initial)
        page.click("#account-edit [type=submit]")
        page.get_by_text("editor01").first.wait_for()
        for width in [320, 680, 700, 820, 1051, 1200]:
            page.set_viewport_size({"width": width, "height": 800})
            assert page.evaluate("document.documentElement.scrollWidth") <= width, width
        page.set_viewport_size({"width": 1300, "height": 800})
        page.click("[data-console=next]")
        assert page.locator("tbody tr").count() == 3
        page.click("[data-console=status][data-value=off]")
        assert page.locator("tbody tr").count() == 2
        page.click("[data-console=reset]")
        page.fill("#member-search", "editor01")
        page.click("#admin [data-action=member-role]")
        page.select_option("#account-edit select", "viewer")
        page.click("#account-edit [type=submit]")
        page.wait_for_selector("#admin tbody .u-role.viewer")
        page.click("#admin [data-action=member-active]")
        page.click("#account-edit [type=submit]")
        page.wait_for_selector("#admin tbody .u-state.off")
        page.click("[data-console=tab][data-value=rights]")
        page.click("[data-console=members][data-value=viewer]")
        assert page.locator("#member-role").input_value() == "viewer"
        page.reload()
        page.wait_for_selector("#admin tbody")
        page.click("[data-console=return]")
        page.wait_for_selector("#workspace:visible")
        self.assertFalse(self.errors)
