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
    with pytest.raises(RuntimeError, match="never funded"):
        parking.park(user, run, run.config.profile(), parking_host(GOOD, safe=None), "nuc-client")
    assert not parking.is_parked(user, NETWORK, "nuc-client")


def test_park_refuses_a_bad_archive(user, run):
    with pytest.raises(ValueError):
        parking.park(user, run, run.config.profile(), parking_host(state_archive({"x": b"1"})), "nuc-client")
    assert not parking.is_parked(user, NETWORK, "nuc-client")


def test_restore_uploads_state_and_claims_it(user, run):
    parking.claim(user, NETWORK, "nuc-client", "r0")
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
    parking.park(user, run, run.config.profile(), parking_host(GOOD), "nuc-client")

    def respond(argv, data):
        return ok() if argv[:2] == ["sh", "-c"] else fail(stderr="tar: broken")

    with pytest.raises(RuntimeError, match="restoring identity"):
        parking.restore(user, run, run.config.profile(), FakeHost(respond), "nuc-client")
    assert not parking.restored(run)
