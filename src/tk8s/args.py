"""What the command line says, checked: cluster names, memory sizes, Kubernetes versions, and
the create flags or -f file turned into a UserCluster."""

import argparse
import re
from pathlib import Path

from . import model
from .create import cilium_values, kubeadm_config

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,15}$")
K8S_RE = re.compile(r"^1\.[0-9]+\.[0-9]+$")


class UsageError(Exception):
    pass


# what a -f file says itself: refused next to -f, whatever the value
FILE_FLAGS = (
    "--control-planes",
    "--workers",
    "--cpu",
    "--memory",
    "--apiserver-lb",
    "--routers",
    "--hosts",
    "--ip-range",
    "--network-driver",
    "--datapath",
    "--no-join",
)


# --preset: a named topology, expanded into the flags below before anything else sees them
PRESETS: dict[str, dict[str, object]] = {
    "lab": {"control_planes": 1, "workers": 2, "apiserver_lb": "proxy", "routers": 1},
    "ha": {"control_planes": 3, "workers": 3, "apiserver_lb": "bgp", "routers": 2},
}
PRESET_FLAGS = ("--control-planes", "--workers", "--apiserver-lb", "--routers", "--no-join", "-f")


def preset_line(name: str) -> str:
    """The expansion [plan] prints, so a preset is visibly a shorthand for flags."""
    p = PRESETS[name]
    return (
        f"preset {name}: --control-planes {p['control_planes']} --workers {p['workers']} "
        f"--apiserver-lb {p['apiserver_lb']} --routers {p['routers']}"
    )


def apply_preset(a: argparse.Namespace, raw: list[str]) -> str | None:
    """Without --preset: None. With it: the topology flags take the preset's values and the
    expansion line comes back; a topology flag on the command line, whatever its value, is
    refused (the rule is no mixing, not no contradiction)."""
    if a.preset is None:
        return None
    for flag in PRESET_FLAGS:
        glued = flag == "-f"  # -fFILE is how argparse also spells -f FILE
        if any(
            x == flag or x.startswith(flag + "=") or (glued and x.startswith("-f")) for x in raw
        ):
            raise UsageError(
                f"--preset {a.preset} cannot be combined with {flag}; "
                "use the expanded flags instead"
            )
    for k, v in PRESETS[a.preset].items():
        setattr(a, k, v)
    return preset_line(a.preset)


def parse_hosts_flag(text: str) -> list[model.UserHost]:
    """--hosts a=local,b=tux@h:2222,c: each item [name=][user@]host[:port]; without name= the
    host is the name (so it has to look like one). `local` is this host (the operator)."""
    out: list[model.UserHost] = []
    for item in text.split(","):
        item = item.strip()
        if not item:
            continue
        name, _, ssh = item.partition("=")
        if not ssh:
            name, ssh = item, item
        if not re.fullmatch(model.HOST_NAME, name):
            raise UsageError(
                f"invalid host name '{name}': use lowercase letters, digits and '-', start "
                "with a letter (write name=user@host to name a host)"
            )
        out.append(model.UserHost(name=name, ssh=ssh))  # "local" becomes ssh None in the model
    if not out:
        raise UsageError("--hosts needs at least one host")
    if sum(1 for h in out if h.ssh is None) > 1:
        raise UsageError("only one host can be local (the one tkctl runs on)")
    return out


def validate_name(name: str) -> str:
    if not NAME_RE.match(name):
        raise UsageError(
            f"invalid cluster name '{name}': use lowercase letters, digits and '-', "
            "start with a letter, max 16 characters"
        )
    return name


def validate_node_name(name: str) -> str:
    """Node names land in unit paths and podman names: the same shape plan gives them."""
    if not re.fullmatch(model.NODE_NAME, name):
        raise UsageError(
            f"invalid node name '{name}': use lowercase letters, digits and '-', "
            "start with a letter"
        )
    return name


def normalize_memory(m: str) -> str:
    if not re.fullmatch(r"[0-9]+[GgMm]", m):
        raise UsageError(
            f"invalid --memory '{m}': use a number followed by G or M, e.g. 4G or 4096M"
        )
    return m.lower()


def validate_k8s(v: str) -> str:
    if not K8S_RE.match(v):
        raise UsageError("--k8s must look like 1.37.0")
    return v


