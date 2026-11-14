"""Park one funded client identity between runs and restore it onto a new VM.

A run with ``persistent_identity = "<name>"`` in run.toml (exactly one
client) skips the slow, costly part of every run against the same exit:
Safe deployment, funding, the PIX top-up and opening channels at the start,
and channel closure plus fund recovery at the end.

* First run: the identity is created and funded as usual. Teardown *parks*
  it instead of recovering: the worker is stopped, the whole per-network
  state directory (keys, tickets, PIX payment state) and the Safe file are
  archived to ``<identity_backup_dir>/<network>/parked/<name>/``, and only
  then are the droplets deleted. Funds stay in the Safe and the channels.
* Later runs: provisioning restores the parked state onto the new client
  before its worker runs, funding is skipped, and teardown parks it again,
  so the parked copy is always the newest state.

One identity must never run on two machines at once (it would double-spend
tickets and corrupt the PIX state), so a run *claims* the parked identity
before any droplet exists and releases it only after parking it again.
The bench does not recover parked funds yet: ``recover`` refuses on a
persistent run, so a parked identity is drained from its backup by hand.
"""

from __future__ import annotations

import base64
import gzip
import io
import json
import logging
import os
import tarfile
from pathlib import Path
from typing import Any

from ..host import Host, run_script, write_file
from ..profiles import Profile
from ..runs import Run, UserConfig, utc_now
from .backup import fetch_files

log = logging.getLogger(__name__)

STATE_ARCHIVE = "state.tar.gz"
SAFE_FILE = "hopr.safe"
RECORD = "parked.json"

_ARCHIVE_STATE = 'tar -C "$1" -czf - . | base64 -w0\n'

# $1 state dir, $2 safe file, $3 worker user, $4 worker home, $5 uploaded archive, $6 uploaded safe file
_RESTORE_STATE = """
systemctl stop gnosisvpn
rm -rf "$1"
install -d -m 700 "$1"
tar -C "$1" -xzf "$5"
install -d -m 700 "$(dirname "$2")"
install -m 600 "$6" "$2"
chown -R "$3:$3" "$4/.local/share/gnosisvpn" "$4/.cache/gnosisvpn"
rm -f "$5" "$6"
systemctl start gnosisvpn
"""


def parked_dir(user: UserConfig, network: str, name: str) -> Path:
    return user.identity_backup_dir / network / "parked" / name


def is_parked(user: UserConfig, network: str, name: str) -> bool:
    directory = parked_dir(user, network, name)
    return all((directory / f).is_file() for f in (STATE_ARCHIVE, SAFE_FILE, RECORD))


def read_record(user: UserConfig, network: str, name: str) -> dict[str, Any]:
    path = parked_dir(user, network, name) / RECORD
    return json.loads(path.read_text()) if path.exists() else {}


