"""Parse ``gnosis_vpn-ctl`` JSON responses from v4, v5 and 1.0 clients.

Three wire generations are in use:

* v4 and v5 wrap a response in a single key named after the command
  (``{"Status": {...}}``, ``{"Balance": {"Ok": {...}}}``) and encode enums
  as a bare string (``"Running"``), a single-key dict
  (``{"PreparingSafe": {...}}``) or, in later v5 builds, an internally
  tagged dict (``{"type": "WaitingToConnect", ...}``). Amounts carry a
  unit and are in whole tokens (``"240 wxHOPR"``).
* 1.0 (``1.0.0-rc.1``) wraps every response in an envelope
  ``{"type": "<snake_case command>", "data": ...}``, tags every enum
  internally with a snake_case ``type`` (``{"type": "preparing_safe", ...}``,
  ``{"type": "disconnected"}``), replaces ``connected`` / ``connecting`` /
  ``reconnecting`` with one ``connection`` enum, and sends amounts as wei
  integer strings (``"481000000012842633472"``). A service-level error is
  a tagged object without ``data`` (``{"type": "worker_offline"}``).

``response_body`` strips either wrapper and ``variant_name`` returns an
enum's variant in PascalCase whatever the encoding. Amounts leave this
module as decimal token strings (``"481.000000012842633472"``), the unit
the funding code hands to ``to_wei(..., "ether")``.

Destination details that differ:

* ``address``: a byte list in early v4 builds, a hex string (mixed case)
  from 0.97 on. Both normalise to lowercase ``0x…`` hex.
* ``meta``: v4 has ``{location, flag}``; v5 and 1.0 have
  ``{name, description, other: {location, flag}}`` plus a ``geo`` block
  (``country_code`` in v5, ``country`` in 1.0).

Everything here is pure: no I/O, so it is covered by offline tests.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_HEX_ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}")
_WEI = re.compile(r"[0-9]+")
WEI_PER_TOKEN = 10**18

# ``ServiceError`` variants of the 1.0 protocol: any request can get one instead of its response.
SERVICE_ERRORS = frozenset(
    {
        "protocol_mismatch",
        "invalid_request",
        "worker_offline",
        "worker_restarting",
        "in_use_by_other_user",
        "root_cannot_own_worker",
    }
)

# Connect answers that mean the worker took the request (the ctl exits 0 on these).
CONNECT_ACCEPTED = frozenset({"Connecting", "WaitingToConnect", "AlreadyConnected"})


def normalise_address(raw: object) -> str:
    """Return a lowercase ``0x`` address from a hex string or byte list."""
    if isinstance(raw, list) and all(isinstance(b, int) and 0 <= b < 256 for b in raw):
        return "0x" + "".join(f"{b:02x}" for b in raw)
    if isinstance(raw, str) and _HEX_ADDRESS.fullmatch(raw):
        return raw.lower()
    raise ValueError(f"unrecognised destination address: {raw!r}")


def pascal_case(name: str) -> str:
    """``preparing_safe`` → ``PreparingSafe``; names without ``_`` or lowercase start pass through."""
    if not name or not name[0].islower():
        return name
    return "".join(part[:1].upper() + part[1:] for part in name.split("_"))


def snake_case(name: str) -> str:
    """``StartClient`` → ``start_client``."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def variant_name(raw: object) -> str:
    """Return a serde enum's variant in PascalCase.

    Accepts ``"X"``, ``{"X": ...}`` and the internally tagged
    ``{"type": "X", ...}`` / ``{"type": "x_y", ...}``.
    """
    if isinstance(raw, dict) and isinstance(raw.get("type"), str):
        return pascal_case(raw["type"])
    if isinstance(raw, dict) and len(raw) == 1:
        return str(next(iter(raw)))
    return str(raw)


def variant_body(raw: object) -> dict[str, Any]:
    """Return an enum's payload: the fields beside ``type``, or a single-key dict's value, or ``{}``."""
    if isinstance(raw, dict) and isinstance(raw.get("type"), str):
        return {key: value for key, value in raw.items() if key != "type"}
    if isinstance(raw, dict) and len(raw) == 1:
        body = next(iter(raw.values()))
        if isinstance(body, dict):
            return body
    return {}


