"""Parking and restoring a persistent client identity. Offline: fakes only."""

import base64
import gzip
import io
import json
import tarfile

import pytest
from conftest import FakeHost, fail, ok
from test_runs import user_config

from gvpn_bench.remote import parking
from gvpn_bench.runs import parse_run_toml, plan_run, render_run_toml

NETWORK = "piz-palu-dev"


def state_archive(files: dict[str, bytes], extra: list[tarfile.TarInfo] | None = None) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(f"./{name}")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        for info in extra or []:
            archive.addfile(info)
    return gzip.compress(raw.getvalue())


GOOD = state_archive({"hopr.id": b"id", "hopr.pass": b"pw", "pix/curvy-pix.redb": b"db", "tickets.redb": b"t"})


@pytest.fixture
def user(tmp_path):
    return user_config(tmp_path)


@pytest.fixture
def run(user):
    return plan_run(user, "v5-piz-palu-dev", "kaunas", run_id="r1")


def test_run_toml_round_trips_the_identity_name(run):
    import dataclasses

    infra = dataclasses.replace(run.config.infra, clients=1)
    ladder = dataclasses.replace(run.config.ladder, rungs=(1,))
    config = dataclasses.replace(run.config, infra=infra, ladder=ladder, persistent_identity="nuc-client")
    text = render_run_toml(config)
    assert 'persistent_identity = "nuc-client"' in text
    assert parse_run_toml(text).persistent_identity == "nuc-client"
    assert "persistent_identity" not in render_run_toml(run.config)


def test_persistent_identity_needs_one_client_and_a_clean_name(run):
    text = render_run_toml(run.config).replace('notes = ""', 'notes = ""\npersistent_identity = "nuc-client"')
    with pytest.raises(ValueError, match="exactly one client"):
        parse_run_toml(text)
    with pytest.raises(ValueError, match="invalid persistent_identity"):
        parse_run_toml(text.replace('"nuc-client"', '"../escape"'))


def test_archive_validation_requires_keys_and_rejects_unsafe_members():
    parking.validate_state_archive(GOOD, ("hopr.id", "hopr.pass"))
    with pytest.raises(ValueError, match="lacks"):
        parking.validate_state_archive(state_archive({"hopr.id": b"id"}), ("hopr.id", "hopr.pass"))
    link = tarfile.TarInfo("./evil")
    link.type = tarfile.SYMTYPE
    link.linkname = "/etc/shadow"
    with pytest.raises(ValueError, match="unsafe"):
        parking.validate_state_archive(state_archive({"hopr.id": b"i", "hopr.pass": b"p"}, [link]), ("hopr.id",))
    with pytest.raises(ValueError, match="unsafe"):
        parking.validate_state_archive(state_archive({"../hopr.id": b"i"}), ())


def test_claim_refuses_a_second_run(user):
    parking.claim(user, NETWORK, "nuc-client", "r1")
    parking.claim(user, NETWORK, "nuc-client", "r1")  # the holder may claim again (resume)
    with pytest.raises(RuntimeError, match="in use by run r1"):
        parking.claim(user, NETWORK, "nuc-client", "r2")
    mode = (parking.parked_dir(user, NETWORK, "nuc-client") / parking.RECORD).stat().st_mode & 0o777
    assert mode == 0o600


def parking_host(archive: bytes, safe: bytes | None = b"0x00000000000000000000000000000000000000aa\n"):
    def respond(argv, _data):
        if "gnosis_vpn-ctl" in " ".join(argv):
            return ok({"ok": True})
        if argv[:2] == ["systemctl", "stop"]:
            return ok()
        if argv[0] == "bash":  # run_script: the archive
            return ok(base64.b64encode(archive).decode())
        if argv[0] == "python3":  # fetch_files: the Safe file
            return ok({} if safe is None else {"hopr.safe": base64.b64encode(safe).decode()})
        raise AssertionError(argv)

    return FakeHost(respond, name="client1")


def test_park_archives_state_and_releases_the_claim(user, run):
    parking.claim(user, NETWORK, "nuc-client", "r1")
    directory = parking.park(user, run, run.config.profile(), parking_host(GOOD), "nuc-client")
    assert (directory / parking.STATE_ARCHIVE).read_bytes() == GOOD
    assert parking.is_parked(user, NETWORK, "nuc-client")
    record = parking.read_record(user, NETWORK, "nuc-client")
    assert record["in_use_by"] is None
    assert record["parked_by_run"] == "r1"
    assert record["safe"].startswith("0x")
    assert run.done("park")
    for name in (parking.STATE_ARCHIVE, parking.SAFE_FILE, parking.RECORD):
        assert (directory / name).stat().st_mode & 0o777 == 0o600


