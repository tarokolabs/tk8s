"""The operator's registry (<data dir>/hosts.yaml): the hosts and LAN addresses registered once with
tkctl add host and add iprange, and what create --multi-host/--hosts takes from it."""

import re
from collections.abc import Callable, Sequence
from ipaddress import IPv4Address

from . import hosts, model
from .create.plan import PlanError, parse_range, pool_need, ranges_text
from .create.preflight import check_tools
from .datatree import PreflightError, data_dirs
from .host import Host
from .paths import Paths
from .phases import Context

SPARE = 4  # node addresses a cluster gets beyond its nodes, for add node (when there are enough)


class RegistryError(Exception):
    pass


def load(paths: Paths) -> model.Registry:
    return model.load_registry(paths.registry_file)


def _save(ctx: Context, reg: model.Registry) -> None:
    ctx.host.write(ctx.paths.registry_file, model.dumps_registry(reg))


def _connect(ctx: Context, h: model.UserHost) -> Host:
    """The host, reachable."""
    out = hosts.build(
        ctx.host, [h], say=ctx.say, quiet=ctx.host.quiet, dry_run=ctx.options.dry_run
    )[h.name]
    hosts.check_reachable(out, h.name)
    return out


# ---- what the clusters hold


def clusters_by_host(paths: Paths) -> dict[str, list[str]]:
    """host name -> the clusters of this operator that run on it."""
    out: dict[str, list[str]] = {}
    for p in sorted(paths.clusters_dir.glob("*/cluster.yaml")):
        for name in model.peek_multi_text(p.read_text())[1]:
            out.setdefault(name, []).append(p.parent.name)
    return out


def _pool(text: str | None) -> list[IPv4Address]:
    try:
        return parse_range(text) if text else []
    except PlanError:  # another cluster's broken file must not block this one
        return []


def ranges_held(paths: Paths, *, but: str | None = None) -> dict[str, list[IPv4Address]]:
    """cluster -> the LAN addresses its cluster.yaml holds, running or stopped."""
    out: dict[str, list[IPv4Address]] = {}
    for p in sorted(paths.clusters_dir.glob("*/cluster.yaml")):
        pool = _pool(model.peek_multi_text(p.read_text())[0])
        if pool and p.parent.name != but:
            out[p.parent.name] = pool
    return out


def addresses_on(host: Host, paths: Paths, *, but: str) -> set[IPv4Address]:
    """The same from another host's cluster.yaml files: clusters another operator manages."""
    out: set[IPv4Address] = set()
    for name in host.listdir(paths.clusters_dir):
        text = host.read(paths.clusters_dir / name / "cluster.yaml")
        if text is not None and name != but:
            out |= set(_pool(model.peek_multi_text(text)[0]))
    return out


# ---- add, get, delete


def add_host(ctx: Context, name: str, target: str) -> None:
    """Checked now rather than in the middle of a create: ssh, the prerequisites, the LAN."""
    reg = load(ctx.paths)
    if not re.fullmatch(model.HOST_NAME, name):
        raise RegistryError(
            f"invalid host name '{name}': use lowercase letters, digits and '-', "
            "start with a letter"
        )
    h = model.UserHost(name=name, ssh=target)
    for old in reg.hosts:
        if old.name == name:
            raise RegistryError(f"host {name} is already registered ({old.ssh or 'local'})")
        if old.ssh == h.ssh:
            raise RegistryError(f"{target} is already registered as host {old.name}")
    host = _connect(ctx, h)
    try:
        podman = check_tools(ctx.on(host))
    except PreflightError as err:
        raise RegistryError(f"host {name}: {err}") from err
    lan = hosts.lan_facts(host, name)
    if reg.hosts:
        first = reg.hosts[0]
        other = hosts.lan_facts(_connect(ctx, first), first.name)
        if (lan.subnet, lan.gateway) != (other.subnet, other.gateway):
            raise RegistryError(
                f"host {name} is on {lan.subnet} via {lan.gateway}, host {first.name} on "
                f"{other.subnet} via {other.gateway}; every host must share one LAN"
            )
        if lan.address == other.address:
            raise RegistryError(f"{target} is the same machine as host {first.name}")
    if any(lan.address in _pool(r) for r in reg.ip_ranges):
        raise RegistryError(
            f"host {name}'s own address {lan.address} is in a registered iprange; "
            "tkctl delete iprange and add it again without that address"
        )
    data_dirs(ctx)  # add host may be the first command on a fresh operator
    _save(ctx, reg.model_copy(update={"hosts": [*reg.hosts, h]}))
    ctx.say(
        f"host {name} added: {h.ssh or 'this host'}, {lan.address} on {lan.iface}, podman {podman}"
    )
    if clusters_by_host(ctx.paths):
        ctx.say("  existing clusters stay on the hosts they were created on")
    if not reg.ip_ranges:
        ctx.say("  next: the LAN addresses clusters may take, tkctl add iprange A-B")


