"""Unit tests for control/bin/deploy_fleet.py — site.yml argv building and deploy wrapper."""

import errno
import os
import select
import signal
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "control", "bin")
)
import deploy_fleet as df
import secretspec_exec

INVENTORY_JSON: dict[str, Any] = {
    "stayturgid": {
        "hosts": {"oneui-device": {}, "fireos-device": {}, "stock-android-device": {}},
    }
}


def test_parse_inventory_hosts():
    assert df.parse_inventory_hosts(INVENTORY_JSON) == ["oneui-device", "fireos-device", "stock-android-device"]


class _Play:
    def __init__(self, cmd):
        self.cmd = cmd
        self.pid = 4242
        self.returncode = 0

    def wait(self, timeout=None):
        return self.returncode


def _patch_popen(monkeypatch, seen, proc=None):
    def fake_popen(cmd, **kwargs):
        seen.append(cmd)
        seen.append(kwargs)
        return proc if proc is not None else _Play(cmd)

    monkeypatch.setattr(df.subprocess, "Popen", fake_popen)


def test_run_playbook_argv_full(monkeypatch):
    seen = []
    _patch_popen(monkeypatch, seen)
    df.run_playbook(df.SITE_PLAYBOOK, limit=["oneui-device", "fireos-device"], check=False, tags=None)
    assert seen[0] == [
        secretspec_exec.BOUNDARY_BIN,
        "run",
        "--reason",
        secretspec_exec.RUN_REASON,
        "--",
        "ansible-playbook",
        str(df.SITE_PLAYBOOK),
        "-e",
        f"stayturgid_repo_root={df.REPO_ROOT}",
        "-e",
        f"stayturgid_download_timeout_seconds={df.download_timeout_seconds()}",
        "--limit",
        "oneui-device,fireos-device",
    ]


def test_run_playbook_argv_skip_tags(monkeypatch):
    seen = []
    _patch_popen(monkeypatch, seen)
    df.run_playbook(df.SITE_PLAYBOOK, limit=["oneui-device"], check=False, tags=None, skip_tags="bootstrap")
    assert seen[0][-2:] == ["--skip-tags", "bootstrap"]


def test_run_playbook_argv_check_and_tags(monkeypatch):
    seen = []
    _patch_popen(monkeypatch, seen)
    df.run_playbook(df.SITE_PLAYBOOK, limit=["oneui-device"], check=True, tags="app-stores")
    assert seen[0] == [
        secretspec_exec.BOUNDARY_BIN,
        "run",
        "--reason",
        secretspec_exec.RUN_REASON,
        "--",
        "ansible-playbook",
        str(df.SITE_PLAYBOOK),
        "-e",
        f"stayturgid_repo_root={df.REPO_ROOT}",
        "-e",
        f"stayturgid_download_timeout_seconds={df.download_timeout_seconds()}",
        "--limit",
        "oneui-device",
        "--check",
        "--diff",
        "--tags",
        "app-stores",
    ]


def test_check_mode_env(monkeypatch):
    monkeypatch.delenv("CHECK", raising=False)
    assert df.check_mode(False) is False
    monkeypatch.setenv("CHECK", "1")
    assert df.check_mode(False) is True
    assert df.check_mode(True) is True


def test_print_footer_check_mode_success(capsys):
    """#184: dry-run footer must not claim the fleet converged."""
    df.print_footer(0, df.Scope.FULL, check=True)
    out = capsys.readouterr().out
    assert "DRY RUN" in out
    assert "no changes were applied" in out
    assert "just deploy" in out
    assert "Fleet deploy complete." not in out


def test_print_footer_check_mode_error(capsys):
    df.print_footer(2, df.Scope.FULL, check=True)
    err = capsys.readouterr().err
    assert "DRY RUN" in err
    assert "No changes were applied" in err


def test_print_footer_real_deploy_success(capsys):
    df.print_footer(0, df.Scope.FULL, check=False)
    out = capsys.readouterr().out
    assert "Fleet deploy complete." in out
    assert "DRY RUN" not in out


