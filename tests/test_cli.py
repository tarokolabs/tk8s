import argparse
import os
import re
import stat
from pathlib import Path

import pytest

from tk8s import verbs
from tk8s.args import add_create_flags
from tk8s.cli import NOUNS, main


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("TK_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("TK_OFFLINE", raising=False)
    return tmp_path


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str]:
    rc = main(list(argv))
    out = capsys.readouterr()
    return rc, out.out + out.err


def fake_context(host: object, **kw: object) -> object:
    """verbs.make_context with a FakeHost and no waiting; assume_yes follows --yes."""
    from tests.fixtures import make_ctx
    from tk8s import verbs
    from tk8s.host import FakeHost, Result
    from tk8s.paths import Paths

    assert isinstance(host, FakeHost)
    # create asks for the host NIC's MTU: no default route reads as 1500, unless a test says
    route_q = ("ip", "-j", "route", "show", "default")
    host.responses.setdefault(route_q, Result(0, "[]", ""))
    ctx = make_ctx(
        host,
        Path(os.environ["TK_DATA_DIR"]),
        user=None,
        say=print,
        assume_yes=bool(kw.get("assume_yes")),
    )
    ctx.paths = Paths.from_env(verbs.HOME)  # what the real make_context reads
    return ctx


def test_default_dry_run(capsys: pytest.CaptureFixture[str], data_dir: Path) -> None:
    rc, out = run(capsys, "create", "cluster", "--dry-run")
    assert rc == 0
    assert "name: tk8s\n" in out and "name: tk8s-worker-2" in out
    assert "cpu: 2\n" in out and "memory: 4g" in out
    assert "# ---- /etc/containers/systemd/tk8s/tk8s.network" in out
    assert "# ---- /etc/containers/systemd/tk8s/tk8s-worker-2.container" in out
    assert "kubernetesVersion: 1.37.4" in out
    assert "[plan] " in out and "[units] " in out and "[kubeadm/render] " in out
    assert "[images]" not in out and "[preflight]" not in out  # dry-run never touches the host
    assert not (data_dir / "clusters" / "tk8s").exists()


def test_flags(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = run(
        capsys,
        "create",
        "cluster",
        "demo",
        "--control-planes",
        "3",
        "--workers",
        "4",
        "--cpu",
        "4",
        "--memory",
        "8G",
        "--k8s",
        "1.36.6",
        "--dry-run",
    )
    assert rc == 0 and "name: demo-control-plane-3" in out and "name: demo-worker-4" in out
    assert 'kubernetes: "1.36.6"' in out and "router: 172.22." in out
    rc, out = run(
        capsys, "create", "cluster", "demo", "--control-planes", "3", "--no-join", "--dry-run"
    )
    assert out.count("join: false") == 2
    rc, out = run(capsys, "create", "cluster", "demo", "--gvisor", "--dry-run")
    assert "gvisor: true" in out and "datapath: veth" in out
    rc, out = run(capsys, "create", "cluster", "demo", "--memory", "4096M", "--dry-run")
    assert rc == 0 and "memory: 4096m" in out
    rc, out = run(capsys, "create", "cluster", "demo", "--apiserver-lb", "bgp", "--dry-run")
    assert rc == 0 and "apiserver_lb: bgp" in out and "vip: 172.23." in out
    rc, out = run(capsys, "create", "cluster", "demo", "--dry-run")
    assert "apiserver_lb: proxy" in out and "vip:" not in out


def test_workers_zero_builds_a_control_plane_only_cluster(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc, out = run(capsys, "create", "cluster", "demo", "--workers", "0", "--dry-run")
    assert rc == 0
    assert "name: demo-control-plane-1" in out and "demo-worker" not in out
    assert "cluster demo: 1 control plane + 0 workers" in out
    assert "Wants=demo-router.service demo-control-plane-1.service demo-routes.service" in out


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (
            ["create", "cluster", "demo", "--no-join", "--dry-run"],
            "--no-join needs --control-planes 3 or more",
        ),
        (
            ["create", "cluster", "demo", "--gvisor", "--datapath", "netkit", "--dry-run"],
            "gvisor requires the veth datapath",
        ),
        (["create", "cluster", "Demo", "--dry-run"], "invalid cluster name 'Demo'"),
        (["create", "cluster", "tk8s.k8s", "--dry-run"], "invalid cluster name"),
        (["create", "cluster", "abcdefghijklmnopq", "--dry-run"], "max 16 characters"),
        (["create", "cluster", "demo", "--memory", "4Gi", "--dry-run"], "invalid --memory '4Gi'"),
        (["create", "cluster", "demo", "--memory", "4096", "--dry-run"], "invalid --memory"),
        (
            ["create", "cluster", "demo", "--control-planes", "0", "--dry-run"],
            "--control-planes must be a positive integer",
        ),
        (
            ["create", "cluster", "demo", "--control-planes", "2", "--dry-run"],
            "control-plane count 2 must be odd (1, 3, 5) for etcd quorum",
        ),
        (
            ["create", "cluster", "demo", "--workers", "-1", "--dry-run"],
            "--workers must be an integer",
        ),
        (["create", "cluster", "demo", "--control-planes", "7", "--dry-run"], "at most 5"),
        (
            ["create", "cluster", "-f", "x.yaml", "--apiserver-lb", "bgp", "--dry-run"],
            "-f cannot be combined with --control-planes/--workers/--cpu/--memory/--apiserver-lb",
        ),
        (
            ["create", "cluster", "-f", "x.yaml", "--apiserver-lb=bgp", "--dry-run"],
            "-f cannot be combined with --control-planes/--workers/--cpu/--memory/--apiserver-lb",
        ),
        *(
            (
                ["create", "cluster", "-f", "x.yaml", *flag, "--dry-run"],
                "-f cannot be combined with",
            )
            for flag in (["--network-driver", "bridge"], ["--datapath", "veth"], ["--no-join"])
        ),
        (
            ["create", "cluster", "demo", "--k8s", "1.36", "--dry-run"],
            "--k8s must look like 1.37.0",
        ),
        (
            ["create", "cluster", "demo", "--colour", "red", "--dry-run"],
            "unrecognized arguments: --colour",
        ),
        (["frobnicate", "cluster", "demo"], "unknown command 'frobnicate'"),
        (["pull", "cluster"], "usage: tkctl pull images"),
        (["pull", "images", "--now"], "unrecognized arguments"),
        (["get", "images", "--k8s", "1.36"], "--k8s must look like 1.37.0"),
        (["delete", "images", "--yes"], "usage: tkctl delete images --k8s VERSION"),
    ],
)
def test_bad_invocations_fail_with_the_old_messages(
    capsys: pytest.CaptureFixture[str], argv: list[str], message: str
) -> None:
    rc, out = run(capsys, *argv)
    assert rc != 0 and message in out


TAKEN = (
    "apiVersion: taroko.io/v1alpha1\nkind: Cluster\nmetadata: {name: taken}\n"
    'spec:\n  kubernetes: "1.37.4"\n  cni: cilium\n  datapath: auto\n  gvisor: false\n'
    "  network: {index: 0, nodes: 172.22.0.0/24, gateway: 172.22.0.254, router: 172.22.0.253, "
    "lb_range: 172.22.0.200-172.22.0.219, pods: 10.244.0.0/21, services: 10.98.0.0/24}\n"
    "  nodes: [{role: control-plane, name: taken-control-plane-1, ip: 172.22.0.1, cpu: 2, "
    "memory: 4g, join: true}]\n"
    "status: {phase: Ready, tk8s: test}\n"
)


