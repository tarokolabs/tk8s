import time
from pathlib import Path

import pytest

from tests.fixtures import make_ctx as fixture_ctx
from tk8s.host import FakeHost, Result
from tk8s.phases import (
    Context,
    Phase,
    PhaseFailed,
    Runner,
    confirm,
    duration,
    poll_until,
    rounds_for,
    scaled,
    tree,
    wait_for,
)

HOME = Path(__file__).resolve().parents[1]


def make_ctx(tmp_path: Path, **opts: bool) -> tuple[Context, FakeHost]:
    host = FakeHost()
    ctx = fixture_ctx(host, tmp_path, user=None)
    for k, v in opts.items():
        setattr(ctx.options, k, v)
    return ctx, host


def counter_phase(name: str, needed_runs: int) -> tuple[Phase, dict[str, int]]:
    """done() after needed_runs calls of run()."""
    state = {"runs": 0}

    def done(ctx: Context) -> bool:
        return state["runs"] >= needed_runs

    def run(ctx: Context) -> None:
        state["runs"] += 1

    return Phase(name, f"do {name}", done, run), state


def test_done_phases_are_skipped_and_the_rest_run_in_order(tmp_path: Path) -> None:
    ctx, host = make_ctx(tmp_path)
    a, sa = counter_phase("a", 0)  # already done
    b, sb = counter_phase("b", 1)
    Runner([a, b]).run(ctx)
    assert (sa["runs"], sb["runs"]) == (0, 1)
    assert host.lines == ["[a] already done", "[b] do b"]


def test_ran_but_not_done_is_a_bug_not_a_retry(tmp_path: Path) -> None:
    ctx, _ = make_ctx(tmp_path)
    p, s = counter_phase("p", 2)
    with pytest.raises(PhaseFailed, match=r"\[p\] ran but is not done"):
        Runner([p]).run(ctx)
    assert s["runs"] == 1


def test_only_and_skip_select_leaves_and_subtrees(tmp_path: Path) -> None:
    ctx, host = make_ctx(tmp_path)
    r1, _ = counter_phase("render", 1)
    i1, _ = counter_phase("init", 1)
    kube = Phase("kubeadm", "kubeadm", lambda c: False, lambda c: None, children=(r1, i1))
    other, _ = counter_phase("other", 1)
    Runner([kube, other], only="kubeadm/init").run(ctx)
    assert host.lines == ["[kubeadm/init] do init"]
    host.lines.clear()
    Runner([kube, other], skip={"kubeadm"}).run(ctx)
    assert host.lines == ["[kubeadm/render] skipped", "[kubeadm/init] skipped", "[other] do other"]
    with pytest.raises(
        PhaseFailed, match="unknown phase 'nope'; phases: kubeadm/render, kubeadm/init, other"
    ):
        Runner([kube, other], only="nope").run(ctx)


def test_host_failure_becomes_a_phase_failure_with_rerun_hint(tmp_path: Path) -> None:
    ctx, host = make_ctx(tmp_path)
    host.responses[("podman", "pull")] = Result(125, "", "manifest unknown")

    def pull(c: Context) -> None:
        c.host.run(["podman", "pull", "i"])

    boom = Phase("x", "x", lambda c: False, pull)
    with pytest.raises(PhaseFailed) as e:
        Runner([boom]).run(ctx)
    assert "[x] failed: podman pull i exited 125: manifest unknown" in str(e.value)


def test_the_runner_remembers_which_phase_failed(tmp_path: Path) -> None:
    ctx, _ = make_ctx(tmp_path)
    a, _ = counter_phase("a", 1)

    def fail(c: Context) -> None:
        raise ValueError("cilium install exited 1")

    b = Phase("b", "b", lambda c: False, fail)
    runner = Runner([a, b])
    with pytest.raises(ValueError):
        runner.run(ctx)
    assert runner.failed_at == "b"
    ok = Runner([a])
    ok.run(ctx)
    assert ok.failed_at is None


def test_an_interrupt_is_recorded_too_and_a_skipped_or_done_phase_is_not(tmp_path: Path) -> None:
    ctx, _ = make_ctx(tmp_path)
    done, _ = counter_phase("done", 0)
    skipped, _ = counter_phase("skipped", 1)

    def stop(c: Context) -> None:
        raise KeyboardInterrupt

    c = Phase("c", "c", lambda c: False, stop)
    runner = Runner([done, skipped, c], skip={"skipped"})
    with pytest.raises(KeyboardInterrupt):
        runner.run(ctx)
    assert runner.failed_at == "c"


def test_ran_but_not_done_is_its_own_failure(tmp_path: Path) -> None:
    from tk8s.phases import NotDone

    ctx, _ = make_ctx(tmp_path)
    p, _ = counter_phase("p", 2)
    with pytest.raises(NotDone):
        Runner([p]).run(ctx)


def test_tree_lists_children_indented(tmp_path: Path) -> None:
    r1, _ = counter_phase("render", 1)
    kube = Phase("kubeadm", "init and join", lambda c: False, lambda c: None, children=(r1,))
    assert tree([kube]) == ["kubeadm            init and join", "  render             do render"]


