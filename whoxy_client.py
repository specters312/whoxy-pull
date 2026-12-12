"""Small, credential-safe client and private on-disk storage for the CLI."""

import getpass
import http.client
import json
import os
import stat
import sys
import tempfile
import time
import warnings
from pathlib import Path
from urllib.parse import urlencode

CACHE = Path(".whoxy")
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class WhoxyError(Exception):
    """An error whose message is safe to show to the caller."""


class LookupUnavailable(WhoxyError):
    """The registration provider could not determine the domain's status."""


class CursorExpired(WhoxyError):
    """A saved reverse WHOIS cursor is no longer accepted."""


def api_key():
    key = os.environ.get("WHOXY_API_KEY", "").strip()
    if not key and sys.stdin.isatty():
        # getpass can otherwise fall back to reading with echo enabled.
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                key = getpass.getpass("Whoxy API key (hidden): ").strip()
        except (EOFError, OSError, getpass.GetPassWarning):
            raise WhoxyError("Cannot read a hidden key. Set WHOXY_API_KEY.") from None
    if not key:
        raise WhoxyError("Set WHOXY_API_KEY or enter it at the terminal prompt.")
    return key


def check_response(data):
    if not isinstance(data, dict) or type(data.get("status")) is not int:
        raise WhoxyError("Invalid Whoxy response. Expected a numeric status.")
    if data["status"] == 1:
        return data

    # The server can echo user input, a URL or an IP in status_reason.
    reason = str(data.get("status_reason", ""))
    if reason in ("Invalid API Key", "Incorrect API Key"):
        raise WhoxyError("Whoxy rejected the API key. Check WHOXY_API_KEY.")
    if "Zero Account Balance" in reason:
        raise WhoxyError("Whoxy reports no credits remaining for this service.")
    if reason.startswith("IP Restriction Enabled"):
        raise WhoxyError("Whoxy declined this connection due to an IP restriction.")
    if reason in ("Account Not Active", "API Access Blocked"):
        raise WhoxyError("Whoxy account access is disabled.")
    if "maintenance" in reason or "temporarily unavailable" in reason:
        raise WhoxyError("Whoxy is temporarily unavailable. Try again later.")
    if reason.startswith("Invalid Domain Name"):
        raise WhoxyError("Whoxy requires a bare registered domain.")
    if reason == "Live WHOIS Retrieval Failed":
        raise LookupUnavailable(
            "Whoxy could not retrieve this record. Its registration status is unknown."
        )
    if reason.startswith("The pagination cursor is invalid"):
        raise CursorExpired("Whoxy expired this unfinished search. Run it again to start over.")
    if reason == "WHOIS History Retrieval Failed":
        raise WhoxyError("Whoxy could not retrieve this domain's historical records.")
    raise WhoxyError("Whoxy rejected the request. Check your account and input.")


def request(*, credential=None, **params):
    """Issue one HTTPS GET. Never forward the key via redirects or retry a paid request."""
    key = credential or api_key()
    connection = http.client.HTTPSConnection("api.whoxy.com", timeout=60)
    try:
        connection.request("GET", "/?" + urlencode({"key": key, **params}))
        response = connection.getresponse()
        if response.status == 429:
            raise WhoxyError("Whoxy rate limit reached. Wait a minute before retrying.")
        if response.status != 200:
            raise WhoxyError(f"Whoxy returned HTTP {response.status}.")
        body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            raise WhoxyError("Whoxy response exceeded 4 MiB.")
        data = json.loads(body)
        if len(key) >= 10 and key.casefold() in json.dumps(data, ensure_ascii=False).casefold():
            raise WhoxyError("Whoxy echoed a credential. Discarded the response.")
    except TimeoutError:
        raise WhoxyError("Whoxy timed out. Check your balance before retrying.") from None
    except (OSError, http.client.HTTPException):
        raise WhoxyError("Could not complete a secure request to Whoxy.") from None
    except (ValueError, RecursionError):
        raise WhoxyError("Whoxy sent invalid JSON.") from None
    finally:
        connection.close()
    return check_response(data)


def balance():
    data = request(account="balance")
    fields = ("live_whois_balance", "whois_history_balance", "reverse_whois_balance")
    if any(type(data.get(key)) is not int or data[key] < 0 for key in fields):
        raise WhoxyError("Whoxy returned an invalid credit balance.")
    return {key: data[key] for key in fields}


def read_cache(path, lifetime, *, refresh=False):
    """Return None for a miss. An empty result is a valid cache hit."""
    if CACHE.is_symlink() or path.parent.is_symlink() or path.is_symlink():
        raise WhoxyError("Refusing to use a symbolic link for cached records.")
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise WhoxyError("Expected a regular cache file.")
        if refresh or not 0 <= time.time() - info.st_mtime < lifetime:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, RecursionError):
        return None


def write_private(path, text):
    """Replace the file only once all data is written, with owner-only permissions."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            dir=path.parent,
            prefix=".whoxy-",
            suffix=".tmp",
            encoding="utf-8",
            delete=False,
        ) as output:
            temporary = Path(output.name)
            output.write(text)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def save_cache(path, data):
    """A storage failure must not hide an otherwise valid paid response."""
    try:
        if CACHE.is_symlink() or path.parent.is_symlink():
            raise WhoxyError("Refusing to write through a cache directory link.")
        CACHE.mkdir(mode=0o700, exist_ok=True)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        write_private(path, json.dumps(data))
    except OSError:
        print("Warning: could not save the cache. A new lookup may use a credit.", file=sys.stderr)