def is_envelope(response: object) -> bool:
    """True for a 1.0 response: ``{"type": ..., "data": ...}`` or a data-less tagged object."""
    return isinstance(response, dict) and isinstance(response.get("type"), str)


def service_error(response: object) -> str | None:
    """The 1.0 ``ServiceError`` variant (``worker_offline``, ...) if *response* is one."""
    if not isinstance(response, dict) or "data" in response:
        return None
    tag = response.get("type")
    return tag if isinstance(tag, str) and tag in SERVICE_ERRORS else None


def response_body(response: dict[str, Any], command: str) -> Any:
    """The payload of *command*'s response (``command`` in PascalCase, e.g. ``"StartClient"``).

    1.0: ``data`` of ``{"type": "start_client", "data": ...}``; v4/v5: the
    value under ``"StartClient"``. ``None`` when the response is for
    another command or is an error.
    """
    if is_envelope(response):
        return response.get("data") if response["type"] == snake_case(command) else None
    return response.get(command)


def wei_to_tokens(raw: object) -> str:
    """Exact decimal token string for a wei integer string (18 decimals, trailing zeros trimmed)."""
    text = str(raw)
    if not _WEI.fullmatch(text):
        raise ValueError(f"not a wei amount: {raw!r}")
    whole, fraction = divmod(int(text), WEI_PER_TOKEN)
    if fraction == 0:
        return str(whole)
    return f"{whole}.{fraction:018d}".rstrip("0")


@dataclass(frozen=True)
class Destination:
    id: str
    address: str
    location: str
    name: str
    country: str | None
    raw: dict[str, Any] = field(repr=False, compare=False)


def parse_destination(raw: dict[str, Any]) -> Destination:
    meta = raw.get("meta") or {}
    other = meta.get("other") or {}
    geo = raw.get("geo") or {}
    location = meta.get("location") or other.get("location") or "Unknown"
    country = meta.get("flag") or other.get("flag") or geo.get("country_code") or geo.get("country")
    return Destination(
        id=str(raw["id"]),
        address=normalise_address(raw["address"]),
        location=str(location),
        name=str(meta.get("name") or raw["id"]),
        country=country,
        raw=raw,
    )


@dataclass(frozen=True)
class FundingRequest:
    """A node's funding need; amounts are decimal token strings (``"0.005"``), never wei."""

    node_address: str
    wxhopr: str
    xdai: str


@dataclass(frozen=True)
class ClientStatus:
    run_mode: str
    destinations: list[Destination]
    connected_id: str | None
    connecting_id: str | None
    connecting_phase: str | None
    reconnecting_id: str | None
    disconnecting_ids: list[str]
    funding_request: FundingRequest | None
    route_health: dict[str, Any]
    probe: dict[str, Any] | None
    raw: dict[str, Any] = field(repr=False)

    @property
    def running(self) -> bool:
        return self.run_mode == "Running"

    def connection_state(self, destination_id: str) -> str:
        """``Connected``, ``Connecting``, ``Reconnecting``, ``Disconnecting`` or ``None``."""
        if self.connected_id == destination_id:
            return "Connected"
        if self.connecting_id == destination_id:
            return "Connecting"
        if self.reconnecting_id == destination_id:
            return "Reconnecting"
        if destination_id in self.disconnecting_ids:
            return "Disconnecting"
        return "None"

    def find_by_address(self, address: str) -> Destination | None:
        """Return the single destination for *address*; raise if ambiguous."""
        wanted = address.lower()
        matches = [d for d in self.destinations if d.address == wanted]
        if len(matches) > 1:
            raise ValueError(f"ambiguous destination address {address}")
        return matches[0] if matches else None


def _destination_id(raw: object) -> str | None:
    """``destination_id`` (v4/v5) or ``destination`` (1.0, an id string) of a connection entry."""
    if not isinstance(raw, dict):
        return None
    if raw.get("destination_id") is not None:
        return str(raw["destination_id"])
    if isinstance(raw.get("destination"), str):
        return raw["destination"]
    return None


def _phase(raw: object) -> str | None:
    if raw is None:
        return None
    return variant_name(raw)


def _token_amount(raw: object, *, wei: bool) -> str:
    if wei:
        return wei_to_tokens(raw)
    return str(raw).split()[0]