def test_dry_run_never_checks_done_after_run(tmp_path: Path) -> None:
    ctx, host = make_ctx(tmp_path, dry_run=True)
    p, s = counter_phase("p", 99)  # would never be done
    Runner([p]).run(ctx)
    assert s["runs"] == 1 and host.lines == ["[p] do p", ""]


def test_completed_phases_are_recorded_in_cluster_yaml_through_the_host(ctx: Context) -> None:
    from tk8s import model

    host = ctx.host
    assert isinstance(host, FakeHost)
    host.files[ctx.state_dir / "cluster.yaml"] = model.dumps(ctx.require_cluster())  # plan ran
    p, _ = counter_phase("p", 1)
    Runner([p]).run(ctx)
    saved = model.load_text(host.files[ctx.state_dir / "cluster.yaml"])
    assert saved.status is not None and "p" in saved.status.completed


def test_a_phase_without_completion_state_runs_every_time(tmp_path: Path) -> None:
    ctx, host = make_ctx(tmp_path)
    runs = {"n": 0}

    def run(c: Context) -> None:
        runs["n"] += 1

    always = Phase("preflight", "check the host", None, run)
    Runner([always]).run(ctx)
    Runner([always]).run(ctx)
    assert runs["n"] == 2 and host.lines == ["[preflight] check the host"] * 2


def test_a_done_check_that_hits_the_host_fails_the_phase_not_the_program(tmp_path: Path) -> None:
    ctx, host = make_ctx(tmp_path)
    host.responses[("podman", "build")] = Result(1, "", "build broke")

    def done(c: Context) -> bool:
        c.host.run(["podman", "build", "x"])
        return True

    p = Phase("images", "x", done, lambda c: None)
    with pytest.raises(PhaseFailed, match=r"\[images\] failed: podman build x exited 1"):
        Runner([p]).run(ctx)


def test_nothing_is_recorded_before_plan_wrote_cluster_yaml(ctx: Context) -> None:
    """preflight completes before plan; recording it would create cluster.yaml early and make
    plan look already done."""
    from tk8s import model

    host = ctx.host
    assert isinstance(host, FakeHost)
    first = Phase("preflight", "check", None, lambda c: None)
    ran: list[str] = []

    def plan_run(c: Context) -> None:
        ran.append("plan")
        c.host.write(c.state_dir / "cluster.yaml", model.dumps(c.require_cluster()))

    plan = Phase("plan", "plan", lambda c: c.host.exists(c.state_dir / "cluster.yaml"), plan_run)
    Runner([first, plan]).run(ctx)
    assert ran == ["plan"] and host.lines == ["[preflight] check", "[plan] plan"]
    saved = model.load_text(host.files[ctx.state_dir / "cluster.yaml"])
    assert saved.status is not None and list(saved.status.completed) == ["plan"]


def test_record_false_leaves_status_completed_alone(ctx: Context, host: FakeHost) -> None:
    from tk8s import model

    c = ctx.require_cluster()
    host.files[ctx.state_dir / "cluster.yaml"] = model.dumps(c)
    phase, _ = counter_phase("x", 1)
    Runner([phase], record=False).run(ctx)
    saved = model.load_text(host.files[ctx.state_dir / "cluster.yaml"])
    assert saved.status is not None and "x" not in saved.status.completed
    again, _ = counter_phase("x", 1)  # a fresh phase: the first one is done now
    Runner([again]).run(ctx)  # the default still records
    saved = model.load_text(host.files[ctx.state_dir / "cluster.yaml"])
    assert saved.status is not None and "x" in saved.status.completed


def test_context_name_stands_in_for_a_missing_cluster(tmp_path: Path) -> None:
    ctx, _ = make_ctx(tmp_path)
    with pytest.raises(PhaseFailed):
        _ = ctx.state_dir
    ctx.name = "gone"
    assert ctx.cluster_name == "gone" and ctx.state_dir == tmp_path / "clusters" / "gone"


def test_only_accepts_a_leaf_name_as_well_as_the_full_path(tmp_path: Path) -> None:
    ctx, _ = make_ctx(tmp_path)
    a, sa = counter_phase("a", 1)
    b, sb = counter_phase("b", 1)
    parent = Phase("p", "parent", None, lambda c: None, children=(a, b))
    Runner([parent], only="b").run(ctx)
    assert (sa["runs"], sb["runs"]) == (0, 1)
    Runner([parent], only="p/a").run(ctx)
    assert (sa["runs"], sb["runs"]) == (1, 1)


def test_confirm_takes_y_refuses_the_rest_and_eof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, _ = make_ctx(tmp_path)
    answers = iter(["y", "n", ""])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    confirm(ctx, "Delete it? [y/N] ", PhaseFailed)
    with pytest.raises(PhaseFailed, match="aborted"):
        confirm(ctx, "Delete it? [y/N] ", PhaseFailed)
    with pytest.raises(PhaseFailed, match="aborted"):
        confirm(ctx, "Delete it? [y/N] ", PhaseFailed)

    def eof(prompt: str) -> str:
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)
    with pytest.raises(PhaseFailed, match="aborted"):
        confirm(ctx, "Delete it? [y/N] ", PhaseFailed)
    ctx.options.assume_yes = True
    confirm(ctx, "never asked", PhaseFailed)


