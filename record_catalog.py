"""Shared, local record selection for the terminal, JSON and MCP interfaces."""

import hashlib
import json
from collections import Counter
from dataclasses import asdict, dataclass
from typing import Optional

from portfolio import (
    Registration,
    cached_registration,
    local_matches,
    read_portfolio,
    read_record_data,
    recent_registrations,
    record_path,
    saved_records,
    utc_today,
    valid_date,
)
from whoxy_client import WhoxyError
from whoxy_history import parse_history, recent_history


class SelectionError(WhoxyError):
    """A caller needs to list the currently available records again."""


@dataclass(frozen=True)
class RecordPreview:
    record_id: str
    domain: str
    source: str
    query_time: Optional[str]
    registered: Optional[bool]
    registrar: Optional[str]
    expiry_date: Optional[str]
    provider: Optional[str]
    registrant_organization: Optional[str]
    capture_count: int


@dataclass(frozen=True)
class RecordPage:
    records: list[RecordPreview]
    total: int
    next_offset: Optional[int]


@dataclass(frozen=True)
class RecordReport(RecordPreview):
    create_date: Optional[str]
    update_date: Optional[str]
    days_to_expiry: Optional[int]
    organization_available: bool
    portfolio_organization_matches: Optional[bool]
    portfolio_matches: list[str]


def filter_domains(domains, filters):
    return [name for name in domains if not filters or any(part in name for part in filters)]


@dataclass(frozen=True)
class Choice:
    record: Registration
    source: str
    query_time: Optional[str] = None
    capture_count: int = 1

    def preview(self):
        # Bind a choice to its content. Never reuse a menu position as an ID.
        identity = asdict(self)
        del identity["capture_count"]
        # Keep older IDs valid, but tell apart records that differ only by email.
        if not self.record.registrant_email:
            del identity["record"]["registrant_email"]
        # Keep IDs issued before provider labels were introduced valid.
        if self.record.provider == "whoxy" and not self.record.registrant_organization:
            del identity["record"]["provider"], identity["record"]["registrant_organization"]
        data = json.dumps(identity, sort_keys=True, separators=(",", ":"))
        key = hashlib.sha256(data.encode()).hexdigest()[:20]
        row = self.record
        return RecordPreview(
            "rec_" + key,
            row.domain,
            self.source,
            self.query_time,
            row.registered,
            row.registrar,
            row.expiry_date,
            None if self.source == "portfolio" else row.provider,
            row.registrant_organization,
            self.capture_count,
        )

    def report(self, portfolio, *, use_cache=False, skip=False, filters=()):
        row = self.record
        expected, _ = portfolio.get(row.domain, (None, None))
        verified = None
        if self.source != "portfolio" and row.organization_id and expected:
            verified = row.organization_id == expected
        matches = []
        if verified is not False and self.source != "history":
            matches = local_matches(row, portfolio, use_cache=use_cache, skip=skip)
        expiry = valid_date(row.expiry_date) if self.source != "history" else None
        return RecordReport(
            **asdict(self.preview()),
            create_date=row.create_date,
            update_date=row.update_date,
            days_to_expiry=(expiry - utc_today()).days if expiry else None,
            organization_available=bool(row.organization_id),
            portfolio_organization_matches=verified,
            portfolio_matches=filter_domains(matches, filters),
        )


def historical_choices(snapshots):
    return [
        Choice(item.record, "history", item.query_time, count)
        for item, count in Counter(snapshots).items()
    ]


class RecordCatalog:
    """Build a snapshot of user-provided records. Listing and selecting never use the API."""

    def __init__(self, *, record_file=None, portfolio_file=None, use_cache=True, history_page=None):
        self.include_recent = use_cache and not (record_file or portfolio_file or history_page)
        self.portfolio = (
            read_portfolio(portfolio_file)
            if portfolio_file or not (record_file or history_page)
            else {}
        )
        if history_page:
            choices = historical_choices(history_page.snapshots)
        elif record_file:
            data = read_record_data(record_file)
            if isinstance(data, dict) and "whois_records" in data:
                choices = historical_choices(parse_history(data).snapshots)
            else:
                choices = [Choice(row, "file", time) for row, time in saved_records(data)]
        else:
            recent = {}
            if use_cache:
                if portfolio_file:
                    for name in self.portfolio:
                        row = cached_registration(record_path(name))
                        if row:
                            recent[name] = row
                else:
                    recent = {row.domain: row for row in recent_registrations()}
            choices = [Choice(row, "cache") for row in recent.values()]
            for name, (org, expiry) in self.portfolio.items():
                if name not in recent:
                    row = Registration(
                        name,
                        None,
                        organization_id=org,
                        expiry_date=expiry.isoformat() if expiry else None,
                    )
                    choices.append(Choice(row, "portfolio"))
            if use_cache:
                allowed = self.portfolio if portfolio_file else None
                choices.extend(historical_choices(recent_history(allowed)))
        self._by_id = {}
        self.previews = []
        for choice in choices:
            preview = choice.preview()
            if preview.record_id not in self._by_id:
                self._by_id[preview.record_id] = choice
                self.previews.append(preview)
        self.previews.sort(key=lambda row: row.query_time or "", reverse=True)
        self.previews.sort(key=lambda row: (row.domain, row.source == "history"))

    def page(self, query="", offset=0, limit=25, *, domain=None):
        if offset < 0 or not 1 <= limit <= 100:
            raise WhoxyError("Use a nonnegative offset and a limit between 1 and 100.")
        text = query.strip().casefold()
        rows = [row for row in self.previews if text in row.domain] if text else self.previews
        if domain:
            rows = [row for row in rows if row.domain == domain]
        end = offset + limit
        return RecordPage(rows[offset:end], len(rows), end if end < len(rows) else None)

    def email(self, record_id):
        """For the terminal picker only. Reports and previews never carry an address."""
        choice = self._by_id.get(record_id)
        return choice.record.registrant_email if choice else None

    def lookup(self, record_id, *, skip=False, filters=()):
        choice = self._by_id.get(record_id)
        if choice is None:
            raise SelectionError("Record unavailable or changed. List records and choose again.")
        return choice.report(
            self.portfolio, use_cache=self.include_recent, skip=skip, filters=filters
        )
