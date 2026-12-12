"""Terminal controls and human-readable summaries. Paid requests need an explicit yes."""

from pathlib import Path

from portfolio import contact_email, domain_name, get_registration, prefer_rdap
from record_catalog import Choice, RecordCatalog, filter_domains
from reverse_search import cached_search, search_all
from terminal_style import heading, print_hints, print_table, style
from whoxy_client import LookupUnavailable, WhoxyError, write_private
from whoxy_history import cached_history, get_history, history_path

PAGE_SIZE = 8


def report_status(report, check_expiry):
    days = report.days_to_expiry
    return 3 if check_expiry is not None and (days is None or days <= check_expiry) else 0


def display_report(report, check_expiry=None):
    result_code = report_status(report, check_expiry)
    print(f"{report.domain} ({report.source})")
    if report.provider:
        print(f"Provider     {'RDAP' if report.provider == 'rdap' else 'Whoxy'}")
    if report.query_time:
        print(f"Recorded     {report.query_time} UTC")
    if report.registrant_organization:
        print(f"Organization {report.registrant_organization}")
    if report.source == "history":
        if report.capture_count > 1:
            print(f"Grouped      {report.capture_count} identical archive entries")
        print(f"Registrar    {report.registrar or 'Unknown'}")
        print(f"Created      {report.create_date or 'Unknown'}")
        print(f"Updated      {report.update_date or 'Unknown'}")
        print(f"Expiry then  {report.expiry_date or 'Unknown'}")
        print("Historical snapshot. Check the live record for current registration and renewal.")
        return result_code
    if report.registered is False:
        print("Not registered. No portfolio comparison was made.")
        return result_code
    if report.registered is None:
        print("Portfolio entry. Registration has not been checked.")
    else:
        print("Registered")
        print(f"Registrar    {report.registrar or 'Unknown'}")
        print(f"Created      {report.create_date or 'Unknown'}")
        print(f"Updated      {report.update_date or 'Unknown'}")
    days = report.days_to_expiry
    renewal = ""
    if days is not None:
        unit = "day" if abs(days) == 1 else "days"
        if days < 0:
            renewal = f" ({-days} {unit} past the recorded expiry)"
        elif days == 0:
            renewal = " (today)"
        else:
            renewal = f" (in {days} {unit})"
    print(f"Expires      {report.expiry_date or 'Unknown'}{renewal}")
    if result_code:
        print("Review the renewal date with your registrar.")
    if report.portfolio_organization_matches:
        print("The registrant organization matches your portfolio entry.")
    if report.portfolio_organization_matches is False:
        print("The registrant organization differs from your portfolio. Skipped local matching.")
    elif not report.organization_available:
        print("No usable registrant organization for local matching.")
    elif report.portfolio_matches:
        print(
            f"Other domains with the same organization in your portfolio ({len(report.portfolio_matches)})"
        )
        for name in report.portfolio_matches:
            print(f"  {name}")
    else:
        print("No other matching domains in your local portfolio.")
    return result_code


def ask(prompt):
    try:
        return input(prompt).strip().lower()
    except EOFError:
        print()
        return "q"


def ask_action(actions):
    print_hints(actions)
    return ask("Action > ")


