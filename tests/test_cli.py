"""Exercise the real CLI in a temporary workspace with HTTPS replaced at the boundary."""

import io
import json
import os
import runpy
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from portfolio import RECORDS, utc_today

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "whoxy-company.py"
main = runpy.run_path(str(CLI))["main"]
TEST_KEY = "fictitious+test&value"
BALANCE = {
    "status": 1,
    "live_whois_balance": 10,
    "whois_history_balance": 4,
    "reverse_whois_balance": 0,
    "query_stats": {"your_ip_address": "192.0.2.1"},
}


def registration(domain="example.test", org="Example Cooperative", **fields):
    return {
        "status": 1,
        "domain_name": domain,
        "domain_registered": "yes",
        "domain_registrar": {"registrar_name": "Example Registrar"},
        "create_date": "2016-01-01",
        "expiry_date": "2099-01-02",
        "registrant_contact": {
            "company_name": org,
            "email_address": "private@example.test",
            "phone_number": "private-number",
        },
        "raw_whois": "private-raw-data",
        **fields,
    }


class CommandTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(workspace.name)
        env = patch.dict(os.environ, {"WHOXY_API_KEY": TEST_KEY})
        env.start()
        self.addCleanup(env.stop)
        https = patch("http.client.HTTPSConnection", autospec=True)
        self.https = https.start()
        self.addCleanup(https.stop)
        self.conn = self.https.return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        self.reply(registration())

    def reply(self, payload):
        self.response.read.return_value = json.dumps(payload).encode()

    def cli(self, *args, status=0):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = main(list(args))
            except SystemExit as exc:
                code = exc.code
        self.assertNotIn(TEST_KEY, out.getvalue() + err.getvalue())
        self.assertEqual(code, status, msg=err.getvalue())
        if status not in (0, 3):
            self.assertEqual(out.getvalue(), "")
            return err.getvalue()
        self.assertEqual(err.getvalue(), "")
        return out.getvalue()

    def query(self):
        method, path = self.conn.request.call_args.args
        self.assertEqual(method, "GET")
        self.assertEqual(urlsplit(path).path, "/")
        return parse_qs(urlsplit(path).query)

    def test_demo_with_real_entrypoint(self):
        env = os.environ.copy()
        env.pop("WHOXY_API_KEY", None)
        command = [
            sys.executable,
            str(CLI),
            "example.test",
            "--json",
            "--offline",
            "--record",
            str(ROOT / "examples/registration.json"),
            "--portfolio",
            str(ROOT / "examples/holdings.csv"),
        ]
        proc = subprocess.run(command, env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["portfolio_matches"], ["store.test"])
        self.assertEqual(result["source"], "file")
        self.assertFalse(list(Path.cwd().iterdir()))

    def test_balance_is_one_request_and_does_not_save_anything(self):
        self.reply(BALANCE)
        result = json.loads(self.cli("--balance", "--json"))
        self.assertEqual(result, {k: v for k, v in BALANCE.items() if k.endswith("_balance")})
        self.https.assert_called_once_with("api.whoxy.com", timeout=60)
        self.conn.request.assert_called_once()
        self.assertEqual(self.query(), {"key": [TEST_KEY], "account": ["balance"]})
        self.conn.close.assert_called_once()
        self.assertFalse(list(Path.cwd().iterdir()))

    def test_no_key_no_terminal(self):
        del os.environ["WHOXY_API_KEY"]
        with patch("sys.stdin.isatty", return_value=False):
            self.assertIn("WHOXY_API_KEY", self.cli("--balance", status=1))
        self.https.assert_not_called()

    def test_hidden_prompt(self):
        del os.environ["WHOXY_API_KEY"]
        self.reply(BALANCE)
        with (
            patch("sys.stdin.isatty", return_value=True),
            patch("getpass.getpass", return_value=TEST_KEY) as prompt,
        ):
            self.cli("--balance")
        prompt.assert_called_once()
        self.assertEqual(self.query()["key"], [TEST_KEY])

    def test_invalid_cli_and_old_positionals_do_not_echo_keys_or_make_requests(self):
        for args in [
            (),
            (TEST_KEY, "example.test"),
            ("--key", TEST_KEY, "example.test"),
            ("--balance=" + TEST_KEY,),
            ("--check-expiry", TEST_KEY, "example.test"),
            ("--offline", "--company", "sample.test", "--refresh"),
            ("--balance", "example.test"),
            ("--balance", "--offline"),
            ("--balance", "--check-expiry", "0"),
            ("example.test", "--check-expiry", "-1"),
            ("example.test", "--check-expiry", "3.5"),
            ("--refresh", "--record", "sample.json", "example.test"),
            ("--refresh", "--offline", "example.test"),
            ("https://example.test/",),
            ("example..test",),
            ("192.0.2.1",),
            ("bad@address",),
            ("../file",),
            ("example.test", "--filter", ", ,"),
            ("Company", "--portfolio", "list.csv"),
        ]:
            with self.subTest(arguments=args):
                self.cli(*args, status=2)
        self.https.assert_not_called()

    def test_only_one_domain_request_and_private_cache(self):
        result = json.loads(self.cli("EXAMPLE.test.", "--json"))
        self.assertTrue(result["registered"])
        self.assertEqual(result["source"], "live")
        self.assertEqual(result["portfolio_matches"], [])
        self.assertEqual(self.query(), {"key": [TEST_KEY], "whois": ["example.test"]})
        (path,) = RECORDS.glob("*.json")
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(RECORDS.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(RECORDS.parent.stat().st_mode), 0o700)
        for private in (TEST_KEY, "private-", "Example Cooperative", "raw_whois"):
            self.assertNotIn(private, path.read_text() + json.dumps(result))
        # The address is kept locally for --reverse, but never printed as JSON.
        self.assertNotIn("private@", json.dumps(result))
        del os.environ["WHOXY_API_KEY"]
        cached = json.loads(self.cli("--offline", "--json", "example.test"))
        self.assertEqual(cached, {**result, "source": "cache"})
        self.conn.request.assert_called_once()

    def test_local_match_finds_only_previously_entered_domains(self):
        for domain, org in (("shop.test", "Example  COOPERATIVE"), ("other.test", "Elsewhere")):
            self.reply(registration(domain, org))
            self.cli(domain)
        self.reply(registration())
        result = json.loads(self.cli("example.test", "--json"))
        self.assertEqual(result["portfolio_matches"], ["shop.test"])
        self.assertEqual(self.conn.request.call_count, 3)
        self.assertIn("shop.test", self.cli("example.test", "--offline"))
        self.assertEqual(self.conn.request.call_count, 3)

    def test_explicit_portfolio_is_the_only_source_for_comparison(self):
        self.reply(registration("cached.test"))
        self.cli("cached.test")
        self.reply(registration())
        rows = (
            "domain,organization,expiry_date\n"
            "EXAMPLE.test,Example Cooperative,\n"
            "shop.test,EXAMPLE COOPERATIVE,\n"
            "shop.test,Example Cooperative,\n"
            "closed.test,Example Cooperative,2000-01-01\n"
            "elsewhere.test,Another Organization,\n"
        )
        Path("holdings.csv").write_text(rows, encoding="utf-8")
        args = ("example.test", "--portfolio", "holdings.csv", "--json")
        self.assertEqual(json.loads(self.cli(*args))["portfolio_matches"], ["shop.test"])
        result = json.loads(self.cli(*args, "--skip", "--filter", "CLOSED"))
        self.assertEqual(result["portfolio_matches"], ["closed.test"])
        self.assertEqual(self.conn.request.call_count, 2)

    def test_default_csv_and_invalid_csv_before_billing(self):
        path = Path("portfolio.csv")
        for bad in (
            "bad,headers\n",
            "domain,organization\nnot a domain,Example\n",
            "domain,organization,expiry_date\nshop.test,Example,na\n",
            "domain,organization\nshop.test,Example\nshop.test,Other\n",
        ):
            path.write_text(bad, encoding="utf-8")
            self.cli("example.test", status=1)
        self.https.assert_not_called()
        path.write_text("domain,organization\nshop.test,Example Cooperative\n", encoding="utf-8")
        self.assertIn("shop.test", self.cli("example.test"))

    def test_redacted_private_or_missing_organization_does_not_match(self):
        for org in (None, "", "*****", "Contact Privacy Inc.", "REDACTED", "Domains By Proxy, LLC"):
            with self.subTest(org=org):
                self.reply(registration(org=org))
                data = json.loads(self.cli("example.test", "--refresh", "--json"))
                self.assertFalse(data["organization_available"])
                self.assertEqual(data["portfolio_matches"], [])
        self.assertEqual(self.conn.request.call_count, 6)

    def test_unregistered_record_drops_contact_and_old_dates(self):
        self.reply(registration(domain_registered="no"))
        data = json.loads(self.cli("example.test", "--json"))
        self.assertFalse(data["registered"])
        self.assertIsNone(data["expiry_date"])
        self.assertFalse(data["organization_available"])
        self.assertIn("Not registered", self.cli("example.test"))
        self.conn.request.assert_called_once()

    def test_renewal_check_includes_threshold_today_past_and_unknown_dates(self):
        for delta, threshold, status in [(31, 30, 0), (30, 30, 3), (0, 0, 3), (-1, 0, 3)]:
            expiry = (utc_today() + timedelta(days=delta)).isoformat()
            self.reply(registration(expiry_date=expiry))
            args = ("example.test", "--check-expiry", str(threshold))
            output = self.cli(*args, "--refresh", status=status)
            self.assertEqual("Review the renewal" in output, status == 3)
            result = json.loads(self.cli(*args, "--offline", "--json", status=status))
            self.assertEqual(result["days_to_expiry"], delta)
        for payload in (
            registration(expiry_date="2025-02-29"),
            registration(domain_registered="no"),
        ):
            self.reply(payload)
            self.cli("example.test", "--check-expiry", "14", "--refresh", status=3)

    def test_organization_mismatch_suppresses_unreliable_matches(self):
        path = Path("portfolio.csv")
        path.write_text(
            "domain,organization\nexample.test,Another Company\nshop.test,Example Cooperative\n",
            encoding="utf-8",
        )
        result = json.loads(self.cli("example.test", "--json"))
        self.assertIs(result["portfolio_organization_matches"], False)
        self.assertEqual(result["portfolio_matches"], [])
        self.assertIn("differs", self.cli("example.test", "--offline"))
        path.write_text("domain,organization\nexample.test,Example Cooperative\n", encoding="utf-8")
        self.assertIn("matches your portfolio entry", self.cli("example.test", "--offline"))
        self.conn.request.assert_called_once()

    def test_registered_with_missing_organization_or_dates(self):
        self.reply(registration(org=None, expiry_date=None, domain_registrar=None))
        text = self.cli("example.test")
        self.assertIn("No usable registrant organization", text)
        self.assertIn("Unknown", text)

    def test_reflection_in_an_otherwise_valid_record_is_discarded(self):
        self.reply(registration(domain_registrar={"registrar_name": TEST_KEY.upper()}))
        self.assertIn("credential", self.cli("example.test", status=1))
        self.assertFalse(RECORDS.exists())

    def test_interruption_never_publishes_a_file(self):
        self.conn.request.side_effect = KeyboardInterrupt
        self.assertIn("Cancelled", self.cli("example.test", status=130))
        self.conn.close.assert_called_once()
        self.assertFalse(list(Path.cwd().iterdir()))

    def test_refresh_failures_preserve_previous_record(self):
        self.cli("example.test")
        original = self.cli("example.test", "--offline")
        for data in (
            registration("wrong.test"),
            registration(domain_registered=None),
            {"status": 0},
            {"status": 0, "status_reason": "Live WHOIS Retrieval Failed"},
        ):
            self.reply(data)
            self.cli("example.test", "--refresh", status=1)
            self.assertEqual(original, self.cli("example.test", "--offline"))

    def test_provider_retrieval_failure_is_not_an_unregistered_domain(self):
        self.reply({"status": 0, "status_reason": "Live WHOIS Retrieval Failed"})
        result = json.loads(self.cli("example.test", "--check-expiry", "7", "--json", status=1))
        self.assertEqual(set(result), {"error"})
        self.assertEqual(result["error"]["code"], "lookup_unavailable")
        self.assertIn("registration status is unknown", result["error"]["message"])
        self.assertEqual(self.query(), {"key": [TEST_KEY], "whois": ["example.test"]})
        self.cli("example.test", "--offline", status=1)
        self.conn.request.assert_called_once()
        self.assertFalse(list(Path.cwd().iterdir()))

    def test_direct_json_errors_are_structured_on_stderr(self):
        Path("bad.json").write_text("{", encoding="utf-8")
        for args, status, code in (
            (("--json", "example.test", "--check-expiry", "-1"), 2, "usage"),
            (("--json=" + TEST_KEY, "example.test"), 2, "usage"),
            (("--json", "example.test", "--record", "missing.json"), 1, "file_error"),
            (("--json", "example.test", "--record", "bad.json"), 1, "invalid_data"),
        ):
            with self.subTest(code=code):
                result = json.loads(self.cli(*args, status=status))
                self.assertEqual(result["error"]["code"], code)
                self.assertNotIn("missing.json", str(result))
        self.https.assert_not_called()
        self.reply({"status": 0, "status_reason": "Incorrect API Key"})
        result = json.loads(self.cli("--balance", "--json", status=1))
        self.assertEqual(result["error"]["code"], "whoxy_error")
        self.conn.request.side_effect = KeyboardInterrupt
        result = json.loads(self.cli("example.test", "--json", status=130))
        self.assertEqual(result["error"]["code"], "cancelled")

    def test_cache_miss_corruption_and_expiry_never_bill_in_offline_mode(self):
        self.cli("--offline", "example.test", status=1)
        self.https.assert_not_called()
        self.cli("example.test")
        (path,) = RECORDS.glob("*.json")
        os.utime(path, (1, 1))
        self.cli("--offline", "example.test", status=1)
        for invalid in ("{", "{}", "null", '{"domain": "not.example", "registered": 1}'):
            path.write_text(invalid, encoding="utf-8")
            self.cli("--offline", "example.test", status=1)
        self.conn.request.assert_called_once()
        self.cli("example.test")
        self.assertEqual(self.conn.request.call_count, 2)

    def test_file_mode_never_falls_back_to_network(self):
        for text in ("{", "null", "[]", '{"status":0}', json.dumps(registration("other.test"))):
            Path("input.json").write_text(text, encoding="utf-8")
            self.cli("example.test", "--record", "input.json", status=1)
        self.cli("example.test", "--record", "missing.json", status=1)
        self.https.assert_not_called()

    def test_malformed_or_sensitive_server_errors_are_sanitized(self):
        for payload in (
            {"status": 0, "status_reason": "failure " + TEST_KEY},
            {"status": 0, "status_reason": "Incorrect API Key"},
            {"status": 0, "status_reason": "WHOIS Lookup API - Zero Account Balance"},
            {"status": 0, "status_reason": "IP Restriction Enabled: 192.0.2.1"},
            {"status": 0, "status_reason": "Account Not Active"},
            {"status": 0, "status_reason": "Invalid Domain Name"},
            {"status": 0, "status_reason": "Live WHOIS Retrieval Failed"},
            {"status": 0, "status_reason": "Whoxy is under maintenance"},
            {"status": True},
            {"status": 1},
            {**BALANCE, "live_whois_balance": -1},
            [],
            None,
        ):
            with self.subTest(payload=payload):
                self.reply(payload)
                self.assertNotIn("192.0.2.1", self.cli("--balance", status=1))
        self.response.read.return_value = b"not-json"
        self.assertIn("invalid JSON", self.cli("--balance", status=1))
        self.response.read.return_value = b"0" * (4 * 1024 * 1024 + 1)
        self.assertIn("exceeded", self.cli("--balance", status=1))

    def test_redirect_or_http_error_is_never_retried(self):
        for status in (302, 401, 429, 503):
            self.response.status = status
            self.cli("example.test", status=1)
        self.assertEqual(self.conn.request.call_count, 4)
        self.assertEqual(self.conn.close.call_count, 4)
        self.response.read.assert_not_called()
        self.assertFalse(RECORDS.exists())

    def test_transport_error_never_leaks_query_or_causes_another_lookup(self):
        for error in (TimeoutError, OSError):
            self.conn.request.side_effect = error("sensitive URL " + TEST_KEY)
            self.cli("Example Cooperative", status=1)
        self.assertEqual(self.conn.request.call_count, 2)
        self.assertFalse(list(Path.cwd().iterdir()))

    def test_manual_cache_rechecks_dates_and_filters_and_discards_contacts(self):
        today = utc_today()
        self.reply(
            {
                "status": 1,
                "search_result": [
                    {
                        "domain_name": "Today.test",
                        "expiry_date": today.isoformat(),
                        "extra": "private",
                    },
                    {"domain_name": "today.test", "expiry_date": today.isoformat()},
                    {
                        "domain_name": "expired.test",
                        "expiry_date": (today - timedelta(days=1)).isoformat(),
                    },
                    {"domain_name": "missing.test"},
                    {"domain_name": "invalid.test", "expiry_date": "unknown"},
                ],
            }
        )
        self.cli("Example Cooperative")
        (report,) = Path().glob("domains_*.txt")
        self.assertEqual(report.read_text(), "today.test\n")
        (cache,) = Path(".whoxy").glob("*.json")
        self.assertNotIn("private", cache.read_text())
        self.assertNotIn(TEST_KEY, cache.read_text())
        self.cli("Example Cooperative", "--skip", "--filter", ",INVALID, missing,")
        self.assertEqual(report.read_text(), "missing.test\ninvalid.test\n")
        self.cli("Example Cooperative", "--filter", "nothing")
        self.assertEqual(report.read_text(), "")
        self.conn.request.assert_called_once()

    def test_empty_search_is_cached_without_an_extra_charge(self):
        self.reply({"status": 1, "total_pages": 0, "total_results": 0, "search_result": []})
        for _ in range(2):
            self.assertIn("Wrote 0", self.cli("Example Cooperative"))
        self.conn.request.assert_called_once()

    def test_offline_misses_do_not_disclose_queries(self):
        for query in ("test+local@example.test", "Example Cooperative"):
            self.assertNotIn(query, self.cli(query, "--offline", status=1))
        self.https.assert_not_called()
        self.assertFalse(list(Path.cwd().iterdir()))

    def test_rejected_or_incomplete_search_does_not_replace_existing_files(self):
        self.reply({"status": 1, "search_result": [{"domain_name": "example.test"}]})
        self.cli("Example Cooperative", "--skip")
        before = {p: p.read_bytes() for p in Path(".").rglob("*") if p.is_file()}
        self.assertEqual(len(before), 2)
        for invalid in (
            {"status": 0},
            {"status": 1},
            {"status": 1, "search_result": [], "total_pages": 2},
            {"status": 1, "search_result": [], "search_after": "more"},
            {"status": 1, "search_result": [], "current_results": 1},
            {"status": 1, "search_result": [None]},
        ):
            self.reply(invalid)
            self.cli("Example Cooperative", "--refresh", status=1)
            self.assertEqual({p: p.read_bytes() for p in before}, before)
