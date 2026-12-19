"""What each tkctl verb does with its parsed flags: build the context, hand the work to the
module that owns it, print the closing lines."""

import argparse
import math
import os
import re
from collections.abc import Sequence
from ipaddress import IPv4Address
from pathlib import Path

from . import delete, hosts, images, lifecycle, model, registry, verify, versions
from .apiretry import Backoff
from .args import (
    FILE_FLAGS,
    UsageError,
    apply_preset,
    check_host_flags,
    host_names,
    normalize_memory,
    user_cluster_from_file,
    user_cluster_from_flags,
    validate_k8s,
    validate_name,
    validate_node_name,
)
from .create import DRY_RUN_PHASES, PHASES
from .create.plan import (
    PlanError,
    load_existing,
    parse_range,
    resolve,
    used_indices,
    used_indices_on,
)
from .host import DryRunHost, Host
from .mesh import ops as mesh
from .node import add as node_add
from .node import common as node_common
from .node import delete as node_delete
from .paths import Paths
from .phases import Context, NotDone, Options, Runner, WaitTimeout, tk8s_version, tree

HOME = Path(__file__).resolve().parents[2]


# ---- create cluster


def resume_hint(failed_at: str | None, *, dry_run: bool, interrupted: bool = False) -> str | None:
    """What to do after a create failed in a phase: rerun it. Not after preflight or plan,
    which build nothing yet and fail the same way until the cause is fixed, nor after a dry
    run or a failure outside every phase (an unknown --phase)."""
    if dry_run or failed_at is None or failed_at in ("preflight", "plan"):
        return None
    where = f"interrupted in [{failed_at}]" if interrupted else f"failed at [{failed_at}]"
    return f"{where}; rerun the same command to resume from there (finished phases are skipped)"


def with_range(
    ctx: Context,
    user: model.UserCluster,
    reg: model.Registry,
    existing: model.Cluster | None,
    lans: dict[str, hosts.LanFacts] | None,
) -> model.UserCluster:
    """The cluster's LAN addresses, from the registered ranges. A resume keeps the ones it has:
    its own containers may already answer for them. `lans` is None in a dry run, which asks
    neither the LAN nor the other hosts."""
    spec = user.spec
    assert spec.hosts is not None and spec.network is not None
    if existing is not None and existing.spec.network.range is not None:
        rng = existing.spec.network.range
    else:
        name = user.metadata.name
        used = {ip for p in registry.ranges_held(ctx.paths, but=name).values() for ip in p}

        def busy(ips: Sequence[IPv4Address]) -> list[tuple[str, str]]:
            first = spec.hosts[0].name if spec.hosts else ""
            return hosts.in_use(ctx.hosts[first], lans[first].iface, ips) if lans else []

        if lans is not None:
            for remote in ctx.hosts.values():
                if remote is not ctx.host:
                    used |= registry.addresses_on(remote, ctx.paths, but=name)
        rng = registry.take_addresses(reg, spec, used, busy, ctx.say)
    network = spec.network.model_copy(update={"range": rng})
    return user.model_copy(update={"spec": spec.model_copy(update={"network": network})})