def print_records(records, offset, domain, catalog):
    # Archives often repeat one registrar in capitals. Prefer its mixed-case spelling.
    spelling = {}
    for row in catalog.previews:
        if row.registrar and not row.registrar.isupper():
            spelling.setdefault(row.registrar.casefold(), row.registrar)
    days = [(row.domain, row.query_time[:10]) for row in records if row.query_time]
    emails = [catalog.email(row.record_id) for row in records]
    rows = []
    for number, (row, email) in enumerate(zip(records, emails), offset + 1):
        if row.query_time:
            repeated = days.count((row.domain, row.query_time[:10])) > 1
            when = (row.query_time[:16] if repeated else row.query_time[:10],)
        elif row.source == "cache":
            when = ("current", "green")
        else:
            when = (row.source,)
        if row.capture_count > 1:
            when = (f"{when[0]} ×{row.capture_count}", *when[1:])
        company = row.registrant_organization
        registrar = row.registrar or ""
        cells = [
            (str(number), "cyan"),
            when,
            (company, "bold") if company else ("not shown", "dim"),
            ("unregistered" if row.registered is False else row.expiry_date or "unknown",),
            (spelling.get(registrar.casefold(), registrar), "dim"),
        ]
        if any(emails):
            cells.insert(3, (email, "bold") if email else ("not shown", "dim"))
        if not domain:
            cells.insert(1, (row.domain, "bold"))
        rows.append(cells)
    headers = ["#", "Record", "Company", "Expiry", "Registrar"]
    if any(emails):
        headers.insert(3, "Email")
    if not domain:
        headers.insert(1, "Domain")
    shrink = [headers.index(h) for h in ("Registrar", "Company", "Email", "Domain") if h in headers]
    print_table(headers, rows, shrink)


def browse(catalog, domain, allow_new):
    """Resume on the same page and filter when returning from the detail view."""
    query, offset = "", 0
    while True:
        page = catalog.page(query, offset, PAGE_SIZE, domain=domain)
        if domain and not page.total and not query:
            if allow_new:
                yield domain
                return
            raise WhoxyError("No matching local record for that domain.")
        shown = f"Showing {offset + 1}-{offset + len(page.records)} of {page.total}"
        heading(f"{domain or 'Whoxy'}  ·  Choose a record", shown if page.records else "")
        if page.records:
            print_records(page.records, offset, domain, catalog)
        elif query:
            print("No matches. Enter / to clear the filter.")
        else:
            print("No local records. Use --record with a saved file or --portfolio with a CSV.")
            if not allow_new:
                return

        hints = []
        if page.records:
            hints.append("number to open")
        if allow_new and not domain:
            hints.append("type a domain")
        if catalog.previews:
            hints.append("/text to filter")
        if page.next_offset is not None:
            hints.append("n next")
        if offset:
            hints.append("p previous")
        print_hints([*hints, "q quit"])
        answer = ask("Choose > ")
        if answer in ("q", "quit", ""):
            return
        if answer.startswith("/"):
            query, offset = answer[1:].strip(), 0
        elif answer == "n" and page.next_offset is not None:
            offset = page.next_offset
        elif answer == "p" and offset:
            offset -= PAGE_SIZE
        elif answer.isascii() and answer.isdecimal() and len(answer) <= 9:
            index = int(answer) - offset - 1
            if 0 <= index < len(page.records):
                yield page.records[index]
            else:
                print("Choose a number shown on this page.")
        elif not domain and (typed := domain_name(answer)):
            exact = catalog.page(domain=typed)
            if not exact.total and allow_new:
                yield typed
            elif exact.total == 1:
                yield exact.records[0]
            elif exact.total:
                query, offset = typed, 0
            else:
                print("That domain is outside the selected record source.")
        else:
            print("Choose one of the displayed options.")


def confirm_live(domain, provider):
    if prefer_rdap(domain, provider):
        answer = ask(f"Check {domain} with public RDAP? No Whoxy credit [y/N] > ")
    else:
        answer = ask(f"Run Live WHOIS for {domain}? One credit on success [y/N] > ")
    return answer in ("yes", "y")


def search_actions(email):
    return ["c company domains", *(["e email domains"] if email else [])]


def record_search(action, report, email):
    """Search the opened record's own value. Without a company, fall back to the full list."""
    if action == "e":
        return "email", email
    company = report.registrant_organization
    return ("company", company) if company else None


