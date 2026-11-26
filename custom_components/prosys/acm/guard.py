"""Write guard for the SOAP client (no third-party imports).

A write is allowed only when the client was created with allow_write=True AND its host is
in the allow-list: either passed explicitly (e.g. from the Home Assistant config entry, when
the user enabled control) or, by default, from the PROSYS_WRITE_ALLOWED_HOSTS environment
variable (comma separated; used by the test scripts). Addresses are never hard-coded.
"""

from __future__ import annotations

import os

WRITE_ALLOWED_ENV = "PROSYS_WRITE_ALLOWED_HOSTS"


class WriteNotAllowed(PermissionError):
    """Raised when a write is attempted without explicit permission."""


def allowed_write_hosts() -> set[str]:
    raw = os.environ.get(WRITE_ALLOWED_ENV, "")
    return {h.strip() for h in raw.split(",") if h.strip()}
