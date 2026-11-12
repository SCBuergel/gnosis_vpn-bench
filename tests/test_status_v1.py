"""1.0 (``1.0.0-rc.1``) ctl JSON: envelope, snake_case tags, wei amounts.

The first three samples are verbatim from a live client (package
2026.11.12+build.165746). The others follow the client's serde types at
v1.0.0-rc.1 (gnosis_vpn-ipc/src/protocol.rs) and use placeholder
addresses and RFC 5737 IPs.
"""

import json
from decimal import Decimal

import pytest
from conftest import V4_DESTINATION, ok, status_payload

from gvpn_bench.remote import steps
from gvpn_bench.status import (
    balance_body,
    connect_accepted,
    parse_destination,
    parse_status,
    response_body,
    service_error,
    start_client_accepted,
    variant_name,
    wei_to_tokens,
)
from gvpn_bench.vpn import CtlError, VpnClient

LIVE_STATUS_PREPARING_SAFE = json.loads(
    '{"type":"status","data":{"run_mode":{"type":"preparing_safe",'
    '"node_address":"0x1Cdc529823dF81e5378507be124e09983496E22b","node_xdai":"0","node_wxhopr":"0",'
    '"funding_tool":null,"error":null,"balance_recommendation":{"wxhopr":"481000000012842633472",'
    '"xdai":"5000000000000000","channel_stakes":"480000000012842633472","fee_to_start":"1000000000000000000",'
    '"txs_to_start":3,"xdai_fee_per_tx":"50000000000000","topup_headroom":"0"}},"destinations":[],'
    '"target":null,"connection":{"type":"disconnected"},"disconnecting":[],"probe":null,'
    '"pix_chunk_bytes":null,"probing":null,"recent":[]}}'
)
LIVE_BALANCE_UNAVAILABLE = json.loads(
    '{"type":"balance","data":{"type":"unavailable","reason":"balance data not yet available"}}'
)
LIVE_INFO = json.loads(
    '{"type":"info","data":{"version":"1.0.0-rc.1","package_version":"2026.11.12+build.165746",'
    '"log_file":"/var/log/gnosisvpn/gnosisvpn.log","worker_log_dir":"/home/gvpnbench/.local/state/gnosisvpn"}}'
)

EXIT = "0x" + "ab" * 20
NODE = "0x" + "cd" * 20
SAFE = "0x" + "ef" * 20
PEER = "0x" + "12" * 20

V1_DESTINATION = {
    "id": "gvpn-de-1-k3x9",
    "meta": {"name": "GVPN-DE-1", "description": None, "other": {"location": "Frankfurt"}},
    "geo": {"country": "DE", "source": {"type": "announced_ip"}},
    "address": EXIT,
    "hops": 1,
    "gnosis_vpn_server": "192.0.2.10:8000",
    "wireguard_server": "192.0.2.10:51820",
    "source": {"type": "discovered"},
    "overrides": {"configured_meta": {}, "configured_gnosis_vpn_server": None, "configured_wireguard_server": None},
}

RUNNING = {
    "type": "running",
    "hopr_status": {"type": "running"},
    "funding_status": None,
    "channel_maintenance": {"type": "ok"},
}

PROBE = {
    "destination": "gvpn-de-1-k3x9",
    "state": {"type": "ready"},
    "session_since": 1762950000000,
    "versions": {"api": ["4"], "server": "1.0.0"},
    "api_version": "4",
    "ping_rtt": 120,
    "load": {
        "slots": {"total": 10, "available": 3, "connected": 7},
        "load_avg": {"one": 0.1, "five": 0.2, "fifteen": 0.3, "nproc": 4},
    },
    "checked_at": 1762950001000,
    "consecutive_failures": 0,
    "last_error": None,
}


def v1_status(connection: dict, *, disconnecting: list | None = None, run_mode: dict | None = None) -> dict:
    return {
        "type": "status",
        "data": {
            "run_mode": run_mode or RUNNING,
            "destinations": [
                {
                    "destination": V1_DESTINATION,
                    "route_health": {
                        "state": {"type": "routable"},
                        "last_error": None,
                        "walk": None,
                        "quick_probe": None,
                    },
                }
            ],
            "target": connection.get("destination"),
            "connection": connection,
            "disconnecting": disconnecting or [],
            "probe": PROBE,
            "pix_chunk_bytes": 1048576,
            "probing": {"level": {"type": "high"}, "reason": {"type": "connecting"}, "focus": []},
            "recent": [],
        },
    }