def view_history(domain, args):
    page = cached_history(history_path(domain))
    if page is None:
        if args.offline:
            raise WhoxyError("No saved history page. Offline mode made no request.")
        answer = ask(
            f"Get one history page for {domain}? One history credit even if empty [y/N] > "
        )
        if answer not in ("yes", "y"):
            print("Cancelled. No request made.")
            return 0
        page, _ = get_history(domain)
    if not page.snapshots:
        print("No historical records found. This says nothing about current registration.")
        return 0
    if page.partial:
        print(f"First page only. Loaded {len(page.snapshots)} of {page.total_results} entries.")
    catalog = RecordCatalog(history_page=page)
    for selected in browse(catalog, domain, False):
        report = catalog.lookup(selected.record_id)
        display_report(report)
        email = catalog.email(selected.record_id)
        searches = [] if args.offline else search_actions(email)
        action = ask_action([*searches, "b back", "Enter finish"])
        if searches and (action == "c" or (action == "e" and email)):
            return related_domains(domain, args, search=record_search(action, report, email))
        if action != "b":
            break
    return 0


def search_options(domain, record):
    """Distinct companies and emails, current registration first, then newest history."""
    page = cached_history(history_path(domain))
    sources = [(record, "current")] if record else []
    for item in page.snapshots if page else ():
        sources.append((item.record, f"history, last seen {item.query_time[:10]}"))
    options = {}
    for kind, field in (("company", "registrant_organization"), ("email", "registrant_email")):
        for row, origin in sources:
            if value := getattr(row, field):
                options.setdefault((kind, value.casefold()), (kind, value, origin))
    return list(options.values()), page


def choose_searches(domain, record, offline):
    while True:
        options, page = search_options(domain, record)
        heading(f"{domain}  ·  Choose what to search")
        if options:
            rows = [
                ((str(n), "cyan"), (kind,), (value, "bold"), (origin, "dim"))
                for n, (kind, value, origin) in enumerate(options, 1)
            ]
            print_table(["#", "Type", "Search for", "Found in"], rows, (2,))
        else:
            print("No company name or email found on this domain.")
        hints = ["number, or several like 1,2", "a all"] if options else []
        hints.append("type an exact company name or email")
        # History saved before emails were kept, or without any, can be fetched again.
        no_emails = page and not any(s.record.registrant_email for s in page.snapshots)
        can_buy = not offline and (page is None or no_emails)
        if can_buy:
            hints.append("h reload history for emails" if page else "h find more in history")
        print_hints([*hints, "q quit"])
        answer = ask("Search > ")
        if answer in ("", "q", "quit"):
            return []
        if answer == "a" and options:
            return [(kind, value) for kind, value, _ in options]
        if answer == "h" and can_buy:
            prompt = f"Get one history page for {domain}? One history credit even if empty [y/N] > "
            if ask(prompt) in ("y", "yes"):
                get_history(domain, refresh=page is not None)
            continue
        parts = answer.replace(",", " ").split()
        if parts and all(p.isascii() and p.isdecimal() and len(p) <= 4 for p in parts):
            picked = dict.fromkeys(int(p) for p in parts)
            if all(1 <= n <= len(options) for n in picked):
                return [options[n - 1][:2] for n in picked]
            print("Choose numbers shown in the list.")
        elif "@" in answer:
            if email := contact_email(answer):
                return [("email", email)]
            print("Enter one complete email address. Privacy-service addresses are not searched.")
        elif len(answer) > 2 and answer.isprintable():
            return [("company", answer)]
        else:
            print("Choose one of the displayed options.")


def approve_pages(pages, remaining, capped):
    amount = "More than" if capped else "About"
    count = f"{amount} {remaining} more records." if remaining else "More records remain."
    credit = "credit" if pages == 1 else "credits"
    return ask(f"  {count} Fetch them for up to {pages} {credit}? [y/N] > ") in ("y", "yes")


