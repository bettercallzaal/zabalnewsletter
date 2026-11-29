"""Tests for src/draft_linter.py. Standard library only; no internet access.

Network behaviour is tested against a local stub server on 127.0.0.1.
"""

import contextlib
import io
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from src import draft_linter as dl  # noqa: E402

CLEAN_DRAFT = """# Quiet Tuesday

## Headline
A steady day in the studio.

## Opener
The day moved slowly and that was fine.

## Main story
We finished one track. A part of it still feels unsettled.

## What's next
Three sessions this week, and one rest day.

## Links
See https://zabal.thezao.com for more.
"""


def rules(findings):
    return [f.rule for f in findings]


class Stub(BaseHTTPRequestHandler):
    """HEAD returns 405 (forces the GET fallback); GET returns 200 for /ok, 404 otherwise."""

    def do_HEAD(self):  # noqa: N802
        self.send_response(405 if self.path == "/ok" else 404)
        self.end_headers()

    def do_GET(self):  # noqa: N802
        self.send_response(200 if self.path == "/ok" else 404)
        self.end_headers()

    def log_message(self, *args):  # keep test output quiet
        pass


class LinterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    # 1. headings
    def test_headings_clean_passes(self):
        self.assertEqual(dl.check_headings(CLEAN_DRAFT.splitlines()), [])

    def test_headings_missing_fails(self):
        text = CLEAN_DRAFT.replace("## Links", "## Sources")
        self.assertIn("heading-missing", rules(dl.check_headings(text.splitlines())))

    def test_headings_out_of_order_fails(self):
        text = CLEAN_DRAFT.replace("## Opener", "## Zzz").replace(
            "## Main story", "## Opener").replace("## Zzz", "## Main story")
        self.assertIn("heading-order", rules(dl.check_headings(text.splitlines())))

    # 2. zabal.art
    def test_zabal_art_fails(self):
        self.assertEqual(rules(dl.check_zabal_art(["see zabal.art/x"])), ["zabal-art-link"])

    def test_zabal_thezao_passes(self):
        self.assertEqual(dl.check_zabal_art(["see https://zabal.thezao.com"]), [])

    def test_zabal_artist_word_passes(self):
        self.assertEqual(dl.check_zabal_art(["zabal.artist"]), [])

    # 3. live links (local stub, no internet)
    def test_check_link_live_after_head_405(self):
        self.assertEqual(dl.check_link(self.base + "/ok"), (True, "HTTP 200"))

    def test_check_link_404_fails(self):
        ok, detail = dl.check_link(self.base + "/missing")
        self.assertFalse(ok)
        self.assertIn("404", detail)

    def test_check_link_unreachable_fails(self):
        # Port 9 on loopback is closed in practice; treat any failure as a finding.
        ok, _ = dl.check_link("http://127.0.0.1:9/", timeout=2)
        self.assertFalse(ok)

    def test_links_rule_uses_fetch(self):
        text = f"ok {self.base}/ok and bad {self.base}/missing."
        findings = dl.check_links(text.splitlines(), dl.check_link)
        self.assertEqual(rules(findings), ["link-dead"])
        self.assertIn("/missing", findings[0].text)
        self.assertTrue(findings[0].text.endswith("/missing"))

    def test_no_network_skips_fetch(self):
        def boom(url):
            raise AssertionError("fetch must not run with network=False")
        self.assertEqual(dl.lint_text(CLEAN_DRAFT, fetch=boom, network=False), [])

    # 4. LINK NEEDED to-do
    def test_link_needed_is_todo_finding(self):
        self.assertEqual(rules(dl.check_todo(["Read more: LINK NEEDED"])), ["todo"])

    def test_no_todo_passes(self):
        self.assertEqual(dl.check_todo(["Read more: https://zabal.thezao.com"]), [])

    # 5. banned words
    def test_banned_word_fails_case_insensitive(self):
        self.assertEqual(rules(dl.check_banned(["Great ROI this week"])), ["banned-word"])
        self.assertEqual(rules(dl.check_banned(["Odds are good"])), ["banned-word"])

    def test_banned_phrase_with_spacing_fails(self):
        self.assertEqual(rules(dl.check_banned(["a price   target"])), ["banned-word"])

    def test_banned_is_whole_word(self):
        # "better" and "bettering" must not trip "bet"; "investigate" must not trip "invest"
        self.assertEqual(dl.check_banned(["better days, investigate the bettering"]), [])

    def test_banned_inside_url_is_ignored(self):
        self.assertEqual(dl.check_banned(["https://example.com/odds/moon"]), [])

    # 6. number words
    def test_number_word_fails(self):
        self.assertEqual(rules(dl.check_number_words(["ten sessions"])), ["number-word"])
        self.assertEqual(rules(dl.check_number_words(["twenty-one days"])), ["number-word"])

    def test_numerals_and_small_words_pass(self):
        self.assertEqual(dl.check_number_words(["nine sessions, 10 tracks, 1000 plays"]), [])

    # 7. dashes
    def test_en_and_em_dash_fail(self):
        self.assertEqual(rules(dl.check_dashes(["a \u2013 b"])), ["dash"])
        self.assertEqual(rules(dl.check_dashes(["a \u2014 b"])), ["dash"])

    def test_hyphen_passes(self):
        self.assertEqual(dl.check_dashes(["a - b and co-op"]), [])

    # output and exit codes through main()
    def _run(self, argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            code = dl.main(argv)
        return code, buf.getvalue()

    def _write(self, text):
        fh = tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8")
        fh.write(text)
        fh.close()
        self.addCleanup(os.remove, fh.name)
        return fh.name

    def test_cli_clean_exit_0_and_says_skipped(self):
        code, out = self._run([self._write(CLEAN_DRAFT), "--no-network"])
        self.assertEqual(code, 0)
        self.assertIn("NOT fetched", out)
        self.assertIn("OK: no findings", out)

    def test_cli_findings_exit_1_with_line_numbers(self):
        draft = CLEAN_DRAFT.replace("A steady day", "A great ROI day")
        code, out = self._run([self._write(draft), "--no-network"])
        self.assertEqual(code, 1)
        self.assertIn("line 4: [banned-word]", out)

    def test_cli_missing_file_exit_2(self):
        code, _ = self._run(["/nonexistent/draft.md", "--no-network"])
        self.assertEqual(code, 2)

    def test_cli_empty_file_exit_2(self):
        code, _ = self._run([self._write("   \n")])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
