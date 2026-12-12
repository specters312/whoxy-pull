"""Single-page history, local selection, and separation from current WHOIS."""

import io
import json
import os
import runpy
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from portfolio import record_path
from record_catalog import RecordCatalog
from whoxy_client import WhoxyError
from whoxy_history import cached_history, get_history, history_path, parse_history

ROOT = Path(__file__).resolve().parents[1]
HISTORY = ROOT / "examples/history.json"
DOMAIN = "example.test"
MAIN = runpy.run_path(str(ROOT / "whoxy-company.py"))["main"]
KEY = "fictional-history-key"


class HistoryTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(work.name)
        env = patch.dict(os.environ, {"WHOXY_API_KEY": KEY})
        env.start()
        self.addCleanup(env.stop)
        network = patch("http.client.HTTPSConnection", autospec=True)
        self.conn = network.start().return_value
        self.addCleanup(network.stop)
        self.data = json.loads(HISTORY.read_text())
        self.reply(self.data)

    def reply(self, data):
        response = self.conn.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps(data).encode()

    def cli(self, *args, keys="", status=0):
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.stdin", io.StringIO(keys)), redirect_stdout(out), redirect_stderr(err):
            try:
                code = MAIN(list(args))
            except SystemExit as error:
                code = error.code
        self.assertEqual(code, status, msg=err.getvalue() + out.getvalue())
        self.assertNotIn(KEY, out.getvalue() + err.getvalue())
        if status in (0, 3):
            self.assertEqual(err.getvalue(), "")
        return out.getvalue()

    def test_one_history_page_reopens_in_cli_catalog_and_never_as_current(self):
        page = json.loads(self.cli("EXAMPLE.TEST.", "--history", "--json"))
        self.assertFalse(page["partial"])
        self.assertEqual(page["total_results"], 3)
        self.assertEqual(page["records"][0]["query_time"], "2024-11-08 18:45:00")
        self.assertEqual(page["records"][1]["registrant_organization"], "Example Corporation")
        self.assertIsNone(page["records"][0]["registered"])
        self.assertEqual(page["records"][-1]["source"], "history")
        self.assertFalse(record_path(DOMAIN).exists())
        self.cli(DOMAIN, "--offline", status=1)
        path = history_path(DOMAIN)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        os.utime(path, (1, 1))
        listed = json.loads(self.cli("--list-records", "--query", DOMAIN))
        self.assertEqual(listed["records"], page["records"])
        selected = page["records"][-1]["record_id"]
        detail = json.loads(self.cli("--select", selected, "--check-expiry", "10", status=3))
        self.assertIsNone(detail["days_to_expiry"])
        self.assertEqual(detail["registrar"], "Original Registrar")
        self.assertEqual(detail["portfolio_matches"], [])
        self.assertIn("3 of 3", self.cli(DOMAIN, "--history"))
        self.conn.request.assert_called_once()
        path = self.conn.request.call_args.args[1]
        self.assertEqual(parse_qs(urlsplit(path).query), {"history": [DOMAIN], "key": [KEY]})

    def test_history_never_overwrites_a_current_registration(self):
        self.reply({"status": 1, "domain_name": DOMAIN, "domain_registered": "yes"})
        self.cli(DOMAIN)
        before = record_path(DOMAIN).read_bytes()
        self.reply(self.data)
        self.cli(DOMAIN, "--history")
        self.assertEqual(record_path(DOMAIN).read_bytes(), before)
        listing = RecordCatalog().page(DOMAIN)
        self.assertEqual(listing.total, 4)
        self.assertEqual(
            [r.source for r in listing.records], ["cache", "history", "history", "history"]
        )
        self.assertEqual(self.conn.request.call_count, 2)

    def test_partial_results_are_explicit_and_no_cursor_is_followed(self):
        self.reply({**self.data, "total_results": 101, "total_pages": 2, "search_after": "opaque"})
        page = json.loads(self.cli(DOMAIN, "--history", "--json"))
        self.assertTrue(page["partial"])
        self.assertEqual((page["loaded_results"], page["total_results"]), (3, 101))
        self.assertIn("Later captures may be missing", self.cli(DOMAIN, "--history", "--offline"))
        self.assertNotIn("opaque", history_path(DOMAIN).read_text())
        self.conn.request.assert_called_once()

    def test_empty_history_is_an_answer_and_not_rebilled(self):
        self.reply({**self.data, "whois_records": [], "total_results": 0, "current_results": 0})
        self.assertIn("No historical", self.cli(DOMAIN, "--history"))
        self.assertIn("No historical", self.cli("-i", DOMAIN, "--history", "--offline"))
        self.assertEqual(RecordCatalog().page().total, 0)
        self.conn.request.assert_called_once()

    def test_picker_requires_confirmation_and_reuses_history_without_new_credits(self):
        for keys in ("", "no\n", "\n"):
            self.assertIn("Cancelled", self.cli("-i", DOMAIN, "--history", keys=keys))
        self.cli("-i", DOMAIN, "--history", "--offline", status=1)
        self.conn.request.assert_not_called()
        text = self.cli("-i", DOMAIN, "--history", keys="y\n2\nb\n3\n\n")
        self.assertIn("Example Corporation", text)
        self.assertIn("Original Company Inc.", text)
        self.assertIn("Expiry then", text)
        self.assertNotIn("past the recorded expiry", text)
        cached = self.cli("-i", DOMAIN, keys="1\nh\n3\n\n")
        self.assertIn("Original Registrar", cached)
        self.assertNotIn("One history credit", cached)
        self.conn.request.assert_called_once()

    def test_saved_history_wrapper_scoped_to_file_and_duplicates_accounted_for(self):
        self.data["whois_records"][1] = self.data["whois_records"][0]
        path = Path("archive.json")
        path.write_text(json.dumps(self.data))
        listing = json.loads(self.cli("--list-records", "--record", str(path)))
        self.assertEqual(listing["total"], 2)
        self.assertEqual(listing["records"][-1]["capture_count"], 2)
        text = self.cli("-i", DOMAIN, "--record", str(path), keys="2\n\n")
        self.assertIn("2 identical archive entries", text)
        self.cli(DOMAIN, "--record", str(path), status=1)
        self.assertFalse(Path(".whoxy").exists())
        self.conn.request.assert_not_called()

    def test_private_archive_fields_are_dropped_from_storage_and_results(self):
        item = self.data["whois_records"][0]
        item["registrant_contact"] = {
            "company_name": "Contact Privacy Inc.",
            "name": "Private Name",
            "email_address": "private@example.test",
        }
        item["raw_whois"] = "do not retain"
        self.reply(self.data)
        text = self.cli(DOMAIN, "--history", "--json") + history_path(DOMAIN).read_text()
        for private in ("Privacy Inc.", "Private Name", "private@", "do not retain", KEY):
            # The registrant email is cached for --reverse, but never printed as JSON.
            self.assertNotIn(private, text.partition("\n")[0] if private == "private@" else text)
        self.assertIsNone(get_history(DOMAIN, offline=True)[0].snapshots[-1].record.organization_id)

    def test_mismatched_or_malformed_history_never_replaces_a_valid_page(self):
        get_history(DOMAIN)
        before = history_path(DOMAIN).read_bytes()
        old = self.data["whois_records"][0]
        for changes in (
            {"domain_name": "other.test"},
            {"current_results": 99},
            {"total_results": True},
            {"search_after": "unexpected"},
            {"whois_records": None},
            {"api_query": "other"},
            {"status": 0, "status_reason": "WHOIS History Retrieval Failed"},
        ):
            self.reply({**self.data, **changes})
            with self.assertRaises(WhoxyError):
                get_history(DOMAIN, refresh=True)
            self.assertEqual(history_path(DOMAIN).read_bytes(), before)
        for bad in (
            None,
            {**old, "query_time": "2020-02-31 12:00:00"},
            {**old, "domain_name": "wrong.test"},
            {**old, "status": 0},
        ):
            self.data["whois_records"][0] = bad
            with self.assertRaises(WhoxyError):
                parse_history(self.data)

    def test_configured_portfolio_cannot_see_an_unrelated_history_page(self):
        get_history(DOMAIN)
        path = Path("local.csv")
        path.write_text("domain,organization\nother.test,Other\n")
        self.assertEqual(RecordCatalog(portfolio_file=path).page(DOMAIN).total, 0)
        self.assertEqual(RecordCatalog(record_file=HISTORY).page(DOMAIN).total, 3)
        self.assertEqual(RecordCatalog(use_cache=False).page(DOMAIN).total, 0)
        self.conn.request.assert_called_once()

    def test_damaged_archive_and_unrelated_arguments_do_not_start_a_lookup(self):
        path = history_path(DOMAIN)
        path.parent.mkdir(parents=True)
        path.write_text('{"snapshots": []}')
        self.assertIsNone(cached_history(path))
        self.cli(DOMAIN, "--history", "--offline", status=1)
        for flags in (
            ("--balance",),
            ("--list-records",),
            ("--provider", "rdap"),
            ("--check-expiry", "1"),
            ("--record", "ignored"),
            ("--company",),
        ):
            self.cli(DOMAIN, "--history", *flags, status=2)
        self.cli("--history", status=2)
        self.cli("--provider", "rdap", "Company", status=2)
        self.cli("--provider", "rdap", "--balance", status=2)
        self.conn.request.assert_not_called()
