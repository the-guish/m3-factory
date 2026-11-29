"""The tokens of the callers of the token API, kept as hashes in a file.

Each line of the file holds a role and the SHA-256 of a token, in hex:

    worker 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08

A line that opens with `#` is a comment. The task queue reads the same format, so one file
serves both.
"""

from __future__ import annotations

import hashlib
import hmac
from pathlib import Path


def role_of(token: str, file: str | Path) -> str | None:
    """The role of a token, or None for a token without a known hash.

    The file is read at each call, so a replaced token needs no restart.
    """
    digest = hashlib.sha256(token.encode()).hexdigest()
    found = None
    for line in Path(file).read_text().splitlines():
        fields = line.split()
        if len(fields) != 2 or fields[0].startswith("#"):
            continue
        if hmac.compare_digest(fields[1].lower(), digest):
            found = fields[0]
    return found
