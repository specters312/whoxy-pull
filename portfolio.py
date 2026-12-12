"""Registration summaries and local comparisons for domains already in a portfolio."""

import csv
import hashlib
import json
import os
import re
import unicodedata
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

import rdap_client
from whoxy_client import (
    CACHE,
    LookupUnavailable,
    WhoxyError,
    check_response,
    read_cache,
    request,
    save_cache,
)

RECORDS = CACHE / "records"
PROVIDERS = ("auto", "whoxy", "rdap")
DAY = 24 * 60 * 60
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
PRIVATE_ORG = re.compile(
    r"redact|privacy|private registration|registration private|whoisguard|"
    r"withheld|proxy|anonym|not disclosed|not available|data protected|"
    r"contact protection|confidential|gdpr|masked|do not publish|"
    r"whois protection|identity protect|domain protection services|"
    r"personal data|not provided|non-public|undisclosed|not applicable"
)


def domain_name(value):
    """Canonicalize a bare DNS name. Never guess a registrable parent domain."""
    if not isinstance(value, str):
        return None
    value = unicodedata.normalize("NFC", value.removesuffix(".")).lower()
    try:
        encoded = value.encode("idna")
        # Prevent the standard library's legacy IDNA mappings from silently
        # checking a different domain, e.g. transforming sharp s into "ss".
        if not value.isascii() and encoded.decode("idna") != value:
            return None
        name = encoded.decode("ascii")
    except UnicodeError:
        return None
    labels = name.split(".")
    if len(name) > 253 or len(labels) < 2 or not all(LABEL.fullmatch(s) for s in labels):
        return None
    if not re.fullmatch(r"[a-z]{2,63}|xn--[a-z0-9-]+", labels[-1]):
        return None
    return name


def valid_date(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    return None


def utc_today():
    return datetime.now(timezone.utc).date()


def organization_id(value):
    """Keep a comparison digest, never the contact object or a person's email."""
    if not isinstance(value, str):
        return None
    name = " ".join(unicodedata.normalize("NFC", value).casefold().split())
    if (
        name in ("", "n/a", "n.a.", "na", "none", "unknown", "null", "private", "individual")
        or not any(c.isalpha() for c in name)
        or not name.isprintable()
        or "@" in name
        or "*" in name
        or PRIVATE_ORG.search(name)
    ):
        return None
    return hashlib.sha256(name.encode()).hexdigest()


def record_path(domain):
    return RECORDS / (hashlib.sha256(domain.encode()).hexdigest() + ".json")


def corporate_name(value):
    """Only display recognizable business labels. Never substitute a contact's name."""
    if not organization_id(value) or not value.isprintable() or len(value) > 160:
        return None
    label = " ".join(value.split())
    if re.search(
        r"\b(?:corporation|corp|incorporated|inc|llc|ltd|limited|plc|gmbh|llp|"
        r"company|co|group|holdings|ag|bv|nv|lp)\.?$", label, re.I
    ):
        return label
    return None


def contact_email(value):
    """Return a searchable registrant address. Masked and privacy-service addresses are useless."""
    if not isinstance(value, str) or len(value) > 254:
        return None
    value = value.strip().lower()
    local, _, host = value.partition("@")
    if not re.fullmatch(r"[a-z0-9.!#$%&'+/=?^_`{|}~-]+", local) or not domain_name(host):
        return None
    return None if PRIVATE_ORG.search(value) else value


@dataclass(frozen=True)
class Registration:
    domain: str
    registered: Optional[bool]  # A CSV row alone can't confirm registration.
    registrar: Optional[str] = None
    create_date: Optional[str] = None
    update_date: Optional[str] = None
    expiry_date: Optional[str] = None
    organization_id: Optional[str] = None
    provider: str = "whoxy"
    registrant_organization: Optional[str] = None
    registrant_email: Optional[str] = None  # Terminal only. Never in JSON or MCP output.

    @classmethod
    def from_whoxy(cls, domain, data, *, source="file"):
        if domain_name(data.get("domain_name")) != domain:
            raise WhoxyError("The WHOIS response does not match the requested domain.")
        if data.get("domain_registered") == "no":
            return cls(domain, False)
        historical = source == "history"
        status_missing = historical and "domain_registered" not in data
        if data.get("domain_registered") != "yes" and not status_missing:
            raise WhoxyError("Missing or invalid registration status.")

        registrar = data.get("domain_registrar")
        name = registrar.get("registrar_name") if isinstance(registrar, dict) else None
        contact = data.get("registrant_contact")
        company = contact.get("company_name") if isinstance(contact, dict) else None
        label = corporate_name(company) if source in ("history", "live") else None
        email = contact.get("email_address") if isinstance(contact, dict) else None
        dates = {}
        for field in ("create_date", "update_date", "expiry_date"):
            if valid_date(data.get(field)):
                dates[field] = data[field]
        return cls(
            domain,
            None if status_missing else True,
            registrar=" ".join(name.split())
            if isinstance(name, str) and name.isprintable()
            else None,
            organization_id=organization_id(label if historical else company),
            registrant_organization=label,
            registrant_email=contact_email(email) if source in ("history", "live") else None,
            **dates,
        )


def validated_registration(raw, *, historical=False):
    if not isinstance(raw, dict):
        return None
    try:
        record = Registration(**raw)
    except TypeError:
        return None
    if not record.domain or domain_name(record.domain) != record.domain:
        return None
    if record.provider not in ("rdap", "whoxy"):
        return None
    if record.provider == "rdap" and (historical or not rdap_client.supported(record.domain)):
        return None
    if type(record.registered) is not bool and not (historical and record.registered is None):
        return None
    if record.registered is False and record != Registration(record.domain, False):
        return None
    if record.registrar is not None and (
        not isinstance(record.registrar, str) or not record.registrar.isprintable()
    ):
        return None
    if record.organization_id is not None and (
        not isinstance(record.organization_id, str)
        or not re.fullmatch("[0-9a-f]{64}", record.organization_id)
    ):
        return None
    label = record.registrant_organization
    if label is not None and (
        corporate_name(label) != label or organization_id(label) != record.organization_id
    ):
        return None
    email = record.registrant_email
    if email is not None and contact_email(email) != email:
        return None
    for value in (record.create_date, record.update_date, record.expiry_date):
        if value is not None and valid_date(value) is None:
            return None
    return record


def cached_registration(path, *, refresh=False):
    record = validated_registration(read_cache(path, DAY, refresh=refresh))
    if record and record_path(record.domain) == path:
        return record
    return None


def capture_time(value):
    if isinstance(value, str) and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}", value
    ):
        try:
            datetime.fromisoformat(value)
            return value
        except ValueError:
            pass
    return None