def add_create_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("name", nargs="?")
    p.add_argument("--control-planes", type=int, default=1)
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--cpu", type=int, default=2)
    p.add_argument("--memory", default="4G")
    p.add_argument("--k8s")
    p.add_argument("--gvisor", action="store_true")
    p.add_argument("--datapath", choices=["auto", "netkit", "veth"])
    p.add_argument("--cilium-set", action="append", dest="cilium_set", default=[])
    p.add_argument("--kubeadm-config", dest="kubeadm_config")
    p.add_argument("--apiserver-lb", choices=["proxy", "bgp"])
    p.add_argument("--routers", type=int, choices=[1, 2], default=1)
    p.add_argument("--hosts")
    p.add_argument("--ip-range", dest="ip_range")
    p.add_argument("--network-driver", choices=["macvlan", "bridge"])
    p.add_argument("--preset", choices=sorted(PRESETS))
    p.add_argument("--no-join", action="store_true")
    p.add_argument("-f", dest="file")
    p.add_argument("--allow-overlap", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--phase")
    p.add_argument("--skip-phases", default="")
    p.add_argument("--list-phases", action="store_true")


def cilium_values_flag(a: argparse.Namespace) -> model.CiliumValues | None:
    """--cilium-set KEY=VALUE, repeated; none given is None (no field in cluster.yaml)."""
    try:
        return cilium_values.from_cli(a.cilium_set) or None
    except ValueError as err:
        raise UsageError(f"--cilium-set {err}") from err


def kubeadm_config_flag(a: argparse.Namespace) -> model.KubeadmConfig | None:
    """--kubeadm-config FILE: its documents by kind; none given is None."""
    if not a.kubeadm_config:
        return None
    path = Path(a.kubeadm_config)
    if not path.is_file():
        raise UsageError(f"--kubeadm-config: file not found: {path}")
    try:
        return model.load_kubeadm_config(path) or None
    except ValueError as err:
        raise UsageError(f"--kubeadm-config: {err}") from err


def user_cluster_from_flags(a: argparse.Namespace) -> model.UserCluster:
    """argparse-level checks only; what a -f file and the flags share is plan.validate's."""
    if a.control_planes < 1:
        raise UsageError("--control-planes must be a positive integer")
    if a.no_join and a.control_planes == 1:
        raise UsageError("--no-join needs --control-planes 3 or more")
    if a.workers < 0:
        raise UsageError("--workers must be an integer")
    if a.cpu < 1:
        raise UsageError("--cpu must be a positive integer")
    memory = normalize_memory(a.memory)
    groups = [model.NodeGroup(role="control-plane", cpu=a.cpu, memory=memory)]
    if a.control_planes > 1:
        groups.append(
            model.NodeGroup(
                role="control-plane",
                count=a.control_planes - 1,
                cpu=a.cpu,
                memory=memory,
                join=not a.no_join,
            )
        )
    if a.workers:
        groups.append(model.NodeGroup(role="worker", count=a.workers, cpu=a.cpu, memory=memory))
    if a.ip_range and not a.hosts:
        raise UsageError("--ip-range needs --hosts")
    if a.hosts and not a.ip_range:
        raise UsageError("--hosts needs --ip-range A-B (addresses reserved on the hosts' LAN)")
    if a.network_driver and not a.hosts:
        raise UsageError(
            "--network-driver needs --hosts (it picks how the nodes sit on the hosts' LAN)"
        )
    hosts = parse_hosts_flag(a.hosts) if a.hosts else None
    if a.ip_range and not re.fullmatch(model.RANGE, a.ip_range):
        raise UsageError(
            f"invalid --ip-range '{a.ip_range}': comma-separated A-B segments (or single "
            "addresses), e.g. 192.168.1.64-79,192.168.1.208-223"
        )
    network = (
        model.UserNetwork(
            apiserver_lb=a.apiserver_lb,
            routers=a.routers,
            range=a.ip_range,
            driver=a.network_driver,
        )
        if a.apiserver_lb or a.routers == 2 or a.ip_range
        else None
    )
    spec = model.UserSpec(
        kubernetes=a.k8s,
        gvisor=a.gvisor,
        datapath=a.datapath,
        network=network,
        nodes=groups,
        hosts=hosts,
        cilium_values=cilium_values_flag(a),
        kubeadm_config=kubeadm_config_flag(a),
    )
    name = validate_name(a.name or "tk8s")
    return model.UserCluster(metadata=model.Metadata(name=name), spec=spec)


def user_cluster_from_file(a: argparse.Namespace, topo_flags: bool) -> model.UserCluster:
    if topo_flags:
        raise UsageError(f"-f cannot be combined with {'/'.join(FILE_FLAGS)}; put them in the file")
    path = Path(a.file)
    if not path.is_file():
        raise UsageError(f"file not found: {path}")
    if a.name:
        raise UsageError(f"the cluster name comes from metadata.name in {path}")
    u = model.load_user_file(path)
    validate_name(u.metadata.name)
    spec = u.spec
    if a.k8s:
        spec = spec.model_copy(update={"kubernetes": a.k8s})
    if a.gvisor:
        spec = spec.model_copy(update={"gvisor": True, "datapath": "veth"})
    if flag := cilium_values_flag(a):
        # layered over the file's: a flag's key wins, the file's other keys stay
        spec = spec.model_copy(update={"cilium_values": {**(spec.cilium_values or {}), **flag}})
    if kflag := kubeadm_config_flag(a):
        # merged over the file's, by the same rules as over tkctl's own
        mine = spec.kubeadm_config or {}
        merged = {
            **mine,
            **{k: kubeadm_config.merge(k, mine.get(k, {}), v) for k, v in kflag.items()},
        }
        spec = spec.model_copy(update={"kubeadm_config": merged})
    return u.model_copy(update={"spec": spec})
