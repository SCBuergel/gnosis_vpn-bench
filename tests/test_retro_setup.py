"""Checks added after the session retrospective of 2026-11-26: plan-time
warnings and estimate, package versions, IP masking, retried uploads, the
package safety net and the results-table reminder. All offline."""

import dataclasses
import io
import logging
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_runs import user_config

from gvpn_bench import estimate, host, masking, versions
from gvpn_bench.cli import main
from gvpn_bench.host import CommandResult, write_file
from gvpn_bench.profiles import load_target
from gvpn_bench.remote import ladder, provision
from gvpn_bench.remote.assets import asset
from gvpn_bench.runs import plan_run

PACKAGES_INDEX = """\
Package: gnosisvpn
Version: 1.1.0+20261124011050
Filename: pool/snapshot/g/gnosisvpn/gnosisvpn_1.1.0+20261124011050_amd64.deb
Size: 100
SHA256: aaa

Package: other
Version: 9.9.9
Filename: pool/snapshot/o/other/other_9.9.9_amd64.deb

Package: gnosisvpn
Version: 1.1.0+20261126011027
Filename: pool/snapshot/g/gnosisvpn/gnosisvpn_1.1.0+20261126011027_amd64.deb
Size: 200
SHA256: bbb
"""


def test_mask_replaces_addresses_and_nothing_else():
    assert masking.mask("ssh root@10.2.3.4:22 ok") == "ssh root@<ip>:22 ok"
    assert masking.mask("client 1.2.0, build 1.2.3.4.5") == "client 1.2.0, build 1.2.3.4.5"
    sink = io.StringIO()
    masking.mask_stream(io.StringIO("a 192.168.1.1\nb\n"), sink)
    assert sink.getvalue() == "a <ip>\nb\n"


def test_mask_command_filters_stdin(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("origin 203.0.113.9 ready\n"))
    with pytest.raises(SystemExit) as stopped:
        main(["mask"])
    assert stopped.value.code == 0
    # A filter prints only its input: no "step ... finished" line.
    assert capsys.readouterr().out == "origin <ip> ready\n"


def test_versions_picks_the_newest_package_of_each_channel():
    packages = versions.parse_index("snapshot", PACKAGES_INDEX)
    assert [p.version for p in packages] == ["1.1.0+20261124011050", "1.1.0+20261126011027"]
    newest = versions.newest(packages)
    assert newest is not None and newest.sha256 == "bbb" and newest.url.endswith("1.1.0+20261126011027_amd64.deb")
    stable = [dataclasses.replace(packages[0], version=v) for v in ("1.2.0", "1.10.0", "1.9.3")]
    picked = versions.newest(stable)
    assert picked is not None and picked.version == "1.10.0"


def test_versions_reports_an_unreadable_channel_instead_of_failing():
    def fetch(url: str) -> str:
        if "/experimental/" in url:
            raise OSError("404")
        return PACKAGES_INDEX

    found = versions.latest(fetch)
    assert isinstance(found["snapshot"], versions.Package)
    assert found["experimental"] == "not readable: 404"
    text = versions.describe(found)
    assert "snapshot     1.1.0+20261126011027" in text and "experimental not readable" in text
    # Each channel is its own distribution; only stable uses "main".
    assert versions.index_url("stable").endswith("/dists/stable/main/binary-amd64/Packages")
    assert versions.index_url("snapshot").endswith("/dists/snapshot/snapshot/binary-amd64/Packages")


def test_plan_estimate_counts_rungs_and_exits(tmp_path):
    one = plan_run(user_config(tmp_path), "v4-jura-prod", "austria-jura-prod", run_id="est1")
    lines = estimate.describe(one.config)
    rungs = len(one.config.ladder.rungs)
    per_exit = rungs * (one.config.ladder.deadline_s + one.config.ladder.gap_s) / 60
    assert estimate.ladder_minutes(one.config) == per_exit
    assert lines[0].startswith("estimate: first rung about 10 min")
    assert f"{per_exit:.0f} min per exit ({rungs} rungs" in lines[1]
    two = plan_run(user_config(tmp_path), "v4-jura-prod", ["netherlands-jura-prod", "austria-jura-prod"], run_id="est2")
    assert "for 2 exits" in estimate.describe(two.config)[1]


