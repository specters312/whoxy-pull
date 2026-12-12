"""Test the terminal and JSON paths against the same local snapshots."""

import io
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from portfolio import RECORDS

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "whoxy-company.py"
main = runpy.run_path(str(CLI))["main"]
RECORDS_FILE = ROOT / "examples" / "records.json"
PORTFOLIO = ROOT / "examples" / "holdings.csv"
DEMO = ("--record", str(RECORDS_FILE), "--portfolio", str(PORTFOLIO))


class PickerTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(workspace.name)
        network = patch(
            "http.client.HTTPSConnection", side_effect=AssertionError("unexpected HTTP")
        )
        network.start()
        self.addCleanup(network.stop)
        self.rows = json.loads(RECORDS_FILE.read_text(encoding="utf-8"))

    def run_cli(self, *args, keys="", status=0, tty=False):
        out, err, user = io.StringIO(), io.StringIO(), io.StringIO(keys)
        user.isatty = out.isatty = lambda: tty
        with patch("sys.stdin", user), redirect_stdout(out), redirect_stderr(err):
            try:
                code = main(list(args))
            except SystemExit as exc:
                code = exc.code
        self.assertEqual(code, status, err.getvalue() + out.getvalue())
        if not status or status == 3:
            self.assertEqual(err.getvalue(), "")
        return out.getvalue()

    def machine(self, *args, status=0):
        return json.loads(self.run_cli(*args, status=status))

    def test_real_subprocess_json_round_trip_without_key(self):
        env = os.environ.copy()
        env.pop("WHOXY_API_KEY", None)

        def invoke(*args):
            result = subprocess.run(
                [sys.executable, "-B", str(CLI), *DEMO, *args],
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=8,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")
            return json.loads(result.stdout)

        page = invoke("--list-records", "--json", "--query", "EXAMPLE")
        self.assertEqual(page["total"], 2)
        selected = invoke("--select", page["records"][1]["record_id"])
        self.assertEqual(selected["registrar"], "Original Registrar")
        self.assertEqual(selected["query_time"], "2022-04-19 12:15:00")
        self.assertIs(selected["portfolio_organization_matches"], False)
        self.assertFalse(list(Path(".").iterdir()))

    def test_default_interactive_only_in_a_terminal(self):
        response = self.run_cli(*DEMO, tty=True, keys="2\n\n")
        self.assertIn("Choose a record", response)
        self.assertIn("Registrar    Original Registrar", response)
        self.assertIn("Choose a record", self.run_cli(tty=True, keys="q\n"))
        self.assertEqual(self.run_cli(status=2), "")

    def test_picker_handles_invalid_choices_filter_back_and_quit(self):
        text = self.run_cli("-i", *DEMO, keys="0\n99\n/unmatched\n/store\n1\nb\n/\n1\nq\n")
        self.assertIn("Choose a number shown", text)
        self.assertIn("No matches", text)
        self.assertIn("Registrar    Store Registrar", text)
        self.assertIn("Registrar    Example Registrar", text)
        self.assertNotIn("live WHOIS", text)
        self.assertEqual(text.count("Selected rec_"), 2)

    def test_numbering_is_for_the_current_page_only(self):
        Path("portfolio.csv").write_text(
            "domain,organization\n" + "".join(f"d{i:02}.test,Org\n" for i in range(12)),
            encoding="utf-8",
        )
        text = self.run_cli("-i", "--offline", keys="n\np\nn\n1\n9\n\n")
        self.assertIn("Showing 9-12 of 12", text)
        self.assertIn("Choose a number shown", text)
        self.assertIn("d08.test (portfolio)", text)
        page = self.machine("--list-records", "--limit", "4", "--offset", "4")
        self.assertEqual((page["next_offset"], page["total"]), (8, 12))
        self.assertEqual(page["records"][0]["domain"], "d04.test")
        self.assertIsNone(page["records"][0]["registered"])

    def test_confirm_checks_only_the_selected_domain_then_reuses_cache(self):
        args = ("-i", "--portfolio", str(PORTFOLIO))
        with patch("portfolio.request", return_value=self.rows[2]) as send:
            result = self.run_cli(*args, keys="4\nr\ny\n")
            send.assert_called_once_with(whois="store.test")
            self.assertIn("Run Live WHOIS for store.test?", result)
            self.assertIn("store.test (live)", result)
            cached = self.run_cli("-i", "--offline", keys="1\n\n")
            self.assertIn("store.test (cache)", cached)
            self.assertNotIn("matches your portfolio entry", cached)
            self.assertEqual(send.call_count, 1)
        self.assertEqual(len(list(RECORDS.glob("*.json"))), 1)

    def test_typed_domain_is_normalized_but_never_becomes_a_company_query(self):
        with patch("portfolio.request", return_value=self.rows[0]) as send:
            text = self.run_cli("-i", keys="A Company\nuser@example.test\nEXAMPLE.TEST.\nyes\n")
            send.assert_called_once_with(whois="example.test")
            self.assertIn("example.test (live)", text)
            self.assertIn("One credit", text)

    def test_cancel_eof_and_invalid_live_responses_never_spend(self):
        with patch("portfolio.request") as send:
            for keys in ("", "q\n", "example.test\n", "example.test\n\n", "example.test\nno\n"):
                self.run_cli("-i", keys=keys)
            self.run_cli("-i", "--portfolio", str(PORTFOLIO), keys="1\nr\nn\nq\n")
            self.run_cli("-i", "example.test", keys="not sure\n")
            send.assert_not_called()
        self.assertFalse(list(Path(".").iterdir()))

    def test_requested_domain_scopes_picker_to_matching_snapshots(self):
        text = self.run_cli("--interactive", "example.test", *DEMO, keys="2\n\n")
        self.assertIn("Showing 1-2 of 2", text)
        self.assertNotIn("Store Registrar", text)
        self.run_cli("example.test", *DEMO, status=1)
        self.run_cli("-i", "missing.test", *DEMO, status=1)

    def test_back_preserves_domain_filter_and_saved_records_stay_local(self):
        text = self.run_cli("-i", *DEMO, keys="/store\n1\nb\nunlisted.test\n1\n\n")
        self.assertGreaterEqual(text.count("Showing 1-1 of 1"), 2)
        self.assertEqual(text.count("Registrar    Store Registrar"), 2)
        self.assertIn("outside the selected record source", text)
        self.assertNotIn("One credit", text)

    def test_machine_selection_preserves_expiry_exit_code_and_json(self):
        rows = self.machine("--list-records", *DEMO)["records"]
        record = self.machine(
            "--select", rows[1]["record_id"], *DEMO, "--check-expiry", "1", status=3
        )
        self.assertEqual(record["record_id"], rows[1]["record_id"])
        self.assertLess(record["days_to_expiry"], 0)

    def test_picker_offline_mode_and_invalid_combinations(self):
        for args in (
            ("-i", "--json"),
            ("-i", "--company"),
            ("-i", "--refresh"),
            ("-i", "--balance"),
            ("-i", "user@example.test"),
            ("--offset", "3"),
        ):
            self.run_cli(*args, status=2)
        text = self.run_cli("-i", "--offline", *DEMO, keys="2\nr\ny\nq\n")
        self.assertNotIn("One credit", text)
        self.assertIn("No local records", self.run_cli("-i", "--offline"))

    def test_machine_errors_are_json_and_do_not_echo_input(self):
        Path("failed.json").write_text(
            json.dumps({"status": 0, "status_reason": "Live WHOIS Retrieval Failed"})
        )
        for args, status, code in [
            (("--list-records", "--record", "missing-file.json"), 1, "file_error"),
            (("--list-records", "--record", "failed.json", "--json"), 1, "lookup_unavailable"),
            (("--select", "arbitrary-input"), 1, "record_unavailable"),
            (("--select", "arbitrary-input", "--refresh"), 2, "usage"),
            (("--list-records", "--limit", "101"), 2, "usage"),
            (("--list-records", "--offset", "-1"), 2, "usage"),
            (("--list-records", "--select", "arbitrary-input"), 2, "usage"),
            (("--list-records", "arbitrary-input"), 2, "usage"),
            (("--select",), 2, "usage"),
        ]:
            with self.subTest(args=args):
                body = self.machine(*args, status=status)
                self.assertEqual(body["error"]["code"], code)
                self.assertNotIn("arbitrary-input", str(body))
                self.assertNotIn("missing-file", str(body))

    def test_snapshot_ids_survive_reordering_and_fail_when_contents_change(self):
        path = Path("snapshots.json")
        data = [*self.rows, self.rows[0]]
        path.write_text(json.dumps(data))
        args = ("--record", str(path))
        page = self.machine("--list-records", *args)
        self.assertEqual(page["total"], 3)
        selection = page["records"][1]["record_id"]
        path.write_text(json.dumps(list(reversed(data))))
        self.assertEqual(
            self.machine("--select", selection, *args)["registrar"], "Original Registrar"
        )
        data[1]["expiry_date"] = "2040-01-01"
        path.write_text(json.dumps(data))
        self.assertEqual(
            self.machine("--select", selection, *args, status=1)["error"]["code"],
            "record_unavailable",
        )

    def test_selection_excludes_contact_data_and_respects_local_filters(self):
        row = self.rows[0]
        row["raw_whois"] = "do not expose"
        row["registrant_contact"]["email_address"] = "private@example.test"
        Path("input.json").write_text(json.dumps(row))
        args = ("--record", "input.json", "--portfolio", str(PORTFOLIO))
        page = self.machine("--list-records", *args)
        chosen = page["records"][0]["record_id"]
        report = self.machine("--select", chosen, *args, "--filter", "retired", "--skip")
        self.assertEqual(report["portfolio_matches"], ["retired.test"])
        for secret in ("do not expose", "private@", "organization_id", "Example Cooperative"):
            self.assertNotIn(secret, str((report, page)))

    def test_cloud_portfolio_matches_use_organization_and_selected_snapshot(self):
        # A similar domain name alone is insufficient evidence of a relationship.
        path = Path("inventory.csv")
        path.write_text(
            PORTFOLIO.read_text(encoding="utf-8").rstrip() + "\n"
            "north-cloud.test,EXAMPLE   COOPERATIVE,2099-03-01\n"
            "NORTH-CLOUD.test,Example Cooperative,2099-03-01\n"
            "example-cloud.test,Other Company,2099-03-01\n",
            encoding="utf-8",
        )
        args = ("--offline", "--record", str(RECORDS_FILE), "--portfolio", str(path))
        page = self.machine("--list-records", "--query", "example.test", *args)
        newer, older = [row["record_id"] for row in page["records"]]
        report = self.machine("--select", newer, *args)
        self.assertEqual(report["portfolio_matches"], ["north-cloud.test", "store.test"])
        filtered = self.machine("--select", newer, "--filter", "CLOUD", *args)
        self.assertEqual(filtered["portfolio_matches"], ["north-cloud.test"])
        prior = self.machine("--select", older, *args)
        self.assertIs(prior["portfolio_organization_matches"], False)
        self.assertEqual(prior["portfolio_matches"], [])
        text = self.run_cli("-i", "example.test", *args, keys="1\nb\n2\n\n")
        self.assertEqual(text.count("north-cloud.test"), 1)
        self.assertNotIn("example-cloud.test", text)
        self.assertIn("Skipped local matching", text)
        self.assertFalse(Path(".whoxy").exists())

    def test_bad_input_or_empty_array_does_not_trigger_a_live_request(self):
        args = ("--list-records", "--record", "bad.json")
        for invalid in ("{", "[1]", '[{"status": 1}]'):
            Path("bad.json").write_text(invalid)
            self.assertEqual(self.machine(*args, status=1)["error"]["code"], "invalid_data")
        Path("bad.json").write_text("[]")
        self.assertEqual(self.machine(*args), {"total": 0, "records": [], "next_offset": None})
