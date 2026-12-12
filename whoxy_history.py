"""One explicitly requested Whoxy history page, kept separate from current registrations."""

from dataclasses import asdict, dataclass

from portfolio import (
    Registration,
    capture_time,
    domain_name,
    record_path,
    validated_registration,
)
from whoxy_client import (
    CACHE,
    WhoxyError,
    check_response,
    read_cache,
    request,
    save_cache,
)

HISTORY = CACHE / "history"


@dataclass(frozen=True)
class Snapshot:
    query_time: str
    record: Registration


@dataclass(frozen=True)
class HistoryPage:
    domain: str
    total_results: int
    snapshots: list[Snapshot]

    @property
    def partial(self):
        return self.total_results > len(self.snapshots)


def parse_history(data, expected=None):
    """Normalize nested history rows, which can omit status and domain_registered."""
    data = check_response(data)
    domain = domain_name(data.get("domain_name"))
    if not domain or (expected and domain != expected):
        raise WhoxyError("The history response does not match the requested domain.")
    rows = data.get("whois_records")
    if data.get("api_query", "whois_history") != "whois_history" or not isinstance(rows, list):
        raise WhoxyError("Expected a Whoxy history page.")
    total = data.get("total_results", len(rows))
    count = data.get("current_results", len(rows))
    if (
        type(total) is not int
        or type(count) is not int
        or count != len(rows)
        or not 0 <= count <= min(total, 100)
        or (not count and total)
        or ("search_after" in data and total <= count)
    ):
        raise WhoxyError("Inconsistent history counts. The earlier archive is unchanged.")
    snapshots = []
    for row in rows:
        if not isinstance(row, dict):
            raise WhoxyError("Invalid historical record.")
        if "status" in row:
            check_response(row)
        captured = capture_time(row.get("query_time"))
        if not captured:
            raise WhoxyError("Missing or invalid historical capture time.")
        record = Registration.from_whoxy(domain, row, source="history")
        snapshots.append(Snapshot(captured, record))
    snapshots.sort(key=lambda item: item.query_time, reverse=True)
    return HistoryPage(domain, total, snapshots)


def history_path(domain):
    return HISTORY / record_path(domain).name


def cached_history(path, *, refresh=False):
    # Captures are historical by definition. Only --refresh should buy a newer page.
    data = read_cache(path, float("inf"), refresh=refresh)
    if not isinstance(data, dict):
        return None
    domain = domain_name(data.get("domain"))
    total = data.get("total_results")
    rows = data.get("snapshots")
    if (
        not domain
        or history_path(domain) != path
        or type(total) is not int
        or not isinstance(rows, list)
        or not 0 <= len(rows) <= min(total, 100)
        or (not rows and total)
    ):
        return None
    snapshots = []
    for row in rows:
        if not isinstance(row, dict):
            return None
        captured = capture_time(row.get("query_time"))
        record = validated_registration(row.get("record"), historical=True)
        if not captured or not record or record.domain != domain:
            return None
        snapshots.append(Snapshot(captured, record))
    return HistoryPage(domain, total, snapshots)


def get_history(domain, *, refresh=False, offline=False):
    path = history_path(domain)
    saved = cached_history(path, refresh=refresh)
    if saved is not None:
        return saved, "cache"
    if offline:
        raise WhoxyError("No saved history page. Offline mode made no request.")
    page = parse_history(request(history=domain), expected=domain)
    save_cache(path, asdict(page))
    return page, "whoxy"


def recent_history(domains=None):
    if CACHE.is_symlink() or HISTORY.is_symlink():
        raise WhoxyError("Refusing to use a symbolic link for history.")
    paths = HISTORY.glob("*.json") if domains is None else (history_path(d) for d in domains)
    for path in paths:
        if path.is_symlink() or not path.is_file():
            continue
        page = cached_history(path)
        if page:
            yield from page.snapshots