def cmd_create(a: argparse.Namespace, raw: list[str]) -> int:
    if a.list_phases:
        print("\n".join(tree(PHASES)))
        return 0
    if a.k8s:
        validate_k8s(a.k8s)
    if a.gvisor and a.datapath is None:
        a.datapath = "veth"
    topo = any(x.partition("=")[0] in FILE_FLAGS for x in raw)  # --workers 3, --workers=3
    preset = apply_preset(a, raw)
    reg = model.Registry()
    if a.file:
        user = user_cluster_from_file(a, topo)
    elif check_host_flags(a):
        names = host_names(a)
        reg = registry.load(Paths.from_env(HOME))
        user = user_cluster_from_flags(a, registry.select(reg, names))
    else:
        user = user_cluster_from_flags(a)
    ctx = make_context(dry_run=a.dry_run, verbose=a.verbose, preset=preset, api_retry=True)
    name = user.metadata.name
    existing = load_existing(ctx.paths, name)
    if existing is not None and existing.status is None:
        # not a create to resume: a tk8s before v2026.10.7 wrote this file, and resuming would
        # re-resolve the topology from today's flags and overwrite it
        raise UsageError(
            f"cluster {name} has a cluster.yaml without status (created by an older tk8s); "
            f"delete it first: tkctl delete cluster {name}"
        )
    if existing is not None and existing.status is not None and existing.status.phase == "Ready":
        raise UsageError(f"cluster {name} already exists; delete it first or pick another name")
    lans, operator = None, None
    chosen = user.spec.hosts
    if chosen is not None:
        ctx.hosts = hosts.build(ctx.host, chosen, say=print, quiet=not a.verbose, dry_run=a.dry_run)
        net = user.spec.network
        wants_range = not a.file and net is not None and net.range is None
        if not a.dry_run:
            lans = {}
            for h in chosen:
                hosts.check_reachable(ctx.hosts[h.name], h.name)
                lans[h.name] = hosts.lan_facts(ctx.hosts[h.name], h.name)
            operator = hosts.local_hostname(ctx.host)
        if wants_range:
            user = with_range(ctx, user, reg, existing, lans)
        if a.dry_run:
            if user.spec.network is None or user.spec.network.range is None:
                raise PlanError("spec.hosts needs spec.network.range (and the other way round)")
            lan = hosts.dry_run_lan(parse_range(user.spec.network.range)[0])
            lans = {h.name: lan for h in chosen}
            operator = "dry-run"
    # the MTU netavark gives the cluster's bridge, which the router has to be told (#124); a
    # resume keeps the one in cluster.yaml, and dry-run asks the host nothing
    asks = existing is None and not a.dry_run and user.spec.hosts is None
    host_mtu = hosts.host_mtu(ctx.host, "localhost") if asks else 1500
    used = used_indices(ctx.paths)
    for remote in ctx.hosts.values():
        if remote is not ctx.host and not a.dry_run:
            used |= used_indices_on(remote, ctx.paths)
    ctx.cluster = resolve(
        user,
        k8s_default=ctx.versions.kubernetes.default,
        existing=existing,
        used_indices=used,
        allow_overlap=a.allow_overlap,
        tk8s_version=tk8s_version(HOME),
        lans=lans,
        operator=operator,
        host_mtu=host_mtu,
    )
    phases = DRY_RUN_PHASES if a.dry_run else PHASES
    skip = {s for s in a.skip_phases.split(",") if s}
    runner = Runner(phases, only=a.phase, skip=skip)
    try:
        runner.run(ctx)
    except WaitTimeout as err:
        raise WaitTimeout(
            f"{err}\nrerun the same command to resume from this phase; on a slow machine, "
            "TK_WAIT_SCALE=3 gives every wait three times as long"
        ) from err
    except NotDone:  # a bug: the rerun would do the same
        raise
    except (Exception, KeyboardInterrupt) as err:
        interrupted = isinstance(err, KeyboardInterrupt)
        hint = resume_hint(runner.failed_at, dry_run=a.dry_run, interrupted=interrupted)
        if hint is not None:
            setattr(err, "hint", hint)  # noqa: B010  # cli prints it after the error
        raise
    if a.dry_run or a.phase:
        return 0
    c = ctx.require_cluster()
    if skip:
        print()
        print(
            f"cluster {c.name} is not marked Ready: skipped {','.join(sorted(skip))}; "
            f"rerun tkctl create cluster {c.name} to finish"
        )
        return 0
    if c.status is not None and c.status.phase != "Ready":
        status = c.status.model_copy(update={"phase": "Ready"})
        ctx.save_cluster(c.model_copy(update={"status": status}))
    print()
    print(f"cluster {c.name} is ready")
    print(f"  kubeconfig: {ctx.state_dir}/kubeconfig   (tkctl use cluster {c.name})")
    print(f"  units:      /etc/containers/systemd/{c.name}/   target: {c.name}.target")
    print(f"  describe:   tkctl describe cluster {c.name}")
    return 0


# ---- the registry: hosts and ipranges


def cmd_registry(verb: str, noun: str, a: argparse.Namespace) -> int:
    ctx = make_context(verbose=a.verbose)
    if verb == "get":
        registry.list_hosts(ctx) if noun == "hosts" else registry.list_ip_ranges(ctx)
    elif noun == "host":
        if verb == "add" and a.name and a.target:
            registry.add_host(ctx, a.name, a.target)
        elif verb == "delete" and a.name:
            registry.delete_host(ctx, a.name)
        else:
            tail = " local|[user@]host[:port]" if verb == "add" else ""
            raise UsageError(f"usage: tkctl {verb} host NAME{tail}")
    else:
        if not a.range:
            raise UsageError(f"usage: tkctl {verb} iprange A-B[,C-D]")
        if not re.fullmatch(model.RANGE, a.range):
            raise UsageError(f"invalid iprange '{a.range}': A-B[,C-D], e.g. 192.168.1.64-79")
        (registry.add_ip_range if verb == "add" else registry.delete_ip_range)(ctx, a.range)
    return 0


# ---- verify cluster


