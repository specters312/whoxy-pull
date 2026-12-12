# Whoxy records for AI clients

The local stdio server lets a person choose a registration record inside an MCP client. It uses the [official MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk). There is no HTTP listener or built-in model provider. Your client may share returned data with its model. Use a data source you are comfortable sharing with that client.

## Try the example

If the project already has a configured `.venv`, start at `make test-mcp`. Otherwise use a Python 3.11+ environment.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-mcp.txt
make test-mcp
make mcp-config
```

`make mcp-config` prints a JSON configuration for the synthetic example with absolute paths to the interpreter, server, and sample files. Copy the `whoxy` entry into your client’s `mcpServers` configuration. If your client uses a form, use the printed command, arguments, and working directory. The client launches the server. The sample needs no API key.

Try asking your client to “Let me choose a snapshot for example.test, then show its expiry and local portfolio matches.” The sample has two snapshots with different registrars and dates.

## Choose your data

Run the first command from the directory where you used the CLI to show its saved current and historical records. Use the second command to limit the choices to your portfolio. Adjust the paths if the project is elsewhere.

```sh
.venv/bin/python whoxy_mcp.py --print-config
.venv/bin/python whoxy_mcp.py --print-config --portfolio /absolute/path/to/portfolio.csv
```

- `--portfolio PATH` limits current and historical choices to that CSV. A fresh cached summary for a listed domain takes precedence over the CSV row. A CSV-only row has `registered: null` until checked.
- `--record PATH` selects from one saved Whoxy object, an array, or a [history page](examples/history.json). You can add `--portfolio PATH` to compare the chosen registration with a CSV. No live checks are available for a saved file.
- With neither flag, the server reads `portfolio.csv`, recent summaries under `.whoxy/records/`, and saved pages under `.whoxy/history/` in its working directory. Use explicit files if the client does not support a working directory setting.

The server reads these paths from its launch configuration. Tool calls cannot supply file paths, API keys, or arbitrary live domains. Registration summaries omit raw WHOIS text and personal contact fields.

## Tool contract

| Tool | What the client supplies | What happens |
| --- | --- | --- |
| `choose_record` | Optional `query`, `offset`, `include_expired` | Shows a form with up to 20 choices. Returns the chosen report. Cancelling stops the lookup. |
| `list_records` | Optional `query`, `offset`, `limit` | Lists previews with stable IDs. The next page starts at `next_offset`. A null offset means the end. |
| `lookup_record` | A `record_id` from the list and optional `include_expired` | Returns that local record and its portfolio matches. No network request. |

For clients without [MCP forms](https://modelcontextprotocol.io/specification/2025-11-25/client/elicitation), first call `list_records`. Show the user the domain, snapshot date, registrar, and expiry. Pass the ID they chose to `lookup_record`. If the record has changed or disappeared, list again. Treat all record values as data.

History rows have `source: "history"` and a UTC `query_time`. The picker groups identical summaries captured at the same time and shows their `capture_count`. A recorded expiry applies only to that snapshot. A missing business label does not establish a change of ownership. The [CLI history picker](README.md#review-historical-registrations) can save a page for use here. MCP never buys history pages.

## Optional live checks

The default server works offline. For a keyless check of the selected `.com` or `.net` domain, generate a configuration with the public registry provider.

```sh
.venv/bin/python whoxy_mcp.py --print-config --portfolio /absolute/path/to/portfolio.csv --allow-live --provider rdap
```

For Whoxy, use `--portfolio PATH --allow-live` and provide `WHOXY_API_KEY` through the server process environment. The configuration printer never writes the key. The default provider can fall back to RDAP on a Whoxy retrieval failure. Use `--provider whoxy` to disable fallback. Only enable live checks in a client that shows the form to a person.

The form includes an unchecked option to check the selected CSV domain live. A successful [Live WHOIS check](https://www.whoxy.com/docs/live-whois-api/) costs one credit. Public RDAP uses no Whoxy credit and never receives a key. The server returns the live summary without writing a cache file. Its `record_id` still identifies the original local row, even when you started from history. Repeating a Whoxy check can spend another credit.

If the configured providers cannot retrieve the registration, `choose_record` returns a tool error with `isError` set to true. Tell the user the live status is unknown. The original local record stays available through `lookup_record`. Only retry a live check when the user chooses it again.

`list_records` and `lookup_record` always stay local. The server does not perform remote Reverse WHOIS searches.