def _funding_request(run_mode_raw: object, *, wei: bool) -> FundingRequest | None:
    if variant_name(run_mode_raw) != "PreparingSafe":
        return None
    body = variant_body(run_mode_raw)
    recommendation = body.get("balance_recommendation")
    if not recommendation or "node_address" not in body:
        return None
    return FundingRequest(
        node_address=normalise_address(body["node_address"]),
        wxhopr=_token_amount(recommendation["wxhopr"], wei=wei),
        xdai=_token_amount(recommendation["xdai"], wei=wei),
    )


@dataclass(frozen=True)
class _Connection:
    connected_id: str | None = None
    connecting_id: str | None = None
    connecting_phase: str | None = None
    reconnecting_id: str | None = None


def _connection(status: dict[str, Any]) -> _Connection:
    if "connection" in status:
        # 1.0: one tagged enum; the destination is an id string.
        connection = status["connection"]
        state = variant_name(connection)
        body = variant_body(connection)
        destination = _destination_id(body)
        if state == "Connected":
            return _Connection(connected_id=destination)
        if state == "Connecting":
            return _Connection(connecting_id=destination, connecting_phase=_phase(body.get("phase")))
        if state == "Reconnecting":
            return _Connection(reconnecting_id=destination, connecting_phase=_phase(body.get("phase")))
        if state == "Disconnected":
            return _Connection()
        raise ValueError(f"unknown connection state {state!r}")
    connecting = status.get("connecting")
    return _Connection(
        connected_id=_destination_id(status.get("connected")),
        connecting_id=_destination_id(connecting),
        connecting_phase=_phase(connecting.get("phase")) if isinstance(connecting, dict) else None,
        reconnecting_id=_destination_id(status.get("reconnecting")),
    )


def parse_status(payload: dict[str, Any]) -> ClientStatus:
    """Parse a full ``status`` response (1.0 envelope, ``{"Status": {...}}``, or the bare body)."""
    # Only the 1.0 envelope carries wei amounts; v4/v5 send whole tokens.
    wei = is_envelope(payload)
    if wei:
        error = service_error(payload)
        if error is not None:
            raise ValueError(f"status refused: {error}")
        status = response_body(payload, "Status")
    else:
        status = payload.get("Status", payload)
    if not isinstance(status, dict):
        raise ValueError("status response has no Status object")
    destinations: list[Destination] = []
    route_health: dict[str, Any] = {}
    for entry in status.get("destinations") or []:
        destination = parse_destination(entry["destination"])
        destinations.append(destination)
        if entry.get("route_health") is not None:
            route_health[destination.id] = entry["route_health"]
    connection = _connection(status)
    disconnecting = [dest_id for dest_id in map(_destination_id, status.get("disconnecting") or []) if dest_id]
    run_mode_raw = status.get("run_mode", "Unknown")
    return ClientStatus(
        run_mode=variant_name(run_mode_raw),
        destinations=destinations,
        connected_id=connection.connected_id,
        connecting_id=connection.connecting_id,
        connecting_phase=connection.connecting_phase,
        reconnecting_id=connection.reconnecting_id,
        disconnecting_ids=disconnecting,
        funding_request=_funding_request(run_mode_raw, wei=wei),
        route_health=route_health,
        probe=status.get("probe"),
        raw=status,
    )


def start_client_accepted(response: dict[str, Any]) -> bool:
    return variant_name(response_body(response, "StartClient")) in {"Started", "AlreadyRunning"}


def connect_accepted(response: dict[str, Any]) -> bool:
    """True if the worker took a ``connect`` request (connecting, waiting for a route, or already there)."""
    body = response_body(response, "Connect")
    return body is not None and variant_name(body) in CONNECT_ACCEPTED


def balance_body(response: dict[str, Any]) -> dict[str, Any] | None:
    """The available balances (``info`` with node and Safe addresses, ``channels_out``), or ``None``.

    1.0: ``{"type": "balance", "data": {"type": "available", ...}}``;
    v4/v5: ``{"Balance": {"Ok": {...}}}``. Only the address fields are
    read by recovery; amounts inside stay as the client sent them.
    """
    body = response_body(response, "Balance")
    if is_envelope(response):
        if isinstance(body, dict) and variant_name(body) == "Available":
            return variant_body(body)
        return None
    ok = body.get("Ok") if isinstance(body, dict) else None
    return ok if isinstance(ok, dict) else None
