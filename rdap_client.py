"""Read one registration from the .com or .net registry and its verified registrar."""

import http.client
import json
import re
from datetime import datetime, timezone

from whoxy_client import MAX_RESPONSE_BYTES, LookupUnavailable

REGISTRY = "rdap.verisign.com"
# IANA registrar 299. Never connect to a URL supplied by an RDAP response.
CSC_HOST = "rdap.cscglobal.com"
CSC_PATH = "/dbs/rdap-api/v1/domain/"


def supported(domain):
    return bool(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.(?:com|net)", domain))


def _get(host, path, domain):
    connection = http.client.HTTPSConnection(host, timeout=12)
    try:
        connection.request(
            "GET", path, headers={"Accept": "application/rdap+json, application/json"}
        )
        response = connection.getresponse()
        if response.status != 200:
            raise LookupUnavailable(
                f"RDAP returned HTTP {response.status}. Registration status is unknown."
            )
        body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            raise LookupUnavailable("The RDAP response exceeded 4 MiB.")
        data = json.loads(body)
    except (OSError, http.client.HTTPException):
        raise LookupUnavailable("Could not complete a secure RDAP request.") from None
    except (ValueError, RecursionError):
        raise LookupUnavailable("The registry sent invalid RDAP data.") from None
    finally:
        connection.close()
    if (
        not isinstance(data, dict)
        or data.get("objectClassName") != "domain"
        or "errorCode" in data
        or not isinstance(data.get("ldhName"), str)
        or data["ldhName"].lower() != domain
    ):
        raise LookupUnavailable("The RDAP response does not identify the requested domain.")
    return data


def _objects(data, key):
    items = data.get(key)
    if isinstance(items, list):
        yield from (item for item in items if isinstance(item, dict))


def _entity(data, role):
    matches = [
        row
        for row in _objects(data, "entities")
        if isinstance(row.get("roles"), list) and role in row["roles"]
    ]
    return matches[0] if len(matches) == 1 else {}


def _field(entity, name):
    card = entity.get("vcardArray")
    if not isinstance(card, list) or len(card) != 2 or card[0] != "vcard":
        return None
    if isinstance(card[1], list):
        for item in card[1]:
            if isinstance(item, list) and len(item) == 4 and item[0] == name:
                value = item[3]
                if name == "org" and isinstance(value, list) and value:
                    value = value[0]
                if isinstance(value, str) and value.isprintable() and len(value) <= 256:
                    return " ".join(value.split()) or None
    return None


def _is_csc(registrar):
    return any(
        item.get("type") == "IANA Registrar ID" and item.get("identifier") == "299"
        for item in _objects(registrar, "publicIds")
    )


def _organization(data, registrar, domain):
    # Only the registrant's organization is relevant. Never use their formatted name.
    org = _field(_entity(data, "registrant"), "org")
    if org or not _is_csc(registrar):
        return org
    path = CSC_PATH + domain
    expected = f"https://{CSC_HOST}{path}"
    if not any(
        item.get("rel") == "related"
        and isinstance(item.get("href"), str)
        and item["href"].lower() == expected
        for item in _objects(data, "links")
    ):
        return None
    try:
        detail = _get(CSC_HOST, path, domain)
    except LookupUnavailable:
        # A registrar outage cannot invalidate the registry's dates or registration.
        return None
    if _is_csc(_entity(detail, "registrar")):
        return _field(_entity(detail, "registrant"), "org")
    return None


def _date(data, action):
    for event in _objects(data, "events"):
        value = event.get("eventDate")
        if event.get("eventAction") == action and isinstance(value, str):
            try:
                moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if moment.tzinfo is not None:
                    return moment.astimezone(timezone.utc).date().isoformat()
            except (ValueError, OverflowError):
                continue
    return None


def lookup(domain):
    """Return only the fields needed by the single-domain registration summary."""
    if not supported(domain):
        raise LookupUnavailable("RDAP here requires a bare .com or .net domain.")
    tld = domain.rsplit(".", 1)[1]
    data = _get(REGISTRY, f"/{tld}/v1/domain/{domain}", domain)
    registrar = _entity(data, "registrar")
    return {
        "registrar": _field(registrar, "fn"),
        "organization": _organization(data, registrar, domain),
        "create_date": _date(data, "registration"),
        "update_date": _date(data, "last changed"),
        "expiry_date": _date(data, "expiration"),
    }