def cmd_verify(a: argparse.Namespace) -> int:
    if a.list_phases:
        print("\n".join(tree(verify.PHASES)))
        return 0
    ctx = cluster_context(
        a.name, "verify", verbose=a.verbose, usage="usage: tkctl verify cluster NAME [--phase P]"
    )
    return 1 if verify.run(ctx, only=a.phase) else 0


# ---- get clusters, describe, stop, start, use


def cluster_context(
    name: str | None, verb: str, *, verbose: bool = False, usage: str | None = None
) -> Context:
    """The context of an existing cluster, for the verbs that take `cluster NAME`."""
    if not name:
        raise UsageError(usage or f"usage: tkctl {verb} cluster NAME")
    ctx = make_context(verbose=verbose)
    lifecycle.load_cluster(ctx, validate_name(name))
    return ctx


def cmd_get_clusters() -> int:
    lifecycle.list_clusters(make_context())
    return 0


def cmd_cluster(verb: str, a: argparse.Namespace) -> int:
    looking = verb == "describe"  # read-only verbs print no `$` lines: nothing to redo
    ctx = cluster_context(a.name, verb, verbose=a.verbose and not looking)
    c = ctx.require_cluster()
    if verb == "describe":
        lifecycle.describe(ctx, c, a.output)
    elif verb == "stop":
        lifecycle.stop(ctx, c)
    elif verb == "start":
        lifecycle.start(ctx, c)
    else:
        lifecycle.use(ctx, c)
    return 0


# ---- connect / disconnect cluster


def cmd_connect(a: argparse.Namespace) -> int:
    names = list(a.names)
    if len(names) < 2:
        raise UsageError("usage: tkctl connect cluster A B [C...]")
    for n in names:
        validate_name(n)
        if names.count(n) > 1:
            raise UsageError(f"cluster {n} is listed twice")
    mesh.connect(mesh.members(lambda n: cluster_context(n, "connect", verbose=a.verbose), names))
    return 0


def cmd_disconnect(a: argparse.Namespace) -> int:
    if not a.a or not a.b:
        raise UsageError("usage: tkctl disconnect cluster A B")
    validate_name(a.a)
    validate_name(a.b)
    if a.a == a.b:
        raise UsageError(f"cluster {a.a} is listed twice")
    ctx = cluster_context(a.a, "disconnect", verbose=a.verbose)
    try:
        peer: Context | None = cluster_context(a.b, "disconnect", verbose=a.verbose)
    except lifecycle.ClusterNotFound:
        peer = None  # gone: its side cannot be told, ours forgets it
    c = ctx.require_cluster()
    if c.status is None or a.b not in c.status.mesh:
        raise UsageError(f"clusters {a.a} and {a.b} are not connected (tkctl get clusters)")
    mesh.disconnect(ctx, peer, a.b)
    return 0


# ---- delete cluster


def cmd_delete_cluster(a: argparse.Namespace) -> int:
    if a.list_phases:
        print("\n".join(tree([delete.PHASE])))
        return 0
    if not a.name:
        raise UsageError("usage: tkctl delete cluster NAME [--yes]")
    name = validate_name(a.name)
    ctx = make_context(assume_yes=a.yes, verbose=a.verbose)
    ctx.name = name
    try:
        lifecycle.load_cluster(ctx, name)
    except lifecycle.ClusterNotFound:
        pass  # no cluster.yaml: delete what the units and podman still know
    except model.ClusterFileError as err:
        print(f"  {err}; deleting what the units and podman still know")
    if not delete.found(ctx):
        raise lifecycle.ClusterError(
            f"cluster {name} not found: no state under {ctx.paths.clusters_dir}, no units, "
            "no network (tkctl get clusters)"
        )
    delete.confirm_delete(ctx)
    Runner([delete.PHASE], only=a.phase, record=False).run(ctx)
    if a.phase:
        return 0
    print(f"cluster {name} deleted")
    return 0


# ---- add node, join node, delete node


def running_cluster(ctx: Context, name: str) -> model.Cluster:
    """Node verbs talk to the apiserver and the LB: the cluster has to be Ready and up."""
    c = lifecycle.load_cluster(ctx, validate_name(name))
    if c.status is None or c.status.phase != "Ready":
        raise lifecycle.ClusterError(f"cluster {c.name} is not fully created (tkctl get clusters)")
    if lifecycle.state_of(ctx, c) != "Running":
        raise lifecycle.ClusterError(
            f"cluster {c.name} is not running (tkctl start cluster {c.name})"
        )
    return c