def test_scope_ansible_tags():
    assert df.Scope.FULL.ansible_tags is None
    assert df.Scope.FDROID.ansible_tags == "fdroid"
    assert df.Scope.PLAY.ansible_tags == "play,post-ui"
    assert df.Scope.APP_STORES.ansible_tags == "app-stores"
    assert df.Scope.BOOTSTRAP_APKS.ansible_tags == "bootstrap-apks"
    assert df.Scope.SCRIPTS.ansible_tags == "scripts"


def test_resolve_hosts_explicit():
    assert df.resolve_hosts(["oneui-device"]) == ["oneui-device"]


class _FakeContext:
    def __init__(self, collections_path):
        self.collections_path = collections_path


def _stub_install_collections_context(monkeypatch, tmp_path):
    monkeypatch.setattr(df, "resolve_ansible_context", lambda root: _FakeContext(tmp_path))


def test_install_collections_runs_when_no_stamp(monkeypatch, tmp_path):
    calls = []
    _stub_install_collections_context(monkeypatch, tmp_path)
    monkeypatch.setattr(df.subprocess, "run", lambda *a, **k: calls.append(a))
    df.install_collections()
    assert len(calls) == 1
    assert (tmp_path / ".requirements-hash").read_text().strip() == df._requirements_hash()


def test_install_collections_skips_when_hash_matches_and_installed(monkeypatch, tmp_path):
    calls = []
    _stub_install_collections_context(monkeypatch, tmp_path)
    monkeypatch.setattr(df.subprocess, "run", lambda *a, **k: calls.append(a))
    (tmp_path / "ansible_collections").mkdir()
    (tmp_path / ".requirements-hash").write_text(df._requirements_hash())
    df.install_collections()
    assert calls == []


def test_install_collections_reruns_when_hash_stale(monkeypatch, tmp_path):
    calls = []
    _stub_install_collections_context(monkeypatch, tmp_path)
    monkeypatch.setattr(df.subprocess, "run", lambda *a, **k: calls.append(a))
    (tmp_path / "ansible_collections").mkdir()
    (tmp_path / ".requirements-hash").write_text("stale-hash")
    df.install_collections()
    assert len(calls) == 1
    assert (tmp_path / ".requirements-hash").read_text().strip() == df._requirements_hash()


def test_install_collections_reruns_when_collections_dir_missing(monkeypatch, tmp_path):
    """Hash matching a stamp doesn't matter if the collections were removed."""
    calls = []
    _stub_install_collections_context(monkeypatch, tmp_path)
    monkeypatch.setattr(df.subprocess, "run", lambda *a, **k: calls.append(a))
    (tmp_path / ".requirements-hash").write_text(df._requirements_hash())
    df.install_collections()
    assert len(calls) == 1


def test_resolve_hosts_explicit_offline_not_filtered(monkeypatch):
    """Naming an offline host explicitly is an intentional override (#104)."""

    def fail_inventory_list(*_args, **_kwargs):
        raise AssertionError("inventory_list must not be called when hosts is non-empty")

    monkeypatch.setattr(df, "inventory_list", fail_inventory_list)
    assert df.resolve_hosts(["p7a"]) == ["p7a"]


def test_offline_hosts_filters_by_fleet_status_var():
    data = {
        "_meta": {
            "hostvars": {
                "s24": {},
                "p7a": {"stayturgid_fleet_status": "offline"},
                "hd8": {"stayturgid_fleet_status": "online"},
            }
        }
    }
    assert df.offline_hosts(data, ["s24", "p7a", "hd8"]) == ["p7a"]


def test_resolve_hosts_default_skips_offline(monkeypatch, capsys):
    data = {
        "stayturgid": {"hosts": {"s24": {}, "p7a": {}, "hd8": {}}},
        "_meta": {"hostvars": {"p7a": {"stayturgid_fleet_status": "offline"}}},
    }
    monkeypatch.setattr(df, "inventory_list", lambda group="stayturgid": data)
    assert df.resolve_hosts([]) == ["s24", "hd8"]
    assert "skipping offline host(s) p7a" in capsys.readouterr().err


