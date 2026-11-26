"""Hide IPv4 addresses in text that leaves the operator's machine.

``gnosis_vpn-bench mask`` filters stdin with this; the results scan uses
the same pattern to refuse a push that still contains an address.
"""

from __future__ import annotations

import re
from typing import TextIO

# Lookarounds instead of \b, so "v1.2.3.4.5" and longer dotted numbers do not match.
IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
PLACEHOLDER = "<ip>"


def mask(text: str) -> str:
    """*text* with every IPv4 address replaced by ``<ip>``."""
    return IPV4.sub(PLACEHOLDER, text)


def mask_stream(source: TextIO, sink: TextIO) -> None:
    """Copy *source* to *sink* line by line, masked, flushing so a pipe stays live."""
    for line in source:
        sink.write(mask(line))
        sink.flush()