def test_park_refuses_an_identity_without_a_safe(user, run):
    parking.claim(user, NETWORK, "nuc-client", "r1")
    with pytest.raises(RuntimeError, match="never funded"):
        parking.park(user, run, run.config.profile(), parking_host(GOOD, safe=None), "nuc-client")
    assert not parking.is_parked(user, NETWORK, "nuc-client")


def test_park_refuses_a_bad_archive(user, run):
    parking.claim(user, NETWORK, "nuc-client", "r1")
    with pytest.raises(ValueError):
        parking.park(user, run, run.config.profile(), parking_host(state_archive({"x": b"1"})), "nuc-client")
    assert not parking.is_parked(user, NETWORK, "nuc-client")


def test_restore_uploads_state_and_claims_it(user, run):
    parking.claim(user, NETWORK, "nuc-client", "r1")
    parking.park(user, run, run.config.profile(), parking_host(GOOD), "nuc-client")
    writes: dict[str, bytes] = {}
    scripts: list[list[str]] = []

    def respond(argv, data):
        if argv[:2] == ["sh", "-c"]:  # write_file
            writes[argv[4]] = data
            return ok()
        if argv[0] == "bash":
            scripts.append(argv)
            return ok()
        raise AssertionError(argv)

    parking.restore(user, run, run.config.profile(), FakeHost(respond, name="client1"), "nuc-client")
    assert GOOD in writes.values()
    assert any(value.startswith(b"0x") for value in writes.values())
    assert len(scripts) == 1 and scripts[0][-6].endswith("/networks/piz-palu-dev")
    assert parking.read_record(user, NETWORK, "nuc-client")["in_use_by"] == "r1"
    assert parking.restored(run)
    assert json.loads((run.state / "restored-identity.json").read_text())["identity"] == "nuc-client"


def test_restore_failure_is_loud(user, run):
    parking.claim(user, NETWORK, "nuc-client", "r1")
    parking.park(user, run, run.config.profile(), parking_host(GOOD), "nuc-client")

    def respond(argv, data):
        return ok() if argv[:2] == ["sh", "-c"] else fail(stderr="tar: broken")

    with pytest.raises(RuntimeError, match="restoring identity"):
        parking.restore(user, run, run.config.profile(), FakeHost(respond), "nuc-client")
    assert not parking.restored(run)


# -- claim lifecycle -------------------------------------------------------------


def test_park_needs_this_runs_claim(user, run):
    with pytest.raises(RuntimeError, match="does not hold"):
        parking.park(user, run, run.config.profile(), parking_host(GOOD), "nuc-client")
    parking.claim(user, NETWORK, "nuc-client", "other-run")
    with pytest.raises(RuntimeError, match="held by other-run"):
        parking.park(user, run, run.config.profile(), parking_host(GOOD), "nuc-client")
    assert not parking.is_parked(user, NETWORK, "nuc-client")


def test_park_never_replaces_a_parked_identity_with_another_safe(user, run):
    parking.claim(user, NETWORK, "nuc-client", "r1")
    parking.park(user, run, run.config.profile(), parking_host(GOOD), "nuc-client")
    parking.claim(user, NETWORK, "nuc-client", "r1")
    other = parking_host(GOOD, safe=b"0x00000000000000000000000000000000000000bb\n")
    with pytest.raises(RuntimeError, match="strand"):
        parking.park(user, run, run.config.profile(), other, "nuc-client")
    safe = (parking.parked_dir(user, NETWORK, "nuc-client") / parking.SAFE_FILE).read_bytes()
    assert safe.strip().endswith(b"aa")


def test_release_only_frees_the_holders_claim(user):
    parking.claim(user, NETWORK, "nuc-client", "r1")
    assert not parking.release(user, NETWORK, "nuc-client", "r2")
    assert parking.read_record(user, NETWORK, "nuc-client")["in_use_by"] == "r1"
    assert parking.release(user, NETWORK, "nuc-client", "r1")
    parking.claim(user, NETWORK, "nuc-client", "r2")


def persistent_run(user, profile="v5-piz-palu-dev", run_id="p1"):
    from gvpn_bench.runs import open_run

    run = plan_run(user, profile, "kaunas", run_id=run_id)
    text = (run.path / "run.toml").read_text()
    text = text.replace('notes = ""', 'notes = ""\npersistent_identity = "nuc-client"')
    text = text.replace("clients = 3", "clients = 1").replace("rungs = [1, 2, 3]", "rungs = [1]")
    (run.path / "run.toml").write_text(text)
    return open_run(run_id, user)


