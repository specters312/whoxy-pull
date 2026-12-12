"""One domain, a company choice, then every reverse WHOIS page. HTTPS is always faked."""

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

ROOT = Path(__file__).resolve().parents[1]
main = runpy.run_path(str(ROOT / "whoxy-company.py"))["main"]
KEY = "fictitious-test-key"
LIST = Path("domains_example.test.txt")
PARTIAL = Path("domains_example.test.partial.txt")


def whois(org="Example, Inc.", **fields):
    return {
        "status": 1,
        "domain_name": "example.test",
        "domain_registered": "yes",
        "registrant_contact": {"company_name": org},
        **fields,
    }


def page(*names, total=None, after=None, expiry="2099-01-01"):
    rows = [{"domain_name": name, "expiry_date": expiry} for name in names]
    data = {"status": 1, "search_result": rows, "current_results": len(rows)}
    if total is not None:
        data["total_results"] = total
    if after:
        data["search_after"] = after
    return data


class ReverseTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(workspace.name)
        env = patch.dict(os.environ, {"WHOXY_API_KEY": KEY})
        env.start()
        self.addCleanup(env.stop)
        https = patch("http.client.HTTPSConnection", autospec=True)
        self.conn = https.start().return_value
        self.addCleanup(https.stop)
        self.conn.getresponse.return_value.status = 200

    def run_cli(self, *args, keys="", replies=(), status=0):
        """Every reply must be used, so an unexpected paid request fails the test."""
        self.conn.request.reset_mock()
        read = self.conn.getresponse.return_value.read
        read.side_effect = [
            r if isinstance(r, BaseException) else json.dumps(r).encode() for r in replies
        ]
        out, err = io.StringIO(), io.StringIO()
        with patch("sys.stdin", io.StringIO(keys)), redirect_stdout(out), redirect_stderr(err):
            try:
                code = main(list(args))
            except SystemExit as exc:
                code = exc.code
        text = out.getvalue() + err.getvalue()
        self.assertEqual(code, status, text)
        self.assertNotIn(KEY, text)
        self.assertEqual(self.conn.request.call_count, len(replies), text)
        return text

    def reverse(self, *args, **kwargs):
        return self.run_cli("example.test", "--reverse", *args, **kwargs)

    def sent(self):
        queries = [
            parse_qs(urlsplit(call.args[1]).query) for call in self.conn.request.call_args_list
        ]
        return [{k: v[0] for k, v in q.items() if k != "key"} for q in queries]

    def test_one_domain_to_every_page_then_cached(self):
        replies = [
            whois(),
            page("b.test", "a.test", total=250, after="c1"),
            page("a.test", "c.test", after="c2"),
            page("d.test"),
        ]
        text = self.reverse(keys="1\ny\ny\n", replies=replies)
        search = {"reverse": "whois", "company": "Example, Inc."}
        self.assertEqual(
            self.sent(),
            [
                {"whois": "example.test"},
                search,
                {**search, "search_after": "c1"},
                {**search, "search_after": "c2"},
            ],
        )
        self.assertIn("up to 3 credits", text)
        self.assertEqual(LIST.read_text(), "a.test\nb.test\nc.test\nd.test\n")
        self.assertFalse(list(Path(".whoxy").glob("*.partial.json")))
        self.reverse(keys="1\n")
        self.reverse("--offline", "--filter", "c.", keys="1\n")
        self.assertEqual(LIST.read_text(), "c.test\n")

    def test_nothing_is_bought_without_a_yes(self):
        self.reverse(keys="", replies=[whois()])
        for keys in ("q\n", "1\n", "1\nn\n", "9\nq\n"):
            self.reverse(keys=keys)
        self.assertFalse(list(Path(".").glob("domains_*")))

    def test_declined_pages_are_kept_and_resumed(self):
        first = page("a.test", total=150, after="c1")
        text = self.reverse(keys="1\ny\nn\n", replies=[whois(), first])
        self.assertIn("INCOMPLETE", text)
        self.assertEqual(PARTIAL.read_text(), "a.test\n")
        self.assertFalse(LIST.exists())
        self.reverse(keys="1\ny\n", replies=[page("b.test")])
        self.assertEqual(self.sent()[0]["search_after"], "c1")
        self.assertEqual(LIST.read_text(), "a.test\nb.test\n")
        self.assertFalse(PARTIAL.exists())

    def test_failure_or_interrupt_midway_resumes_at_the_failed_page(self):
        start = [whois(), page("a.test", total=300, after="c1"), page("b.test", after="c2")]
        text = self.reverse(keys="1\ny\ny\n", replies=[*start, TimeoutError()], status=1)
        self.assertIn("Completed pages are saved", text)
        self.reverse(keys="1\ny\n", replies=[KeyboardInterrupt()], status=130)
        self.reverse(keys="1\ny\n", replies=[page("c.test")])
        self.assertEqual(self.sent()[0]["search_after"], "c2")
        self.assertEqual(LIST.read_text(), "a.test\nb.test\nc.test\n")

    def test_interrupted_refresh_resumes_instead_of_returning_the_old_search(self):
        self.reverse(keys="1\ny\n", replies=[whois(), page("old.test", total=1)])
        first = page("a.test", total=150, after="c1")
        text = self.reverse("--refresh", keys="1\ny\nn\n", replies=[first])
        self.assertIn("without --refresh", text)
        self.assertEqual(LIST.read_text(), "old.test\n")
        self.reverse(keys="1\ny\n", replies=[page("b.test")])
        self.assertEqual(LIST.read_text(), "a.test\nb.test\n")

    def test_expired_cursor_restarts_cleanly(self):
        first = page("a.test", total=150, after="c1")
        self.reverse(keys="1\ny\nn\n", replies=[whois(), first])
        reason = "The pagination cursor is invalid or has expired. Please restart the search."
        bad = {"status": 0, "status_reason": reason}
        self.assertIn("start over", self.reverse(keys="1\ny\n", replies=[bad], status=1))
        self.reverse(keys="1\ny\n", replies=[page("z.test", total=1)])
        self.assertEqual(LIST.read_text(), "z.test\n")

    def test_underestimated_count_asks_again(self):
        replies = [
            whois(),
            page("a.test", total=2, after="c1"),
            page("b.test", after="c2"),
        ]
        self.reverse(keys="1\ny\ny\nn\n", replies=replies)
        self.assertEqual(PARTIAL.read_text(), "a.test\nb.test\n")

    def test_repeated_cursor_stops(self):
        replies = [whois(), page("a.test", total=900, after="c1"), page("b.test", after="c1")]
        self.assertIn("repeated", self.reverse(keys="1\ny\ny\n", replies=replies, status=1))

    def test_history_adds_older_names_and_all_are_merged(self):
        history = {
            "status": 1,
            "domain_name": "example.test",
            "whois_records": [
                {
                    "domain_name": "example.test",
                    "query_time": f"201{i}-01-01 00:00:00",
                    "registrant_contact": {"company_name": org},
                }
                for i, org in enumerate(("Old Example LLC", "EXAMPLE, INC."))
            ],
        }
        replies = [whois(), history, page("a.test", total=1), page("b.test", total=1)]
        text = self.reverse(keys="h\ny\na\ny\ny\n", replies=replies)
        companies = [q["company"] for q in self.sent()[2:]]
        self.assertEqual(companies, ["Example, Inc.", "Old Example LLC"])
        self.assertIn("last seen 2010-01-01", text)
        self.assertEqual(LIST.read_text(), "a.test\nb.test\n")

    def test_hidden_name_can_be_typed_and_expired_domains_are_listed(self):
        old = page("a.test", total=1, expiry="2001-01-01")
        text = self.reverse(keys="Example Inc\ny\n", replies=[whois("*****"), old])
        self.assertIn("No company name or email found", text)
        self.assertEqual(LIST.read_text(), "a.test\n")
        self.assertEqual(Path("domains_example.test.unexpired.txt").read_text(), "")
        self.assertIn("may still be live", text)

    def test_key_is_prompted_once_for_all_pages(self):
        self.reverse(keys="q\n", replies=[whois()])
        del os.environ["WHOXY_API_KEY"]
        replies = [page("a.test", total=250, after="c1"), page("b.test", after="c2"), page()]
        with patch("reverse_search.api_key", return_value=KEY) as prompt:
            self.reverse(keys="1\ny\ny\n", replies=replies)
        prompt.assert_called_once()

    def test_picker_action(self):
        self.reverse(keys="q\n", replies=[whois()])
        self.run_cli("-i", keys="1\nc\ny\n", replies=[page("a.test", total=1)])
        self.assertEqual(self.sent()[0]["company"], "Example, Inc.")
        self.assertEqual(LIST.read_text(), "a.test\n")

    def test_selected_history_record_is_the_one_searched(self):
        rows = [
            {
                "domain_name": "example.test",
                "query_time": f"201{i}-01-01 00:00:00",
                "registrant_contact": {"company_name": org},
            }
            for i, org in enumerate(("Old Example LLC", "Example, Inc."))
        ]
        history = {"status": 1, "domain_name": "example.test", "whois_records": rows}
        replies = [history, page("old.test", total=1)]
        self.run_cli("-i", "example.test", "--history", keys="y\n2\nc\ny\n", replies=replies)
        self.assertEqual(self.sent()[1]["company"], "Old Example LLC")
        self.assertEqual(LIST.read_text(), "old.test\n")

    def test_email_is_listed_and_searched(self):
        contact = {"company_name": "Example, Inc.", "email_address": "DNS@Example.test"}
        replies = [whois(registrant_contact=contact), page("a.test", total=1)]
        text = self.reverse(keys="2\ny\n", replies=replies)
        self.assertIn("dns@example.test", text)
        self.assertEqual(self.sent()[1], {"reverse": "whois", "email": "dns@example.test"})
        self.assertEqual(LIST.read_text(), "a.test\n")
        # The same address, opened from its record, reuses the saved search.
        self.run_cli("-i", keys="1\ne\n")
        both = page("b.test", total=1)
        self.reverse(keys="a\ny\n", replies=[both])
        self.assertEqual(LIST.read_text(), "a.test\nb.test\n")
        listing = self.run_cli("--list-records")
        self.assertNotIn("dns@", listing)

    def test_records_differing_only_by_email_are_both_kept(self):
        rows = [
            {
                "domain_name": "example.test",
                "query_time": "2011-01-01 00:00:00",
                "registrant_contact": {"email_address": f"{name}@example.test"},
            }
            for name in ("one", "two")
        ]
        history = {"status": 1, "domain_name": "example.test", "whois_records": rows}
        text = self.run_cli("-i", "example.test", "--history", keys="y\nq\n", replies=[history])
        self.assertIn("one@example.test", text)
        self.assertIn("two@example.test", text)

    def test_masked_and_privacy_emails_are_not_offered(self):
        for address in ("*****", "abc@domainsbyproxy.com", "not an address", "a@b@example.test"):
            contact = {"company_name": "Example, Inc.", "email_address": address}
            reply = whois(registrant_contact=contact)
            # A new domain cache each time, so every reply is used.
            for path in Path(".whoxy/records").glob("*.json"):
                path.unlink()
            text = self.reverse(keys="2\nq\n", replies=[reply])
            self.assertNotIn(address, text)

    def test_typed_email_and_history_saved_without_emails(self):
        self.reverse(keys="bad@\nOps@Example.test\ny\n", replies=[whois(), page(total=0)])
        self.assertEqual(self.sent()[1]["email"], "ops@example.test")

        def history(**contact):
            row = {"domain_name": "example.test", "query_time": "2011-01-01 00:00:00"}
            row["registrant_contact"] = contact
            return {"status": 1, "domain_name": "example.test", "whois_records": [row]}

        self.reverse(keys="h\ny\nq\n", replies=[history(company_name="Old LLC")])
        new = history(company_name="Old LLC", email_address="old@example.test")
        text = self.reverse(keys="h\ny\nq\n", replies=[new])
        self.assertIn("reload history for emails", text)
        self.assertIn("old@example.test", text)

    def test_invalid_combinations(self):
        for args in (
            ("--reverse",),
            ("Example Inc", "--reverse"),
            ("example.test", "--reverse", "--json"),
            ("example.test", "--reverse", "--history"),
            ("example.test", "--reverse", "-i"),
        ):
            self.run_cli(*args, status=2)
