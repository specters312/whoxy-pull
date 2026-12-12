# Whoxy Domain Fetcher

Check a current registration, choose a dated WHOIS snapshot, or compare a registration with your portfolio. The terminal picker and JSON commands use only Python 3.9 or newer. An optional [MCP server](MCP.md) lets an AI client present the same choices.

For a free current check of a bare `.com` or `.net` name, replace `example.com` with your domain. The second command opens your saved results without making any requests.

```sh
python3 whoxy-company.py example.com --provider rdap --refresh
python3 whoxy-company.py -i example.com --offline
```

## Get all related domains from one domain

```sh
python3 whoxy-company.py example.com --reverse
```

1. The domain's registration is checked, using the same [providers and cache](#check-a-registration) as a normal check.
2. Choose from the companies and registrant emails found. Enter a number, several like `1,2`, or `a` for all. Press `h` to add older ones from WHOIS history for one history credit, or type an exact company name or email yourself.
3. After you approve the first page, the tool shows how many records remain and the most credits they can use. Approve once to fetch every page.
4. Every domain found is saved to `domains_example.com.txt`. Those with a future expiry date on record are also saved to `domains_example.com.unexpired.txt`.

Each page holds 100 records and costs one [Reverse WHOIS credit](https://www.whoxy.com/docs/reverse-whois-api/). Pages are saved as they arrive, so if you stop or a request fails, run the command again to continue. An unfinished list is written to `domains_example.com.partial.txt` and never replaces a complete one. Finished searches are reused for 30 days. `--refresh` buys the search again and `--offline` uses only saved results.

- Whoxy matches the full company name. Case does not matter but punctuation does, so `Example Inc` and `Example, Inc.` are separate searches. Include each variant you need.
- Results include past registrations, so some domains may now belong to someone else. A live domain can be missing from the `.unexpired` list when its newer WHOIS records omit the company name. Use `--filter` to keep only matching names.
- Emails are exact matches too. Masked and privacy-service addresses are not offered. RDAP checks do not supply emails, so they come from Whoxy live checks and history. History saved by an earlier version has none until you press `h` to reload it.
- Names are offered only when they end in a recognized business designation. Type the name if it is missing.

To search from a specific record, open it in the picker with `-i example.com` and press `c` for its company or `e` for its email. That record’s value is searched directly. If the record has no company name, you choose one from the list. This also works for records opened through `h` history.

## Choose a record

Run the picker in a terminal from the repository root.

```sh
python3 whoxy-company.py
```

With no local records, type a bare domain. Otherwise, choose a number to open a record. The menu shows the source, expiry, and any available capture time and registrar. If you have several snapshots of the same domain, you can open each one individually.

| Input | Action |
| --- | --- |
| `/store` or `/` | Filter by domain text or clear the filter |
| `n` or `p` | Move to the next or previous page |
| A displayed number | Open that record and show local matches |
| `b` | Go back to the same page and filter |
| `r` | Check the displayed domain's current registration |
| `h` | Open that domain’s history, confirming any new request first |
| `c` or `e` | Fetch all domains for that record’s company or email, confirming credits first |
| Enter or `q` | Finish or quit |

The picker shows current local entries first and history in reverse capture order for each domain. After a live check, press `h` for history or Enter to finish. With `--offline` or `--record`, the picker stays local. With `--portfolio`, choices are limited to the CSV unless you also provide a record file. When both are set, the file supplies the choices and the CSV supplies the comparisons.

### Try the picker without a key

```sh
make pick
```

Choose `2` for the older snapshot of `example.test`, press `b`, then choose `1` for the newer snapshot. Only the newer one matches the example portfolio. All sample data is synthetic. To run the picker without Make, use

```sh
python3 whoxy-company.py -i --record examples/records.json --portfolio examples/holdings.csv
```

Use `-i example.test` to restrict the picker to one domain. Use `-i --portfolio portfolio.csv` to review your own entries. A CSV row alone does not establish registration status.

### JSON commands for agents

The following commands never prompt, contact Whoxy, or spend credits. The first lists choices. For the second, substitute a complete `record_id` from that list.

```sh
python3 whoxy-company.py --list-records --record examples/records.json --portfolio examples/holdings.csv
python3 whoxy-company.py --select RECORD_ID --record examples/records.json --portfolio examples/holdings.csv
```

- `--list-records` returns `records`, `total`, and `next_offset`. Narrow the list with `--query store`. Use `--offset` and `--limit` for paging. The default is 25 rows and the maximum is 100.
- `--select` returns the selected snapshot. Use the same data sources for both calls. IDs are based on record contents, so reordering the input keeps them stable. History rows include the UTC `query_time` and a `capture_count` for identical summaries at that time.
- Both commands write one JSON object to standard output. On failure, read `error.code` and `error.message`. If the code is `record_unavailable`, list again and ask the user to choose. Never substitute the record at the old menu position.
- For a client that supports MCP, run `make mcp-config` after [setting up the optional server](MCP.md).

## Check a registration

For a noninteractive offline example, run `make demo` or the equivalent command.

```sh
python3 whoxy-company.py example.test --record examples/registration.json --portfolio examples/holdings.csv
```

For direct API commands, supply the domain or account option explicitly.

```sh
python3 whoxy-company.py --balance
python3 whoxy-company.py example.com
```

The CLI prompts for a hidden API key when it needs one. For unattended use, supply `WHOXY_API_KEY` through your environment or secret manager. The program does not read `.env` files. The old positional key argument was removed to avoid exposing keys in shell history and process listings.

| Provider | Live behavior |
| --- | --- |
| `--provider auto` (default) | With a configured key, try Whoxy first. If it returns `Live WHOIS Retrieval Failed` for a supported name, use RDAP. With no environment key, supported names go straight to RDAP. Other domains use Whoxy. |
| `--provider rdap` | Use the public [Verisign registry](https://www.verisign.com/news-insights/registration-data-access-protocol/help/) for second-level `.com` and `.net` domains. No key or Whoxy credit is used. |
| `--provider whoxy` | Use Whoxy alone. A successful [Live WHOIS request](https://www.whoxy.com/docs/live-whois-api/) uses one credit, including a response confirming a domain is unregistered. |

[RDAP](https://www.icann.org/en/contracted-parties/registry-operators/resources/registration-data-access-protocol) supplies current registration data. If the registry identifies [CSC, registrar 299](https://www.iana.org/assignments/registrar-ids), and gives its exact referral for the requested name, the client can read its public organization field. A missing registrar response leaves the registry dates available. Other registrar referrals are ignored. The Whoxy key goes only to Whoxy.

Direct domain checks can spend a credit without confirmation. The client never automatically retries a paid request. Whoxy’s [balance check](https://www.whoxy.com/docs/account-balance/) is free. A fresh cache hit uses no credits. An explicit provider will only reuse its own cached result. In JSON, `source` indicates how you obtained the result and `provider` identifies the service.

Use a bare registered domain without a URL scheme, path, or port. The CLI accepts a final dot and normalizes case. For internationalized names that do not round-trip through Python’s IDNA codec, enter the domain’s ASCII punycode form.

The summary shows the registrar, recorded dates, and days to expiry. A missing record or service error exits with an error. Only an explicit unregistered response produces “Not registered.”

## Review historical registrations

Open a sample archive without a key or network access.

```sh
python3 whoxy-company.py -i --record examples/history.json
```

For your own domain, choose a record and press `h` or open the history picker directly. It asks before buying a page.

```sh
python3 whoxy-company.py -i example.com --history
python3 whoxy-company.py example.com --history --offline --json
python3 whoxy-company.py -i example.com --offline
```

The first command opens just the history. The second returns the saved page as JSON. The last shows the current cache and history together. You can also supply a saved [Whoxy History response](examples/history.json) to `--record` for the picker, `--list-records`, or `--select`.

Running `--history` **without `-i`** buys a page immediately on a cache miss. `--history --refresh` explicitly requests a new first page. A successful [Whoxy History request](https://www.whoxy.com/docs/whois-history-api/) costs one separate history credit, even for an empty page. The archive returns up to 100 captures per page, oldest first. No further page is requested automatically. If `partial` is true, newer captures may be missing. Compare `loaded_results` with `total_results` for coverage.

Historical dates describe the registration at the UTC capture time. Missing organization labels alone do not establish an ownership change. A historical selection has `source: "history"`, no current expiry countdown, and no cross-domain matches. An omitted registration status remains `null`. Use a live check for renewal decisions.

## Local portfolio matching

The domain command compares the published registrant organization with domains you have checked in the last 24 hours and any `portfolio.csv` in the working directory. To limit the comparison to one file, pass `--portfolio PATH`. No other domains are queried. A domain check never starts a remote Reverse WHOIS search unless you use `--reverse` or press `c` or `e`.

Use a UTF-8 CSV with `domain` and `organization` columns. The `expiry_date` column is optional. Quote names containing commas.

```csv
domain,organization,expiry_date
example.test,Example Cooperative,2035-02-03
store.test,Example Cooperative,2035-05-10
```

- The organization comparison ignores case and repeated spaces. Punctuation matters. An organization match alone does not prove current ownership.
- If the checked domain has a different organization in the CSV, the CLI flags the mismatch and skips local matches. It also skips missing, redacted, and common privacy-service names.
- The list excludes the input domain and entries with known past expiry dates. Use `--skip` to include expired entries. `--filter "store,shop"` keeps names containing either substring, ignoring case.
- `--record PATH` reads a saved [Whoxy JSON response](examples/registration.json) or an [array of responses](examples/records.json). Each entry needs a numeric success status, domain name, and registration status. The optional `query_time` identifies when a snapshot was taken. Use the picker or an ID if multiple records match. Imported files are never sent to Whoxy or copied into the cache.

## Renewal checks and scripts

```sh
python3 whoxy-company.py example.com --check-expiry 30 --json
python3 whoxy-company.py example.com --offline --json
```

`--check-expiry DAYS` returns exit code 3 when the domain is unregistered, expiry is unknown, or the recorded date falls on or before today plus the requested number of days. Dates use UTC.

For a direct domain or balance command with `--json`, read the result from standard output on exit 0 or 3. On failure, standard output stays empty. Read `error.code` and `error.message` from the JSON object on standard error. The [record picker commands](#json-commands-for-agents) keep both results and errors on standard output.

If no selected provider can retrieve the registration, the CLI exits with code 1 and reports `lookup_unavailable`. Registration remains unknown. A failed request leaves the previous valid record in place. [Whoxy charges no credit for a retrieval failure](https://www.whoxy.com/docs/credits-and-limits/).

| Exit code | Meaning |
| --- | --- |
| 0 | Completed, including a valid empty result |
| 1 | Key, service, input file, or storage error |
| 2 | Invalid command-line arguments |
| 3 | Renewal needs review when using `--check-expiry` |
| 130 | Interrupted |

`--offline` fails on a missing or stale cache entry. `--refresh` bypasses the cache and can spend a credit. `--balance --json` prints only credit counts.

## Existing company and email searches

The existing manual company and email modes accept one value. Use `--company` for a business name that looks like a domain. These commands remain separate from registration checks.

The old script requested the first page twice and could automatically retry a company as a person’s name. Both behaviors have been removed. Each successful [Reverse WHOIS page](https://www.whoxy.com/docs/reverse-whois-api/) costs one credit, including an empty result. The CLI accepts a complete single-page response. If Whoxy indicates more pages or inconsistent counts, it exits with an error and leaves the previous files unchanged. For larger companies, use [`--reverse`](#get-all-related-domains-from-one-domain).

A successful run writes `domains_<type>_<digest>.txt` in the working directory, one distinct domain per line. Empty results produce an empty file. The default keeps records with a valid expiry date of today or later. `--skip` includes missing, invalid, and expired dates. Filters and expiry checks run again on every cache read. Historical registration records may be out of date.

## Local files and privacy

- `.whoxy/records/` holds current summaries, valid for 24 hours. Manual results stay fresh for 30 days. Stale files remain on disk until replaced or removed. `.whoxy/history/` holds the last requested history page until you replace or remove it. A historical snapshot can never replace a current record.
- Registration summaries use an organization digest for comparison. Live checks and history can also show and cache a business label ending in a recognized designation such as Corporation, LLC, or Ltd. Missing, masked, or unrecognized labels are omitted. The registrant email is also cached and shown in the terminal so you can search on it. It is never included in JSON or MCP output. Raw WHOIS text, other contact details, and account metadata are discarded. Digests do not encrypt data. Protect your working directory and any CSV or JSON inputs.
- Git ignores the default portfolio, caches, generated reports, and local credential files. Keep custom input files outside the repository. If a key is exposed, replace it in [Whoxy API Settings](https://www.whoxy.com/docs/authentication/).

## Checks

```sh
make test
python3 -m unittest discover -v
```

Both commands run the same offline suite. Run `make test-mcp` for the optional server. The GitHub Actions workflow runs the tests and demo on pushes and pull requests without a Whoxy key.

Licensed under [Apache 2.0](LICENSE).