# -- status -------------------------------------------------------------------


def test_live_preparing_safe_status_gives_funding_in_tokens():
    status = parse_status(LIVE_STATUS_PREPARING_SAFE)
    assert status.run_mode == "PreparingSafe" and not status.running
    assert status.destinations == [] and status.connected_id is None and status.connecting_id is None
    request = status.funding_request
    assert request is not None
    assert request.node_address == "0x1cdc529823df81e5378507be124e09983496e22b"
    # Whole tokens, the unit fund_nodes passes to to_wei(..., "ether").
    assert request.wxhopr == "481.000000012842633472"
    assert request.xdai == "0.005"


def test_funding_amounts_convert_back_to_the_exact_wei():
    web3 = pytest.importorskip("web3")
    request = parse_status(LIVE_STATUS_PREPARING_SAFE).funding_request
    assert request is not None
    assert web3.Web3.to_wei(request.wxhopr, "ether") == 481000000012842633472
    assert web3.Web3.to_wei(request.xdai, "ether") == 5000000000000000


def test_funding_requests_step_hands_tokens_to_the_wallet(monkeypatch):
    class Vpn:
        def try_status(self):
            return parse_status(LIVE_STATUS_PREPARING_SAFE)

    entry = type("E", (), {"name": "client1"})()
    monkeypatch.setattr(steps, "client_hosts", lambda run: [(entry, None)])
    monkeypatch.setattr(steps, "vpn_for", lambda host, profile: Vpn())
    (node,) = steps.funding_requests(None, None, timeout_s=1)
    assert node == {
        "name": "client1",
        "address": "0x1cdc529823df81e5378507be124e09983496e22b",
        "wxhopr": "481.000000012842633472",
        "xdai": "0.005",
    }
    assert Decimal(node["wxhopr"]) * 10**18 == 481000000012842633472
    assert Decimal(node["xdai"]) * 10**18 == 5000000000000000


def test_wei_to_tokens_is_exact_and_strict():
    assert wei_to_tokens("0") == "0"
    assert wei_to_tokens("1") == "0.000000000000000001"
    assert wei_to_tokens("1000000000000000000") == "1"
    assert wei_to_tokens("1500000000000000000") == "1.5"
    assert wei_to_tokens("240000000000000000000") == "240"
    for bad in ("240 wxHOPR", "0.01", "-1", "", "1e18"):
        with pytest.raises(ValueError):
            wei_to_tokens(bad)


def test_v1_amount_with_a_unit_is_rejected_not_guessed():
    payload = json.loads(json.dumps(LIVE_STATUS_PREPARING_SAFE))
    payload["data"]["run_mode"]["balance_recommendation"]["wxhopr"] = "481 wxHOPR"
    with pytest.raises(ValueError):
        parse_status(payload)


def test_v1_preparing_safe_without_recommendation_has_no_request():
    payload = json.loads(json.dumps(LIVE_STATUS_PREPARING_SAFE))
    payload["data"]["run_mode"]["balance_recommendation"] = None
    assert parse_status(payload).funding_request is None


def test_v4_token_amounts_still_parse_as_tokens():
    payload = status_payload(
        [],
        run_mode={"PreparingSafe": {"node_address": NODE, "balance_recommendation": {"wxhopr": "240", "xdai": "1"}}},
    )
    request = parse_status(payload).funding_request
    assert request is not None and (request.wxhopr, request.xdai) == ("240", "1")


def test_v1_running_connected():
    connection = {
        "type": "connected",
        "destination": "gvpn-de-1-k3x9",
        "since": 1762950000000,
        "tunnel_ping_rtt": 85,
        "stall": None,
        "pix": None,
    }
    status = parse_status(v1_status(connection))
    assert status.running and status.run_mode == "Running"
    (dest,) = status.destinations
    assert (dest.id, dest.address, dest.location, dest.country, dest.name) == (
        "gvpn-de-1-k3x9",
        EXIT,
        "Frankfurt",
        "DE",
        "GVPN-DE-1",
    )
    assert status.find_by_address(EXIT.upper().replace("0X", "0x")) == dest
    assert status.connected_id == "gvpn-de-1-k3x9"
    assert status.connection_state("gvpn-de-1-k3x9") == "Connected"
    assert status.route_health["gvpn-de-1-k3x9"]["state"] == {"type": "routable"}
    assert status.probe["load"]["slots"]["available"] == 3