def related_domains(domain, args, record=None, search=None):
    """One domain in, every domain with the chosen companies or emails out.

    A search such as ("email", address) comes from a record the user already opened.
    """
    again = "Run it again without --refresh" if args.refresh else "Run the same command"
    if record is None and not search:
        try:
            record, _ = get_registration(domain, offline=args.offline, provider=args.provider)
        except LookupUnavailable as error:
            print(error)
        except WhoxyError:
            if not args.offline:
                raise
    searches = [search] if search else choose_searches(domain, record, args.offline)
    if not searches:
        print("Cancelled. No search made.")
        return 0

    found, unexpired, complete, searched = set(), set(), True, 0
    try:
        for kind, label in searches:
            saved, _ = cached_search(kind, label, refresh=args.refresh, offline=args.offline)
            if args.offline:
                if saved is None:
                    print(f"{label}: no saved search. Offline mode made no request.")
                    complete = False
                    continue
                result = saved
            else:
                if saved is None:
                    prompt = f"Reverse WHOIS for {label}? One credit for the first page [y/N] > "
                    if ask(prompt) not in ("y", "yes"):
                        print(f"Skipped {label}.")
                        complete = False
                        continue
                result = search_all(kind, label, approve_pages, refresh=args.refresh)
            searched += 1
            current = result.unexpired()
            complete = complete and result.complete
            found.update(result.domains)
            unexpired.update(current)
            notes = [f"{len(current)} with a future expiry on record"]
            if result.skipped:
                notes.append(f"{result.skipped} unreadable names skipped")
            if not result.complete:
                notes.append("INCOMPLETE")
            print(f"{label}: {len(result.domains)} domains" + "".join(f", {note}" for note in notes))
    except (WhoxyError, KeyboardInterrupt):
        print(f"Stopped early. Completed pages are saved. {again} to continue.")
        raise
    if not searched:
        return 0

    # An unfinished search must never replace an earlier complete list.
    stem = f"domains_{domain}{'' if complete else '.partial'}"
    for suffix, group in (("", found), (".unexpired", unexpired)):
        names = filter_domains(sorted(group), args.filters)
        output = Path(f"{stem}{suffix}.txt")
        write_private(output, "".join(f"{name}\n" for name in names))
        print(f"Wrote {len(names)} domains to {output}")
    if complete:
        for suffix in ("", ".unexpired"):
            Path(f"domains_{domain}.partial{suffix}.txt").unlink(missing_ok=True)
    else:
        print(f"This list is partial. {again} to continue.")
    if len(found) > len(unexpired):
        print("Domains outside the .unexpired list may still be live. Check them before ruling them out.")
    return 0


def interactive(args):
    if args.history:
        return view_history(args.domain, args)
    catalog = RecordCatalog(record_file=args.record, portfolio_file=args.portfolio)
    can_refresh = not (args.offline or args.record)
    for selected in browse(catalog, args.domain, can_refresh and not args.portfolio):
        if isinstance(selected, str):
            domain = selected
            if not confirm_live(domain, args.provider):
                print("Cancelled. No request made.")
                return 0
        else:
            report = catalog.lookup(selected.record_id, skip=args.skip, filters=args.filters)
            print(f"\nSelected {report.record_id}")
            status = display_report(report, args.check_expiry)
            email = catalog.email(selected.record_id)
            actions = ["b back", "Enter finish"]
            if can_refresh:
                actions[:0] = ["r live registration", "h history", *search_actions(email)]
            while True:
                action = ask_action(actions)
                if action in ("", "q", "quit"):
                    return status
                if action == "b":
                    break
                if can_refresh and action == "h":
                    return view_history(report.domain, args)
                if can_refresh and (action == "c" or (action == "e" and email)):
                    search = record_search(action, report, email)
                    return related_domains(report.domain, args, search=search)
                if can_refresh and action == "r":
                    if confirm_live(report.domain, args.provider):
                        break
                    print("Cancelled. No request made.")
                else:
                    print("Choose one of the displayed options.")
            if action == "b":
                continue
            domain = report.domain

        # Only an explicit yes above may reach the paid code path.
        row, source = get_registration(domain, refresh=True, provider=args.provider)
        report = Choice(row, source).report(
            catalog.portfolio,
            use_cache=catalog.include_recent,
            skip=args.skip,
            filters=args.filters,
        )
        status = display_report(report, args.check_expiry)
        action = ask_action(["h history", *search_actions(row.registrant_email), "Enter finish"])
        if action == "h":
            view_history(domain, args)
        elif action == "c" or (action == "e" and row.registrant_email):
            search = record_search(action, report, row.registrant_email)
            related_domains(domain, args, row, search)
        return status
    return 0