def test_resolve_hosts_all_offline_returns_empty(monkeypatch):
    data = {
        "stayturgid": {"hosts": {"p7a": {}}},
        "_meta": {"hostvars": {"p7a": {"stayturgid_fleet_status": "offline"}}},
    }
    monkeypatch.setattr(df, "inventory_list", lambda group="stayturgid": data)
    assert df.resolve_hosts([]) == []


def _stub_deploy_deps(monkeypatch, calls, *, playbook_rc=0, preflight=None):
    monkeypatch.setattr(df, "require_ansible", lambda: None)
    monkeypatch.setattr(df, "warn_prerequisites", lambda scope: None)
    monkeypatch.setattr(df, "install_collections", lambda: None)
    monkeypatch.setattr(
        df, "resolve_ansible_context", lambda root, environ=None: SimpleNamespace(site_dir=Path("/site"))
    )
    monkeypatch.setattr(df, "require_inventory", lambda context: None)
    monkeypatch.setattr(df, "require_fresh_checkout", lambda root, environ=None: None)
    monkeypatch.setattr(df, "require_limit_hosts", lambda context, limit: limit.split(","))
    monkeypatch.setattr(df, "resolved_env", lambda root, environ=None: {"PATH": "/bin"})
    seen = preflight if preflight is not None else []

    def apply_site_preflight(site_dir, repo_root, env, *, activate_vector):
        seen.append(("apply", site_dir, activate_vector))

    def preview_site_preflight(site_dir, repo_root, env, *, activate_vector):
        seen.append(("preview", site_dir, activate_vector))
        return 0

    monkeypatch.setattr(df, "apply_site_preflight", apply_site_preflight)
    monkeypatch.setattr(df, "preview_site_preflight", preview_site_preflight)
    monkeypatch.setattr(df, "ensure_device_aliases", lambda targets: [])

    def run_playbook(playbook, *, limit=None, check, tags, skip_tags=None, extra_vars=None, verbose=0):
        calls.append(("playbook", tags, check, skip_tags))
        return playbook_rc

    monkeypatch.setattr(df, "run_playbook", run_playbook)


def test_deploy_skips_bootstrap_tag(monkeypatch):
    calls = []
    _stub_deploy_deps(monkeypatch, calls)
    rc = df.deploy(df.Scope.FULL, ["oneui-device"], check=False)
    assert rc == 0
    assert calls == [
        ("playbook", None, False, "bootstrap"),
        ("playbook", "mac", False, None),
    ]


def test_deploy_always_runs_mac_even_without_host_limit(monkeypatch):
    """Full-fleet path uses device --limit; Mac must still refresh (L8)."""
    calls = []
    _stub_deploy_deps(monkeypatch, calls)
    monkeypatch.setattr(df, "resolve_hosts", lambda hosts: ["oneui-device", "stock-android-device", "fireos-device"])
    rc = df.deploy(df.Scope.FULL, [], check=False)
    assert rc == 0
    assert ("playbook", "mac", False, None) in calls
    assert calls[-1] == ("playbook", "mac", False, None)


def test_deploy_devices_only_skips_mac_pass(monkeypatch):
    """#57: --devices-only must not launch the second control_node/site.yml pass."""
    calls = []
    _stub_deploy_deps(monkeypatch, calls)
    rc = df.deploy(df.Scope.FULL, ["oneui-device"], check=False, devices_only=True)
    assert rc == 0
    assert calls == [
        ("playbook", None, False, "bootstrap"),
    ]


def test_deploy_devices_only_still_reports_device_playbook_failure(monkeypatch):
    calls = []
    _stub_deploy_deps(monkeypatch, calls, playbook_rc=2)
    rc = df.deploy(df.Scope.FULL, ["oneui-device"], check=False, devices_only=True)
    assert rc == 2
    assert calls == [
        ("playbook", None, False, "bootstrap"),
    ]