def test_existing_cluster_is_refused_and_indices_come_from_the_real_dir(
    capsys: pytest.CaptureFixture[str], data_dir: Path
) -> None:
    taken = data_dir / "clusters" / "taken"
    taken.mkdir(parents=True)
    (taken / "cluster.yaml").write_text(TAKEN)
    rc, out = run(capsys, "create", "cluster", "taken", "--dry-run")
    assert rc == 1 and "cluster taken already exists; delete it first or pick another name" in out
    rc, out = run(capsys, "create", "cluster", "--dry-run")
    assert rc == 0 and "index: 1" in out
    (data_dir / "clash.yaml").write_text(
        "metadata: {name: clash}\nspec:\n  network: {nodes: 172.22.0.0/24}\n"
        "  nodes: [{role: control-plane}]\n"
    )
    rc, out = run(capsys, "create", "cluster", "-f", str(data_dir / "clash.yaml"), "--dry-run")
    assert rc == 1 and "already used" in out


def test_create_refuses_a_cluster_yaml_without_status(
    capsys: pytest.CaptureFixture[str], data_dir: Path
) -> None:
    """A cluster.yaml this tkctl did not write (no status: a tk8s before v2026.10.7) is neither
    Ready nor a create to resume; resuming would re-resolve the topology from the flags and
    overwrite the file. create refuses and names the way out."""
    taken = data_dir / "clusters" / "taken"
    taken.mkdir(parents=True)
    legacy = TAKEN.replace("status: {phase: Ready, tk8s: test}\n", "")
    assert "status:" not in legacy
    (taken / "cluster.yaml").write_text(legacy)
    rc, out = run(capsys, "create", "cluster", "taken", "--control-planes", "3", "--dry-run")
    assert rc == 1
    assert "cluster taken has a cluster.yaml without status" in out
    assert "tkctl delete cluster taken" in out
    assert (taken / "cluster.yaml").read_text() == legacy


def test_file_input(capsys: pytest.CaptureFixture[str], data_dir: Path) -> None:
    f = data_dir / "c.yaml"
    f.write_text(
        "metadata: {name: fromfile}\nspec:\n  nodes: [{role: control-plane, cpu: 4, memory: 4G}, "
        "{role: worker, name: fromfile-big, cpu: 8, memory: 16G}]\n"
    )
    rc, out = run(capsys, "create", "cluster", "-f", str(f), "--dry-run")
    assert rc == 0 and "name: fromfile-big" in out and "memory: 16g" in out
    rc, out = run(capsys, "create", "cluster", "-f", str(f), "--workers", "3", "--dry-run")
    assert rc == 1 and "-f cannot be combined with --control-planes/--workers/--cpu/--memory" in out
    rc, out = run(capsys, "create", "cluster", "named", "-f", str(f), "--dry-run")
    assert rc == 1 and "the cluster name comes from metadata.name" in out
    rc, out = run(capsys, "create", "cluster", "-f", str(data_dir / "missing.yaml"), "--dry-run")
    assert rc == 1 and "file not found" in out
    rc, out = run(
        capsys, "create", "cluster", "-f", str(f), "--k8s", "1.37.2", "--gvisor", "--dry-run"
    )
    assert 'kubernetes: "1.37.2"' in out and "gvisor: true" in out and "datapath: veth" in out


