"""Exercise the SDK over real stdio and replace the optional paid API in memory."""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp import Client, StdioServerParameters
from mcp_types import ElicitResult

from whoxy_client import WhoxyError, check_response
from whoxy_mcp import client_config, create_server

ROOT = Path(__file__).resolve().parents[1]
RECORDS = ROOT / "examples" / "records.json"
CSV = ROOT / "examples" / "holdings.csv"
HISTORY = ROOT / "examples" / "history.json"
EXAMPLE = ("--record", str(RECORDS), "--portfolio", str(CSV))
TEST_SECRET = "placeholder-used-for-tests"


class ServerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(workspace.name)
        env = patch.dict(os.environ, {"WHOXY_API_KEY": TEST_SECRET})
        env.start()
        self.addCleanup(env.stop)
        api = patch("portfolio.request", side_effect=AssertionError("Unexpected Live WHOIS"))
        self.request = api.start()
        self.addCleanup(api.stop)

    async def test_generated_config_launches_real_client_in_both_protocol_modes(self):
        result = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, str(ROOT / "whoxy_mcp.py"), "--print-config", *EXAMPLE],
            capture_output=True,
            text=True,
            check=True,
            timeout=15,
        )
        self.assertNotIn(TEST_SECRET, result.stdout + result.stderr)
        config = json.loads(result.stdout)["mcpServers"]["whoxy"]
        self.assertEqual(config["command"], sys.executable)
        self.assertNotIn("env", config)
        target = StdioServerParameters(**config)

        async def choose_older_record(context, params):
            fields = params.requested_schema["properties"]
            self.assertEqual(set(fields), {"record_id"})
            options = fields["record_id"]["oneOf"]
            self.assertEqual(len(options), 2)
            self.assertIn("Original Registrar", options[1]["title"])
            return ElicitResult(action="accept", content={"record_id": options[1]["const"]})

        for mode in ("auto", "legacy"):
            with self.subTest(mode=mode):
                async with Client(
                    target,
                    mode=mode,
                    elicitation_callback=choose_older_record,
                    read_timeout_seconds=15,
                ) as client:
                    tools = (await client.list_tools()).tools
                    self.assertEqual(
                        {t.name for t in tools}, {"list_records", "lookup_record", "choose_record"}
                    )
                    for tool in tools:
                        self.assertTrue(tool.annotations.read_only_hint)
                        self.assertFalse(tool.annotations.open_world_hint)
                        self.assertTrue(tool.output_schema)
                        inputs = set(tool.input_schema["properties"])
                        self.assertTrue(
                            inputs.isdisjoint({"path", "key", "domain", "selection", "live"})
                        )

                    listed = await client.call_tool(
                        "list_records", {"query": "example", "limit": 1}
                    )
                    self.assertFalse(listed.is_error)
                    self.assertEqual(listed.structured_content["next_offset"], 1)
                    self.assertEqual(listed.structured_content["total"], 2)
                    chosen = await client.call_tool("choose_record", {"query": "example.test"})
                    self.assertFalse(chosen.is_error, chosen.content)
                    self.assertEqual(chosen.structured_content["registrar"], "Original Registrar")
                    detail = await client.call_tool(
                        "lookup_record", {"record_id": chosen.structured_content["record_id"]}
                    )
                    self.assertEqual(chosen.structured_content, detail.structured_content)
                    self.assertNotIn("company_name", str(detail.content))
                    self.assertNotIn("organization_id", str(detail.content))

    async def test_json_cli_and_mcp_resolve_the_same_id_without_form_support(self):
        async with Client(create_server(record_file=RECORDS, portfolio_file=CSV)) as client:
            listed = await client.call_tool("list_records", {"query": "store"})
            record_id = listed.structured_content["records"][0]["record_id"]
            detail = await client.call_tool("lookup_record", {"record_id": record_id})
            cli = await asyncio.to_thread(
                subprocess.run,
                [sys.executable, str(ROOT / "whoxy-company.py"), *EXAMPLE, "--select", record_id],
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            )
            self.assertEqual(json.loads(cli.stdout), detail.structured_content)
            self.assertEqual(detail.structured_content["portfolio_matches"], ["example.test"])
        self.request.assert_not_called()

    async def test_selection_reloads_the_configured_file(self):
        path = Path("test.json")
        path.write_bytes(RECORDS.read_bytes())
        async with Client(create_server(record_file=path)) as client:
            listed = await client.call_tool("list_records", {})
            record_id = listed.structured_content["records"][0]["record_id"]
            path.write_text("[]")
            missing = await client.call_tool("lookup_record", {"record_id": record_id})
            self.assertTrue(missing.is_error)
            self.assertIn("Record unavailable", missing.content[0].text)
            empty = await client.call_tool("choose_record", {})
            self.assertTrue(empty.is_error)
            path.write_text("{")
            self.assertTrue((await client.call_tool("list_records", {})).is_error)
        self.request.assert_not_called()

    async def test_no_implicit_live_request_on_cancel_or_decline(self):
        for action in ("cancel", "decline"):

            async def respond(context, params, action=action):
                return ElicitResult(action=action)

            server = create_server(portfolio_file=CSV, allow_live=True)
            async with Client(server, elicitation_callback=respond) as client:
                outcome = await client.call_tool("choose_record", {})
                self.assertTrue(outcome.is_error)
                self.assertIn("cancelled", outcome.content[0].text)
        self.request.assert_not_called()

    async def test_live_requires_server_option_and_form_opt_in_for_a_csv_row(self):
        self.request.side_effect = None
        self.request.return_value = {
            "status": 1,
            "domain_name": "store.test",
            "domain_registered": "yes",
            "registrant_contact": {
                "company_name": "Example Cooperative",
                "email_address": "private",
            },
            "raw_whois": "private",
        }
        for mode in ("auto", "legacy"):
            for enabled in (None, False, True):
                self.request.reset_mock()

                async def respond(context, params, enabled=enabled):
                    fields = params.requested_schema["properties"]
                    self.assertFalse(fields["live"].get("default", False))
                    self.assertIn("1 Whoxy credit", fields["live"]["title"])
                    answer = {"record_id": fields["record_id"]["oneOf"][0]["const"]}
                    if enabled is not None:
                        answer["live"] = enabled
                    return ElicitResult(action="accept", content=answer)

                server = create_server(portfolio_file=CSV, allow_live=True)
                async with Client(server, mode=mode, elicitation_callback=respond) as client:
                    outcome = await client.call_tool("choose_record", {"query": "store.test"})
                self.assertFalse(outcome.is_error, outcome.content)
                self.assertNotIn("private", str(outcome.content))
                self.assertNotIn(TEST_SECRET, str(outcome.content))
                if enabled:
                    self.request.assert_called_once_with(whois="store.test")
                    self.assertEqual(outcome.structured_content["source"], "live")
                    async with Client(server) as client:
                        original = await client.call_tool(
                            "lookup_record", {"record_id": outcome.structured_content["record_id"]}
                        )
                        self.assertEqual(original.structured_content["source"], "portfolio")
                    self.request.assert_called_once()
                else:
                    self.request.assert_not_called()
                    self.assertEqual(outcome.structured_content["source"], "portfolio")
                    self.assertIsNone(outcome.structured_content["registered"])
        self.assertFalse(list(Path(".").iterdir()))

    async def test_live_retrieval_error_keeps_the_local_record_unverified(self):
        def unavailable(**params):
            return check_response({"status": 0, "status_reason": "Live WHOIS Retrieval Failed"})

        async def respond(context, params):
            item = params.requested_schema["properties"]["record_id"]["oneOf"][0]
            return ElicitResult(action="accept", content={"record_id": item["const"], "live": True})

        self.request.side_effect = unavailable
        for mode in ("auto", "legacy"):
            self.request.reset_mock()
            server = create_server(portfolio_file=CSV, allow_live=True)
            async with Client(server, mode=mode, elicitation_callback=respond) as client:
                query = {"query": "store.test"}
                failure = await client.call_tool("choose_record", query)
                self.assertTrue(failure.is_error)
                self.assertIn("registration status is unknown", failure.content[0].text)
                self.assertNotIn(TEST_SECRET, str(failure.content))
                listed = await client.call_tool("list_records", query)
                record_id = listed.structured_content["records"][0]["record_id"]
                local = await client.call_tool("lookup_record", {"record_id": record_id})
                self.assertEqual(local.structured_content["source"], "portfolio")
                self.assertIsNone(local.structured_content["registered"])
            self.request.assert_called_once_with(whois="store.test")
        self.assertFalse(list(Path(".").iterdir()))

    async def test_wrong_page_or_invalid_id_is_not_a_live_selection(self):
        async def respond(context, params):
            return ElicitResult(action="accept", content={"record_id": "absent", "live": True})

        server = create_server(portfolio_file=CSV, allow_live=True)
        async with Client(server, elicitation_callback=respond) as client:
            self.assertTrue((await client.call_tool("choose_record", {})).is_error)
            self.assertTrue((await client.call_tool("list_records", {"limit": 0})).is_error)
            self.assertTrue(
                (await client.call_tool("lookup_record", {"record_id": "absent"})).is_error
            )
        self.request.assert_not_called()

    async def test_missing_configured_file_does_not_reveal_the_path(self):
        path = Path("restricted-input-file.csv")
        async with Client(create_server(portfolio_file=path)) as client:
            error = await client.call_tool("list_records", {})
        self.assertTrue(error.is_error)
        self.assertNotIn(path.name, error.content[0].text)
        self.assertNotIn(TEST_SECRET, str(client_config(None, path, True)))

    async def test_history_form_opens_the_chosen_capture_without_current_expiry_claims(self):
        async def respond(context, params):
            fields = params.requested_schema["properties"]
            self.assertNotIn("live", fields)
            options = fields["record_id"]["oneOf"]
            self.assertEqual(len(options), 3)
            self.assertIn("2016-01-04", options[-1]["title"])
            self.assertIn("Original Company Inc.", options[-1]["title"])
            self.assertIn("expiry then", options[-1]["title"])
            return ElicitResult(action="accept", content={"record_id": options[-1]["const"]})

        server = create_server(record_file=HISTORY)
        async with Client(server, elicitation_callback=respond) as client:
            report = await client.call_tool("choose_record", {"query": "example.test"})
            self.assertFalse(report.is_error, report.content)
            data = report.structured_content
            self.assertEqual(data["source"], "history")
            self.assertEqual(data["query_time"], "2016-01-04 09:00:00")
            self.assertIsNone(data["days_to_expiry"])
            self.assertNotIn("registrant_contact", str(report.content))
            reopened = await client.call_tool("lookup_record", {"record_id": data["record_id"]})
            self.assertEqual(reopened.structured_content, data)
        self.request.assert_not_called()

    async def test_free_live_mode_needs_no_key_and_still_requires_form_consent(self):
        del os.environ["WHOXY_API_KEY"]
        path = Path("portfolio.csv")
        path.write_text("domain,organization\nexample.com,Example Corporation\n")
        config = client_config(None, path, True, "rdap")
        self.assertEqual(config["mcpServers"]["whoxy"]["args"][-2:], ["--provider", "rdap"])
        with self.assertRaises(WhoxyError):
            create_server(portfolio_file=path, provider="rdap")

        with patch("portfolio.rdap_client.lookup") as registry:
            for enabled in (False, True):

                async def respond(context, params, enabled=enabled):
                    fields = params.requested_schema["properties"]
                    self.assertIn("free", fields["live"]["title"])
                    option = fields["record_id"]["oneOf"][0]
                    return ElicitResult(
                        action="accept", content={"record_id": option["const"], "live": enabled}
                    )

                registry.return_value = {"organization": "Example Corporation"}
                server = create_server(portfolio_file=path, allow_live=True, provider="rdap")
                async with Client(server, elicitation_callback=respond) as client:
                    reply = await client.call_tool("choose_record", {})
                    self.assertFalse(reply.is_error, reply.content)
                    if enabled:
                        registry.assert_called_once_with("example.com")
                        self.assertEqual(reply.structured_content["provider"], "rdap")
                        self.assertEqual(
                            reply.structured_content["registrant_organization"],
                            "Example Corporation",
                        )
                    else:
                        registry.assert_not_called()
                        self.assertEqual(reply.structured_content["source"], "portfolio")
        self.request.assert_not_called()
        self.assertFalse(Path(".whoxy").exists())

    def test_live_server_requires_key_and_explicit_portfolio(self):
        with self.assertRaises(WhoxyError):
            create_server(allow_live=True)
        with self.assertRaises(WhoxyError):
            create_server(allow_live=True, portfolio_file=CSV, record_file=RECORDS)
        del os.environ["WHOXY_API_KEY"]
        with self.assertRaisesRegex(WhoxyError, "WHOXY_API_KEY"):
            create_server(allow_live=True, portfolio_file=CSV)