def test_deploy_check_skips_mutating_bootstrap_tag(monkeypatch):
    calls = []
    _stub_deploy_deps(monkeypatch, calls)
    rc = df.deploy(df.Scope.FULL, ["oneui-device"], check=True)
    assert rc == 0
    assert calls == [
        ("playbook", None, True, "bootstrap"),
    ]


def test_deploy_playbook_failure(monkeypatch):
    calls = []
    _stub_deploy_deps(monkeypatch, calls, playbook_rc=2)
    rc = df.deploy(df.Scope.FULL, ["oneui-device"], check=False)
    assert rc == 2
    assert calls == [
        ("playbook", None, False, "bootstrap"),
        ("playbook", "mac", False, None),
    ]


def test_deploy_check_skips_bootstrap(monkeypatch):
    calls = []
    _stub_deploy_deps(monkeypatch, calls)
    rc = df.deploy(df.Scope.FDROID, ["oneui-device"], check=True)
    assert rc == 0
    assert calls == [
        ("playbook", "fdroid", True, "bootstrap"),
    ]


def test_deploy_all_hosts_offline_refuses_not_all_fallback(monkeypatch, capsys):
    """An empty limit string falls back to 'all' in require_limit_hosts — must
    never reach there when every host is offline (#104)."""
    calls = []
    _stub_deploy_deps(monkeypatch, calls)

    def fail_require_limit_hosts(*_args, **_kwargs):
        raise AssertionError("require_limit_hosts must not be called with zero targets")

    monkeypatch.setattr(df, "require_limit_hosts", fail_require_limit_hosts)
    monkeypatch.setattr(df, "resolve_hosts", lambda hosts: [])
    rc = df.deploy(df.Scope.FULL, [], check=False)
    assert rc == 1
    assert calls == []
    assert "every fleet host is marked offline" in capsys.readouterr().err


def test_deploy_runs_site_preflight_before_playbook(monkeypatch):
    calls = []
    _stub_deploy_deps(monkeypatch, calls, preflight=calls)
    rc = df.deploy(df.Scope.FULL, ["oneui-device"], check=False)
    assert rc == 0
    assert calls[0] == ("apply", Path("/site"), True)
    assert calls[1] == ("playbook", None, False, "bootstrap")


def test_deploy_devices_only_syncs_but_skips_vector(monkeypatch):
    calls = []
    _stub_deploy_deps(monkeypatch, calls, preflight=calls)
    df.deploy(df.Scope.FULL, ["oneui-device"], check=False, devices_only=True)
    assert calls[0] == ("apply", Path("/site"), False)


def test_deploy_check_only_previews_site_preflight(monkeypatch):
    calls = []
    _stub_deploy_deps(monkeypatch, calls, preflight=calls)
    rc = df.deploy(df.Scope.FULL, ["oneui-device"], check=True)
    assert rc == 0
    assert calls == [
        ("preview", Path("/site"), True),
        ("playbook", None, True, "bootstrap"),
    ]


def test_deploy_check_reports_preflight_failure_after_playbook(monkeypatch):
    """A dry run still shows the Ansible plan, but must not exit green when a
    real deploy would have stopped at site-sync."""
    calls = []
    _stub_deploy_deps(monkeypatch, calls)
    monkeypatch.setattr(df, "preview_site_preflight", lambda *a, **k: 2)
    rc = df.deploy(df.Scope.FULL, ["oneui-device"], check=True)
    assert rc == 2
    assert calls == [("playbook", None, True, "bootstrap")]


def test_deploy_site_preflight_error_stops_before_ansible(monkeypatch):
    calls = []
    _stub_deploy_deps(monkeypatch, calls)

    def fail(*_args, **_kwargs):
        raise df.SitePreflightError("site-sync refreshed 1 generated file(s)", exit_code=4)

    monkeypatch.setattr(df, "apply_site_preflight", fail)
    with pytest.raises(df.SitePreflightError):
        df.deploy(df.Scope.FULL, ["oneui-device"], check=False)
    assert calls == []


