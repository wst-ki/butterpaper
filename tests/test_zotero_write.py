"""Tests for loopback-only Zotero Local Write API v3 collection creation and auth handling."""
from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from butterpaper import cli, zotero_audit, zotero_write

VALID_TOKEN = "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6"
VALID_TOKEN_2 = "Z9y8X7w6V5u4T3s2R1q0P9o8N7m6L5k4"


class ZoteroWriteTests(unittest.TestCase):
    def test_rejects_non_loopback_api_base(self):
        for bad in (
            "https://127.0.0.1:23119/api/",
            "http://example.com:23119/api/",
            "http://192.168.1.10:23119/api/",
            "http://127.0.0.1:23119/api/?foo=bar",
        ):
            with self.assertRaises(ValueError):
                zotero_write.ZoteroLocalClient(bad)

    def test_parse_collection_path_validation(self):
        self.assertEqual(
            zotero_write.parse_collection_path("Projects / Sub / Paper"),
            ["Projects", "Sub", "Paper"],
        )
        for bad in ("", "   ", "/Leading", "Trailing/", "A//B", "A/../B", "A/./B"):
            with self.assertRaises(ValueError):
                zotero_write.parse_collection_path(bad)

    def test_create_collection_already_exists_does_not_authorize_or_write(self):
        fake_cols = [
            {"key": "PAR00001", "data": {"name": "Projects", "parentCollection": False}},
            {"key": "CHI00001", "data": {"name": "Demo", "parentCollection": "PAR00001"}},
        ]
        with mock.patch.object(zotero_audit, "get_json", return_value=fake_cols), mock.patch.object(
            zotero_write, "_http_request"
        ) as m_http:
            res = zotero_write.create_collection_path(
                "http://127.0.0.1:23119/api/",
                "Projects/Demo",
            )
        self.assertEqual(res["status"], "already_exists")
        self.assertEqual(res["key"], "CHI00001")
        self.assertEqual(res["parent_key"], "PAR00001")
        m_http.assert_not_called()

    def test_create_collection_dry_run_and_missing_parent_guard(self):
        fake_cols = [{"key": "PAR00001", "data": {"name": "Projects", "parentCollection": False}}]
        with mock.patch.object(zotero_audit, "get_json", return_value=fake_cols), mock.patch.object(
            zotero_write, "_http_request"
        ) as m_http:
            with self.assertRaises(ValueError) as ctx:
                zotero_write.create_collection_path(
                    "http://127.0.0.1:23119/api/",
                    "Projects/Missing/Leaf",
                )
            self.assertIn("--parents", str(ctx.exception))
            rep = zotero_write.create_collection_path(
                "http://127.0.0.1:23119/api/",
                "Projects/Missing/Leaf",
                parents=True,
                dry_run=True,
            )
        self.assertEqual(rep["status"], "dry_run")
        self.assertEqual(rep["existing_parent"], "Projects")
        self.assertEqual(rep["existing_parent_key"], "PAR00001")
        self.assertEqual(rep["would_create"], ["Projects/Missing", "Projects/Missing/Leaf"])
        m_http.assert_not_called()

    def test_create_child_with_remember_token_and_v10_v11_headers(self):
        for version in ("10.0.10", "11.0.0"):
            fake_cols = [{"key": "PAR00001", "data": {"name": "Projects", "parentCollection": False}}]
            calls: list[tuple[str, str, dict, bytes | None]] = []

            def _fake_http(host, port, method, path, *, headers, body=None, timeout=30):
                calls.append((method, path, dict(headers), body))
                if method == "GET" and path == "/api/":
                    return 200, {"zotero-server-id": "srv_demo_1", "x-zotero-version": version}, "ok"
                if method == "POST" and path == "/api/local/authorize":
                    return (
                        200,
                        {"zotero-server-id": "srv_demo_1"},
                        json.dumps({"key": VALID_TOKEN, "remember": True}),
                    )
                if method == "POST" and path == "/api/users/0/collections":
                    return (
                        200,
                        {"zotero-server-id": "srv_demo_1"},
                        json.dumps({"successful": {"0": {"key": "NEW00001"}}}),
                    )
                raise AssertionError(f"Unexpected call: {method} {path}")

            with tempfile.TemporaryDirectory() as tmp:
                auth_file = Path(tmp) / "auth.json"
                with mock.patch.object(zotero_audit, "get_json", return_value=fake_cols), mock.patch.object(
                    zotero_write, "_http_request", side_effect=_fake_http
                ):
                    res = zotero_write.create_collection_path(
                        "http://127.0.0.1:23119/api/",
                        "Projects/NewLeaf",
                        auth_file=auth_file,
                    )
                self.assertEqual(res["status"], "created")
                self.assertEqual(res["key"], "NEW00001")
                self.assertEqual(res["parent_key"], "PAR00001")
                self.assertEqual(res["zotero_version"], version)
                # Verify payload sent exact parentCollection key
                post_body = json.loads(calls[-1][3].decode("utf-8"))
                self.assertEqual(post_body, [{"name": "NewLeaf", "parentCollection": "PAR00001"}])
                # Verify token persisted with 0600 mode
                self.assertTrue(auth_file.is_file())
                mode = stat.S_IMODE(os.stat(auth_file).st_mode)
                self.assertEqual(mode, 0o600)
                # Verify auth_status never exposes token
                with mock.patch.object(zotero_write, "_http_request", side_effect=_fake_http):
                    st = zotero_write.ZoteroLocalClient(
                        "http://127.0.0.1:23119/api/", auth_file=auth_file
                    ).auth_status()
                self.assertTrue(st["has_saved_grant"])
                self.assertNotIn(VALID_TOKEN, json.dumps(st))

    def test_single_use_grant_and_parents_creation_and_401_cleanup(self):
        fake_cols: list[dict] = []
        created_seq = iter(["NEW00010", "NEW00020"])
        auth_calls = 0

        def _fake_http(host, port, method, path, *, headers, body=None, timeout=30):
            nonlocal auth_calls
            if method == "GET" and path == "/api/":
                return 200, {"zotero-server-id": "srv_demo_2", "x-zotero-version": "11.0.0"}, "ok"
            if method == "POST" and path == "/api/local/authorize":
                auth_calls += 1
                return (
                    200,
                    {"zotero-server-id": "srv_demo_2"},
                    json.dumps({"key": VALID_TOKEN_2, "remember": False}),
                )
            if method == "POST" and path == "/api/users/0/collections":
                return (
                    200,
                    {"zotero-server-id": "srv_demo_2"},
                    json.dumps({"successful": {"0": {"key": next(created_seq)}}}),
                )
            raise AssertionError(f"Unexpected call: {method} {path}")

        with tempfile.TemporaryDirectory() as tmp:
            auth_file = Path(tmp) / "auth.json"
            with mock.patch.object(zotero_audit, "get_json", return_value=fake_cols), mock.patch.object(
                zotero_write, "_http_request", side_effect=_fake_http
            ):
                res = zotero_write.create_collection_path(
                    "http://127.0.0.1:23119/api/",
                    "Top/Child",
                    parents=True,
                    auth_file=auth_file,
                )
            self.assertEqual(res["status"], "created")
            self.assertEqual(res["key"], "NEW00020")
            self.assertEqual(auth_calls, 2)  # single-use token discarded after first POST
            self.assertFalse(auth_file.exists())

            # Test stale saved grant auto-cleanup on 401
            zotero_write._save_auth_store(auth_file, {"127.0.0.1:23119:srv_demo_2": VALID_TOKEN})

            def _fake_401(host, port, method, path, *, headers, body=None, timeout=30):
                if method == "GET" and path == "/api/":
                    return 200, {"zotero-server-id": "srv_demo_2", "x-zotero-version": "11.0.0"}, "ok"
                return 401, {"zotero-server-id": "srv_demo_2"}, f"bad key {VALID_TOKEN}"

            client = zotero_write.ZoteroLocalClient("http://127.0.0.1:23119/api/", auth_file=auth_file)
            with mock.patch.object(zotero_write, "_http_request", side_effect=_fake_401):
                with self.assertRaises(ValueError) as ctx:
                    client.write_json("POST", "users/0/collections", [{"name": "X", "parentCollection": False}])
            self.assertNotIn(VALID_TOKEN, str(ctx.exception))
            self.assertEqual(zotero_write._load_auth_store(auth_file), {})

    def test_cli_collection_list_and_auth_forget_all(self):
        fake_cols = [{"key": "C1", "data": {"name": "Alpha", "parentCollection": False}}]
        with tempfile.TemporaryDirectory() as tmp:
            auth_file = Path(tmp) / "auth.json"
            zotero_write._save_auth_store(auth_file, {"127.0.0.1:23119:srv1": VALID_TOKEN})
            with mock.patch.dict(os.environ, {"BUTTERPAPER_ZOTERO_AUTH_FILE": str(auth_file)}), mock.patch.object(
                zotero_audit, "get_json", return_value=fake_cols
            ):
                self.assertEqual(cli.main(["bib", "collection", "list", "--filter", "alp"]), 0)
                self.assertEqual(cli.main(["bib", "auth", "forget", "--all"]), 0)
            self.assertEqual(zotero_write._load_auth_store(auth_file), {})


if __name__ == "__main__":
    unittest.main()