def test_plan_prints_estimate(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("gvpn_bench.runcli.load_user_config", lambda: user_config(tmp_path))
    with pytest.raises(SystemExit):
        main(["plan", "--profile", "v4-jura-prod", "--target", "austria-jura-prod", "--id", "est3"])
    out = capsys.readouterr().out
    assert out.count("estimate:") == 3 and "WARNING" not in out


def test_target_name_must_agree_with_label_or_location():
    austria = load_target("austria-jura-prod")
    assert estimate.name_warning(austria) is None
    misnamed = dataclasses.replace(
        austria, name="frankfurt-piz-palu-prod", network="piz-palu-prod", label="GVPN-FRA-1", location="France"
    )
    warning = estimate.name_warning(misnamed)
    assert warning is not None and "frankfurt-piz-palu-prod" in warning and "GVPN-FRA-1" in warning
    assert estimate.name_warning(dataclasses.replace(misnamed, name="france-piz-palu-prod")) is None


def test_every_target_file_name_agrees_with_its_label_or_location():
    root = Path(__file__).resolve().parent.parent / "targets"
    wrong = [w for path in sorted(root.glob("*.toml")) if (w := estimate.name_warning(load_target(path.stem)))]
    assert wrong == []


def test_plan_refuses_a_client_config_the_profile_cannot_install(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text("version = 7\n")
    with pytest.raises(ValueError, match="sets no client_config_path"):
        plan_run(user_config(tmp_path), "v5-piz-palu-dev", "kaunas", run_id="cc1", client_config=config)
    assert not (tmp_path / "runs" / "cc1").exists()


class FlakyHost:
    """Fails with ssh's own exit code a number of times, then succeeds."""

    name = "client7"

    def __init__(self, failures: int, returncode: int = host.RC_SSH_FAILED) -> None:
        self.failures = failures
        self.returncode = returncode
        self.calls = 0

    def run(self, argv, *, timeout_s=90, input_bytes=None, expected_failure=False) -> CommandResult:
        self.calls += 1
        if self.calls <= self.failures:
            return CommandResult(self.returncode, "", "Connection closed by UNKNOWN port 65535")
        return CommandResult(0, "", "")


def test_write_file_retries_a_dropped_ssh_connection(monkeypatch):
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    flaky = FlakyHost(failures=2)
    write_file(flaky, "/root/gvpn-bench/ssh-keeper.sh", b"#!/bin/sh\n")
    assert flaky.calls == 3
    dead = FlakyHost(failures=99)
    with pytest.raises(RuntimeError, match="cannot write"):
        write_file(dead, "/root/x", b"")
    assert dead.calls == host.WRITE_ATTEMPTS


def test_write_file_does_not_retry_a_command_failure(monkeypatch):
    monkeypatch.setattr(host.time, "sleep", lambda seconds: None)
    denied = FlakyHost(failures=99, returncode=1)
    with pytest.raises(RuntimeError):
        write_file(denied, "/root/x", b"")
    assert denied.calls == 1


def test_ensure_packages_script_is_static_and_valid():
    script = asset("ensure-packages.sh")
    checked = subprocess.run(["bash", "-n"], input=script.encode(), capture_output=True)
    assert checked.returncode == 0, checked.stderr
    assert "apt-get update" in script and '"$@"' in script


def test_machines_get_their_packages_checked_before_setup(monkeypatch):
    seen: list[list[str]] = []

    class Recorder:
        name = "origin"

        def run(self, argv, *, timeout_s=90, input_bytes=None, expected_failure=False) -> CommandResult:
            seen.append(list(argv))
            return CommandResult(0, "all packages present\n", "")

    provision.ensure_packages(Recorder())
    assert seen[0][-len(provision.PACKAGES) :] == provision.PACKAGES and "nginx" in seen[0]

    class Broken(Recorder):
        def run(self, argv, *, timeout_s=90, input_bytes=None, expected_failure=False) -> CommandResult:
            return CommandResult(1, "", "could not install: nginx")

    with pytest.raises(RuntimeError, match="packages missing after retries"):
        provision.ensure_packages(Broken())


def test_reminder_after_each_rung_that_landed(caplog):
    caplog.set_level(logging.INFO, logger="gnosis_speedtest")
    rungs = [ladder.empty_rung(1, ["client1"], "failed", "timeout", "lost")]
    ladder.remind(rungs, 3)
    assert "REMINDER: post the preliminary results table (rung 1 landed, 1 of 3: failed)" in caplog.text
    caplog.clear()
    # Rungs skipped after a failure produce no result, so no reminder.
    rungs.append(ladder.empty_rung(2, ["client1", "client2"], "not_run", "not_run"))
    ladder.remind(rungs, 3)
    ladder.remind([], 3)
    assert "REMINDER" not in caplog.text


def test_sweep_logs_each_exit_and_a_reminder(monkeypatch, caplog):
    from gvpn_bench.remote import sweep
    from gvpn_bench.status import Destination

    exits = [
        Destination("1", "0xaa", "Kaunas", "Kaunas", None, {}),
        Destination("2", "0xbb", "Bristol", "Bristol", None, {}),
    ]
    rows = {
        "0xaa": {"exit_label": "Kaunas", "status": "connected", "download_mbps": 12.345, "ping_mean_ms": 41.6},
        "0xbb": {"exit_label": "Bristol", "status": "timeout", "download_mbps": None, "ping_mean_ms": None},
    }
    client = SimpleNamespace(name="client1")
    monkeypatch.setattr(sweep, "vpn_for", lambda host, profile: SimpleNamespace(status=lambda: StatusStub(exits)))
    monkeypatch.setattr(
        sweep, "check_exit", lambda host, ip, profile, destination, origin, target: rows[destination.address]
    )
    caplog.set_level(logging.INFO, logger="gnosis_speedtest")

    assert sweep.run_sweep([client], {"client1": "<ip>"}, None, "<ip>", "<ip>") == [rows["0xbb"], rows["0xaa"]]

    assert "exit Kaunas via client1: connected, 12.345 Mbit/s, ping 42 ms" in caplog.text
    assert "exit Bristol via client1: timeout, n/a Mbit/s, ping n/a ms" in caplog.text
    assert "REMINDER: post the preliminary results table (exit 1 of 2 landed)" in caplog.text
    assert "REMINDER: post the preliminary results table (exit 2 of 2 landed)" in caplog.text


@dataclasses.dataclass
class StatusStub:
    destinations: list


def test_mask_command_ends_quietly_when_its_reader_leaves():
    lines = "".join(f"line {number} 10.0.0.1\n" for number in range(20000))
    launcher = Path(__file__).resolve().parent.parent / "gnosis_vpn-bench"
    done = subprocess.run(
        f"{launcher} mask | head -n 1", shell=True, input=lines, capture_output=True, text=True, timeout=60
    )
    assert done.stdout == "line 0 <ip>\n"
    assert done.stderr == ""