def test_main_reports_site_preflight_error_without_footer(monkeypatch, capsys):
    def fail(*_args, **_kwargs):
        raise df.SitePreflightError("site-sync refreshed 1 generated file(s)", exit_code=4)

    monkeypatch.setattr(df, "deploy", fail)
    rc = df.main(["oneui-device"])
    assert rc == 4
    out = capsys.readouterr()
    assert "ERROR: site-sync refreshed 1 generated file(s)" in out.err
    assert "Fleet deploy" not in out.out + out.err


@pytest.mark.parametrize(
    ("term_handler", "exit_signal"),
    [(signal.SIG_DFL, signal.SIGTERM), (signal.SIG_IGN, signal.SIGKILL)],
)
def test_run_playbook_timeout_reaps_real_process(monkeypatch, capsys, term_handler, exit_signal):
    script = (
        "import signal, time; "
        f"signal.signal(signal.SIGTERM, {int(term_handler)}); "
        "print('ready', flush=True); time.sleep(60)"
    )
    with subprocess.Popen(
        [sys.executable, "-c", script], start_new_session=True, stdout=subprocess.PIPE, text=True
    ) as proc:
        try:
            assert proc.stdout is not None
            assert select.select([proc.stdout], [], [], 5)[0]
            assert proc.stdout.readline() == "ready\n"
            monkeypatch.setattr(df, "DEPLOY_TIMEOUT_SECONDS", 0.1)
            _patch_popen(monkeypatch, [], proc=proc)

            rc = df.run_playbook(df.SITE_PLAYBOOK, limit=["oneui-device"], check=False, tags=None)

            assert rc == 124
            assert proc.returncode == -exit_signal
            err = capsys.readouterr().err
            assert "did not finish within 0.1s" in err
            assert "The play process group exited" in err
            assert "partial download is kept" in err
        finally:
            if proc.returncode is None:
                proc.kill()
                proc.wait(timeout=5)


def test_run_playbook_timeout_escalates_past_eperm_and_reports_it_after_reap(monkeypatch, capsys):
    signals = []
    probe_returncodes = []

    class Expired:
        pid = 4242
        returncode: int | None = None

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired("ansible-playbook", timeout)

        def poll(self):
            if (self.pid, signal.SIGKILL) in signals:
                self.returncode = -signal.SIGKILL
            return self.returncode

    proc = Expired()
    _patch_popen(monkeypatch, [], proc=proc)
    ticks = iter((0, 6, 10, 13))
    monkeypatch.setattr(df, "time", SimpleNamespace(monotonic=ticks.__next__))

    def killpg(pid, sig):
        signals.append((pid, sig))
        if sig == 0:
            probe_returncodes.append(proc.returncode)
            raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(df.os, "killpg", killpg)
    rc = df.run_playbook(df.SITE_PLAYBOOK, limit=["oneui-device"], check=False, tags=None)
    assert rc == 124
    assert signals == [(4242, signal.SIGTERM), (4242, 0), (4242, signal.SIGKILL), (4242, 0)]
    assert probe_returncodes == [None, -signal.SIGKILL]
    err = capsys.readouterr().err
    assert f"did not finish within {df.DEPLOY_TIMEOUT_SECONDS}s" in err
    assert "The deploy failed" in err
    assert "Cleanup could not be confirmed" in err
    assert "Permission denied while stopping or checking play process group 4242" in err
    assert "The play process group exited" not in err


def test_run_playbook_passes_configured_timeout(monkeypatch):
    seen = []

    class Recording(_Play):
        def wait(self, timeout=None):
            seen.append(timeout)
            return 0

    _patch_popen(monkeypatch, seen, proc=Recording([]))
    df.run_playbook(df.SITE_PLAYBOOK, limit=["oneui-device"], check=False, tags=None)
    assert seen[1]["start_new_session"] is True
    assert seen[2] == df.DEPLOY_TIMEOUT_SECONDS


