"""Validation of portfolio inputs, privacy rules and local persistence."""

import getpass
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from dataclasses import asdict
from datetime import date
from pathlib import Path
from unittest.mock import patch

from portfolio import (
    Registration,
    cached_registration,
    domain_name,
    get_registration,
    organization_id,
    read_portfolio,
    record_path,
    valid_date,
)
from whoxy_client import WhoxyError, api_key, save_cache, write_private


class DomainTests(unittest.TestCase):
    def test_bare_names_and_unicode(self):
        self.assertEqual(domain_name("Store.Example.TEST."), "store.example.test")
        self.assertEqual(domain_name("BÜCHER.test"), "xn--bcher-kva.test")
        self.assertEqual(domain_name("cafe\u0301.test"), domain_name("café.test"))
        self.assertEqual(domain_name("xn--fa-hia.test"), "xn--fa-hia.test")
        self.assertIsNone(domain_name("faß.test"))  # would silently map to fass.test

    def test_invalid_domain_shapes(self):
        for value in (
            None,
            1,
            True,
            [],
            "",
            "a",
            ".",
            "x..test",
            ".test",
            "a.example..",
            "a_1.test",
            "a-.test",
            "-a.test",
            "localhost",
            "192.0.2.3",
            "https://example.test",
            "*.example.test",
            "a" * 64 + ".test",
            ".".join(["a" * 63] * 4),
            "example.test\nother.test",
        ):
            with self.subTest(domain=value):
                self.assertIsNone(domain_name(value))

    def test_calendar_dates_are_strict_even_on_newer_python(self):
        self.assertEqual(valid_date("2024-02-29"), date(2024, 2, 29))
        for value in (None, 4, "20240401", "2024-W05-3", "2023-02-29", "2025-3-4", "unknown"):
            self.assertIsNone(valid_date(value))

    def test_organization_comparison_normalizes_case_and_spacing_but_keeps_punctuation(self):
        self.assertEqual(organization_id("EXAMPLE   Inc."), organization_id("Example Inc."))
        self.assertNotEqual(organization_id("Example Inc."), organization_id("Example Inc"))
        for value in ("REDACTED FOR PRIVACY", "N/A", "*****", "GDPR", "1234", "a@b.test"):
            self.assertIsNone(organization_id(value))

    def test_fails_if_hidden_input_is_unavailable(self):
        with (
            patch.dict(os.environ, {"WHOXY_API_KEY": " "}),
            patch("sys.stdin.isatty", return_value=True),
            patch("getpass.getpass", side_effect=getpass.GetPassWarning),
            self.assertRaisesRegex(WhoxyError, "hidden key"),
        ):
            api_key()


class StorageTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(workspace.name)

    def test_partial_write_preserves_previous_file_and_cleans_up(self):
        output = Path("report.txt")
        write_private(output, "original")
        with patch("pathlib.Path.replace", side_effect=OSError), self.assertRaises(OSError):
            write_private(output, "replacement")
        self.assertEqual(output.read_text(), "original")
        self.assertEqual(list(Path(".").iterdir()), [output])

    def test_cache_write_failure_keeps_paid_record_available(self):
        result = {"domain_registered": "yes", "domain_name": "example.test"}
        log = io.StringIO()
        with (
            patch("portfolio.request", return_value=result) as send,
            patch("whoxy_client.write_private", side_effect=OSError),
            redirect_stderr(log),
        ):
            record, source = get_registration("example.test")
        send.assert_called_once()
        self.assertEqual(source, "live")
        self.assertTrue(record.registered)
        self.assertIn("could not save", log.getvalue())

    @unittest.skipUnless(os.name == "posix", "needs symlinks")
    def test_cache_directory_link_never_used(self):
        Path("unrelated").mkdir()
        Path(".whoxy").symlink_to("unrelated", target_is_directory=True)
        with patch("portfolio.request") as send, self.assertRaises(WhoxyError):
            get_registration("example.test")
        send.assert_not_called()
        with self.assertRaises(WhoxyError):
            save_cache(record_path("example.test"), {})
        self.assertFalse(list(Path("unrelated").iterdir()))

    def test_invalid_cache_records_are_not_used(self):
        original = Registration("example.test", True)
        path = record_path(original.domain)
        for invalid in (
            {"domain": "other.test"},
            {"registered": "yes"},
            {"registrar": 123},
            {"organization_id": ["company"]},
            {"expiry_date": "not-a-date"},
            {"registrar": "\n"},
            {"registered": False, "registrar": "old"},
        ):
            save_cache(path, {**asdict(original), **invalid})
            self.assertIsNone(cached_registration(path))
        save_cache(path, asdict(original))
        self.assertEqual(cached_registration(path), original)

    def test_directory_in_place_of_cache_file_is_reported_before_billing(self):
        record_path("example.test").mkdir(parents=True)
        for refresh in (False, True):
            with patch("portfolio.request") as send, self.assertRaisesRegex(WhoxyError, "regular"):
                get_registration("example.test", refresh=refresh)
            send.assert_not_called()

    def test_invalid_encoding_and_duplicate_headers(self):
        path = Path("portfolio.csv")
        for body in (b"domain,organization\n\xff", b"domain,organization,domain\n"):
            path.write_bytes(body)
            with self.assertRaises(WhoxyError):
                read_portfolio(path)

    def test_bom_and_quoted_fields(self):
        path = Path("portfolio.csv")
        path.write_text('domain,organization\nexample.test,"Example, Inc."\n', encoding="utf-8-sig")
        self.assertEqual(
            read_portfolio(path)["example.test"], (organization_id("Example, Inc."), None)
        )
        data = {"status": 1, "domain_name": "example.test", "domain_registered": "yes"}
        path = Path("record.json")
        path.write_text(json.dumps(data), encoding="utf-8-sig")
        self.assertEqual(
            get_registration("example.test", path), (Registration("example.test", True), "file")
        )
