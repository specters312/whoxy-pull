"""Exercise real provider routing with synthetic HTTPS responses."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch
from urllib.parse import parse_qs, urlsplit

from portfolio import (
    cached_registration,
    get_registration,
    live_registration,
    record_path,
)
from rdap_client import CSC_HOST, CSC_PATH, REGISTRY, lookup
from whoxy_client import MAX_RESPONSE_BYTES, LookupUnavailable, WhoxyError

DOMAIN = "example.com"
KEY = "synthetic-api-placeholder"


def response(data, status=200):
    reply = Mock(status=status)
    reply.read.return_value = data if isinstance(data, bytes) else json.dumps(data).encode()
    return reply


def rdap(domain=DOMAIN, *, referral=False, company=None, registrar_id="299"):
    data = {
        "objectClassName": "domain",
        "ldhName": domain.upper(),
        "entities": [
            {
                "roles": ["registrar"],
                "publicIds": [{"type": "IANA Registrar ID", "identifier": registrar_id}],
                "vcardArray": ["vcard", [["fn", {}, "text", "Example Registrar"]]],
            }
        ],
        "events": [
            {"eventAction": "registration", "eventDate": "1998-01-01T00:15:00+01:00"},
            {"eventAction": "expiration", "eventDate": "2030-09-12T00:00:00Z"},
            {"eventAction": "last changed", "eventDate": "2020-04-30T11:10:00.123Z"},
            {"eventAction": "last update of RDAP database", "eventDate": "2026-07-01T00:00:00Z"},
        ],
    }
    if referral:
        data["links"] = [
            {"rel": "related", "href": f"https://{CSC_HOST}{CSC_PATH}{domain.upper()}"}
        ]
    if company:
        data["entities"].append(
            {
                "roles": ["registrant"],
                "vcardArray": [
                    "vcard",
                    [
                        ["fn", {}, "text", "Private Contact"],
                        ["org", {}, "text", company],
                        ["email", {}, "text", "private@example.test"],
                    ],
                ],
            }
        )
    return data


class LiveRegistrationTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(work.name)
        env = patch.dict(os.environ, {"WHOXY_API_KEY": ""})
        env.start()
        self.addCleanup(env.stop)
        network = patch("http.client.HTTPSConnection", autospec=True)
        self.https = network.start()
        self.addCleanup(network.stop)
        self.conn = self.https.return_value

    def test_public_lookup_verifies_referral_projects_fields_and_reuses_cache(self):
        self.conn.getresponse.side_effect = [
            response(rdap(referral=True)),
            response(rdap(company=["Example Corporation", "Private Department"])),
        ]
        record, source = get_registration(DOMAIN)
        self.assertEqual((source, record.provider), ("live", "rdap"))
        self.assertTrue(record.registered)
        self.assertEqual(record.registrant_organization, "Example Corporation")
        self.assertEqual(record.registrar, "Example Registrar")
        self.assertEqual(record.create_date, "1997-12-31")
        self.assertEqual(record.update_date, "2020-04-30")
        self.assertEqual(record.expiry_date, "2030-09-12")
        self.assertEqual(get_registration(DOMAIN, offline=True), (record, "cache"))
        self.assertEqual(
            self.https.call_args_list, [call(REGISTRY, timeout=12), call(CSC_HOST, timeout=12)]
        )
        self.assertEqual(
            [req.args[:2] for req in self.conn.request.call_args_list],
            [("GET", "/com/v1/domain/example.com"), ("GET", CSC_PATH + DOMAIN)],
        )
        self.assertEqual(self.conn.close.call_count, 2)
        stored = record_path(DOMAIN).read_text()
        for private in ("Private", "private@", "vcard", "entities", "links"):
            self.assertNotIn(private, stored)

    def test_only_retrieval_failure_falls_back_and_key_never_reaches_rdap(self):
        os.environ["WHOXY_API_KEY"] = KEY
        self.conn.getresponse.side_effect = [
            response({"status": 0, "status_reason": "Live WHOIS Retrieval Failed"}),
            response(rdap(referral=True)),
            response(rdap(company="Example Inc.")),
        ]
        result = live_registration(DOMAIN)
        self.assertEqual(result.provider, "rdap")
        calls = self.conn.request.call_args_list
        self.assertEqual(
            parse_qs(urlsplit(calls[0].args[1]).query), {"key": [KEY], "whois": [DOMAIN]}
        )
        self.assertNotIn(KEY, str(calls[1:]))
        self.assertEqual(
            [c.args[0] for c in self.https.call_args_list], ["api.whoxy.com", REGISTRY, CSC_HOST]
        )

    def test_whoxy_only_and_other_errors_make_no_extra_request(self):
        os.environ["WHOXY_API_KEY"] = KEY
        for reason, provider in [
            ("Live WHOIS Retrieval Failed", "whoxy"),
            ("Incorrect API Key", "auto"),
            ("WHOIS Lookup API - Zero Account Balance", "auto"),
            ("Unknown", "auto"),
        ]:
            with self.subTest(reason=reason):
                self.https.reset_mock()
                self.conn.getresponse.return_value = response(
                    {"status": 0, "status_reason": reason}
                )
                with self.assertRaises(WhoxyError):
                    get_registration(DOMAIN, provider=provider)
                self.https.assert_called_once_with("api.whoxy.com", timeout=60)
        self.assertFalse(record_path(DOMAIN).exists())

    def test_explicit_source_never_returns_another_providers_cache(self):
        os.environ["WHOXY_API_KEY"] = KEY
        self.conn.getresponse.return_value = response(rdap("example.net", company="Example Inc."))
        row, _ = get_registration("example.net", provider="rdap")
        self.assertEqual(row.provider, "rdap")
        with self.assertRaises(WhoxyError):
            get_registration("example.net", provider="whoxy", offline=True)
        self.https.assert_called_once_with(REGISTRY, timeout=12)
        self.assertEqual(self.conn.request.call_args.args[1], "/net/v1/domain/example.net")
        self.assertNotIn(KEY, str(self.conn.request.call_args))

    def test_registrar_failure_or_mismatch_does_not_override_verified_registry_dates(self):
        for detail in (
            response(rdap("different.com", company="Wrong Inc.")),
            response(rdap(company="Wrong Inc.", registrar_id="999")),
            response(rdap(company="REDACTED FOR PRIVACY")),
            response({}, status=429),
            response(b"not json"),
            TimeoutError(),
        ):
            self.conn.getresponse.side_effect = [response(rdap(referral=True)), detail]
            result = live_registration(DOMAIN)
            self.assertTrue(result.registered)
            self.assertEqual(result.expiry_date, "2030-09-12")
            self.assertIsNone(result.registrant_organization)
            self.assertIsNone(result.organization_id)

    def test_no_unverified_referral_and_no_arbitrary_host_or_subdomain(self):
        for domain in ("sub.example.com", "example.org", "/example.com", "example.com/path"):
            with self.assertRaises(LookupUnavailable):
                lookup(domain)
        self.https.assert_not_called()
        for ref in (
            "https://another.test/domain/example.com",
            f"https://{CSC_HOST}{CSC_PATH}other.com",
        ):
            data = rdap(referral=True)
            data["links"][0]["href"] = ref
            self.conn.getresponse.return_value = response(data)
            self.assertIsNone(live_registration(DOMAIN).organization_id)
        self.conn.getresponse.return_value = response(rdap(referral=True, registrar_id="987"))
        self.assertIsNone(live_registration(DOMAIN).organization_id)
        self.assertEqual(self.https.call_args_list, [call(REGISTRY, timeout=12)] * 3)

    def test_malformed_or_missing_registry_response_cannot_replace_a_valid_record(self):
        self.conn.getresponse.return_value = response(rdap())
        previous, _ = get_registration(DOMAIN)
        for bad in (
            response({}, 302),
            response({"errorCode": 404}, 404),
            response({}, 503),
            response(b"not json"),
            response(b" " * (MAX_RESPONSE_BYTES + 1)),
            response({"objectClassName": "entity", "ldhName": DOMAIN}),
            response(rdap("other.com")),
            response(None),
            TimeoutError(),
            OSError(),
        ):
            self.conn.getresponse.side_effect = [bad]
            with self.assertRaises(LookupUnavailable):
                get_registration(DOMAIN, refresh=True)
            self.assertEqual(cached_registration(record_path(DOMAIN)), previous)

    def test_missing_or_personal_fields_are_not_exposed(self):
        for name in ("Person Name", "private@example.com", "Registrant Privacy Inc.", "Org\nInc."):
            data = rdap(company=name)
            data["events"] = [None, {"eventAction": "expiration", "eventDate": "not-a-date"}]
            self.conn.getresponse.return_value = response(data)
            result = live_registration(DOMAIN)
            self.assertIsNone(result.expiry_date)
            self.assertIsNone(result.registrant_organization)
