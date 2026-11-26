"""The newest Gnosis VPN package in each APT channel.

``gnosis_vpn-bench versions`` prints them, so the version a run should
test is looked up once, in one place, before anything is provisioned.
"""

from __future__ import annotations

import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

APT_ROOT = "https://download.gnosisvpn.io/linux/apt"
# Each channel is its own distribution; only stable keeps its packages in "main".
CHANNELS = {"stable": "main", "snapshot": "snapshot", "experimental": "experimental"}
PACKAGE = "gnosisvpn"

Fetch = Callable[[str], str]


@dataclass(frozen=True)
class Package:
    channel: str
    version: str
    url: str
    sha256: str
    size: int


def index_url(channel: str) -> str:
    return f"{APT_ROOT}/dists/{channel}/{CHANNELS[channel]}/binary-amd64/Packages"


def parse_index(channel: str, text: str) -> list[Package]:
    """The ``gnosisvpn`` entries of an APT ``Packages`` file, in file order."""
    packages = []
    for stanza in text.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in stanza.splitlines() if ": " in line and not line.startswith(" "))
        if fields.get("Package") != PACKAGE or "Version" not in fields or "Filename" not in fields:
            continue
        packages.append(
            Package(
                channel=channel,
                version=fields["Version"],
                url=f"{APT_ROOT}/{fields['Filename']}",
                sha256=fields.get("SHA256", ""),
                size=int(fields.get("Size", "0")),
            )
        )
    return packages


def _sort_key(version: str) -> tuple[tuple[int, ...], str]:
    """Order by the numeric release, then by the build suffix (a timestamp for snapshots)."""
    release, _, build = version.partition("+")
    numbers = tuple(int(part) for part in release.split("-")[0].split(".") if part.isdigit())
    return numbers, build


def newest(packages: list[Package]) -> Package | None:
    return max(packages, key=lambda package: _sort_key(package.version), default=None)


def _http_get(url: str) -> str:
    with urllib.request.urlopen(url, timeout=30) as response:
        return response.read().decode("utf-8", errors="replace")


def latest(fetch: Fetch = _http_get) -> dict[str, Package | str]:
    """Newest package per channel, or the error text for a channel that could not be read."""
    found: dict[str, Package | str] = {}
    for channel in CHANNELS:
        try:
            package = newest(parse_index(channel, fetch(index_url(channel))))
        except (OSError, ValueError) as error:
            found[channel] = f"not readable: {error}"
            continue
        found[channel] = package if package is not None else "no gnosisvpn package in the index"
    return found


def describe(found: dict[str, Package | str]) -> str:
    lines = []
    for channel, package in found.items():
        if isinstance(package, str):
            lines.append(f"{channel:<12} {package}")
            continue
        lines.append(f"{channel:<12} {package.version}")
        lines.append(f"{'':<12} url    {package.url}")
        lines.append(f"{'':<12} sha256 {package.sha256}")
    return "\n".join(lines)
