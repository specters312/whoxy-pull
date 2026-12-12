#!/usr/bin/env python3
"""Whoxy CLI for single-domain registration checks and existing manual searches."""

import argparse
import json
import sys
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path

from portfolio import (
    PROVIDERS,
    domain_name,
    get_registration,
    read_portfolio,
    utc_today,
    valid_date,
)
from record_catalog import (
    Choice,
    RecordCatalog,
    SelectionError,
    filter_domains,
    historical_choices,
)
from record_picker import related_domains, display_report, interactive, report_status
from reverse_search import search_id
from whoxy_client import (
    CACHE,
    LookupUnavailable,
    WhoxyError,
    balance,
    read_cache,
    request,
    save_cache,
    write_private,
)
from whoxy_history import get_history


def extract_domains(data):
    """Reject incomplete replies instead of saving partial results as a complete cache."""
    rows = data.get("search_result")
    if not isinstance(rows, list):
        raise WhoxyError("Missing or invalid search results.")
    counts = {
        "current_page": 1,
        "total_pages": int(bool(rows)),
        "current_results": len(rows),
        "total_results": len(rows),
    }
    if "search_after" in data or any(
        field in data and (type(data[field]) is not int or data[field] != count)
        for field, count in counts.items()
    ):
        raise WhoxyError(
            "The response is incomplete or spans multiple pages. "
            "Stopped after one request. Previous files are unchanged."
        )

    records = []
    for row in rows:
        name = domain_name(row.get("domain_name")) if isinstance(row, dict) else None
        if not name:
            raise WhoxyError("Invalid domain in search results. Previous files are unchanged.")
        expiry = valid_date(row.get("expiry_date"))
        records.append({"domain_name": name, "expiry_date": expiry.isoformat() if expiry else None})
    return records


def get_domains(search_type, search_value, args):
    """Keep manual searches separate from the single-domain workflow."""
    identifier = search_id(search_type, search_value)
    cache_file = CACHE / f"{identifier}.json"
    output_file = Path(f"domains_{identifier}.txt")
    records = read_cache(cache_file, timedelta(days=30).total_seconds(), refresh=args.refresh)
    if records is not None:
        records = extract_domains({"search_result": records})
    elif args.offline:
        raise WhoxyError("No fresh search cache. Offline mode made no request.")
    else:
        data = request(reverse="whois", **{search_type: search_value})
        records = extract_domains(data)
        save_cache(cache_file, records)

    today = utc_today()
    domains = []
    for row in records:
        expiry = valid_date(row["expiry_date"])
        if args.skip or (expiry and expiry >= today):
            domains.append(row["domain_name"])
    names = filter_domains(dict.fromkeys(domains), args.filters)
    write_private(output_file, "".join(f"{name}\n" for name in names))
    print(f"Wrote {len(names)} domains to {output_file}")


def show_registration(domain, args):
    portfolio = read_portfolio(args.portfolio)
    record, source = get_registration(
        domain, args.record, refresh=args.refresh, offline=args.offline, provider=args.provider
    )
    report = Choice(record, source).report(
        portfolio,
        use_cache=args.portfolio is None and args.record is None,
        skip=args.skip,
        filters=args.filters,
    )
    if args.json:
        # Keep the original single-domain JSON contract.
        summary = asdict(report)
        del summary["record_id"], summary["query_time"], summary["capture_count"]
        print(json.dumps(summary))
        return report_status(report, args.check_expiry)
    return display_report(report, args.check_expiry)


def show_history(args):
    page, source = get_history(args.domain, refresh=args.refresh, offline=args.offline)
    previews = [choice.preview() for choice in historical_choices(page.snapshots)]
    if args.json:
        print(
            json.dumps(
                {
                    "domain": page.domain,
                    "source": source,
                    "total_results": page.total_results,
                    "loaded_results": len(page.snapshots),
                    "partial": page.partial,
                    "records": [asdict(row) for row in previews],
                }
            )
        )
    else:
        print(
            f"{page.domain}   WHOIS history ({source})   "
            f"{len(page.snapshots)} of {page.total_results} entries, {len(previews)} distinct"
        )
        if page.partial:
            print("Only the first page was loaded. Later captures may be missing.")
        if not previews:
            print("No historical records found. This says nothing about current registration.")
        for row in previews:
            copies = f"   ({row.capture_count} identical)" if row.capture_count > 1 else ""
            print(
                f"{row.query_time} UTC   {row.registrant_organization or 'Organization unavailable'}{copies}"
            )
            print(
                f"  {row.registrar or 'Unknown registrar'}   expiry {row.expiry_date or 'unknown'}"
            )
        if previews:
            print(f"Open the picker with python3 whoxy-company.py -i {page.domain} --offline")
    return 0