def test_deploy_blocks_concurrent_run(monkeypatch):
    """A deploy already holding the fleet lock must block a second one (#58)."""
    calls = []
    _stub_deploy_deps(monkeypatch, calls)

    with df.fleet_lock("deploy_fleet.py s24"):
        with pytest.raises(df.FleetLockHeld):
            df.deploy(df.Scope.FULL, ["oneui-device"], check=False)
    assert calls == []


def test_main_passes_devices_only_flag(monkeypatch):
    seen = {}

    def fake_deploy(scope, hosts, *, check, verbose=0, devices_only=False):
        seen["devices_only"] = devices_only
        return 0

    monkeypatch.setattr(df, "deploy", fake_deploy)
    rc = df.main(["--devices-only", "oneui-device"])
    assert rc == 0
    assert seen["devices_only"] is True


def test_main_defaults_devices_only_false(monkeypatch):
    seen = {}

    def fake_deploy(scope, hosts, *, check, verbose=0, devices_only=False):
        seen["devices_only"] = devices_only
        return 0

    monkeypatch.setattr(df, "deploy", fake_deploy)
    rc = df.main(["oneui-device"])
    assert rc == 0
    assert seen["devices_only"] is False


def test_main_reports_lock_conflict_with_exit_code_3(monkeypatch):
    def raise_held(*_args, **_kwargs):
        raise df.FleetLockHeld("another fleet-touching script is already running: x (pid 1, started now)")

    monkeypatch.setattr(df, "deploy", raise_held)
    rc = df.main(["oneui-device"])
    assert rc == 3


def test_load_play_env_merges_missing_keys(tmp_path, monkeypatch):
    play_env = tmp_path / "play.env"
    play_env.write_text(
        "export GPLAY_EMAIL='a@b.com'\n"
        "export GPLAY_AAS_TOKEN='aas_et/test'\n"
        "# comment\n"
        "GPLAY_AUTH_TOKEN=ignored_if_set\n"
    )
    monkeypatch.setattr(df.Path, "home", classmethod(lambda cls: tmp_path.parent))
    # Point load_play_env at our file by patching Path.home()/.config/...
    # Simpler: call with a custom path via monkeypatch of Path.home structure
    cfg = tmp_path / ".config" / "stayturgid"
    cfg.mkdir(parents=True)
    (cfg / "play.env").write_text(play_env.read_text())
    monkeypatch.setattr(df.Path, "home", classmethod(lambda cls, _t=tmp_path: _t))

    env = {"GPLAY_AUTH_TOKEN": "keep-me", "PATH": "/bin"}
    df.load_play_env(env)
    assert env["GPLAY_EMAIL"] == "a@b.com"
    assert env["GPLAY_AAS_TOKEN"] == "aas_et/test"
    assert env["GPLAY_AUTH_TOKEN"] == "keep-me"  # existing wins


def test_load_play_env_missing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(df.Path, "home", classmethod(lambda cls, _t=tmp_path: _t))
    env = {"PATH": "/bin"}
    df.load_play_env(env)
    assert env == {"PATH": "/bin"}


def test_repo_env_includes_ansible_config(monkeypatch, tmp_path):
    monkeypatch.setattr(df.Path, "home", classmethod(lambda cls, _t=tmp_path: _t))
    monkeypatch.delenv("GPLAY_EMAIL", raising=False)
    site = tmp_path / "site-example"
    (site / "inventory").mkdir(parents=True)
    (site / "ansible.cfg").write_text("[defaults]\ninventory = inventory/hosts.yml\n", encoding="utf-8")
    (site / "inventory" / "hosts.yml").write_text("all: {}\n", encoding="utf-8")
    monkeypatch.setenv("ANSIBLE_CONFIG", str(site / "ansible.cfg"))
    monkeypatch.delenv("STAYTURGID_FETCH_SSH_HOST", raising=False)
    monkeypatch.delenv("STAYTURGID_REPO_ROOT", raising=False)
    env = df.repo_env()
    assert env["ANSIBLE_CONFIG"] == str(site / "ansible.cfg")
    assert env["STAYTURGID_ROOT"] == str(df.REPO_ROOT)
    assert env["STAYTURGID_FETCH_SSH_HOST"] == "vps"
    assert env["STAYTURGID_REPO_ROOT"] == str(df.REPO_ROOT)
    monkeypatch.setenv("STAYTURGID_FETCH_SSH_HOST", "")
    assert df.repo_env()["STAYTURGID_FETCH_SSH_HOST"] == ""