def cmd_add_node(a: argparse.Namespace) -> int:
    if not a.cluster:
        raise UsageError(
            "usage: tkctl add node CLUSTER --role worker|control-plane [--cpu N] [--memory SIZE] "
            "[--host NAME] [--no-join]"
        )
    if a.role not in ("worker", "control-plane"):
        raise UsageError("--role must be worker or control-plane")
    if a.cpu is not None and a.cpu < 1:
        raise UsageError("--cpu must be a positive integer")
    memory = normalize_memory(a.memory) if a.memory else None
    ctx = make_context(verbose=a.verbose)
    c = running_cluster(ctx, a.cluster)
    ctx.request = model.NodeRequest(role=a.role, cpu=a.cpu, memory=memory, host=a.host)
    Runner([node_add.add_phase(join=not a.no_join)], record=False).run(ctx)
    print()
    if a.no_join:
        print(f"{ctx.node} left unjoined; join with: tkctl join node {c.name} {ctx.node}")
    else:
        print(f"node {ctx.node} added to cluster {c.name}")
    return 0


def cmd_join_node(a: argparse.Namespace) -> int:
    if not a.cluster or not a.node:
        raise UsageError("usage: tkctl join node CLUSTER NODE")
    validate_node_name(a.node)
    ctx = make_context(verbose=a.verbose)
    c = running_cluster(ctx, a.cluster)
    if node_common.find(c, a.node) is None:
        raise lifecycle.ClusterError(f"node {a.node} not found in cluster {c.name}")
    ctx.node = a.node
    Runner([node_add.JOIN_PHASE], record=False).run(ctx)
    print()
    print(f"node {a.node} joined cluster {c.name}")
    return 0


def cmd_delete_node(a: argparse.Namespace) -> int:
    if a.list_phases:
        print("\n".join(tree([node_delete.PHASE])))
        return 0
    if not a.cluster or not a.node:
        raise UsageError("usage: tkctl delete node CLUSTER NODE [--yes]")
    validate_node_name(a.node)
    ctx = make_context(assume_yes=a.yes, verbose=a.verbose)
    c = running_cluster(ctx, a.cluster)
    ctx.node = a.node
    # entry is the last phase: an interrupted delete still finds the node
    node_common.deletable(c, a.node)
    node_delete.confirm_delete(ctx)
    Runner([node_delete.PHASE], only=a.phase, record=False).run(ctx)
    if a.phase:
        return 0
    print(f"node {a.node} removed")
    return 0


# ---- images verbs


def cmd_images(verb: str, a: argparse.Namespace) -> int:
    if a.k8s:
        validate_k8s(a.k8s)
    if verb == "delete" and not a.k8s:
        raise UsageError("usage: tkctl delete images --k8s VERSION [--yes]")
    ctx = make_context(
        assume_yes=getattr(a, "yes", False),
        refresh=getattr(a, "refresh", False),
        verbose=a.verbose,
    )
    k8s = a.k8s or ctx.versions.kubernetes.default
    if verb == "pull":
        images.ensure(ctx, k8s)
    elif verb == "get":
        print(f"{'STATUS':<8} IMAGE")
        for s, img in images.listing(ctx, k8s):
            print(f"{s:<8} {img}")
    else:
        images.prune(ctx, k8s)
    return 0


# ---- wiring


def wait_scale_env() -> float:
    """TK_WAIT_SCALE: a positive number every wait limit is multiplied by; 1 when unset."""
    raw = os.environ.get("TK_WAIT_SCALE") or "1"
    try:
        v = float(raw)
    except ValueError:
        v = 0.0
    if not math.isfinite(v) or v <= 0:
        raise UsageError(f"TK_WAIT_SCALE must be a positive number, got {raw!r}")
    return v


def make_context(
    *,
    dry_run: bool = False,
    verbose: bool = False,
    assume_yes: bool = False,
    refresh: bool = False,
    preset: str | None = None,
    api_retry: bool = False,
) -> Context:
    paths = Paths.from_env(HOME)
    opts = Options(
        dry_run=dry_run,
        preset=preset,
        offline=os.environ.get("TK_OFFLINE") == "1",
        assume_yes=assume_yes or os.environ.get("TK_ASSUME_YES") == "1",
        refresh=refresh,
        verify_timeout=int(os.environ.get("TK_VERIFY_TIMEOUT") or 180),
        api_backoff=Backoff() if api_retry else None,
        wait_scale=wait_scale_env(),
    )
    quiet = not verbose  # the `$ command` lines are -v's; [phase] and result lines always show
    host: Host = DryRunHost(print, quiet=quiet) if dry_run else Host(print, quiet=quiet)
    return Context(
        host=host,
        paths=paths,
        versions=versions.load(paths.home / "versions.yaml"),
        options=opts,
        say=print,
    )