def test_phase_flags(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = run(capsys, "create", "cluster", "--list-phases")
    assert rc == 0 and out.splitlines()[0].startswith("preflight") and "  render" in out
    rc, out = run(capsys, "create", "cluster", "--dry-run", "--phase", "units")
    assert rc == 0 and "[units]" in out and "[plan]" not in out and "[kubeadm/render]" not in out
    rc, out = run(capsys, "create", "cluster", "--dry-run", "--skip-phases", "kubeadm")
    assert "[kubeadm/render] skipped" in out and "kubernetesVersion" not in out
    rc, out = run(capsys, "create", "cluster", "--dry-run", "--phase", "nope")
    assert rc == 1 and "unknown phase 'nope'" in out


def test_help_and_version(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = run(capsys, "--help")
    assert rc == 0
    for s in (
        "create cluster",
        "add node",
        "pull images",
        "at most 5",
        "TK_OFFLINE",
        "--refresh",
        "--phase",
    ):
        assert s in out, s
    assert "kube-vip" not in out
    rc, out = run(capsys, "version")
    assert rc == 0 and "kubernetes default 1.37.4" in out


def test_plugins_follow_kubectl_rules(
    capsys: pytest.CaptureFixture[str], data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plug = data_dir / "plugins"
    plug.mkdir()
    for name in ("tkctl-hello", "tkctl-hello-world", "tkctl-create"):
        f = plug / name
        f.write_text("#!/bin/sh\necho never\n")
        f.chmod(f.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{plug}{os.pathsep}{os.environ['PATH']}")
    execs: list[list[str]] = []

    def fake_execvp(file: str, args: list[str]) -> None:
        execs.append(args)
        raise SystemExit(0)

    monkeypatch.setattr("tk8s.cli.os.execvp", fake_execvp)
    with pytest.raises(SystemExit):
        main(["hello", "create", "class", "k8s-101", "--students", "3"])
    assert execs[-1] == [str(plug / "tkctl-hello"), "create", "class", "k8s-101", "--students", "3"]
    with pytest.raises(SystemExit):
        main(["hello", "world", "a", "--x"])
    assert execs[-1] == [str(plug / "tkctl-hello-world"), "a", "--x"]  # longest match wins
    _rc, out = run(capsys, "create", "cluster", "--dry-run")
    assert "name: tk8s" in out and len(execs) == 2  # a plugin cannot shadow a built-in verb
    _, out = run(capsys, "--help")
    assert "Plugins found on PATH: create hello hello-world" in out
    assert main(["frobnicate", "cluster", "demo"]) != 0 and len(execs) == 2


def test_plugins_exec_with_the_callers_environment(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plug = data_dir / "plugins"
    plug.mkdir()
    f = plug / "tkctl-lab"
    f.write_text("#!/bin/sh\necho lab\n")
    f.chmod(f.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{plug}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("TK_LAB_PVE_TOKEN", "secret")
    seen: dict[str, object] = {}

    def fake_execvp(file: str, args: list[str]) -> None:
        seen["file"], seen["args"], seen["env"] = file, args, dict(os.environ)
        raise SystemExit(0)

    monkeypatch.setattr("tk8s.cli.os.execvp", fake_execvp)
    with pytest.raises(SystemExit):
        main(["lab", "create", "class", "k8s-101"])
    assert seen["file"] == str(f) and seen["args"] == [str(f), "create", "class", "k8s-101"]
    assert seen["env"]["TK_LAB_PVE_TOKEN"] == "secret"  # type: ignore[index]


def test_host_and_preflight_errors_are_one_line(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tk8s.datatree import PreflightError
    from tk8s.host import HostError

    def boom(ctx: object, k8s: str) -> None:
        raise PreflightError("/opt/taroko is owned by someone, not student")

    monkeypatch.setattr("tk8s.verbs.images.ensure", boom)
    rc, out = run(capsys, "pull", "images")
    assert rc == 1 and out.strip() == "tkctl: /opt/taroko is owned by someone, not student"

    def boom2(ctx: object, k8s: str) -> None:
        raise HostError(["curl", "x"], 22, "The requested URL returned error: 404")

    monkeypatch.setattr("tk8s.verbs.images.ensure", boom2)
    rc, out = run(capsys, "pull", "images")
    assert rc == 1 and out.startswith("tkctl: curl x exited 22")


def test_a_broken_cluster_yaml_of_another_cluster_does_not_block_create(
    capsys: pytest.CaptureFixture[str], data_dir: Path
) -> None:
    old = data_dir / "clusters" / "old"
    old.mkdir(parents=True)
    (old / "cluster.yaml").write_text(
        "metadata: {name: old}\nspec:\n  runtime: crio\n  network: {index: 0}\n  nodes: []\n"
    )
    rc, out = run(capsys, "create", "cluster", "--dry-run")
    assert rc == 0 and "index: 1" in out  # the old file's index still counts


def test_create_runs_every_phase_and_marks_the_cluster_ready(
    capsys: pytest.CaptureFixture[str], data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.fixtures import ready_host
    from tk8s import model, verbs
    from tk8s.host import FakeHost

    host = FakeHost()
    monkeypatch.setattr(verbs, "make_context", lambda **kw: fake_context(host, **kw))
    ready_host(host, data_dir)
    rc, out = run(capsys, "create", "cluster", "demo")
    assert rc == 0
    phases = [line.split("]")[0][1:] for line in out.splitlines() if line.startswith("[")]
    assert phases == [
        "preflight",
        "plan",
        "images",
        "units",
        "nodes/cni-plugins",
        "nodes/up",
        "kubeadm/render",
        "kubeadm/frr",
        "kubeadm/init",
        "kubeadm/kubeconfig",
        "kubeadm/join",
        "cni/install",
        "cni/nodes-ready",
        "cni/host-routes",
        "addons/runtimeclass",
        "addons/gvisor",
        "addons/metrics-server",
        "addons/local-path",
    ]
    assert "cluster demo is ready" in out and "tkctl use cluster demo" in out
    saved = model.load_text(host.files[data_dir / "clusters" / "demo" / "cluster.yaml"])
    assert saved.status is not None and saved.status.phase == "Ready"


def test_create_records_the_mtu_of_the_hosts_default_route_nic(
    capsys: pytest.CaptureFixture[str], data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#124: the router has to be told the MTU netavark gives the nodes."""
    from tk8s import model, verbs
    from tk8s.host import FakeHost, Result

    route = '[{"dst":"default","gateway":"192.168.11.254","dev":"ens18"}]'
    host = FakeHost(
        responses={
            ("ip", "-j", "route", "show", "default"): Result(0, route, ""),
            ("ip", "-j", "link", "show", "dev", "ens18"): Result(0, '[{"mtu":9000}]', ""),
        }
    )
    monkeypatch.setattr(verbs, "make_context", lambda **kw: fake_context(host, **kw))
    rc, out = run(capsys, "create", "cluster", "demo", "--phase", "plan")
    assert rc == 0, out
    saved = model.load_text(host.files[data_dir / "clusters" / "demo" / "cluster.yaml"])
    assert saved.spec.network.mtu == 9000


def test_dry_run_assumes_an_mtu_of_1500(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = run(capsys, "create", "cluster", "--dry-run")
    assert rc == 0 and "    mtu: 1500\n" in out and "Options=mtu=1500\n" in out
    assert "ip -j route" not in out  # dry-run asks the host nothing


def test_verify_cluster_verb(
    capsys: pytest.CaptureFixture[str], data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tk8s import verify

    rc, out = run(capsys, "verify", "cluster")
    assert rc == 1 and "usage: tkctl verify cluster NAME [--phase P]" in out
    rc, out = run(capsys, "verify", "cluster", "nope")
    assert rc == 1
    assert f"cluster nope not found under {data_dir}/clusters (tkctl get clusters)" in out
    calls: list[tuple[object, str | None]] = []

    def fake_run(ctx: object, only: str | None = None) -> int:
        calls.append((ctx, only))
        return 1

    monkeypatch.setattr(verify, "run", fake_run)
    (data_dir / "clusters" / "demo").mkdir(parents=True)
    (data_dir / "clusters" / "demo" / "cluster.yaml").write_text(TAKEN.replace("taken", "demo"))
    monkeypatch.setenv("TK_VERIFY_TIMEOUT", "30")
    rc, out = run(capsys, "verify", "cluster", "demo", "--phase", "nodes")
    assert rc == 1 and calls[0][1] == "nodes"
    assert calls[0][0].options.verify_timeout == 30  # type: ignore[attr-defined]
    rc, out = run(capsys, "verify", "cluster", "--list-phases")
    first, second = out.splitlines()[:2]
    assert rc == 0 and first.startswith("hosts") and second.startswith("nodes")
    assert "tcproute" in out and "mesh" in out


def test_stdout_is_line_buffered_so_redirected_logs_show_each_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io
    import sys

    from tk8s import cli

    fake = io.TextIOWrapper(io.BytesIO(), line_buffering=False)
    monkeypatch.setattr(sys, "stdout", fake)
    cli.main(["version"])
    assert fake.line_buffering  # a `tkctl create … > log` shows every phase as it happens


def test_skipped_phases_leave_the_cluster_creating(
    capsys: pytest.CaptureFixture[str], data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.fixtures import ready_host
    from tk8s import model, verbs
    from tk8s.host import FakeHost

    host = FakeHost()
    monkeypatch.setattr(verbs, "make_context", lambda **kw: fake_context(host, **kw))
    ready_host(host, data_dir)
    c = model.load_text(host.files[data_dir / "clusters" / "demo" / "cluster.yaml"])
    assert c.status is not None
    host.files[data_dir / "clusters" / "demo" / "cluster.yaml"] = model.dumps(
        c.model_copy(update={"status": c.status.model_copy(update={"phase": "Creating"})})
    )
    rc, out = run(capsys, "create", "cluster", "demo", "--skip-phases", "cni")
    assert rc == 0 and "cluster demo is ready" not in out
    assert "not marked Ready: skipped cni; rerun tkctl create cluster demo to finish" in out
    saved = model.load_text(host.files[data_dir / "clusters" / "demo" / "cluster.yaml"])
    assert saved.status is not None and saved.status.phase == "Creating"


def test_cluster_verbs_reach_lifecycle(
    capsys: pytest.CaptureFixture[str], data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.fixtures import ready_host
    from tk8s import verbs
    from tk8s.host import FakeHost

    host = FakeHost()
    asked: list[dict[str, object]] = []

    def context(**kw: object) -> object:
        asked.append(kw)
        return fake_context(host, **kw)

    monkeypatch.setattr(verbs, "make_context", context)
    c = ready_host(host, data_dir)
    state = data_dir / "clusters" / "demo"
    state.mkdir(parents=True)
    (state / "cluster.yaml").write_text(host.files[state / "cluster.yaml"])
    rc, out = run(capsys, "get", "clusters")
    assert rc == 0 and out.startswith("NAME") and "demo " in out
    assert not asked[-1].get("verbose")  # read-only verbs never print `$` lines
    rc, out = run(capsys, "describe", "cluster", "demo", "-v")
    assert rc == 0 and "Name:        demo" in out and "Status:" in out
    assert not asked[-1].get("verbose")
    rc, out = run(capsys, "describe", "cluster", "demo", "-o", "yaml")
    assert rc == 0 and out.startswith("apiVersion")
    rc, out = run(capsys, "stop", "cluster", "demo")
    assert rc == 0 and out.rstrip().endswith("cluster demo stopped")
    assert not asked[-1].get("verbose") and "  $ " not in out  # the default is the short form
    rc, out = run(capsys, "-v", "stop", "cluster", "demo")  # -v before the verb reaches the context
    assert rc == 0 and asked[-1].get("verbose") is True
    rc, out = run(capsys, "start", "cluster", "demo")
    assert rc == 0 and ["systemctl", "start", "demo.target"] in [k.argv for k in host.calls]
    monkeypatch.setenv("HOME", str(data_dir / "home"))
    rc, out = run(capsys, "use", "cluster", "demo")
    assert rc == 0 and "~/.kube/config: current context demo" in out
    assert c.name == "demo"


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["stop", "cluster"], "usage: tkctl stop cluster NAME"),
        (["start"], "usage: tkctl start cluster NAME"),
        (["use", "cluster", "Nope"], "invalid cluster name 'Nope'"),
        (["describe", "cluster", "nope"], "cluster nope not found under"),
        (["stop", "cluster", "nope"], "cluster nope not found under"),
        (["get", "nothing"], "usage: tkctl get clusters | tkctl get images [--k8s VERSION]"),
    ],
)
def test_cluster_verb_usage_errors(
    capsys: pytest.CaptureFixture[str], argv: list[str], message: str
) -> None:
    rc, out = run(capsys, *argv)
    assert rc != 0 and message in out, out


def test_delete_cluster_verb(
    capsys: pytest.CaptureFixture[str], data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.fixtures import ready_host
    from tk8s import verbs
    from tk8s.host import FakeHost

    host = FakeHost()
    monkeypatch.setattr(verbs, "make_context", lambda **kw: fake_context(host, **kw))
    ready_host(host, data_dir)
    state = data_dir / "clusters" / "demo"
    state.mkdir(parents=True)
    (state / "cluster.yaml").write_text(host.files[state / "cluster.yaml"])
    host.dirs.add(state)
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    rc, out = run(capsys, "delete", "cluster", "demo")
    assert rc == 1 and out.rstrip().endswith("tkctl: aborted")
    assert (state / "cluster.yaml").exists()
    rc, out = run(capsys, "delete", "cluster", "demo", "--list-phases")
    assert rc == 0 and out.splitlines()[0].startswith("delete") and "  state" in out
    rc, out = run(capsys, "delete", "cluster", "demo", "--yes", "--phase", "delete/stop")
    assert rc == 0 and "[delete/stop]" in out and "deleted" not in out
    rc, out = run(capsys, "delete", "cluster", "demo", "--yes")
    assert rc == 0 and "[delete/stop]" in out and out.rstrip().endswith("cluster demo deleted")
    assert ["rm", "-rf", str(state)] in [k.argv for k in host.calls]
    rc, out = run(capsys, "delete", "cluster", "nothing", "--yes")
    assert rc == 1 and "cluster nothing not found: no state under" in out and "no network" in out
    rc, out = run(capsys, "delete", "cluster")
    assert rc == 1 and "usage: tkctl delete cluster NAME [--yes]" in out
    (state / "cluster.yaml").write_text("metadata: {name: demo}\nspec: {runtime: crio}\n")
    host.dirs.add(state)
    rc, out = run(capsys, "delete", "cluster", "demo", "--yes")
    assert (
        rc == 0 and "cluster.yaml" in out and "cluster demo deleted" in out
    )  # reported, not fatal


def test_tk_assume_yes_is_read_once_in_make_context(monkeypatch: pytest.MonkeyPatch) -> None:
    from tk8s import verbs

    monkeypatch.delenv("TK_ASSUME_YES", raising=False)
    assert not verbs.make_context().options.assume_yes
    assert verbs.make_context(assume_yes=True).options.assume_yes
    monkeypatch.setenv("TK_ASSUME_YES", "1")
    assert verbs.make_context().options.assume_yes


def test_node_verbs(
    capsys: pytest.CaptureFixture[str], data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.fixtures import new_node_answers, ready_host
    from tk8s import model, verbs
    from tk8s.host import FakeHost, Result

    host = FakeHost()
    monkeypatch.setattr(verbs, "make_context", lambda **kw: fake_context(host, **kw))
    c = ready_host(host, data_dir)
    state = data_dir / "clusters" / "demo"
    state.mkdir(parents=True)
    new_node_answers(host, "demo-worker-3", ready_after=0)
    assert c.status is not None
    ready = c.model_copy(update={"status": c.status.model_copy(update={"phase": "Ready"})})
    (state / "cluster.yaml").write_text(model.dumps(ready))
    host.files[state / "cluster.yaml"] = model.dumps(ready)
    rc, out = run(capsys, "add", "node", "demo", "--role", "worker", "--no-join")
    assert rc == 0 and "[add/plan]" in out
    assert out.rstrip().endswith(
        "demo-worker-3 left unjoined; join with: tkctl join node demo demo-worker-3"
    )
    (state / "cluster.yaml").write_text(
        host.files[state / "cluster.yaml"]
    )  # the next verb reads disk
    host.active.add("demo-worker-3.service")
    rc, out = run(capsys, "join", "node", "demo", "demo-worker-3")
    assert rc == 0 and "[join/kubeadm]" in out
    assert out.rstrip().endswith("node demo-worker-3 joined cluster demo")
    (state / "cluster.yaml").write_text(host.files[state / "cluster.yaml"])
    host.podman.add("container:demo-worker-3")
    host.responses[("kubectl", "get", "node", "demo-worker-3")] = [
        Result(0, "", ""),
        Result(1, "", 'Error from server (NotFound): nodes "demo-worker-3" not found'),
    ]  # joined, then gone
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    rc, out = run(capsys, "delete", "node", "demo", "demo-worker-3")
    assert rc == 1 and out.rstrip().endswith("tkctl: aborted")
    rc, out = run(capsys, "delete", "node", "demo", "demo-worker-3", "--yes")
    assert rc == 0 and "[delete/drain]" in out
    assert out.rstrip().endswith("node demo-worker-3 removed")
    rc, out = run(capsys, "delete", "node", "demo", "demo-control-plane-1", "--yes")
    assert rc == 1 and "the first control plane demo-control-plane-1 cannot be deleted" in out


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["add", "node", "demo"], "--role must be worker or control-plane"),
        (["add", "node", "demo", "--role", "lb"], "--role must be worker or control-plane"),
        (
            ["add", "node", "demo", "--role", "worker", "--memory", "4Gi"],
            "invalid --memory '4Gi'",
        ),
        (
            ["add", "node"],
            "usage: tkctl add node CLUSTER --role worker|control-plane [--cpu N] [--memory SIZE] "
            "[--host NAME] [--no-join]",
        ),
        (["join", "node", "demo"], "usage: tkctl join node CLUSTER NODE"),
        (["delete", "node", "demo"], "usage: tkctl delete node CLUSTER NODE [--yes]"),
        (["add", "node", "nope", "--role", "worker"], "cluster nope not found under"),
    ],
)
def test_node_verb_usage_errors(
    capsys: pytest.CaptureFixture[str], argv: list[str], message: str
) -> None:
    rc, out = run(capsys, *argv)
    assert rc != 0 and message in out, out


def test_add_node_refuses_a_cluster_still_creating(
    capsys: pytest.CaptureFixture[str], data_dir: Path
) -> None:
    from tests.fixtures import ready_host
    from tk8s import model
    from tk8s.host import FakeHost

    c = ready_host(FakeHost(), data_dir)  # resolve() leaves status.phase at Creating
    state = data_dir / "clusters" / "demo"
    state.mkdir(parents=True)
    (state / "cluster.yaml").write_text(model.dumps(c))
    rc, out = run(capsys, "add", "node", "demo", "--role", "worker")
    assert rc == 1 and "cluster demo is not fully created (tkctl get clusters)" in out


def test_node_verbs_need_a_running_cluster(
    capsys: pytest.CaptureFixture[str], data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.fixtures import ready_host
    from tk8s import model, verbs
    from tk8s.host import FakeHost

    host = FakeHost()
    monkeypatch.setattr(verbs, "make_context", lambda **kw: fake_context(host, **kw))
    c = ready_host(host, data_dir)
    assert c.status is not None
    ready = c.model_copy(update={"status": c.status.model_copy(update={"phase": "Ready"})})
    state = data_dir / "clusters" / "demo"
    state.mkdir(parents=True)
    (state / "cluster.yaml").write_text(model.dumps(ready))
    host.active.discard("demo.target")  # Stopped
    for argv in (
        ["add", "node", "demo", "--role", "worker"],
        ["join", "node", "demo", "demo-worker-2"],
        ["delete", "node", "demo", "demo-worker-2", "--yes"],
    ):
        rc, out = run(capsys, *argv)
        assert rc == 1 and "cluster demo is not running (tkctl start cluster demo)" in out, argv


def test_delete_node_lists_its_phases_and_accepts_short_names(
    capsys: pytest.CaptureFixture[str], data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rc, out = run(capsys, "delete", "node", "--list-phases")
    assert (
        rc == 0
        and out.splitlines()[0].startswith("delete")
        and "  drain" in out
        and "  entry" in out
    )


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["join", "node", "demo", "../x"], "invalid node name '../x'"),
        (
            ["delete", "node", "demo", "Demo-control-plane-1", "--yes"],
            "invalid node name 'Demo-control-plane-1'",
        ),
        (["join", "node", "demo", "demo-worker-1/x"], "invalid node name"),
    ],
)
def test_node_names_are_validated_before_anything_runs(
    capsys: pytest.CaptureFixture[str], argv: list[str], message: str
) -> None:
    rc, out = run(capsys, *argv)
    assert rc != 0 and message in out, out


def test_a_closed_pipe_ends_quietly(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`tkctl version | head -1`: the reader goes away, tkctl must not print a traceback."""
    from tk8s import cli

    def boom(args: list[str]) -> int:
        raise BrokenPipeError

    monkeypatch.setattr(cli, "_main", boom)
    assert main(["version"]) == 0
    assert capsys.readouterr().err == ""


def test_ctrl_c_is_one_line_and_130(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tk8s import cli

    def boom(args: list[str]) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_main", boom)
    assert main(["create", "cluster"]) == 130
    assert capsys.readouterr().err == "tkctl: interrupted\n"


# ---- --routers and --preset


def test_preset_ha_expands_and_prints_the_flags(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = run(capsys, "create", "cluster", "demo", "--preset", "ha", "--dry-run")
    assert rc == 0
    assert "  preset ha: --control-planes 3 --workers 3 --apiserver-lb bgp --routers 2\n" in out
    assert "  cluster demo: 3 control planes + 3 workers," in out
    assert "    apiserver_lb: bgp\n    routers: 2\n" in out


def test_preset_lab_is_todays_default(capsys: pytest.CaptureFixture[str]) -> None:
    _, plain = run(capsys, "create", "cluster", "--dry-run")
    _, lab = run(capsys, "create", "cluster", "--preset", "lab", "--dry-run")
    line = "  preset lab: --control-planes 1 --workers 2 --apiserver-lb proxy --routers 1\n"
    assert line in lab and lab.replace(line, "") == plain


@pytest.mark.parametrize(
    ("extra", "flag"),
    [
        (["--workers", "1"], "--workers"),
        (["--control-planes", "3"], "--control-planes"),
        (["--apiserver-lb=bgp"], "--apiserver-lb"),
        (["--routers", "2"], "--routers"),
        (["--no-join"], "--no-join"),
        (["-f", "x.yaml"], "-f"),
    ],
)
def test_preset_refuses_a_topology_flag_even_with_the_same_value(
    capsys: pytest.CaptureFixture[str], extra: list[str], flag: str
) -> None:
    rc, out = run(capsys, "create", "cluster", "demo", "--preset", "ha", *extra, "--dry-run")
    assert rc == 1
    assert f"--preset ha cannot be combined with {flag}; use the expanded flags instead" in out


def test_routers_flag_reaches_cluster_yaml(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = run(capsys, "create", "cluster", "demo", "--routers", "2", "--dry-run")
    assert rc == 0 and "    apiserver_lb: proxy\n    routers: 2\n" in out


def test_preset_cannot_be_bypassed_by_an_abbreviated_or_glued_flag(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """argparse would accept --work for --workers and -fx.yaml for -f x.yaml; neither may slip
    past the no-mixing rule (the first is refused outright, the second is seen as -f)."""
    rc, out = run(capsys, "create", "cluster", "demo", "--preset", "ha", "--work", "5", "--dry-run")
    assert rc == 2 and "unrecognized arguments: --work 5" in out
    rc, out = run(capsys, "create", "cluster", "demo", "--preset", "ha", "-fx.yaml", "--dry-run")
    assert rc == 1 and "--preset ha cannot be combined with -f" in out


# ---- --hosts and --ip-range


def register(data_dir: Path, *hosts: str, ranges: str = "") -> None:
    """hosts.yaml as tkctl add host and add iprange write it; each host is name=ssh."""
    from tk8s import model

    reg = model.Registry(
        hosts=[model.UserHost(name=h.split("=")[0], ssh=h.split("=")[1]) for h in hosts],
        ip_ranges=ranges.split() if ranges else [],
    )
    (data_dir / "hosts.yaml").write_text(model.dumps_registry(reg))


def test_multi_host_is_every_registered_host_and_its_addresses_are_allocated(
    capsys: pytest.CaptureFixture[str], data_dir: Path
) -> None:
    register(data_dir, "b=tux@h", "a=local", "c=h3", ranges="192.168.1.64-99")
    create = ("create", "cluster", "demo", "--workers", "1", "--dry-run")
    rc, out = run(capsys, *create, "--multi-host")
    # registration order, not the alphabet; 1 router + shim + 2 nodes + 4 spare + 6
    assert rc == 0 and "placement: demo-control-plane-1 b, demo-worker-1 a" in out
    assert "    range: 192.168.1.64-192.168.1.77\n" in out
    rc, out = run(capsys, *create, "--hosts", "c,b")  # some of them; no operator, so no shim
    assert rc == 0 and "placement: demo-control-plane-1 c, demo-worker-1 b" in out
    assert "    range: 192.168.1.64-192.168.1.76\n" in out
    # the driver reaches the plan without --ip-range, and its pool is exactly six
    rc, out = run(capsys, *create, "--multi-host", "--network-driver", "bridge")
    assert rc == 0 and "driver: bridge" in out
    assert "    range: 192.168.1.64-192.168.1.69\n" in out
    rc, out = run(capsys, *create, "--multi-host", "--ip-range", "192.168.1.200-220")
    assert rc == 0 and "    range: 192.168.1.200-192.168.1.220\n" in out


def test_allocation_passes_over_other_clusters_and_a_resume_keeps_its_own(
    capsys: pytest.CaptureFixture[str], data_dir: Path
) -> None:
    from tests.fixtures import MULTI_YAML
    from tk8s import model, registry, verbs
    from tk8s.paths import Paths

    register(
        data_dir, "a=local", "b=tux@192.168.1.231", "c=192.168.1.232", ranges="192.168.1.64-120"
    )
    (data_dir / "clusters" / "demo").mkdir(parents=True)
    (data_dir / "clusters" / "demo" / "cluster.yaml").write_text(
        MULTI_YAML
    )  # holds .64-.70, .80-.89
    (data_dir / "clusters" / "broken").mkdir()
    (data_dir / "clusters" / "broken" / "cluster.yaml").write_text("spec: {network: {range: x}}")
    rc, out = run(capsys, "create", "cluster", "two", "--multi-host", "--dry-run")
    assert rc == 0 and "    range: 192.168.1.71-192.168.1.79,192.168.1.90-192.168.1.95\n" in out
    existing = model.load_text(MULTI_YAML)
    user = model.UserCluster(
        metadata=model.Metadata(name="demo"),
        spec=model.UserSpec(
            nodes=[model.NodeGroup(role="control-plane")],
            hosts=[model.UserHost(name="a")],
            network=model.UserNetwork(),
        ),
    )
    ctx = verbs.make_context(dry_run=True)
    reg = registry.load(Paths.from_env(verbs.HOME))
    again = verbs.with_range(ctx, user, reg, existing, None)
    assert again.spec.network is not None
    assert again.spec.network.range == existing.spec.network.range


def test_dry_run_multi_host_prints_hosts_placement_and_remote_files(
    capsys: pytest.CaptureFixture[str], data_dir: Path
) -> None:
    register(data_dir, "a=local", "b=tux@192.168.1.231", "c=192.168.1.232")
    rc, out = run(
        capsys,
        "create",
        "cluster",
        "demo",
        "--control-planes",
        "3",
        "--hosts",
        "a,b,c",
        "--ip-range",
        "192.168.1.64-70,192.168.1.80-89",
        "--dry-run",
    )
    assert rc == 0
    assert "  host a: eth0 (this host, shim 192.168.1.65)\n" in out  # one router: no router-1/-2
    assert "  host b: eth0\n" in out
    assert (
        "  placement: demo-control-plane-1 a, demo-control-plane-2 b, demo-control-plane-3 c" in out
    )
    assert "  routers: demo-router a\n" in out
    assert "warning" not in out
    assert "    range: 192.168.1.64-192.168.1.70,192.168.1.80-192.168.1.89\n" in out
    assert "  operator: dry-run\n" in out
    assert (
        "# ---- tux@192.168.1.231:/etc/containers/systemd/demo/demo-control-plane-2.container"
        in out
    )


def test_dry_run_warns_when_one_host_holds_most_control_planes(
    capsys: pytest.CaptureFixture[str], data_dir: Path
) -> None:
    register(data_dir, "a=local", "b=h")
    rc, out = run(
        capsys,
        "create",
        "cluster",
        "--control-planes",
        "3",
        "--hosts",
        "a,b",
        "--ip-range",
        "192.168.1.64-192.168.1.95",
        "--dry-run",
    )
    assert rc == 0
    assert "  warning: host a holds 2 of 3 control planes; losing it stops the apiserver" in out


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["--ip-range", "192.168.1.64-192.168.1.95"], "--ip-range needs --multi-host or --hosts"),
        (["--hosts", "a,b"], "no LAN addresses are registered for clusters; tkctl add iprange"),
        (["--hosts", "a,b", "--multi-host"], "give one"),
        (["--hosts", ","], "--hosts needs at least one registered host"),
        (["--multi-host", "-f", "c.yaml"], "-f cannot be combined with"),
        (["--hosts", "a,b", "--ip-range", "x", "-f", "c.yaml"], "-f cannot be combined with"),
        (["--hosts", "a,d"], "host d is not registered (registered: a, b); tkctl add host d"),
        (["--hosts", "a,c=tux@h"], "register it once: tkctl add host c tux@h"),
    ],
)
def test_hosts_flag_mistakes_are_usage_errors(
    capsys: pytest.CaptureFixture[str], data_dir: Path, argv: list[str], message: str
) -> None:
    register(data_dir, "a=local", "b=h")
    rc, out = run(capsys, "create", "cluster", *argv, "--dry-run")
    assert rc == 1 and message in out


def test_delete_cluster_on_a_copy_host_refuses_and_keeps_everything(
    capsys: pytest.CaptureFixture[str], data_dir: Path
) -> None:
    """A copy of cluster.yaml names its operator; this host is not it (status.operator is op)."""
    from tests.fixtures import MULTI_YAML

    state = data_dir / "clusters" / "demo"
    state.mkdir(parents=True)
    (state / "cluster.yaml").write_text(MULTI_YAML)
    rc, out = run(capsys, "delete", "cluster", "demo", "--yes")
    assert rc == 1 and "cluster demo is managed from op; run tkctl there" in out
    assert (state / "cluster.yaml").exists()


def test_a_malformed_ip_range_is_a_usage_error_not_a_traceback(
    capsys: pytest.CaptureFixture[str], data_dir: Path
) -> None:
    register(data_dir, "a=local", "b=h")
    argv = ["--hosts", "a,b", "--ip-range", "192.168.1.70-79,x", "--dry-run"]
    rc, out = run(capsys, "create", "cluster", *argv)
    assert rc == 1 and "invalid --ip-range '192.168.1.70-79,x'" in out
    assert "Traceback" not in out


def test_connect_cluster_verb(
    capsys: pytest.CaptureFixture[str], data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tk8s import verbs
    from tk8s.host import FakeHost
    from tk8s.mesh import ops

    host = FakeHost()
    monkeypatch.setattr(verbs, "make_context", lambda **kw: fake_context(host, **kw))
    for args in (("connect", "cluster"), ("connect", "cluster", "demo")):
        rc, out = run(capsys, *args)
        assert rc == 1 and "usage: tkctl connect cluster A B [C...]" in out
    rc, out = run(capsys, "connect", "cluster", "demo", "demo")
    assert rc == 1 and "cluster demo is listed twice" in out
    rc, out = run(capsys, "connect", "cluster", "demo", "nope")
    assert rc == 1 and f"cluster demo not found under {data_dir}/clusters" in out
    called: list[list[str]] = []
    monkeypatch.setattr(ops, "connect", lambda ctxs: called.append([c.cluster_name for c in ctxs]))
    for name, index in (("demo", 0), ("other", 1)):
        state = data_dir / "clusters" / name
        state.mkdir(parents=True)
        text = TAKEN.replace("taken", name).replace("index: 0", f"index: {index}")
        text = text.replace("172.22.0.", f"172.22.{index}.")
        (state / "cluster.yaml").write_text(text)
    rc, out = run(capsys, "connect", "cluster", "other", "demo")
    assert rc == 0 and called == [["demo", "other"]]  # members() sorts by name
    rc, out = run(capsys, "--help")
    assert "tkctl connect cluster A B [C...]" in out and "tkctl disconnect cluster A B" in out


def test_disconnect_cluster_verb(
    capsys: pytest.CaptureFixture[str], data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tk8s import verbs
    from tk8s.host import FakeHost
    from tk8s.mesh import ops

    host = FakeHost()
    monkeypatch.setattr(verbs, "make_context", lambda **kw: fake_context(host, **kw))
    for args in (("disconnect", "cluster"), ("disconnect", "cluster", "demo")):
        rc, out = run(capsys, *args)
        assert rc == 1 and "usage: tkctl disconnect cluster A B" in out
    rc, out = run(capsys, "disconnect", "cluster", "demo", "demo")
    assert rc == 1 and "cluster demo is listed twice" in out
    called: list[tuple[str, str | None, str]] = []

    def fake(ctx: object, peer: object, name: str) -> None:
        called.append((ctx.cluster_name, peer.cluster_name if peer else None, name))  # type: ignore[attr-defined]

    monkeypatch.setattr(ops, "disconnect", fake)
    for name, index in (("demo", 0), ("other", 1)):
        state = data_dir / "clusters" / name
        state.mkdir(parents=True)
        text = TAKEN.replace("taken", name).replace("index: 0", f"index: {index}")
        (state / "cluster.yaml").write_text(text.replace("172.22.0.", f"172.22.{index}."))
    rc, out = run(capsys, "disconnect", "cluster", "demo", "other")
    assert rc == 1 and "clusters demo and other are not connected (tkctl get clusters)" in out
    text = (data_dir / "clusters" / "demo" / "cluster.yaml").read_text()
    (data_dir / "clusters" / "demo" / "cluster.yaml").write_text(
        text.replace("tk8s: test}", "tk8s: test, mesh: [other]}")
    )
    rc, out = run(capsys, "disconnect", "cluster", "demo", "other")
    assert rc == 0 and called == [("demo", "other", "other")]
    rc, out = run(capsys, "disconnect", "cluster", "demo", "nope")  # never connected: refused
    assert rc == 1 and "clusters demo and nope are not connected (tkctl get clusters)" in out
    text = (data_dir / "clusters" / "demo" / "cluster.yaml").read_text()
    (data_dir / "clusters" / "demo" / "cluster.yaml").write_text(
        text.replace("mesh: [other]", "mesh: [nope, other]")
    )
    rc, out = run(capsys, "disconnect", "cluster", "demo", "nope")  # recorded, file gone
    assert rc == 0 and called[-1] == ("demo", None, "nope")


def test_verbose_adds_the_command_lines_and_quiet_is_gone(
    capsys: pytest.CaptureFixture[str], data_dir: Path
) -> None:
    rc, out = run(capsys, "create", "cluster", "demo", "--dry-run")
    assert rc == 0 and "[units]" in out and "  $ " not in out
    for argv in (
        ["create", "cluster", "demo", "--dry-run", "-v"],
        ["--verbose", "get", "clusters"],
    ):
        assert run(capsys, *argv)[0] == 0  # accepted anywhere on the line
    for verbose in (False, True):
        verbs.make_context(dry_run=True, verbose=verbose).host.run(["true"])
        assert ("  $ true" in capsys.readouterr().out) is verbose
    rc, out = run(capsys, "create", "cluster", "demo", "--dry-run", "--quiet")
    assert rc != 0 and "unrecognized arguments: --quiet" in out
    rc, out = run(capsys, "--help")
    assert "-v, --verbose" in out and "--quiet" not in out


def test_driver_flag_needs_hosts_and_reaches_the_plan(
    capsys: pytest.CaptureFixture[str], data_dir: Path
) -> None:
    rc, out = run(capsys, "create", "cluster", "demo", "--network-driver", "bridge", "--dry-run")
    assert rc == 1 and "--network-driver needs --multi-host or --hosts" in out
    rc, out = run(capsys, "create", "cluster", "demo", "--network-driver", "ipvlan", "--dry-run")
    assert rc != 0 and "invalid choice" in out
    rc, out = run(capsys, "--help")
    assert "--network-driver macvlan|bridge" in out


def test_cilium_set_flag_lands_in_cluster_yaml_and_overrides_the_file(
    capsys: pytest.CaptureFixture[str], data_dir: Path
) -> None:
    f = data_dir / "c.yaml"
    f.write_text(
        "metadata: {name: fromfile}\nspec:\n  cilium_values: {debug.enabled: true, "
        "operator.replicas: 1}\n  nodes: [{role: control-plane}]\n"
    )
    rc, out = run(
        capsys, "create", "cluster", "-f", str(f), "--cilium-set", "debug.enabled=false",
        "--cilium-set", "x.y=1.20", "--dry-run",
    )  # fmt: skip
    assert rc == 0, out
    assert (
        "  cilium_values:\n    debug.enabled: false\n    operator.replicas: 1\n    x.y: '1.20'\n"
        in out
    )
    rc, out = run(capsys, "create", "cluster", "-f", str(f), "--dry-run")
    assert rc == 0 and "    debug.enabled: true\n    operator.replicas: 1\n" in out


def test_cilium_set_without_a_file_and_its_usage_errors(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out = run(capsys, "create", "cluster", "--cilium-set", "debug.enabled=true", "--dry-run")
    assert rc == 0 and "  cilium_values:\n    debug.enabled: true\n" in out
    rc, out = run(capsys, "create", "cluster", "--dry-run")
    assert rc == 0 and "cilium_values" not in out
    rc, out = run(capsys, "create", "cluster", "--cilium-set", "novalue", "--dry-run")
    assert rc == 1 and "--cilium-set wants KEY=VALUE, got 'novalue'" in out
    rc, out = run(capsys, "create", "cluster", "--cilium-set", "routingMode=tunnel", "--dry-run")
    assert rc == 1 and "spec.cilium_values: tkctl manages routingMode" in out
    rc, out = run(capsys, "create", "cluster", "--cilium-set", "a[0].b=1", "--dry-run")
    assert rc == 1 and "Traceback" not in out and "--cilium-set key 'a[0].b' is not a dotted" in out


def test_kubeadm_config_flag_lands_in_cluster_yaml_and_merges_over_the_file(
    capsys: pytest.CaptureFixture[str], data_dir: Path
) -> None:
    f = data_dir / "c.yaml"
    f.write_text(
        "metadata: {name: fromfile}\nspec:\n  nodes: [{role: control-plane}]\n"
        "  kubeadm_config:\n    KubeletConfiguration: {maxPods: 100, serializeImagePulls: false}\n"
    )
    k = data_dir / "k.yaml"
    k.write_text(
        "apiVersion: kubeadm.k8s.io/v1beta4\nkind: InitConfiguration\n"
        "timeouts: {kubernetesAPICall: 10m0s}\n---\nkind: KubeletConfiguration\nmaxPods: 200\n"
    )
    rc, out = run(
        capsys, "create", "cluster", "-f", str(f), "--kubeadm-config", str(k), "--dry-run"
    )
    assert rc == 0, out
    assert "  kubeadm_config:\n" in out
    assert "      maxPods: 200\n      serializeImagePulls: false\n" in out
    assert "kubernetesAPICall: 10m0s" in out
    assert "maxPods: 200" in out.split("init-config.yaml", 1)[1]  # merged into the init config


def test_kubeadm_config_flag_usage_errors(
    capsys: pytest.CaptureFixture[str], data_dir: Path
) -> None:
    rc, out = run(capsys, "create", "cluster", "--kubeadm-config", "/nope.yaml", "--dry-run")
    assert rc == 1 and "--kubeadm-config: file not found: /nope.yaml" in out
    k = data_dir / "k.yaml"
    k.write_text("kind: JoinConfiguration\n")
    rc, out = run(capsys, "create", "cluster", "--kubeadm-config", str(k), "--dry-run")
    assert rc == 1 and "Traceback" not in out and "JoinConfiguration" in out
    k.write_text("kind: KubeletConfiguration\ncgroupDriver: cgroupfs\n")
    rc, out = run(capsys, "create", "cluster", "--kubeadm-config", str(k), "--dry-run")
    assert rc == 1 and "tkctl manages KubeletConfiguration.cgroupDriver" in out


def test_kubeadm_config_flag_over_a_file_is_still_checked(
    capsys: pytest.CaptureFixture[str], data_dir: Path
) -> None:
    f = data_dir / "c.yaml"
    f.write_text("metadata: {name: fromfile}\nspec:\n  nodes: [{role: control-plane}]\n")
    k = data_dir / "k.yaml"
    k.write_text("kind: ClusterConfiguration\napiServer: null\n")
    rc, out = run(
        capsys, "create", "cluster", "-f", str(f), "--kubeadm-config", str(k), "--dry-run"
    )
    assert rc == 1 and "tkctl manages ClusterConfiguration.apiServer;" in out


@pytest.mark.parametrize("value", ["0", "-1", "abc", "inf", "nan"])
def test_a_bad_wait_scale_is_a_usage_error(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("TK_WAIT_SCALE", value)
    rc, out = run(capsys, "create", "cluster", "--dry-run")
    assert rc == 1 and "Traceback" not in out
    assert f"TK_WAIT_SCALE must be a positive number, got {value!r}" in out


def test_wait_scale_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    from tk8s import verbs

    assert verbs.make_context().options.wait_scale == 1
    monkeypatch.setenv("TK_WAIT_SCALE", "2.5")
    assert verbs.make_context().options.wait_scale == 2.5


def test_a_failed_create_says_a_rerun_resumes(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tk8s import phases
    from tk8s.phases import WaitTimeout

    def boom(self: object, ctx: object) -> None:
        raise WaitTimeout("[cni/install] cilium did not become ready within 10 minutes")

    monkeypatch.setattr(phases.Runner, "run", boom)
    rc, out = run(capsys, "create", "cluster", "--dry-run")
    assert rc == 1
    assert "cilium did not become ready within 10 minutes\n" in out
    assert (
        "rerun the same command to resume from this phase; on a slow machine, TK_WAIT_SCALE=3 "
        "gives every wait three times as long" in out
    )


def test_resume_hint_names_the_phase_that_failed() -> None:
    from tk8s.verbs import resume_hint

    assert resume_hint("cni/install", dry_run=False) == (
        "failed at [cni/install]; rerun the same command to resume from there "
        "(finished phases are skipped)"
    )
    # preflight and plan build nothing yet, a dry run builds nothing at all, and a failure
    # outside every phase (an unknown --phase) has nothing to resume
    for at, dry in (("preflight", False), ("plan", False), ("cni/install", True), (None, False)):
        assert resume_hint(at, dry_run=dry) is None
    assert resume_hint("kubeadm/join", dry_run=False, interrupted=True) == (
        "interrupted in [kubeadm/join]; rerun the same command to resume from there "
        "(finished phases are skipped)"
    )


def test_a_failure_in_a_phase_ends_with_the_resume_hint(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tk8s import phases, verbs
    from tk8s.phases import PhaseFailed

    def boom(self: phases.Runner, ctx: object) -> None:
        self.failed_at = "addons/metrics-server"
        raise PhaseFailed("[addons/metrics-server] failed: kubectl apply exited 1: refused")

    monkeypatch.setattr(phases.Runner, "run", boom)
    monkeypatch.setattr(
        verbs, "resume_hint", lambda at, dry_run, interrupted=False: f"hint for {at}"
    )
    rc, out = run(capsys, "create", "cluster", "--dry-run")
    assert rc == 1
    assert out.endswith("exited 1: refused\nhint for addons/metrics-server\n")


def test_a_preflight_failure_gets_no_rerun_hint(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A preflight refusal fails the same way on a rerun."""
    from tk8s import phases
    from tk8s.phases import PhaseFailed

    def boom(self: phases.Runner, ctx: object) -> None:
        self.failed_at = "preflight"
        raise PhaseFailed("[preflight] node needs 8 CPUs, the host has 4")

    monkeypatch.setattr(phases.Runner, "run", boom)
    rc, out = run(capsys, "create", "cluster", "--dry-run")
    assert rc == 1 and "the host has 4" in out
    assert "rerun" not in out and "TK_WAIT_SCALE" not in out


def test_a_wait_timeout_prints_its_own_hint_only(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tk8s import phases, verbs
    from tk8s.phases import WaitTimeout

    def boom(self: phases.Runner, ctx: object) -> None:
        self.failed_at = "cni/install"
        raise WaitTimeout("[cni/install] cilium did not become ready within 10 minutes")

    monkeypatch.setattr(phases.Runner, "run", boom)
    monkeypatch.setattr(verbs, "resume_hint", lambda at, dry_run, interrupted=False: "OTHER")
    rc, out = run(capsys, "create", "cluster", "--dry-run")
    assert rc == 1 and "TK_WAIT_SCALE=3" in out and "OTHER" not in out


def test_ran_but_not_done_gets_no_rerun_hint(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A phase that ran and still is not done is a bug: a rerun does the same."""
    from tk8s import phases, verbs
    from tk8s.phases import NotDone

    def boom(self: phases.Runner, ctx: object) -> None:
        self.failed_at = "units"
        raise NotDone("[units] ran but is not done")

    monkeypatch.setattr(phases.Runner, "run", boom)
    monkeypatch.setattr(verbs, "resume_hint", lambda at, dry_run, interrupted=False: "HINT")
    rc, out = run(capsys, "create", "cluster", "--dry-run")
    assert rc == 1 and "HINT" not in out


def test_an_interrupted_create_says_a_rerun_resumes(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tk8s import phases, verbs

    def boom(self: phases.Runner, ctx: object) -> None:
        self.failed_at = "images"
        raise KeyboardInterrupt

    monkeypatch.setattr(phases.Runner, "run", boom)
    monkeypatch.setattr(
        verbs, "resume_hint", lambda at, dry_run, interrupted=False: f"{interrupted} {at}"
    )
    rc, out = run(capsys, "create", "cluster", "--dry-run")
    assert rc == 130 and out.endswith("tkctl: interrupted\nTrue images\n")


# ---- --help after a verb


def test_help_after_a_verb_is_that_command_only(capsys: pytest.CaptureFixture[str]) -> None:
    for argv in (["create", "cluster", "--help"], ["create", "-h"]):
        rc, out = run(capsys, *argv)
        assert rc == 0 and "--apiserver-lb proxy|bgp" in out and "--dry-run" in out
        assert "delete cluster" not in out and "TK_DATA_DIR" not in out
    rc, out = run(capsys, "add", "node", "demo", "--help")
    assert rc == 0 and out.startswith("Usage:\n  tkctl add node CLUSTER") and "[--no-join]" in out
    rc, out = run(capsys, "delete", "node", "--help")
    assert rc == 0 and "delete node" in out and "delete cluster" not in out
    rc, out = run(capsys, "delete", "--help")
    assert rc == 0 and "delete node" in out and "delete cluster" in out


def test_help_names_every_create_flag(capsys: pytest.CaptureFixture[str]) -> None:
    p = argparse.ArgumentParser(add_help=False)
    add_create_flags(p)
    _, out = run(capsys, "--help")
    for action in p._actions:
        for flag in action.option_strings:
            assert re.search(rf"(?m)^  (tkctl .*)?{re.escape(flag)}\b", out), flag


@pytest.mark.parametrize(("verb", "noun"), [(v, n) for v, ns in NOUNS.items() for n in sorted(ns)])
def test_nouns_are_taken_in_the_singular_and_the_plural(
    capsys: pytest.CaptureFixture[str], verb: str, noun: str
) -> None:
    other = noun.removesuffix("s") if noun.endswith("s") else f"{noun}s"
    want = run(capsys, verb, noun, "--help")
    assert want[0] == 0 and f"tkctl {verb} {noun}" in want[1]
    assert run(capsys, verb, other, "--help") == want


def test_the_other_number_runs_the_command(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(capsys, "get", "cluster") == run(capsys, "get", "clusters")
    assert run(capsys, "create", "clusters", "--dry-run") == run(
        capsys, "create", "cluster", "--dry-run"
    )
    rc, out = run(capsys, "delete", "nodes", "demo")
    assert rc == 1 and "usage: tkctl delete node CLUSTER NODE" in out
    rc, out = run(capsys, "get", "nodes")  # not a resource of get, in either number
    assert rc == 1 and "usage: tkctl get clusters" in out