def test_v1_connecting_phase_and_disconnecting():
    connection = {
        "type": "connecting",
        "destination": "gvpn-de-1-k3x9",
        "since": 1762950000000,
        "phase": {"type": "opening_ping"},
        "pix": None,
    }
    leaving = [{"destination": "gvpn-lt-1-luiu", "since": 1762949990000, "phase": {"type": "unregister_wg"}}]
    status = parse_status(v1_status(connection, disconnecting=leaving))
    assert status.connection_state("gvpn-de-1-k3x9") == "Connecting"
    assert status.connecting_phase == "OpeningPing"
    assert status.connected_id is None
    assert status.disconnecting_ids == ["gvpn-lt-1-luiu"]
    assert status.connection_state("gvpn-lt-1-luiu") == "Disconnecting"


def test_v1_reconnecting_without_phase():
    connection = {"type": "reconnecting", "destination": "gvpn-de-1-k3x9", "since": 1762950000000, "phase": None}
    status = parse_status(v1_status(connection))
    assert status.connection_state("gvpn-de-1-k3x9") == "Reconnecting"
    assert status.connecting_phase is None


def test_v1_disconnected_and_unknown_connection_state():
    assert parse_status(v1_status({"type": "disconnected"})).connection_state("gvpn-de-1-k3x9") == "None"
    with pytest.raises(ValueError):
        parse_status(v1_status({"type": "teleporting", "destination": "x"}))


def test_v1_warmup_is_not_running():
    run_mode = {"type": "warmup", "stage": {"type": "starting_node"}, "last_error": None}
    status = parse_status(v1_status({"type": "disconnected"}, run_mode=run_mode))
    assert status.run_mode == "Warmup" and not status.running


def test_status_service_error_and_wrong_command_are_rejected():
    with pytest.raises(ValueError, match="worker_offline"):
        parse_status({"type": "worker_offline"})
    with pytest.raises(ValueError):
        parse_status(LIVE_INFO)


def test_v1_destination_country_from_geo():
    dest = parse_destination({**V1_DESTINATION, "meta": {"name": None, "description": None, "other": {}}})
    assert (dest.country, dest.location, dest.name) == ("DE", "Unknown", "gvpn-de-1-k3x9")


# -- enums and envelopes ----------------------------------------------------------


def test_variant_name_normalises_snake_case_tags():
    assert variant_name({"type": "preparing_safe", "node_address": NODE}) == "PreparingSafe"
    assert variant_name({"type": "already_running"}) == "AlreadyRunning"
    assert variant_name({"type": "WaitingToConnect"}) == "WaitingToConnect"
    assert variant_name("Running") == "Running"


def test_response_body_unwraps_both_generations():
    assert response_body(LIVE_INFO, "Info")["version"] == "1.0.0-rc.1"
    assert response_body(LIVE_INFO, "Status") is None
    assert response_body({"StartClient": "Started"}, "StartClient") == "Started"


def test_service_errors():
    assert service_error({"type": "worker_offline"}) == "worker_offline"
    assert service_error({"type": "protocol_mismatch", "service": 2}) == "protocol_mismatch"
    assert service_error(LIVE_INFO) is None
    assert service_error({"type": "pong"}) is None
    assert service_error({"Status": {}}) is None


def test_v1_start_client():
    assert start_client_accepted({"type": "start_client", "data": {"type": "already_running"}})
    assert start_client_accepted({"type": "start_client", "data": {"type": "started"}})
    assert not start_client_accepted({"type": "start_client", "data": {"type": "spawn_failed", "reason": "x"}})
    assert not start_client_accepted({"type": "worker_restarting"})
    assert not start_client_accepted({"type": "stop_client", "data": {"type": "stopped"}})


