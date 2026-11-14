"""Reaching clients through the origin's private network (``ssh_via_origin``).

Needed when the operator shares a public IP with the exit under test: the
ssh-keeper pins the operator's IP outside the tunnel, which collides with the
route the client adds for the exit's own address. Offline: no VM, VPN or chain.
"""

import dataclasses
import json

import pytest
from conftest import FakeHost, ok
from test_runs import user_config

from gvpn_bench.remote.assets import ASSET_DIR
from gvpn_bench.remote.digitalocean import private_ipv4
from gvpn_bench.remote.guards import operator_route
from gvpn_bench.remote.inventory import Machine, host_for, save_inventory
from gvpn_bench.runs import plan_run, render_run_toml

ORIGIN = Machine("origin", "origin", 1, "c-2", "fra1", "now", "192.0.2.1", private_ip="10.114.0.2")
CLIENT = Machine("client1", "client", 2, "c-4", "fra1", "now", "192.0.2.2", private_ip="10.114.0.3")


@pytest.fixture
def run(tmp_path):
    return plan_run(user_config(tmp_path), "v5-piz-palu-dev", "kaunas", run_id="r1")


def via_origin(run):
    run.config = dataclasses.replace(run.config, infra=dataclasses.replace(run.config.infra, ssh_via_origin=True))
    return run


def test_default_reaches_clients_directly(run):
    save_inventory(run, [ORIGIN, CLIENT])
    host = host_for(run, CLIENT)
    assert host.address == "192.0.2.2"
    assert not any("ProxyCommand" in option for option in host.extra_options)


def test_client_goes_through_origin_private_network(run):
    via_origin(run)
    save_inventory(run, [ORIGIN, CLIENT])
    host = host_for(run, CLIENT)
    assert host.address == "10.114.0.3"
    proxy = [option for option in host.extra_options if option.startswith("ProxyCommand=")]
    assert len(proxy) == 1
    assert "-W %h:%p" in proxy[0]
    assert "root@192.0.2.1" in proxy[0]
    assert str(run.state / "id_ed25519") in proxy[0]


def test_origin_itself_is_never_jumped(run):
    via_origin(run)
    save_inventory(run, [ORIGIN, CLIENT])
    host = host_for(run, ORIGIN)
    assert host.address == "192.0.2.1"
    assert not host.extra_options


def test_jump_without_private_addresses_refuses(run):
    via_origin(run)
    origin = dataclasses.replace(ORIGIN, private_ip=None)
    save_inventory(run, [origin, CLIENT])
    with pytest.raises(RuntimeError, match="private"):
        host_for(run, CLIENT)


def test_old_inventory_without_private_ip_still_loads(run):
    (run.state).mkdir(parents=True, exist_ok=True)
    entry = {k: v for k, v in dataclasses.asdict(CLIENT).items() if k != "private_ip"}
    (run.state / "inventory.json").write_text(json.dumps([entry]))
    from gvpn_bench.remote.inventory import load_inventory

    assert load_inventory(run)[0].private_ip is None


def test_run_toml_records_the_switch(run):
    assert "ssh_via_origin = false" in render_run_toml(run.config)
    assert "ssh_via_origin = true" in render_run_toml(via_origin(run).config)


def test_private_ipv4_reads_the_vpc_address():
    droplet = {
        "networks": {
            "v4": [
                {"type": "public", "ip_address": "192.0.2.9"},
                {"type": "private", "ip_address": "10.114.0.9"},
            ]
        }
    }
    assert private_ipv4(droplet) == "10.114.0.9"
    assert private_ipv4({"networks": {"v4": []}}) is None


def route_host(ssh_connection: str, route_get: list[dict]):
    def respond(argv, _data):
        if argv[:2] == ["sh", "-c"]:
            return ok(ssh_connection + "\n")
        if argv[:5] == ["ip", "-j", "-4", "route", "get"]:
            return ok(route_get)
        raise AssertionError(argv)

    return FakeHost(respond)


def test_operator_route_through_a_gateway():
    host = route_host(
        "198.51.100.7 50000 192.0.2.2 22", [{"dst": "198.51.100.7", "gateway": "192.0.2.254", "dev": "eth0"}]
    )
    assert operator_route(host) == ("198.51.100.7", "192.0.2.254", "eth0")
    assert host.calls[1][-1] == "198.51.100.7"


def test_operator_route_on_the_private_network_has_no_gateway():
    host = route_host("10.114.0.2 50000 10.114.0.3 22", [{"dst": "10.114.0.2", "dev": "eth1", "prefsrc": "10.114.0.3"}])
    assert operator_route(host) == ("10.114.0.2", "direct", "eth1")


def test_ssh_keeper_pins_a_directly_connected_operator_without_via():
    script = (ASSET_DIR / "ssh-keeper.sh").read_text()
    assert 'if [ "$GW" = direct ]' in script
    assert 'ip route replace "$MYIP/32" dev "$DEV"' in script
