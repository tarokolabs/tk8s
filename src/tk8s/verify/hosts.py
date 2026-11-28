"""[hosts]: every host of a multi-host cluster answers over ssh, runs the cluster target and has
its macvlan shim up; with driver bridge, its underlay and routes units active and, where it runs
nodes, the nft table and the proxy ARP entries for the LoadBalancer addresses. Nothing to say
on a single host."""

import json

from .. import model
from ..create.units import nft_table, pool_addresses, shim_name
from ..host import Host, HostError, Result
from .report import Report


def _bridge_trouble(c: model.Cluster, name: str, h: Host) -> list[str]:
    out = [
        f"{name}: {unit} inactive"
        for unit in (f"{c.name}-underlay.service", f"{c.name}-routes.service")
        if not h.is_active(unit)
    ]
    if not any(n.host == name for n in c.spec.nodes):
        return out
    table = nft_table(c.name)
    if h.run(
        ["nft", "list", "table", "ip", table], sudo=True, capture=True, check=False
    ).returncode:
        out.append(f"{name}: nft table {table} missing")
    r = h.run(["ip", "-j", "neigh", "show", "proxy"], capture=True, check=False)
    try:
        entries = json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else []
    except ValueError:
        entries = []
    have = {str(e.get("dst")) for e in entries if isinstance(e, dict)}
    missing = [str(ip) for ip in pool_addresses(c) if str(ip) not in have]
    if missing:
        out.append(f"{name}: proxy ARP entries missing ({', '.join(missing)})")
    return out


def check_hosts(r: Report) -> None:
    c = r.ctx.require_cluster()
    if not c.multi_host:
        return
    shim = shim_name(c.name)
    trouble: list[str] = []
    for name, h in r.ctx.node_hosts():
        try:
            reach = h.run(["true"], capture=True, check=False)
        except HostError as err:
            reach = Result(err.returncode, "", str(err).rsplit(": ", 1)[-1])
        if reach.returncode != 0:
            why = reach.stderr.strip().splitlines()[-1] if reach.stderr.strip() else "no answer"
            trouble.append(f"{name}: unreachable ({why})")
            continue
        try:
            active = h.is_active(f"{c.name}.target")
        except HostError as err:
            trouble.append(f"{name}: unreachable ({str(err).rsplit(': ', 1)[-1]})")
            continue
        if not active:
            trouble.append(f"{name}: target inactive")
        if c.is_bridge:
            trouble += _bridge_trouble(c, name, h)
            continue
        if h is r.ctx.host and c.spec.network.shim is not None:
            up = h.run(["ip", "-o", "link", "show", shim], capture=True, check=False)
            if up.returncode != 0:
                trouble.append(f"{name}: shim {shim} missing")
                continue
            addr = h.run(["ip", "-o", "-4", "addr", "show", "dev", shim], capture=True, check=False)
            if f"inet {c.spec.network.shim}/32" not in addr.stdout:
                trouble.append(f"{name}: shim {shim} has no address (want {c.spec.network.shim})")
    if c.is_bridge and all(h is not r.ctx.host for _, h in r.ctx.node_hosts()):
        trouble += _bridge_trouble(c, "operator", r.ctx.host)
    n = len(r.ctx.node_hosts())
    if trouble:
        r.ng("hosts", "; ".join(trouble))
    elif c.is_bridge:
        r.ok(
            f"hosts: {n}/{n} reachable, target active, underlay and routes up, "
            "LoadBalancer addresses answered"
        )
    elif c.spec.network.shim is not None:
        r.ok(f"hosts: {n}/{n} reachable, target active, shim {shim} up")
    else:
        r.ok(f"hosts: {n}/{n} reachable, target active")