def record_command(args):
    catalog = RecordCatalog(record_file=args.record, portfolio_file=args.portfolio)
    if args.list_records:
        page = catalog.page(args.query or "", args.offset or 0, args.limit or 25)
        print(json.dumps(asdict(page)))
        return 0
    report = catalog.lookup(args.select, skip=args.skip, filters=args.filters)
    print(json.dumps(asdict(report)))
    return report_status(report, args.check_expiry)


def machine_error(code, message, *, to_stdout):
    # Record commands always return one object. Direct lookups reserve stdout for results.
    stream = sys.stdout if to_stdout else sys.stderr
    print(json.dumps({"error": {"code": code, "message": message}}), file=stream)


class CommandParser(argparse.ArgumentParser):
    machine = False
    json_errors = False

    def error(self, message):
        if self.machine or self.json_errors:
            machine_error("usage", message, to_stdout=self.machine)
            self.exit(2)
        super().error(message)


def nonnegative(text):
    try:
        if text.isascii() and text.isdecimal():
            return int(text)
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("expected a nonnegative integer")


def parse_args(argv):
    parser = CommandParser(
        description="Check a domain's registration and compare it with your local portfolio.",
        epilog="Use WHOXY_API_KEY or the hidden terminal prompt. Never pass a key as an argument.",
        allow_abbrev=False,
        exit_on_error=False,
    )
    parser.add_argument("value", nargs="?", help="Bare domain, company, or email address")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--balance", action="store_true", help="Check account credits for free")
    actions.add_argument(
        "-i", "--interactive", action="store_true", help="Choose a local record or enter a domain"
    )
    actions.add_argument(
        "--list-records", action="store_true", help="List available records as JSON, offline"
    )
    actions.add_argument("--select", metavar="ID", help="Read one listed record as JSON, offline")
    actions.add_argument(
        "--reverse",
        action="store_true",
        help="Choose a company or email found on this domain and fetch all of its domains",
    )
    parser.add_argument("--query", help="Filter --list-records by domain substring")
    parser.add_argument(
        "--offset", type=nonnegative, help="Start at this zero-based offset when listing"
    )
    parser.add_argument(
        "--limit", type=nonnegative, help="List 1 to 100 records per page (default 25)"
    )
    parser.add_argument(
        "--company", action="store_true", help="Treat a dotted company name as a company"
    )
    parser.add_argument(
        "--record", type=Path, help="Use a saved Whoxy JSON record without a request"
    )
    parser.add_argument("--portfolio", type=Path, help="Compare only with this local CSV")
    parser.add_argument(
        "--provider", choices=PROVIDERS, help="Live registration source (default auto)"
    )
    parser.add_argument(
        "--history",
        action="store_true",
        help="Read one Whoxy history page for a domain (one history credit on a cache miss)",
    )
    parser.add_argument(
        "--json", action="store_true", help="Print domain or balance results as JSON"
    )
    parser.add_argument(
        "--check-expiry",
        type=nonnegative,
        metavar="DAYS",
        help="Exit 3 if expiry is unknown, already past, or within DAYS",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--refresh", action="store_true", help="Bypass a cached response")
    mode.add_argument("--offline", action="store_true", help="Allow only cached or file input")
    parser.add_argument("--skip", action="store_true", help="Include expired domains in lists")
    parser.add_argument("--filter", help="Keep domains containing any comma-separated substring")
    argv = sys.argv[1:] if argv is None else argv
    parser.machine = any(arg.partition("=")[0] in ("--list-records", "--select") for arg in argv)
    parser.json_errors = any(arg.partition("=")[0] == "--json" for arg in argv)
    # argparse's default errors can echo a credential attached to a flag.
    try:
        args, extra = parser.parse_known_args(argv)
    except argparse.ArgumentError as error:
        if error.argument_name == "--check-expiry":
            parser.error("--check-expiry requires a nonnegative whole number of days.")
        parser.error("Invalid or conflicting options. See --help for usage.")
    if extra:
        parser.error("Unexpected arguments. Pass one value and use WHOXY_API_KEY for the key.")
    if not args.list_records and any(v is not None for v in (args.query, args.limit, args.offset)):
        parser.error("--query, --offset and --limit require --list-records.")
    if args.limit is not None and not 1 <= args.limit <= 100:
        parser.error("--limit must be between 1 and 100.")
    if args.provider and (
        args.balance or args.company or args.record or args.history or parser.machine
    ):
        parser.error("--provider applies only to domain registration checks.")
    if args.history and (
        args.balance
        or args.company
        or args.record
        or parser.machine
        or not args.value
        or args.check_expiry is not None
        or args.filter is not None
        or args.skip
        or args.portfolio
    ):
        parser.error("--history requires one domain. Use --record separately for a saved page.")
    if args.reverse and (
        not args.value
        or args.company
        or args.record
        or args.portfolio
        or args.history
        or args.json
        or args.check_expiry is not None
    ):
        parser.error("--reverse requires one domain and runs in the terminal, without --json.")
    if args.balance:
        if any(
            (
                args.value is not None,
                args.check_expiry is not None,
                args.company,
                args.record,
                args.portfolio,
                args.offline,
                args.refresh,
                args.skip,
                args.filter is not None,
            )
        ):
            parser.error("--balance can only be combined with --json.")
        return args
    args.filters = []
    if args.filter is not None:
        args.filters = [part.strip().casefold() for part in args.filter.split(",") if part.strip()]
        if not args.filters:
            parser.error("--filter requires a nonempty substring.")
    if args.list_records or args.select is not None:
        if args.value is not None or args.company or args.refresh:
            parser.error(
                "Record IDs select local data only. Omit the search value, --company and --refresh."
            )
        if args.list_records and (args.skip or args.filters or args.check_expiry is not None):
            parser.error("Use --query to filter a listing. Other filters apply to --select.")
        return args
    if args.value is None and not args.json and sys.stdin.isatty() and sys.stdout.isatty():
        args.interactive = True
    value = (args.value or "").strip()
    if args.interactive:
        if args.company or args.json or args.refresh:
            parser.error("The picker handles domains. Use --list-records or --select for JSON.")
        args.domain = domain_name(value) if value else None
        if args.value is not None and not args.domain:
            parser.error("Use a bare domain in the picker.")
        return args
    if not value or not value.isprintable():
        parser.error("Supply one domain, company, or email address, or use --interactive.")
    args.value = value
    args.domain = None if args.company else domain_name(value)
    if args.domain:
        if args.record and args.refresh:
            parser.error("--record and --refresh cannot be combined.")
    elif (
        args.record
        or args.portfolio
        or args.json
        or args.check_expiry is not None
        or args.history
        or args.provider
        or args.reverse
    ):
        parser.error("Provide a bare domain for these options.")
    elif not args.company:
        if any(c in value for c in "/\\:?#") or (
            "." in value and " " not in value and "@" not in value
        ):
            parser.error("Use a bare registered domain, or --company for a company name.")
        if "@" in value:
            local, _, host = value.partition("@")
            if not local or " " in value or not domain_name(host):
                parser.error("Invalid email address.")
    return args


def main(argv=None):
    args = parse_args(argv)
    args.provider = args.provider or "auto"
    machine = args.list_records or args.select is not None
    structured = machine or args.json
    try:
        if machine:
            return record_command(args)
        if args.interactive:
            return interactive(args)
        if args.balance:
            credits = balance()
            if args.json:
                print(json.dumps(credits))
            else:
                print(f"Live WHOIS credits      {credits['live_whois_balance']}")
                print(f"WHOIS History credits   {credits['whois_history_balance']}")
                print(f"Reverse WHOIS credits   {credits['reverse_whois_balance']}")
        elif args.reverse:
            return related_domains(args.domain, args)
        elif args.history:
            return show_history(args)
        elif args.domain:
            return show_registration(args.domain, args)
        else:
            search_type = "email" if "@" in args.value and not args.company else "company"
            get_domains(search_type, args.value, args)
    except WhoxyError as error:
        if structured:
            if isinstance(error, LookupUnavailable):
                code = "lookup_unavailable"
            elif isinstance(error, SelectionError):
                code = "record_unavailable"
            else:
                code = "invalid_data" if machine or args.record else "whoxy_error"
            machine_error(code, str(error), to_stdout=machine)
        else:
            print(f"Error: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        if structured:
            machine_error("file_error", "Could not read or write local data.", to_stdout=machine)
            return 1
        print(
            f"Local file error: {error.strerror or 'Unable to read or write files.'}",
            file=sys.stderr,
        )
        return 1
    except KeyboardInterrupt:
        if structured:
            machine_error("cancelled", "Cancelled.", to_stdout=machine)
        else:
            print("Cancelled.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