def test_repo_env_fails_without_any_site_selection(monkeypatch, tmp_path):
    """§4.8: zero discovered site-* checkouts must not silently default."""
    monkeypatch.setattr(df.Path, "home", classmethod(lambda cls, _t=tmp_path: _t))
    monkeypatch.delenv("ANSIBLE_CONFIG", raising=False)
    monkeypatch.delenv("STAYTURGID_SITE_DIR", raising=False)
    (tmp_path / "empty-ops").mkdir()
    monkeypatch.setenv("OPS_ROOT", str(tmp_path / "empty-ops"))
    import pytest

    from control.lib.ansible_context import AnsibleConfigError

    with pytest.raises(AnsibleConfigError, match="ANSIBLE_CONFIG, STAYTURGID_SITE_DIR, or OPS_ROOT/.mysite"):
        df.repo_env()


def test_deploy_warns_for_hosts_with_withheld_shizuku_start(monkeypatch, capsys):
    calls = []
    _stub_deploy_deps(monkeypatch, calls)
    seen_vars = []

    def run_playbook(playbook, *, limit=None, check, tags, skip_tags=None, extra_vars=None, verbose=0):
        calls.append(("playbook", tags, check, skip_tags))
        if extra_vars:
            seen_vars.extend(extra_vars)
            path = Path(extra_vars[1].split("=", 1)[1])
            path.write_text("fireos-device\noneui-device\nfireos-device\n")
        return 0

    monkeypatch.setattr(df, "run_playbook", run_playbook)
    rc = df.deploy(df.Scope.FULL, ["oneui-device", "fireos-device"], check=False)
    assert rc == 0
    assert seen_vars[0] == "-e"
    assert seen_vars[1].startswith("stayturgid_shizuku_withheld_file=")
    err = capsys.readouterr().err.splitlines()
    assert err == [
        "WARNING fireos-device: " + df.SHIZUKU_START_WITHHELD_MSG,
        "WARNING oneui-device: " + df.SHIZUKU_START_WITHHELD_MSG,
    ]
    assert not Path(seen_vars[1].split("=", 1)[1]).exists()


def test_deploy_without_withheld_hosts_prints_no_warning(monkeypatch, capsys):
    calls = []
    _stub_deploy_deps(monkeypatch, calls)
    assert df.deploy(df.Scope.FULL, ["oneui-device"], check=False) == 0
    assert "withheld" not in capsys.readouterr().err


def test_read_withheld_hosts_missing_file(tmp_path):
    assert df.read_withheld_hosts(tmp_path / "absent") == []


def test_deploy_adds_device_aliases_before_the_playbook(monkeypatch):
    calls = []
    _stub_deploy_deps(monkeypatch, calls)
    monkeypatch.setattr(df, "ensure_device_aliases", lambda targets: calls.append(("aliases", list(targets))) or [])
    assert df.deploy(df.Scope.FULL, ["m11"], check=False, devices_only=True) == 0
    assert calls[0] == ("aliases", ["m11"])
    assert calls[1][0] == "playbook"


def test_deploy_dry_run_does_not_touch_devices_conf(monkeypatch):
    calls = []
    _stub_deploy_deps(monkeypatch, calls)
    monkeypatch.setattr(df, "ensure_device_aliases", lambda targets: calls.append(("aliases", list(targets))) or [])
    df.deploy(df.Scope.FULL, ["m11"], check=True, devices_only=True)
    assert not any(c[0] == "aliases" for c in calls)
