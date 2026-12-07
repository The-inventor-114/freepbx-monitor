"""Explicit AMI object relationships; no URI or name-prefix guessing."""

import re


def iax_peer_name(value):
    if not isinstance(value, str):
        return ""
    peer, separator, username = value.partition("/")
    if not peer or (separator and (not username or "/" in username)):
        return ""
    return peer


def endpoint_aors(row):
    return {part.strip() for part in row.get("Aor", "").split(",") if part.strip()}


def static_contact_aor(row):
    # Asterisk location.c creates permanent contact IDs as aor@@md5(uri).
    match = re.fullmatch(r"(.+)@@[0-9a-fA-F]{32}", row.get("ObjectName", ""))
    return match[1] if match else None


def endpoint_contacts(endpoint, endpoint_row, contacts):
    aors = endpoint_aors(endpoint_row)
    return [row for row in contacts if row.get("Endpoint") == endpoint or (
        not row.get("Endpoint") and static_contact_aor(row) in aors)]
