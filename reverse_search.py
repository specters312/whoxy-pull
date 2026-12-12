"""Complete Reverse WHOIS searches, following Whoxy's cursor and keeping every paid page."""

import hashlib
from dataclasses import dataclass
from datetime import timedelta

from portfolio import domain_name, utc_today, valid_date
from whoxy_client import (
    CACHE,
    CursorExpired,
    WhoxyError,
    api_key,
    read_cache,
    request,
    save_cache,
)

LIFETIME = timedelta(days=30).total_seconds()
PAGE_RECORDS = 100
COUNT_CAP = 10_000  # Whoxy stops counting here, but the cursor continues.


@dataclass(frozen=True)
class SearchResult:
    domains: dict  # Domain name to the latest known expiry date, or None.
    complete: bool
    skipped: int = 0

    def unexpired(self):
        """Names with a future expiry on record. Absence does not mean a domain expired:

        later captures often omit the company, so only an older expiry date matches.
        """
        today = utc_today()
        return {name for name, expiry in self.domains.items() if expiry and valid_date(expiry) >= today}


def search_id(search_type, value):
    digest = hashlib.sha256(value.casefold().encode()).hexdigest()[:24]
    return f"{search_type}_{digest}"


def _merge(domains, rows):
    """One domain can appear once per captured version. Keep its latest expiry."""
    skipped = 0
    for row in rows:
        name = domain_name(row.get("domain_name")) if isinstance(row, dict) else None
        if not name:
            skipped += 1
            continue
        expiry = valid_date(row.get("expiry_date"))
        dates = [d for d in (domains.get(name), expiry and expiry.isoformat()) if d]
        domains[name] = max(dates, default=None)
    return skipped


def _rows(domains):
    return [{"domain_name": name, "expiry_date": expiry} for name, expiry in domains.items()]


def _page(data):
    rows, cursor = data.get("search_result"), data.get("search_after")
    if (
        not isinstance(rows, list)
        or data.get("current_results", len(rows)) != len(rows)
        or (cursor is not None and (not isinstance(cursor, str) or not cursor or not rows))
    ):
        raise WhoxyError("Invalid reverse WHOIS page. Pages already fetched are saved.")
    return rows, cursor


def _complete(path, refresh):
    rows = read_cache(path, LIFETIME, refresh=refresh)
    domains = {}
    if isinstance(rows, list) and not _merge(domains, rows):
        return SearchResult(domains, True)
    return None


def _unfinished(path, refresh):
    saved = read_cache(path, LIFETIME, refresh=refresh)
    if not isinstance(saved, dict) or not isinstance(saved.get("records"), list):
        return None, None
    cursor, skipped, total = (saved.get(k) for k in ("search_after", "skipped", "total"))
    domains = {}
    if (
        not isinstance(cursor, str)
        or not cursor
        or type(skipped) is not int
        or type(total) is not int
        or _merge(domains, saved["records"])
    ):
        return None, None
    return SearchResult(domains, False, skipped), (cursor, total)


def cached_search(search_type, value, *, refresh=False, offline=False):
    """Return (result, resume point). Only an unfinished search has a resume point."""
    final = CACHE / f"{search_id(search_type, value)}.json"
    complete = _complete(final, refresh)
    if offline and complete:
        return complete, None
    # Both exist only after an interrupted --refresh, which should be resumed.
    unfinished, resume = _unfinished(final.with_suffix(".partial.json"), refresh)
    return (unfinished, resume) if unfinished else (complete, None)


def search_all(search_type, value, approve, *, refresh=False):
    """Fetch every page for an exact company name or email address.

    approve(pages, total, capped) must return True before any page after the first
    is bought, and again if the results outrun that estimate. Never retries a request.
    """
    final = CACHE / f"{search_id(search_type, value)}.json"
    partial = final.with_suffix(".partial.json")
    result, resume = cached_search(search_type, value, refresh=refresh)
    if result and result.complete:
        return result
    domains = dict(result.domains) if result else {}
    skipped = result.skipped if result else 0
    cursor, remaining = resume or (None, 0)
    key = None
    budget = 0 if resume else 1
    seen = {cursor}
    while True:
        if not budget:
            capped = remaining <= 0 or remaining >= COUNT_CAP - PAGE_RECORDS
            budget = max(1, -(-remaining // PAGE_RECORDS))
            if not approve(budget, remaining, capped):
                return SearchResult(domains, False, skipped)
        # Prompt at most once, however many pages follow.
        key = key or api_key()
        params = {"search_after": cursor} if cursor else {}
        try:
            data = request(credential=key, reverse="whois", **{search_type: value}, **params)
        except CursorExpired:
            partial.unlink(missing_ok=True)
            raise
        rows, cursor = _page(data)
        if not resume and len(seen) == 1:
            total = data.get("total_results")
            remaining = total if type(total) is int else len(rows)
        budget -= 1
        remaining = max(0, remaining - len(rows))
        skipped += _merge(domains, rows)
        if cursor is None:
            save_cache(final, _rows(domains))
            partial.unlink(missing_ok=True)
            return SearchResult(domains, True, skipped)
        if cursor in seen:
            raise WhoxyError("Whoxy repeated a page cursor. Pages already fetched are saved.")
        seen.add(cursor)
        save_cache(
            partial,
            {
                "records": _rows(domains),
                "search_after": cursor,
                "skipped": skipped,
                "total": remaining,
            },
        )