def counted(probes: list[int]) -> bool:
    """A probe that never holds and counts its calls."""
    probes.append(1)
    return False


def test_wait_for_polls_until_the_limit_then_fails_with_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, _ = make_ctx(tmp_path)
    ctx.options.poll = 2.0
    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", slept.append)
    seen = iter([False, False, True])
    wait_for(ctx, lambda: next(seen), seconds=10, failure=lambda limit: "never")
    assert slept == [2.0, 2.0]  # no sleep after the probe that held
    probes: list[int] = []
    with pytest.raises(PhaseFailed, match="gave up within 6 s"):
        wait_for(
            ctx,
            lambda: counted(probes),
            seconds=6,
            failure=lambda limit: f"gave up within {limit}",
        )
    assert len(probes) == 3  # 6 s at the nominal 2 s apart
    assert poll_until(lambda: False, rounds=0, delay=0) is False


def test_the_limit_counts_rounds_at_the_nominal_interval(tmp_path: Path) -> None:
    """Tests poll with no sleep; the rounds stay what the limit means at 2 s (5 s slow)."""
    ctx, _ = make_ctx(tmp_path)
    assert rounds_for(ctx, 60) == 30
    assert rounds_for(ctx, 300, slow=True) == 60
    assert rounds_for(ctx, 30) == 15
    ctx.options.wait_scale = 3
    assert rounds_for(ctx, 60) == 90 and scaled(ctx, 120) == 360
    ctx.options.wait_scale = 0.01
    assert rounds_for(ctx, 60) == 1 and scaled(ctx, 60) == 1
    ctx.options.wait_scale = 1.1  # 180 x 1.1 is 198.00000000000003 in floats
    assert scaled(ctx, 180) == 198
    ctx.options.wait_scale = 2.2
    assert scaled(ctx, 180) == 396


def test_wait_scale_stretches_the_limit_and_the_message(tmp_path: Path) -> None:
    ctx, _ = make_ctx(tmp_path)
    ctx.options.wait_scale = 2
    probes: list[int] = []
    with pytest.raises(PhaseFailed, match="within 6 minutes"):
        wait_for(
            ctx,
            lambda: counted(probes),
            seconds=180,
            failure=lambda limit: f"within {limit}",
        )
    assert len(probes) == 180


def test_duration_reads_like_the_messages_always_did() -> None:
    assert duration(60) == "60 s"
    assert duration(90) == "90 s"
    assert duration(120) == "2 minutes"
    assert duration(180) == "3 minutes"
    assert duration(150) == "150 s"
    assert duration(600) == "10 minutes"


# ---- several hosts


def test_host_for_picks_the_hosts_entry_or_falls_back_to_the_operator(
    multi_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = multi_ctx
    assert ctx.host_for("demo-control-plane-2") is hosts["b"]
    assert ctx.host_for("demo-router-1") is hosts["a"] is ctx.host
    assert ctx.host_for("unknown") is ctx.host
    assert [n for n, _ in ctx.node_hosts()] == ["a", "b", "c"]
    assert [n for n, _ in ctx.remote_hosts()] == ["b", "c"]
    sub = ctx.on(hosts["c"])
    assert sub.host is hosts["c"] and sub.hosts is ctx.hosts and sub.cluster is ctx.cluster


def test_single_host_context_has_one_host_and_no_remotes(tmp_path: Path) -> None:
    ctx, host = make_ctx(tmp_path)
    assert ctx.host_for("anything") is host
    assert ctx.node_hosts() == [("", host)] and ctx.remote_hosts() == []


def test_save_cluster_writes_the_operator_and_every_remote_copy(
    multi_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = multi_ctx
    ctx.save_cluster(ctx.require_cluster())
    for h in hosts.values():
        assert "operator: op" in h.files[ctx.state_dir / "cluster.yaml"]
    assert [c.argv[0] for c in hosts["a"].calls] == ["write"]  # the operator wrote once


def test_single_host_save_cluster_writes_only_the_operator(tmp_path: Path) -> None:
    ctx, host = make_ctx(tmp_path)
    ctx.cluster = fixture_ctx(host, tmp_path).cluster
    ctx.save_cluster(ctx.require_cluster())
    assert [c.argv[0] for c in host.calls] == ["write"]


def test_runner_record_updates_every_copy(
    multi_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = multi_ctx
    ctx.save_cluster(ctx.require_cluster())
    Runner([Phase("x", "x", None, lambda ctx: None)]).run(ctx)
    for h in hosts.values():
        assert "  x: " in h.files[ctx.state_dir / "cluster.yaml"]


def test_node_hosts_refuses_a_host_name_it_cannot_reach(
    multi_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, _ = multi_ctx
    del ctx.hosts["c"]
    with pytest.raises(PhaseFailed, match="host c of cluster demo has no connection"):
        ctx.node_hosts()