def read_record_data(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, RecursionError):
        raise WhoxyError("Invalid JSON in the WHOIS file.") from None


def saved_records(data):
    """Accept one Whoxy response or an array of independently saved responses."""
    for row in data if isinstance(data, list) else [data]:
        checked = check_response(row)
        if "whois_records" in checked or checked.get("api_query") == "whois_history":
            raise WhoxyError("Use --interactive or --list-records to choose a historical record.")
        domain = domain_name(checked.get("domain_name"))
        if not domain:
            raise WhoxyError("Invalid domain in the WHOIS file.")
        yield Registration.from_whoxy(domain, checked), capture_time(checked.get("query_time"))


def prefer_rdap(domain, provider):
    return provider == "rdap" or (
        provider == "auto"
        and rdap_client.supported(domain)
        and not os.environ.get("WHOXY_API_KEY", "").strip()
    )


def live_registration(domain, provider="auto"):
    """One Whoxy request at most. Only an explicit retrieval failure permits fallback."""
    if not prefer_rdap(domain, provider):
        try:
            return Registration.from_whoxy(domain, request(whois=domain), source="live")
        except LookupUnavailable:
            if provider != "auto" or not rdap_client.supported(domain):
                raise
    data = rdap_client.lookup(domain)
    company = data.pop("organization")
    return Registration(
        domain,
        True,
        provider="rdap",
        organization_id=organization_id(company),
        registrant_organization=corporate_name(company),
        **data,
    )


def get_registration(domain, record_file=None, *, refresh=False, offline=False, provider="auto"):
    if record_file is not None:
        data = read_record_data(record_file)
        matches = [item for item, _ in saved_records(data) if item.domain == domain]
        if not matches:
            raise WhoxyError("The WHOIS file does not contain the requested domain.")
        if len(matches) > 1:
            raise WhoxyError("Several records match. Use --interactive or --select to choose one.")
        return matches[0], "file"

    path = record_path(domain)
    cached = cached_registration(path, refresh=refresh)
    if cached is not None and provider in ("auto", cached.provider):
        return cached, "cache"
    if offline:
        raise WhoxyError("No fresh WHOIS record in the cache. Offline mode made no request.")

    record = live_registration(domain, provider)
    save_cache(path, asdict(record))
    return record, "live"


def read_portfolio(path):
    """Validate the entire local CSV before making any billable request."""
    if path is None:
        path = Path("portfolio.csv")
        if not path.exists():
            return {}

    entries = {}
    try:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            rows = csv.DictReader(stream, strict=True)
            if not {"domain", "organization"}.issubset(rows.fieldnames or ()):
                raise WhoxyError("The portfolio CSV needs domain and organization columns.")
            if len(set(rows.fieldnames)) != len(rows.fieldnames):
                raise WhoxyError("Duplicate portfolio CSV column name.")
            for row in rows:
                name = domain_name((row["domain"] or "").strip())
                expiry = (row.get("expiry_date") or "").strip()
                if not name or None in row or row["organization"] is None:
                    raise WhoxyError(f"Invalid portfolio entry at line {rows.line_num}.")
                expiry_date = valid_date(expiry)
                if expiry and not expiry_date:
                    raise WhoxyError(f"Invalid expiry_date at portfolio line {rows.line_num}.")
                entry = (organization_id(row["organization"]), expiry_date)
                if name in entries and entries[name] != entry:
                    raise WhoxyError(f"Conflicting portfolio entry at line {rows.line_num}.")
                entries[name] = entry
    except (csv.Error, UnicodeError):
        raise WhoxyError(
            "Invalid portfolio CSV. Use UTF-8 and quote fields containing commas."
        ) from None
    return entries


def recent_registrations():
    """Yield only validated single-domain summaries, never manual search results."""
    if CACHE.is_symlink() or RECORDS.is_symlink():
        raise WhoxyError("Refusing to use a symbolic link for cached records.")
    for path in RECORDS.glob("*.json"):
        if path.is_symlink() or not path.is_file():
            continue
        other = cached_registration(path)
        if other is not None:
            yield other


def local_matches(record, portfolio, *, use_cache, skip=False):
    """Compare only user-supplied domains. No outbound calls or personal-data matching."""
    if record.registered is False or not record.organization_id:
        return []
    entries = dict(portfolio)
    if use_cache:
        for other in recent_registrations():
            if other.registered:
                entries.setdefault(
                    other.domain, (other.organization_id, valid_date(other.expiry_date))
                )
    today = utc_today()
    return sorted(
        name
        for name, (org, expiry) in entries.items()
        if name != record.domain
        and org == record.organization_id
        and (skip or expiry is None or expiry >= today)
    )