def test_connect_responses_of_every_generation():
    routable = {"type": "routable"}
    assert connect_accepted({"type": "connect", "data": {"type": "connecting", "destination": V1_DESTINATION}})
    assert connect_accepted(
        {
            "type": "connect",
            "data": {"type": "waiting_to_connect", "destination": V1_DESTINATION, "route_health": routable},
        }
    )
    assert connect_accepted({"type": "connect", "data": {"type": "already_connected", "destination": V1_DESTINATION}})
    unable = {"type": "unable_to_connect", "destination": V1_DESTINATION, "route_health": {"type": "not_routable"}}
    assert not connect_accepted({"type": "connect", "data": unable})
    assert not connect_accepted({"type": "connect", "data": {"type": "destination_not_found"}})
    assert not connect_accepted({"type": "connect", "data": {"type": "destination_ambiguous", "candidates": ["a"]}})
    assert not connect_accepted({"type": "worker_offline"})
    # v4 and v5
    assert connect_accepted({"Connect": {"Connecting": V4_DESTINATION}})
    assert connect_accepted({"Connect": {"type": "WaitingToConnect", "destination": V4_DESTINATION}})
    assert not connect_accepted({"Error": "DestinationNotFound"})


# -- balance ----------------------------------------------------------------------


V1_BALANCE = {
    "type": "balance",
    "data": {
        "type": "available",
        "node": "4950000000000000",
        "safe": "1000000000000000000",
        "channels_out": [{"address": PEER, "balance": "480000000012842633472", "matched_exit": "gvpn-de-1-k3x9"}],
        "info": {"node_address": NODE, "node_peer_id": "12D3KooWPlaceholderPeerId", "safe_address": SAFE},
        "capacity_allocations": None,
        "ideal_balance": None,
        "funding_status": None,
    },
}


def test_v1_balance_available_has_safe_info_and_channels():
    body = balance_body(V1_BALANCE)
    assert body is not None and "type" not in body
    assert body["info"] == {"node_address": NODE, "node_peer_id": "12D3KooWPlaceholderPeerId", "safe_address": SAFE}
    assert [c["address"] for c in body["channels_out"]] == [PEER]


def test_balance_unavailable_and_legacy():
    assert balance_body(LIVE_BALANCE_UNAVAILABLE) is None
    assert balance_body({"type": "worker_offline"}) is None
    assert balance_body({"Balance": {"Ok": {"info": {"safe_address": SAFE}}}}) == {"info": {"safe_address": SAFE}}
    assert balance_body({"Balance": {"Err": "not ready"}}) is None


def test_recovery_reads_a_v1_balance():
    from gvpn_bench.finance import recover

    class Vpn:
        def __init__(self, answers):
            self.answers = list(answers)

        def ctl(self, command, timeout_s=0):
            return self.answers.pop(0)

    vpn = Vpn([LIVE_BALANCE_UNAVAILABLE, V1_BALANCE])
    balance = recover.read_balance(vpn, "client1", attempts=2, pause_s=0)
    assert balance is not None and balance["info"]["safe_address"] == SAFE


# -- VpnClient ------------------------------------------------------------------


def test_ctl_raises_on_a_service_error(fake_host_factory):
    host = fake_host_factory(lambda argv, _: ok({"type": "worker_offline"}))
    client = VpnClient(host=host, json_flag=("-o", "json"))
    with pytest.raises(CtlError, match="worker_offline"):
        client.ctl("balance")
    assert client.try_status() is None


def test_vpn_client_connects_and_waits_on_v1(fake_host_factory):
    connecting = {"type": "connecting", "destination": "gvpn-de-1-k3x9", "since": 1, "phase": {"type": "init"}}
    connected = {"type": "connected", "destination": "gvpn-de-1-k3x9", "since": 2, "tunnel_ping_rtt": None}
    states = [v1_status({"type": "disconnected"}), v1_status(connecting), v1_status(connected)]

    def respond(argv, _):
        if argv[-2:] == ["connect", "gvpn-de-1-k3x9"]:
            return ok({"type": "connect", "data": {"type": "connecting", "destination": V1_DESTINATION}})
        return ok(states.pop(0) if len(states) > 1 else states[0])

    client = VpnClient(host=fake_host_factory(respond), json_flag=("-o", "json"))
    (destination,) = client.destinations()
    assert client.connect(destination)
    assert client.connection_state(destination.id) == "Connecting"
    assert client.connection_state(destination.id) == "Connected"