def list_hosts(ctx: Context) -> None:
    reg = load(ctx.paths)
    if not reg.hosts:
        ctx.say("no hosts (tkctl add host NAME local|[user@]host[:port])")
        return
    held = clusters_by_host(ctx.paths)
    rows = [(h.name, h.ssh or "local", ", ".join(held.get(h.name, [])) or "-") for h in reg.hosts]
    _table(ctx.say, ("NAME", "SSH", "CLUSTERS"), rows)


def delete_host(ctx: Context, name: str) -> None:
    reg = load(ctx.paths)
    if name not in [h.name for h in reg.hosts]:
        raise RegistryError(f"host {name} is not registered (tkctl get hosts)")
    if held := clusters_by_host(ctx.paths).get(name):
        raise RegistryError(
            f"host {name} runs nodes of {', '.join(held)}; delete the cluster first: "
            f"tkctl delete cluster {held[0]}"
        )
    _save(ctx, reg.model_copy(update={"hosts": [h for h in reg.hosts if h.name != name]}))
    ctx.say(f"host {name} deleted from the registry; nothing on the host was changed")


def add_ip_range(ctx: Context, text: str) -> None:
    reg = load(ctx.paths)
    new = parse_range(text)
    known = {ip for r in reg.ip_ranges for ip in parse_range(r)}
    if twice := [ip for ip in new if ip in known]:
        raise RegistryError(f"{ranges_text(twice)} is already registered (tkctl get ipranges)")
    busy: list[IPv4Address] = []
    for i, h in enumerate(reg.hosts):
        host = _connect(ctx, h)
        lan = hosts.lan_facts(host, h.name)
        if outside := [ip for ip in new if ip not in lan.subnet]:
            raise RegistryError(f"{ranges_text(outside)} is outside the hosts' LAN {lan.subnet}")
        own = {
            lan.subnet.network_address: "the network address",
            lan.subnet.broadcast_address: "the broadcast address",
            lan.gateway: "the gateway",
            lan.address: f"host {h.name}'s own address",
        }
        for ip in new:
            if ip in own:
                raise RegistryError(f"{ip} is {own[ip]}; leave it out of the range")
        if i == 0:  # one LAN: one host's probe is enough
            held = {ip for ips in ranges_held(ctx.paths).values() for ip in ips}
            ask = [ip for ip in new if ip not in held]
            busy = [IPv4Address(ip) for ip, _ in hosts.in_use(host, lan.iface, ask)]
    data_dirs(ctx)
    rng = ranges_text(new)
    _save(ctx, reg.model_copy(update={"ip_ranges": [*reg.ip_ranges, rng]}))
    ctx.say(f"iprange {rng} added: {len(new)} addresses clusters may take")
    if busy:
        ctx.say(
            f"  {len(busy)} of them are in use on the LAN now, create skips those: "
            f"{ranges_text(busy)}"
        )
    ctx.say("  keep them out of DHCP and off other machines")


