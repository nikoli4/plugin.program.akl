"""SMB artwork path validation and ownership identities.

These utilities compare logical SMB and UNC path identities.
They do not resolve server aliases or authorize filesystem writes.
Original logical paths must be retained for VFS operations.
"""


import re


from urllib.parse import urlsplit, unquote


def parse_smb_path(value):
    """Prototype parser for SMB artwork filesystem paths."""

    if not isinstance(value, str) or not value:
        raise ValueError("Missing SMB path.")

    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("Invalid path character.")

    if "\\" in value:
        raise ValueError("Unexpected SMB path separator.")

    parsed = urlsplit(value)

    if parsed.scheme.lower() != "smb":
        raise ValueError("Unsupported filesystem scheme.")

    if not parsed.hostname:
        raise ValueError("Missing SMB server.")

    if parsed.query or parsed.fragment:
        raise ValueError("Unexpected URL query or fragment.")

    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Embedded credentials require separate handling.")

    if parsed.port is not None:
        raise ValueError("Explicit SMB port requires separate handling.")

    raw_parts = parsed.path.split("/")

    if raw_parts and raw_parts[0] == "":
        raw_parts.pop(0)

    if raw_parts and raw_parts[-1] == "":
        raw_parts.pop()

    if not raw_parts:
        raise ValueError("Missing SMB share.")

    parts = []

    for raw in raw_parts:

        if re.search(r"%(?![0-9a-fA-F]{2})", raw):
            raise ValueError("Invalid URL encoding.")

        part = unquote(raw, errors="strict")

        if (
            not part
            or part in (".", "..")
            or "/" in part
            or "\\" in part
            or any(ord(c) < 32 or ord(c) == 127 for c in part)
        ):
            raise ValueError("Unsafe SMB path component.")

        parts.append(part)

    return parsed.hostname.lower(), tuple(parts)


def smb_identity(value):
    host, parts = parse_smb_path(value)

    # Conservative comparison for case-insensitive SMB shares.
    return (
        host.casefold(),
        tuple(part.casefold() for part in parts),
    )


def unc_identity(value):

    if not isinstance(value, str):
        raise ValueError("Invalid UNC path.")

    normalized = value.replace("/", "\\")

    if not normalized.startswith("\\\\"):
        raise ValueError("Not a UNC path.")

    parts = normalized[2:].split("\\")

    if parts and parts[-1] == "":
        parts.pop()

    if len(parts) < 2:
        raise ValueError("Missing UNC server or share.")

    if any(
        not part
        or part in (".", "..")
        or any(ord(c) < 32 or ord(c) == 127 for c in part)
        for part in parts
    ):
        raise ValueError("Invalid UNC component.")

    return (
        parts[0].casefold(),
        tuple(part.casefold() for part in parts[1:]),
    )
