"""Offline tests for batch retry and the no-partial abort. Run: py -m unittest test_upload_retry"""
import io
import os
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mangadex_uploader as mu


class FakeResp:
    def __init__(self, status, body=None):
        self.status_code = status
        self.ok = 200 <= status < 300
        self._body = body or {}
        self.text = str(body)

    def json(self):
        return self._body


def ok_for(names):
    return FakeResp(200, {"data": [
        {"id": f"id-{n}", "attributes": {"originalFileName": n}} for n in names
    ]})


def make_pages(tmp, n):
    pages = []
    for i in range(1, n + 1):
        name = f"{i:03d}.png"
        path = os.path.join(tmp, name)
        with open(path, "wb") as f:
            f.write(b"x")
        pages.append({"filename": name, "extension": "png", "path": path})
    return pages


def sent_names(call):
    return [f[1][0] for f in call.kwargs["files"]]


class UploadRetryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.sleep = mock.patch.object(mu.time, "sleep").start()
        self.addCleanup(mock.patch.stopall)

    def test_failed_batch_is_retried(self):
        pages = make_pages(self.tmp, 7)   # batches of 5 + 2
        replies = [
            ok_for([p["filename"] for p in pages[:5]]),
            FakeResp(502, {"errors": []}),          # batch 2 fails...
            mu.requests.exceptions.ConnectionError("network saturated"),
            ok_for([p["filename"] for p in pages[5:]]),  # ...then works
        ]
        post = mock.patch.object(mu.requests, "post", side_effect=replies).start()
        out = mu.upload_images("t", "s", pages, allow_partial_prompt=False)
        self.assertEqual(len(out), 7)
        self.assertEqual(post.call_count, 4)
        self.assertEqual(self.sleep.call_count, 2)

    def test_retry_sends_only_missing_pages(self):
        pages = make_pages(self.tmp, 5)
        replies = [ok_for(["001.png", "002.png", "003.png"]), ok_for(["004.png", "005.png"])]
        post = mock.patch.object(mu.requests, "post", side_effect=replies).start()
        out = mu.upload_images("t", "s", pages, allow_partial_prompt=False)
        self.assertEqual(sorted(p["filename"] for p in out), [p["filename"] for p in pages])
        self.assertEqual(sent_names(post.call_args_list[1]), ["004.png", "005.png"])

    def test_unattended_never_returns_partial(self):
        pages = make_pages(self.tmp, 7)
        def reply(*a, **k):
            names = [f[1][0] for f in k["files"]]
            if "006.png" in names:
                return FakeResp(503, {})
            return ok_for(names)
        mock.patch.object(mu.requests, "post", side_effect=reply).start()
        inp = mock.patch("builtins.input").start()
        with self.assertRaises(mu.PartialUploadAborted):
            mu.upload_images("t", "s", pages, allow_partial_prompt=False)
        inp.assert_not_called()
        self.assertEqual(self.sleep.call_count, mu.BATCH_RETRIES)

    def test_interactive_prompt_still_works(self):
        pages = make_pages(self.tmp, 2)
        mock.patch.object(mu.requests, "post", side_effect=lambda *a, **k: ok_for([n for n in sent_names(mock.Mock(kwargs=k)) if n == "001.png"])).start()
        mock.patch("builtins.input", return_value="y").start()
        out = mu.upload_images("t", "s", pages, allow_partial_prompt=True)
        self.assertEqual(len(out), 1)
        mock.patch("builtins.input", side_effect=EOFError).start()
        with self.assertRaises(mu.PartialUploadAborted):
            mu.upload_images("t", "s", pages, allow_partial_prompt=True)


class MainAbortTests(unittest.TestCase):
    """main(): missing pages under an edit session -> abandon, no commit, exit 1."""

    def run_main(self, argv, stdin_tty):
        tmp = tempfile.mkdtemp()
        zpath = os.path.join(tmp, "c.zip")
        with zipfile.ZipFile(zpath, "w") as zf:
            for i in range(1, 8):
                zf.writestr(f"{i:03d}.png", b"x")
        series = os.path.join(tmp, "s.toml")
        with open(series, "w") as f:
            f.write('[series]\nmanga_id = "m"\n')
        patches = {
            "load_auth": mock.patch.object(mu, "load_auth", return_value={"auth": {"username": "u", "password": "p"}}),
            "login": mock.patch.object(mu, "login", return_value="tok"),
            "find": mock.patch.object(mu, "find_existing_chapter",
                                      return_value={"id": "old", "attributes": {"version": 3}}),
            "active": mock.patch.object(mu, "get_active_session", return_value=None),
            "edit": mock.patch.object(mu, "create_edit_session", return_value="sess"),
            "abandon": mock.patch.object(mu, "abandon_session"),
            "commit": mock.patch.object(mu, "commit_session", return_value="newid"),
            "sleep": mock.patch.object(mu.time, "sleep"),
        }
        m = {k: p.start() for k, p in patches.items()}
        self.addCleanup(mock.patch.stopall)
        def reply(*a, **k):
            names = [f[1][0] for f in k["files"]]
            return ok_for([n for n in names if n != "007.png"])   # 007 never lands
        mock.patch.object(mu.requests, "post", side_effect=reply).start()
        mock.patch("builtins.input", return_value="y").start()
        fake_stdin = io.StringIO("y\n")
        fake_stdin.isatty = lambda: stdin_tty
        mock.patch.object(mu.sys, "stdin", fake_stdin).start()
        mock.patch.object(sys, "argv", ["x", "--series", series, "--zip", zpath, "--chapter", "1"] + argv).start()
        code = None
        try:
            mu.main()
        except SystemExit as e:
            code = e.code
        return code, m

    def test_piped_stdin_aborts_even_with_y(self):
        code, m = self.run_main([], stdin_tty=False)
        self.assertEqual(code, 1)
        m["commit"].assert_not_called()
        m["abandon"].assert_called_once_with("tok", "sess")

    def test_no_partial_flag_aborts_on_terminal(self):
        code, m = self.run_main(["--no-partial"], stdin_tty=True)
        self.assertEqual(code, 1)
        m["commit"].assert_not_called()
        m["abandon"].assert_called_once()

    def test_terminal_without_flag_can_still_choose_partial(self):
        code, m = self.run_main([], stdin_tty=True)
        self.assertIsNone(code)
        m["commit"].assert_called_once()


if __name__ == "__main__":
    unittest.main()