def _private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def _write_private(path: Path, payload: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(payload)
    tmp.replace(path)


def _write_record(user: UserConfig, network: str, name: str, record: dict[str, Any]) -> None:
    directory = _private_dir(parked_dir(user, network, name))
    _write_private(directory / RECORD, json.dumps(record, indent=2).encode())


def claim(user: UserConfig, network: str, name: str, run_id: str) -> None:
    """Mark the parked identity as in use by *run_id*; refuse if another run holds it."""
    record = read_record(user, network, name)
    holder = record.get("in_use_by")
    if holder not in (None, run_id):
        raise RuntimeError(
            f"identity {name!r} is in use by run {holder}; park it there first (one identity, one machine)"
        )
    record.update({"name": name, "network": network, "in_use_by": run_id})
    _write_record(user, network, name, record)


def release(user: UserConfig, network: str, name: str, run_id: str) -> bool:
    """Drop *run_id*'s claim on the identity. True if it held the claim."""
    record = read_record(user, network, name)
    if record.get("in_use_by") != run_id:
        return False
    record["in_use_by"] = None
    _write_record(user, network, name, record)
    return True


def begin(user: UserConfig, run: Run, profile: Profile) -> None:
    """Claim the run's persistent identity before its first droplet exists.

    Every persistent run claims, a first run included, so two runs can never
    both hold (and later both park over) the same name.
    """
    name = run.config.persistent_identity
    if name is None:
        return
    if profile.worker.kind != "v5-user":
        raise RuntimeError(
            f"persistent_identity needs a per-user (v5) worker; profile {profile.name} is {profile.worker.kind}"
        )
    claim(user, profile.network.name, name, run.config.id)


def validate_state_archive(payload: bytes, required: tuple[str, ...]) -> None:
    """Accept only a complete tar.gz of regular files and dirs that holds the key files."""
    raw = gzip.decompress(payload)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        names = set()
        for member in archive.getmembers():
            parts = [p for p in member.name.split("/") if p not in ("", ".")]
            if ".." in parts or member.name.startswith("/") or not (member.isdir() or member.isfile()):
                raise ValueError(f"unsafe state archive member {member.name!r}")
            if member.isfile():
                stream = archive.extractfile(member)
                if stream is None or len(stream.read()) != member.size:
                    raise ValueError("incomplete state archive")
            names.add("/".join(parts))
    missing = [f for f in required if f not in names]
    if missing:
        raise ValueError(f"state archive lacks {missing}")


def park(user: UserConfig, run: Run, profile: Profile, host: Host, name: str) -> Path:
    """Stop the worker, archive its state and Safe file, release the claim.

    Refuses unless this run holds the claim, and refuses to replace a parked
    identity that has a different Safe: that would strand the parked funds.
    """
    from ..vpn import CtlError
    from .connect import vpn_for

    worker = profile.worker
    network = profile.network.name
    holder = read_record(user, network, name).get("in_use_by")
    if holder != run.config.id:
        raise RuntimeError(f"run {run.config.id} does not hold identity {name!r} (held by {holder}); not parking")
    vpn = vpn_for(host, profile)
    for command in ("disconnect", "stop-client"):
        try:
            vpn.ctl(command, timeout_s=45)
        except CtlError as error:
            log.info("%s: %s before parking: %s", host.name, command, error)
    stopped = host.run(["systemctl", "stop", "gnosisvpn"], timeout_s=90)
    if not stopped.ok:
        raise RuntimeError(f"{host.name}: cannot stop gnosisvpn before parking: {stopped.stderr.strip()[:200]}")
    result = run_script(host, _ARCHIVE_STATE, [worker.identity_dir(network)], timeout_s=300)
    if not result.ok:
        raise RuntimeError(f"{host.name}: state archive failed: {result.stderr.strip()[:200]}")
    archive = base64.b64decode(result.stdout.strip(), validate=True)
    validate_state_archive(archive, worker.identity_files())
    safe = fetch_files(host, [worker.safe_file(network)]).get(Path(worker.safe_file(network)).name)
    if not safe:
        raise RuntimeError(f"{host.name}: no Safe file to park; this identity was never funded")
    parked_safe = parked_dir(user, network, name) / SAFE_FILE
    if parked_safe.is_file() and parked_safe.read_bytes().strip() != safe.strip():
        raise RuntimeError(
            f"identity {name!r} is already parked with another Safe ({parked_safe.read_text().strip()}); "
            "parking this one would strand those funds"
        )
    directory = _private_dir(parked_dir(user, network, name))
    _write_private(directory / STATE_ARCHIVE, archive)
    _write_private(directory / SAFE_FILE, safe)
    record = read_record(user, network, name)
    record.update(
        {
            "name": name,
            "network": network,
            "safe": safe.decode(errors="replace").strip(),
            "parked_at_utc": utc_now(),
            "parked_by_run": run.config.id,
            "in_use_by": None,
        }
    )
    _write_record(user, network, name, record)
    run.mark("park", identity=name)
    log.info("%s: parked identity %s (%d bytes of state)", host.name, name, len(archive))
    return directory


def restore(user: UserConfig, run: Run, profile: Profile, host: Host, name: str) -> None:
    """Put the parked identity onto *host* before its worker is started for real."""
    worker = profile.worker
    network = profile.network.name
    claim(user, network, name, run.config.id)
    directory = parked_dir(user, network, name)
    archive = (directory / STATE_ARCHIVE).read_bytes()
    validate_state_archive(archive, worker.identity_files())
    upload_archive = "/root/gvpn-parked-state.tar.gz"
    upload_safe = "/root/gvpn-parked-hopr.safe"
    write_file(host, upload_archive, archive)
    write_file(host, upload_safe, (directory / SAFE_FILE).read_bytes())
    args = [
        worker.identity_dir(network),
        worker.safe_file(network),
        worker.user,
        worker.home,
        upload_archive,
        upload_safe,
    ]
    result = run_script(host, _RESTORE_STATE, args, timeout_s=180)
    if not result.ok:
        raise RuntimeError(f"{host.name}: restoring identity {name} failed: {result.stderr.strip()[:300]}")
    (run.state / "restored-identity.json").write_text(json.dumps({"identity": name, "at_utc": utc_now()}))
    log.info("%s: restored parked identity %s", host.name, name)


def restored(run: Run) -> bool:
    return (run.state / "restored-identity.json").exists()