def test_begin_claims_and_refuses_root_workers(user):
    run = persistent_run(user)
    parking.begin(user, run, run.config.profile())
    assert parking.read_record(user, NETWORK, "nuc-client")["in_use_by"] == "p1"
    with pytest.raises(RuntimeError, match="in use by run p1"):
        parking.begin(user, persistent_run(user, run_id="p2"), run.config.profile())


def test_begin_refuses_a_v4_root_profile(user):
    import dataclasses

    run = persistent_run(user)
    profile = run.config.profile()
    v4 = dataclasses.replace(profile, worker=dataclasses.replace(profile.worker, kind="v4-root"))
    with pytest.raises(RuntimeError, match="v5"):
        parking.begin(user, run, v4)
    assert parking.read_record(user, NETWORK, "nuc-client") == {}


# -- provision, destroy, teardown, recover and fund on a persistent run ----------------


def test_provision_claims_before_any_droplet(user, monkeypatch):
    from gvpn_bench.remote import steps

    run = persistent_run(user)
    parking.claim(user, NETWORK, "nuc-client", "someone-else")
    monkeypatch.setattr(steps, "step_preflight", lambda run, profile: None)
    monkeypatch.setattr(steps, "provision", lambda *a: pytest.fail("must not create droplets"))
    monkeypatch.setattr(steps, "api_for", lambda user: object())
    with pytest.raises(RuntimeError, match="in use by run someone-else"):
        steps.step_provision(user, run, run.config.profile())


class FakeApi:
    def __init__(self):
        self.deleted = []

    def delete_droplet(self, droplet_id, tag):
        self.deleted.append(droplet_id)

    def droplets_with_tag(self, tag):
        return []


def destroy_env(user, monkeypatch, run):
    from gvpn_bench.remote import deadline, guards, steps
    from gvpn_bench.remote.inventory import Machine, save_inventory

    save_inventory(run, [Machine("client1", "client", 7, "c-4", "fra1", "now", "192.0.2.1")])
    api = FakeApi()
    monkeypatch.setattr(steps, "api_for", lambda u: api)
    monkeypatch.setattr(guards, "stop_heartbeat", lambda run: None)
    monkeypatch.setattr(deadline, "cancel", lambda run: None)
    return steps, api


def test_destroy_releases_a_claim_no_vm_used(user, monkeypatch):
    run = persistent_run(user)
    parking.claim(user, NETWORK, "nuc-client", "p1")
    steps, api = destroy_env(user, monkeypatch, run)
    steps.step_destroy(user, run, run.config.profile())
    assert api.deleted == [7]
    assert parking.read_record(user, NETWORK, "nuc-client")["in_use_by"] is None


def test_destroy_refuses_an_unparked_identity_on_the_client(user, monkeypatch):
    run = persistent_run(user)
    parking.claim(user, NETWORK, "nuc-client", "p1")
    (run.state / "restored-identity.json").write_text("{}")
    steps, api = destroy_env(user, monkeypatch, run)
    with pytest.raises(RuntimeError, match="not parked"):
        steps.step_destroy(user, run, run.config.profile())
    assert api.deleted == []
    assert parking.read_record(user, NETWORK, "nuc-client")["in_use_by"] == "p1"


def test_destroy_after_park_skips_the_recovery_check(user, monkeypatch):
    from gvpn_bench.finance import recover
    from gvpn_bench.finance import wallet as wallet_mod

    run = persistent_run(user)
    run.mark("fund")
    run.mark("park")
    wallet_mod.Journal(run).append(
        {"hash": "0x1", "sender": "0x2", "nonce": 0, "purpose": "fund:client1:xdai", "status": "confirmed"}
    )
    monkeypatch.setattr(recover, "verify_for_destroy", lambda *a: pytest.fail("parked funds stay on purpose"))
    steps, api = destroy_env(user, monkeypatch, run)
    steps.step_destroy(user, run, run.config.profile())
    assert api.deleted == [7]


@pytest.mark.parametrize("funded, restored, parks", [(True, False, True), (False, True, True), (False, False, False)])
def test_teardown_parks_instead_of_recovering(user, monkeypatch, funded, restored, parks):
    from gvpn_bench import runcli
    from gvpn_bench.remote import inventory, steps

    run = persistent_run(user)
    if funded:
        run.mark("fund")
    if restored:
        (run.state / "restored-identity.json").write_text("{}")
    calls = []
    monkeypatch.setattr(inventory, "load_inventory", lambda run: ["x"])
    monkeypatch.setattr(steps, "funds_sent", lambda run: False)
    monkeypatch.setattr(steps, "step_park", lambda *a: calls.append("park") or "dir")
    monkeypatch.setattr(steps, "step_recover_initiate", lambda *a: calls.append("recover"))
    monkeypatch.setattr(steps, "step_destroy", lambda *a: calls.append("destroy"))
    assert runcli._teardown(user, run, run.config.profile())
    assert calls == (["park", "destroy"] if parks else ["destroy"])


