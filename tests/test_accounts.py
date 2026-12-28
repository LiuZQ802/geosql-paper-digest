"""Purely local account and session tests, using a fresh DB for every case."""
import hashlib
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from scholar import accounts
from scholar.accounts import AccountError, Accounts

FIRST = "Test initial 123"
SECOND = "Test replacement 456"
THIRD = "Test changed again 789"
IP = "192.0.2.1"
FIELDS = {"id", "username", "role", "active", "createdAt", "lastLogin", "mustChange"}


class AccountTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "state" / "members.sqlite3"
        self.store = Accounts(self.path)

    def admin(self):
        return self.store.bootstrap("Manager", FIRST)["id"]

    def error(self, status, fn, *args):
        with self.assertRaises(AccountError) as caught:
            fn(*args)
        self.assertEqual(caught.exception.status, status)
        return str(caught.exception)

    def test_first_admin_and_unique_names(self):
        first = self.store.bootstrap("Manager", FIRST)
        self.assertEqual(set(first), FIELDS)
        self.assertIsInstance(first["id"], int)
        self.assertIs(first["active"], True)
        self.assertIs(first["mustChange"], True)
        self.assertIsNone(first["lastLogin"])
        self.assertEqual(first["role"], "admin")
        self.assertIsNone(Accounts(self.path).bootstrap("Other", SECOND))
        self.error(409, self.store.create, first["id"], "MANAGER", FIRST, "admin")
        self.assertEqual(self.store.users(first["id"]), [first])
        _, signed = self.store.login("manager", FIRST, IP)
        self.assertEqual(signed["username"], "Manager")
        self.assertTrue(signed["lastLogin"])

    def test_input_validation_and_no_partial_updates(self):
        for bad in ("ab", "a" * 33, "含中文", "name space", "a/b", None):
            self.error(400, self.store.bootstrap, bad, FIRST)
        for bad in ("z" * 30, " " * 15, "12345678901", "a" * 128 + "X", None):
            self.error(400, self.store.bootstrap, "Admin", bad)
        admin = self.admin()
        self.error(400, self.store.create, admin, "name", SECOND, "owner")
        user = self.store.create(admin, "Mr.Test_01-x", SECOND, "viewer")
        for change in ({}, {"username": "X"}, {"active": "false"}, {"role": "other"},
                       {"active": False, "password": "short"}, {"role": None}):
            self.error(400, self.store.update, admin, user["id"], change)
        self.assertEqual(self.store.users(admin)[1], user)

    def test_absolute_expiration_logout_and_digest_only_storage(self):
        self.admin()
        with patch.object(accounts.time, "time", return_value=1000) as clock:
            first, user = self.store.login("Manager", FIRST, IP)
            second, _ = self.store.login("Manager", FIRST, IP)
            self.assertNotEqual(first, second)
            with closing(sqlite3.connect(self.path)) as db:
                stored = db.execute("SELECT token_hash FROM sessions").fetchall()
                hashed = db.execute("SELECT password_hash FROM accounts").fetchone()[0]
            self.assertTrue(hashed.startswith("scrypt:"))
            self.assertNotIn(FIRST, hashed)
            self.assertIn((hashlib.sha256(first.encode()).digest(),), stored)
            self.assertNotIn(first, str(stored))
            for bad in (None, "", 42, "missing", first + "x"):
                self.assertIsNone(self.store.resolve(bad))
                self.store.logout(bad)
            self.store.logout(second)
            self.assertIsNone(self.store.resolve(second))
            clock.return_value += 12 * 3600 - 1
            self.assertEqual(Accounts(self.path).resolve(first), user)
            clock.return_value += 1
            self.assertIsNone(self.store.resolve(first))

    def test_unknown_disabled_and_incorrect_credentials_match(self):
        admin = self.admin()
        member = self.store.create(admin, "Inactive", SECOND, "editor")
        self.store.update(admin, member["id"], {"active": False})
        wrong = self.error(401, self.store.login, "Manager", SECOND, IP)
        self.assertEqual(wrong, self.error(401, self.store.login, "Inactive", SECOND, IP))
        self.assertEqual(wrong, self.error(401, self.store.login, "Unknown", SECOND, IP))
        self.assertEqual(wrong, self.error(401, self.store.login, None, None, IP))

    def test_throttle_persists_across_clients_and_expires(self):
        self.admin()
        with (patch.object(accounts, "USER_LIMIT", 2), patch.object(accounts, "IP_LIMIT", 3),
              patch.object(accounts.time, "time", return_value=1000) as clock):
            self.error(401, self.store.login, "Manager", SECOND, IP)
            other = Accounts(self.path)
            self.error(401, other.login, "manager", SECOND, IP)
            self.error(429, self.store.login, "MANAGER", FIRST, "192.0.2.2")
            self.error(401, self.store.login, "NONEXISTENT", SECOND, IP)
            self.error(429, other.login, "Someone", SECOND, IP)
            clock.return_value += accounts.LOCK_SECONDS
            self.assertTrue(self.store.login("Manager", FIRST, IP)[0])

    def test_password_change_and_admin_reset_revoke_all_sessions(self):
        admin = self.admin()
        uid = self.store.create(admin, "Writer", FIRST, "editor")["id"]
        tokens = [self.store.login("writer", FIRST, IP)[0] for _ in range(2)]
        self.error(400, self.store.change_password, uid, "wrong", SECOND)
        self.error(400, self.store.change_password, uid, FIRST, FIRST)
        self.assertTrue(self.store.resolve(tokens[0])["mustChange"])
        self.assertFalse(self.store.change_password(uid, FIRST, SECOND)["mustChange"])
        for token in tokens:
            self.assertIsNone(self.store.resolve(token))
        self.error(401, self.store.login, "Writer", FIRST, IP)
        token, _ = self.store.login("Writer", SECOND, IP)
        self.assertTrue(self.store.update(admin, uid, {"password": THIRD})["mustChange"])
        self.assertIsNone(self.store.resolve(token))
        self.assertTrue(self.store.login("Writer", THIRD, IP)[1]["mustChange"])
        self.error(404, self.store.reset_admin, "Writer", FIRST)

    def test_admin_guards_and_recovery(self):
        admin = self.admin()
        uid = self.store.create(admin, "Other", SECOND, "admin")["id"]
        self.error(409, self.store.update, admin, admin, {"role": "viewer"})
        self.error(409, self.store.update, admin, admin, {"active": False})
        token, _ = self.store.login("Other", SECOND, IP)
        self.store.update(admin, uid, {"role": "editor"})
        self.assertIsNone(self.store.resolve(token))
        self.error(403, self.store.create, uid, "Unallowed", FIRST, "admin")
        self.error(403, self.store.users, uid)
        self.error(403, self.store.update, uid, admin, {"active": False})
        self.store.update(admin, uid, {"role": "admin"})
        token, _ = self.store.login("Other", SECOND, IP)
        self.store.update(admin, uid, {"active": False})
        self.assertIsNone(self.store.resolve(token))
        self.error(403, self.store.users, uid)
        self.error(403, self.store.change_password, uid, SECOND, THIRD)
        recovered = self.store.reset_admin("OTHER", THIRD)
        self.assertTrue(recovered["active"] and recovered["mustChange"])
        token, _ = self.store.login("Other", THIRD, IP)
        self.store.reset_admin("Other", FIRST)
        self.assertIsNone(self.store.resolve(token))

    def test_concurrent_bootstrap_and_mutual_demotion(self):
        gate = threading.Barrier(2)

        def bootstrap(name):
            gate.wait()
            return self.store.bootstrap(name, FIRST)

        def demote(pair):
            gate.wait()
            try:
                self.store.update(*pair, {"role": "viewer"})
                return 200
            except AccountError as exc:
                return exc.status

        with ThreadPoolExecutor(max_workers=2) as pool:
            leader, = [user for user in pool.map(bootstrap, ("AdminOne", "AdminTwo")) if user]
            a = leader["id"]
            b = self.store.create(a, "Another", SECOND, "admin")["id"]
            self.assertCountEqual(pool.map(demote, ((a, b), (b, a))), [200, 403])
        with closing(sqlite3.connect(self.path)) as db:
            count = db.execute("SELECT COUNT(*) FROM accounts WHERE role='admin' AND active=1").fetchone()[0]
        self.assertEqual(count, 1)