def list_ip_ranges(ctx: Context) -> None:
    reg = load(ctx.paths)
    if not reg.ip_ranges:
        ctx.say("no ipranges (tkctl add iprange A-B)")
        return
    held = ranges_held(ctx.paths)
    rows = []
    for r in reg.ip_ranges:
        pool = set(parse_range(r))
        mine = {c: len(pool & set(ips)) for c, ips in held.items() if pool & set(ips)}
        free = len(pool) - len(pool & {ip for ips in held.values() for ip in ips})
        who = ", ".join(f"{c} ({n})" for c, n in mine.items()) or "-"
        rows.append((r, f"{free}/{len(pool)}", who))
    _table(ctx.say, ("RANGE", "FREE", "CLUSTERS"), rows)


def delete_ip_range(ctx: Context, text: str) -> None:
    """Clusters keep the addresses in their cluster.yaml; only later creates are affected."""
    reg = load(ctx.paths)
    rng = ranges_text(parse_range(text))
    if rng not in reg.ip_ranges:
        raise RegistryError(f"iprange {rng} is not registered (tkctl get ipranges)")
    _save(ctx, reg.model_copy(update={"ip_ranges": [r for r in reg.ip_ranges if r != rng]}))
    ctx.say(f"iprange {rng} deleted; clusters that use its addresses keep them")


def _table(
    say: Callable[[str], None], head: tuple[str, ...], rows: Sequence[tuple[str, ...]]
) -> None:
    widths = [max(len(r[i]) for r in [head, *rows]) for i in range(len(head))]
    for r in [head, *rows]:
        say("  ".join(x.ljust(w) for x, w in zip(r, widths, strict=True)).rstrip())


# ---- create


def select(reg: model.Registry, names: list[str] | None) -> list[model.UserHost]:
    """The hosts of --multi-host (None: all) or --hosts, in the order registered or given."""
    if not reg.hosts:
        raise RegistryError(
            "no hosts are registered; add each one first: "
            "tkctl add host NAME local|[user@]host[:port]"
        )
    if names is None:
        return list(reg.hosts)
    known = {h.name: h for h in reg.hosts}
    if unknown := [n for n in names if n not in known]:
        raise RegistryError(
            f"host {unknown[0]} is not registered (registered: {', '.join(known)}); "
            f"tkctl add host {unknown[0] if re.fullmatch(model.HOST_NAME, unknown[0]) else 'NAME'} "
            "local|[user@]host[:port]"
        )
    return [known[n] for n in names]


def take_addresses(
    reg: model.Registry,
    spec: model.UserSpec,
    used: set[IPv4Address],
    busy: Callable[[Sequence[IPv4Address]], list[tuple[str, str]]],
    say: Callable[[str], None],
) -> str:
    """The cluster's pool out of the registered ranges: the first addresses no cluster holds and
    nothing on the LAN answers for (`busy` asks; what it finds is skipped and said). Room for
    SPARE more nodes when there is, not with driver bridge (its pool is exactly the LB's)."""
    if not reg.ip_ranges:
        raise RegistryError(
            "no LAN addresses are registered for clusters; tkctl add iprange A-B, "
            "or give this cluster its own: --ip-range A-B"
        )
    need = pool_need(spec)
    bridge = spec.network is not None and spec.network.driver == "bridge"
    want = need if bridge else need + SPARE
    free = [ip for r in reg.ip_ranges for ip in parse_range(r) if ip not in used]
    got: list[IPv4Address] = []
    while len(got) < want and free:
        batch, free = free[: want - len(got)], free[want - len(got) :]
        taken = dict(busy(batch))
        for ip, mac in taken.items():
            say(f"  {ip} is in use on the LAN ({mac}); skipped")
        got += [ip for ip in batch if str(ip) not in taken]
    if len(got) < need:
        raise RegistryError(
            f"the registered ipranges have {len(got)} unused addresses, this cluster "
            f"needs {need}; see tkctl get ipranges, add more with tkctl add iprange A-B"
        )
    return ranges_text(got)