def test_failed_teardown_of_a_persistent_run_points_at_park(user, monkeypatch, capsys):
    from gvpn_bench import runcli
    from gvpn_bench.remote import inventory, steps

    run = persistent_run(user)
    run.mark("fund")
    monkeypatch.setattr(inventory, "load_inventory", lambda run: ["x"])

    def fail(*a):
        raise RuntimeError("ssh down")

    monkeypatch.setattr(steps, "step_park", fail)
    assert runcli._teardown(user, run, run.config.profile()) is False
    out = capsys.readouterr().out
    assert "park p1 and destroy p1" in out and "recover p1" not in out


def test_recover_refuses_a_persistent_run(user, monkeypatch, capsys):
    import argparse

    from gvpn_bench import runcli
    from gvpn_bench.remote import steps

    persistent_run(user)
    monkeypatch.setattr(runcli, "load_user_config", lambda: user)
    monkeypatch.setattr(steps, "step_recover_initiate", lambda *a: pytest.fail("would drain the identity"))
    assert runcli.cmd_recover(argparse.Namespace(run="p1", yes=True)) == 1
    assert "park p1" in capsys.readouterr().out


def test_fund_skips_a_restored_identity(user, monkeypatch):
    import argparse

    from gvpn_bench import runcli
    from gvpn_bench.remote import steps

    run = persistent_run(user)
    (run.state / "restored-identity.json").write_text("{}")
    monkeypatch.setattr(runcli, "load_user_config", lambda: user)
    monkeypatch.setattr(steps, "step_fund_plan", lambda *a: pytest.fail("must not fund a reused identity"))
    assert runcli.cmd_fund(argparse.Namespace(run="p1", yes=True)) == 0
    assert run.done("fund")


def test_prepare_client_restores_a_parked_identity(user, monkeypatch):
    from gvpn_bench.remote import provision

    run = persistent_run(user)
    calls = []
    monkeypatch.setattr(provision, "upload_tools", lambda host: None)
    monkeypatch.setattr(provision, "run_script", lambda *a, **k: ok())
    monkeypatch.setattr(provision, "start_worker", lambda host, profile: calls.append("start"))
    monkeypatch.setattr("gvpn_bench.runs.load_user_config", lambda: user)
    monkeypatch.setattr(parking, "is_parked", lambda u, network, name: name == "nuc-client")
    monkeypatch.setattr(parking, "restore", lambda u, run, profile, host, name: calls.append(("restore", name)))
    provision.prepare_client(run, run.config.profile(), FakeHost(lambda argv, data: ok(), name="client1"))
    assert calls[-2:] == [("restore", "nuc-client"), "start"]


@pytest.mark.parametrize("error", [RuntimeError("create_droplet: 422"), KeyboardInterrupt()])
def test_provision_failing_before_a_droplet_releases_the_claim(user, monkeypatch, error):
    from gvpn_bench.remote import steps

    run = persistent_run(user)

    def fail(*a):
        raise error

    monkeypatch.setattr(steps, "step_preflight", lambda run, profile: None)
    monkeypatch.setattr(steps, "provision", fail)
    monkeypatch.setattr(steps, "api_for", lambda user: object())
    with pytest.raises(type(error)):
        steps.step_provision(user, run, run.config.profile())
    assert parking.read_record(user, NETWORK, "nuc-client")["in_use_by"] is None


def test_provision_failing_after_a_droplet_keeps_the_claim(user, monkeypatch):
    from gvpn_bench.remote import steps
    from gvpn_bench.remote.inventory import Machine, save_inventory

    run = persistent_run(user)

    def fail_after_create(*a):
        save_inventory(run, [Machine("client1", "client", 7, "c-4", "fra1", "now", "192.0.2.1")])
        raise RuntimeError("install failed")

    monkeypatch.setattr(steps, "step_preflight", lambda run, profile: None)
    monkeypatch.setattr(steps, "provision", fail_after_create)
    monkeypatch.setattr(steps, "api_for", lambda user: object())
    with pytest.raises(RuntimeError, match="install failed"):
        steps.step_provision(user, run, run.config.profile())
    # destroy (via teardown) releases it once the droplet is gone, or park takes over.
    assert parking.read_record(user, NETWORK, "nuc-client")["in_use_by"] == "p1"
