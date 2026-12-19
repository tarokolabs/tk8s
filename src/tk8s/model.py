"""cluster.yaml, typed: what the user asked for (spec) and where the platform got to (status).

This is the only module that reads or writes YAML. Everything else works on these objects.
"""

import re
from datetime import datetime
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)

Role = Literal["control-plane", "worker"]
# multi-host node network: macvlan puts every container on the LAN with a MAC of its own; bridge
# keeps the nodes behind each host's own bridge, routed between hosts, for a virtual switch that
# rejects frames from other MACs
Driver = Literal["macvlan", "bridge"]
NODE_NAME = r"^[a-z][a-z0-9-]*$"
CLUSTER_NAME = r"^[a-z][a-z0-9-]{0,15}$"
MEMORY = r"^[0-9]+[gm]$"
HOST_NAME = r"^[a-z][a-z0-9-]{0,31}$"
RANGE = r"^[0-9.]+(-[0-9.]+)?(, *[0-9.]+(-[0-9.]+)?)*$"  # A-B or A [,C-D...]; B may be a last octet
# a Helm value path for the user's own Cilium settings: dotted names only, no [index] and no
# escaped dots (annotation keys with dots cannot be written; a known limit)
CILIUM_KEY = r"^[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*$"
# the values keep the type YAML gave them: bool and int go to Helm as --set, str as --set-string
# (strict: no "1" -> 1, no 1.0 -> 1). No float: 1.20 would come out as 1.2, so a version-like
# value has to be quoted
CiliumValues = dict[str, StrictStr | StrictInt | StrictBool]


def check_cilium_values_raw(v: Any) -> Any:
    """Before typing: a float gets the message that says how to write it instead."""
    if isinstance(v, dict):
        for k, x in v.items():
            if isinstance(x, float):
                raise ValueError(f'cilium_values {k}: {x} is a float; quote it, e.g. "{x}"')
    return v


def check_cilium_values(v: CiliumValues | None) -> CiliumValues | None:
    """Every key a dotted Helm path; an empty mapping is the same as none."""
    if not v:
        return None
    bad = [k for k in v if not re.fullmatch(CILIUM_KEY, k)]
    if bad:
        raise ValueError(
            f"cilium_values key {bad[0]!r} is not a dotted Helm path like hubble.metrics.enabled"
        )
    return v


# the user's own kubeadm configuration (spec.kubeadm_config, --kubeadm-config): kind -> the
# document's fields. Cluster-wide settings only: a joining node takes ClusterConfiguration and
# KubeletConfiguration from the cluster's ConfigMaps, and JoinConfiguration holds nothing but the
# joining node's own (its name, taints, discovery), which tkctl sets.
KUBEADM_KINDS = {
    "InitConfiguration": "kubeadm.k8s.io/v1beta4",
    "ClusterConfiguration": "kubeadm.k8s.io/v1beta4",
    "KubeletConfiguration": "kubelet.config.k8s.io/v1beta1",
}
KubeadmConfig = dict[str, dict[str, Any]]


def _kubeadm_kind(kind: object) -> str:
    """The kind, or ValueError saying why it is not one tkctl takes."""
    if kind == "JoinConfiguration":
        raise ValueError(
            "kubeadm kind JoinConfiguration is not taken: joining nodes take the cluster-wide "
            "settings (ClusterConfiguration, KubeletConfiguration) from the cluster, and the rest "
            "of a JoinConfiguration is the node's own, which tkctl sets"
        )
    if not isinstance(kind, str) or kind not in KUBEADM_KINDS:
        raise ValueError(f"kubeadm kind {kind} is not taken; use {', '.join(KUBEADM_KINDS)}")
    return kind


def check_kubeadm_config(v: KubeadmConfig | None) -> KubeadmConfig | None:
    """Only the kinds tkctl takes; an empty mapping is the same as none."""
    if not v:
        return None
    out: KubeadmConfig = {}
    for kind, doc in v.items():
        _kubeadm_kind(kind)
        # a document pasted whole: its own apiVersion and kind may stay if they are the ones
        api = doc.get("apiVersion", KUBEADM_KINDS[kind])
        if api != KUBEADM_KINDS[kind] or doc.get("kind", kind) != kind:
            raise ValueError(
                f"kubeadm_config {kind}: apiVersion {api}, kind {doc.get('kind', kind)}; "
                f"tkctl writes {KUBEADM_KINDS[kind]} {kind}"
            )
        out[kind] = {k: x for k, x in doc.items() if k not in ("apiVersion", "kind")}
    return out


def load_kubeadm_config(path: Path) -> KubeadmConfig:
    """--kubeadm-config: a multi-document YAML file, each document by its kind. apiVersion may be
    left out; given, it is the one tkctl renders."""
    try:
        documents = [d for d in yaml.safe_load_all(path.read_text()) if d is not None]
    except yaml.YAMLError as err:
        raise ValueError(f"{path} is not YAML: {err}") from err
    out: KubeadmConfig = {}
    for i, d in enumerate(documents, start=1):
        if not isinstance(d, dict):
            raise ValueError(f"{path}: document {i} is not a mapping")
        if "kind" not in d:
            raise ValueError(f"{path}: document {i} has no kind")
        kind = _kubeadm_kind(d["kind"])
        api = d.get("apiVersion", KUBEADM_KINDS[kind])
        if api != KUBEADM_KINDS[kind]:
            raise ValueError(f"{path}: {kind} is {KUBEADM_KINDS[kind]}, not {api}")
        if kind in out:
            raise ValueError(f"{path}: {kind} twice")
        out[kind] = {k: x for k, x in d.items() if k not in ("apiVersion", "kind")}
    return out


class Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# ---- what the user writes: a -f file, or the flags turned into the same shape


class UserHost(Strict):
    """A host of a multi-host cluster: the name cluster.yaml and the output call it, and how
    to reach it ([user@]host[:port]); no ssh (or `local`) means the host tkctl runs on."""

    name: str = Field(pattern=HOST_NAME)
    ssh: str | None = None

    @field_validator("ssh")
    @classmethod
    def _local_is_none(cls, v: str | None) -> str | None:
        return None if v == "local" else v


class NodeGroup(Strict):
    role: Role
    count: int = Field(default=1, ge=1)
    name: str | None = Field(default=None, pattern=NODE_NAME)
    cpu: int = Field(default=2, ge=1)
    memory: str = "4G"  # podman size (4G, 4096M); plan lower-cases it
    join: bool = True
    host: str | None = None  # multi-host: the host name, or "auto"/omitted for round-robin


class UserNetwork(Strict):
    nodes: IPv4Network | None = None
    router: IPv4Address | None = None
    apiserver_lb: Literal["proxy", "bgp"] | None = None
    routers: Literal[1, 2] | None = None
    vip: IPv4Address | None = None
    range: str | None = Field(default=None, pattern=RANGE)  # multi-host: A-B on the hosts' LAN
    router_hosts: list[str] | None = None  # multi-host: where the router container(s) run
    driver: Driver | None = None  # multi-host: how the containers sit on the LAN
    mtu: int | None = Field(default=None, ge=1280, le=16000)  # default: the host NIC's


class UserSpec(Strict):
    kubernetes: str | None = None
    cni: Literal["cilium"] = "cilium"
    datapath: Literal["auto", "netkit", "veth"] | None = None
    gvisor: bool = False
    network: UserNetwork | None = None
    nodes: list[NodeGroup]
    hosts: list[UserHost] | None = None  # present: a multi-host cluster
    cilium_values: CiliumValues | None = None  # extra Cilium Helm values, tkctl's own protected
    kubeadm_config: KubeadmConfig | None = None  # merged over tkctl's, tkctl's own protected

    @field_validator("cilium_values", mode="before")
    @classmethod
    def _cilium_values_raw(cls, v: Any) -> Any:
        return check_cilium_values_raw(v)

    @field_validator("cilium_values")
    @classmethod
    def _cilium_values(cls, v: CiliumValues | None) -> CiliumValues | None:
        return check_cilium_values(v)

    @field_validator("kubeadm_config")
    @classmethod
    def _kubeadm_config(cls, v: KubeadmConfig | None) -> KubeadmConfig | None:
        return check_kubeadm_config(v)


class Registry(Strict):
    """<data dir>/hosts.yaml on the operator: the hosts multi-host clusters are created on, in the
    order they were added (placement and driver bridge's subnets follow it), and the LAN addresses
    clusters may take. create copies what it uses into cluster.yaml, which alone counts after."""

    hosts: list[UserHost] = []
    ip_ranges: list[str] = []


class Metadata(Strict):
    name: str = Field(pattern=CLUSTER_NAME)


class UserCluster(Strict):
    apiVersion: Literal["taroko.io/v1alpha1"] = "taroko.io/v1alpha1"
    kind: Literal["Cluster"] = "Cluster"
    metadata: Metadata
    spec: UserSpec


class NodeRequest(Strict):
    """tkctl add node: what was asked for; plan_add turns it into a Node."""

    role: Role
    cpu: int | None = Field(default=None, ge=1)
    memory: str | None = Field(default=None, pattern=MEMORY)
    host: str | None = None  # multi-host: --host, else the least loaded host


def node_image(k8s: str) -> str:
    return f"ghcr.io/tarokolabs/tk8s/node:v{k8s}"


# ---- what the platform keeps in <state dir>/cluster.yaml


class Host(Strict):
    """A host of a multi-host cluster as plan recorded it, with the LAN interface the node
    network hangs off (the host's own default route interface). driver bridge records more: the
    host's LAN address (the next hop of the other hosts' routes), its node subnet and its router."""

    name: str = Field(pattern=HOST_NAME)
    ssh: str | None = None
    iface: str
    address: IPv4Address | None = None
    nodes: IPv4Network | None = None
    router: IPv4Address | None = None


class Node(Strict):
    role: Role
    name: str = Field(pattern=NODE_NAME)
    ip: IPv4Address
    cpu: int = Field(ge=1)
    memory: str = Field(pattern=MEMORY)
    join: bool = True
    host: str | None = None  # multi-host: the host this node's container runs on
    # the /24 Kubernetes gave the node for its pods, once it registered: what the host routes
    # straight to the node (control-plane-1 does not forward TCP to another node's pods)
    pod_cidr: IPv4Network | None = None


class Network(Strict):
    index: int = Field(ge=0, le=255)
    nodes: IPv4Network
    gateway: IPv4Address
    router: IPv4Address
    apiserver_lb: Literal["proxy", "bgp"] = "proxy"
    routers: Literal[1, 2] = 1  # two: VRRP floats `router` between them (.251 and .252)
    vip: IPv4Address | None = None  # bgp mode only: the anycast apiserver address, 172.23.N.1
    lb_range: str
    pods: IPv4Network
    services: IPv4Network
    range: str | None = Field(default=None, pattern=RANGE)  # multi-host: the reserved pool
    router_hosts: list[str] | None = None  # multi-host: one host per router container
    shim: IPv4Address | None = None  # multi-host: the operator's shim, when it runs nodes too
    # the LoadBalancer address reserved for the clustermesh-apiserver (its own LB-IPAM pool);
    # None on a cluster created before Cluster Mesh support
    mesh: IPv4Address | None = None
    driver: Driver | None = None  # multi-host only; None (a file from before it) means macvlan
    # driver bridge: the hosts' LAN (nodes/gateway/router above are then host 1's subnet)
    lan: IPv4Network | None = None
    lan_gateway: IPv4Address | None = None
    # the nodes' and the routers' MTU, the host NIC's when created (netavark's own default);
    # None on a cluster created before #124: its network and routers keep what they had
    mtu: int | None = Field(default=None, ge=1280, le=16000)

    @model_validator(mode="after")
    def _vip_follows_apiserver_lb(self) -> Network:
        if (self.apiserver_lb == "bgp") != (self.vip is not None):
            raise ValueError(
                "spec.network.vip is required with apiserver_lb: bgp and not allowed with "
                "apiserver_lb: proxy"
            )
        return self


class Router(Strict):
    """One router container of the cluster, derived from Network and never stored: with one
    router it is <cluster>-router at the floating address; with two, <cluster>-router-1 (.251,
    VRRP priority 200) and -2 (.252, 100) behind it."""

    name: str
    dir: str  # the state subdirectory (router, router-1, router-2)
    ip: IPv4Address
    priority: int | None
    host: str | None = None  # multi-host: the host it runs on


class Spec(Strict):
    kubernetes: str
    cni: Literal["cilium"]
    datapath: Literal["auto", "netkit", "veth"]
    datapath_resolved: Literal["netkit", "veth"] | None = None
    gvisor: bool
    network: Network
    nodes: list[Node] = Field(min_length=1)
    hosts: list[Host] | None = None  # present: a multi-host cluster
    cilium_values: CiliumValues | None = None  # the user's own Cilium Helm values, as written
    kubeadm_config: KubeadmConfig | None = None  # the user's own kubeadm settings, as written

    @field_validator("cilium_values", mode="before")
    @classmethod
    def _cilium_values_raw(cls, v: Any) -> Any:
        return check_cilium_values_raw(v)

    @field_validator("cilium_values")
    @classmethod
    def _cilium_values(cls, v: CiliumValues | None) -> CiliumValues | None:
        return check_cilium_values(v)

    @field_validator("kubeadm_config")
    @classmethod
    def _kubeadm_config(cls, v: KubeadmConfig | None) -> KubeadmConfig | None:
        return check_kubeadm_config(v)

    @model_validator(mode="after")
    def _hosts_consistent(self) -> Spec:
        """hosts, range and the placement fields come and go together, and every placement
        names a listed host."""
        net = self.network
        if (self.hosts is None) != (net.range is None):
            raise ValueError("spec.hosts and spec.network.range go together")
        if self.hosts is None:
            if any(n.host is not None for n in self.nodes):
                raise ValueError("a node has a host on a single-host cluster (no spec.hosts)")
            if net.router_hosts is not None:
                raise ValueError("spec.network.router_hosts needs spec.hosts")
            return self
        names: list[str] = []
        for h in self.hosts:
            if h.name in names:
                raise ValueError(f"host name {h.name} is used twice")
            names.append(h.name)
        if sum(1 for h in self.hosts if h.ssh is None) > 1:
            raise ValueError("at most one host without ssh (the one tkctl runs on)")
        for n in self.nodes:
            if n.host not in names:
                raise ValueError(f"node host {n.host} is not in spec.hosts")
        bridge = net.driver == "bridge"
        if bridge and net.router_hosts != names:
            raise ValueError("router_hosts must name every host, in order, with driver: bridge")
        if not bridge and (net.router_hosts is None or len(net.router_hosts) != net.routers):
            raise ValueError(f"router_hosts must name {net.routers} hosts")
        for r in net.router_hosts or []:
            if r not in names:
                raise ValueError(f"router host {r} is not in spec.hosts")
        recorded = [h for h in self.hosts if (h.address, h.nodes, h.router) != (None, None, None)]
        if bridge:
            if len(recorded) != len(self.hosts) or any(
                None in (h.address, h.nodes, h.router) for h in self.hosts
            ):
                raise ValueError("every host needs address, nodes and router with driver: bridge")
            if net.lan is None or net.lan_gateway is None:
                raise ValueError(
                    "spec.network.lan and lan_gateway are required with driver: bridge"
                )
        elif recorded or net.lan is not None or net.lan_gateway is not None:
            raise ValueError("host subnets and the LAN are only recorded with driver: bridge")
        return self


class Status(Strict):
    phase: Literal["Creating", "Ready"]
    completed: dict[str, datetime] = {}
    tk8s: str  # the tk8s version that created the cluster
    # True from the version that sizes nodes (capacity/allocatable from cpu/memory); a cluster
    # created before it keeps today's units and reports the host, and verify skips the check.
    node_capacity: bool = False
    operator: str | None = None  # multi-host: the hostname of the machine that manages it
    # Cluster Mesh: cni records the cluster id (index + 1) and the Cilium version it installed;
    # a cluster without them was created before mesh support and cannot connect. mesh lists
    # the clusters this one is connected to.
    cluster_id: int | None = None
    cilium: str | None = None
    mesh: list[str] = []


class Cluster(Strict):
    apiVersion: Literal["taroko.io/v1alpha1"] = "taroko.io/v1alpha1"
    kind: Literal["Cluster"] = "Cluster"
    metadata: Metadata
    spec: Spec
    status: Status | None = None

    @property
    def name(self) -> str:
        return self.metadata.name

    @property
    def domain(self) -> str:
        return f"{self.name}.k8s"

    @property
    def endpoint_ip(self) -> IPv4Address:
        """What api.<cluster>.k8s resolves to on the operator: the router in proxy mode, the VIP
        in bgp mode; with driver bridge the router of the operator's host (host 1 when it runs
        no node), each node resolving it to its own host's router."""
        net = self.spec.network
        if self.is_bridge:
            router = self.entry_host.router
            assert router is not None
            return router
        return net.vip if net.vip is not None else net.router

    @property
    def floating_ip(self) -> IPv4Address:
        """The nodes' gateway and, in proxy mode, the apiserver entry: the one router's address,
        or the VRRP address the two routers share."""
        return self.spec.network.router

    @property
    def multi_host(self) -> bool:
        return self.spec.hosts is not None

    @property
    def driver(self) -> Driver:
        """The multi-host node network driver; a cluster.yaml from before the field is macvlan."""
        return self.spec.network.driver or "macvlan"

    @property
    def is_bridge(self) -> bool:
        return self.multi_host and self.driver == "bridge"

    def host(self, name: str) -> Host:
        for h in self.spec.hosts or []:
            if h.name == name:
                return h
        raise KeyError(f"cluster {self.name} has no host {name}")

    @property
    def operator_host(self) -> Host | None:
        """The host tkctl runs on when it is one of the cluster's hosts (the entry without ssh)."""
        return next((h for h in self.spec.hosts or [] if h.ssh is None), None)

    @property
    def entry_host(self) -> Host:
        """driver bridge: whose router the operator's kubeconfig points at: the operator's own
        host, or host 1 when the operator runs no node."""
        return self.operator_host or (self.spec.hosts or [])[0]

    @property
    def host_names(self) -> list[str]:
        return [h.name for h in self.spec.hosts or []]

    @property
    def range_start(self) -> IPv4Address:
        """The first address of the reserved LAN range (multi-host): the router's floating one."""
        if self.spec.network.range is None:
            raise ValueError(f"cluster {self.name} has no spec.network.range (single host)")
        return IPv4Address(self.spec.network.range.split("-")[0])

    def host_of(self, container: str) -> str | None:
        """The host a node or router container runs on; None on a single-host cluster or for a
        name the cluster does not have."""
        for n in self.spec.nodes:
            if n.name == container:
                return n.host
        for r in self.routers:
            if r.name == container:
                return r.host
        return None

    @property
    def routers(self) -> list[Router]:
        """On a single host router-1 and -2 sit at .251/.252 of the node subnet; on several hosts
        at the two addresses after the floating one in the range."""
        net = self.spec.network
        if self.is_bridge:
            out: list[Router] = []
            for k, h in enumerate(self.spec.hosts or [], start=1):
                assert h.router is not None
                out.append(
                    Router(
                        name=f"{self.name}-router-{k}",
                        dir=f"router-{k}",
                        ip=h.router,
                        priority=None,
                        host=h.name,
                    )
                )
            return out
        hosts: list[str | None] = [None, None]
        if net.router_hosts is not None:
            hosts = list(net.router_hosts)
        if net.routers == 1:
            return [
                Router(
                    name=f"{self.name}-router",
                    dir="router",
                    ip=net.router,
                    priority=None,
                    host=hosts[0],
                )
            ]
        if net.range is None:
            base = int(net.nodes.network_address)
            first, second = IPv4Address(base + 251), IPv4Address(base + 252)
        else:
            first, second = self.range_start + 1, self.range_start + 2
        n = self.name
        return [
            Router(name=f"{n}-router-1", dir="router-1", ip=first, priority=200, host=hosts[0]),
            Router(name=f"{n}-router-2", dir="router-2", ip=second, priority=100, host=hosts[1]),
        ]

    @property
    def control_planes(self) -> list[Node]:
        return [n for n in self.spec.nodes if n.role == "control-plane"]

    @property
    def workers(self) -> list[Node]:
        return [n for n in self.spec.nodes if n.role == "worker"]

    @property
    def first_control_plane(self) -> Node:
        return self.spec.nodes[0]  # plan guarantees the first entry is a control plane

    @property
    def node_image(self) -> str:
        return node_image(self.spec.kubernetes)


# ---- YAML in


class ClusterFileError(Exception):
    """A cluster file that does not parse or validate; the message names the field."""


class _Loader(yaml.SafeLoader):
    """SafeLoader that refuses duplicate keys (PyYAML keeps the last one silently)."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen: set[Any] = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in seen:
                raise yaml.YAMLError(
                    f"duplicate key {key!r} at line {key_node.start_mark.line + 1}"
                )
            seen.add(key)
        return super().construct_mapping(node, deep)


def _parse(text: str, where: str) -> Any:
    try:
        return yaml.load(text, Loader=_Loader)  # _Loader is a SafeLoader: no arbitrary objects
    except yaml.YAMLError as err:
        raise ClusterFileError(f"{where}: {err}") from err


def _first_error(where: str, err: ValidationError) -> str:
    """One line, naming the field and, for a scalar, the value that was given."""
    e = err.errors()[0]
    loc = ".".join(str(p) for p in e["loc"]) or "document"
    given = e.get("input")
    got = f" (got {given!r})" if isinstance(given, str | int | float | bool) else ""
    return f"{where}: {loc}: {e['msg']}{got}"


def load_user_text(text: str, where: str = "cluster file") -> UserCluster:
    raw = _parse(text, where)
    if isinstance(raw, dict) and "status" in raw:
        raise ClusterFileError(f"{where}: status is written by tkctl, not given in a cluster file")
    try:
        return UserCluster.model_validate(raw)
    except ValidationError as err:
        raise ClusterFileError(_first_error(where, err)) from err


def load_user_file(path: Path) -> UserCluster:
    return load_user_text(path.read_text(), str(path))


def load_text(text: str, where: str = "cluster.yaml") -> Cluster:
    try:
        return Cluster.model_validate(_parse(text, where))
    except ValidationError as err:
        raise ClusterFileError(_first_error(where, err)) from err


def load(path: Path) -> Cluster:
    return load_text(path.read_text(), str(path))


def load_registry(path: Path) -> Registry:
    """No file is an empty registry."""
    if not path.exists():
        return Registry()
    try:
        return Registry.model_validate(_parse(path.read_text(), str(path)) or {})
    except ValidationError as err:
        raise ClusterFileError(_first_error(str(path), err)) from err


# ---- YAML out


class _Quoted(str):
    """Dumped with double quotes: the Kubernetes version must not read like a float."""


class _Dumper(yaml.SafeDumper):
    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        super().increase_indent(flow, False)  # lists indented under their key, kubectl style


_Dumper.add_representer(
    _Quoted, lambda d, v: d.represent_scalar("tag:yaml.org,2002:str", str(v), style='"')
)


def dumps(cluster: Cluster) -> str:
    data = cluster.model_dump(mode="json", exclude_none=True)
    data["spec"]["kubernetes"] = _Quoted(data["spec"]["kubernetes"])
    if data.get("status", {}).get("mesh") == []:  # not connected: say nothing
        del data["status"]["mesh"]
    return yaml.dump(data, Dumper=_Dumper, sort_keys=False, default_flow_style=False)


def dumps_registry(reg: Registry) -> str:
    data = reg.model_dump(mode="json")
    for h in data["hosts"]:
        h["ssh"] = h["ssh"] or "local"  # say it, rather than a bare null
    return yaml.dump(data, Dumper=_Dumper, sort_keys=False, default_flow_style=False)


def peek(path: Path) -> tuple[int | None, str | None]:
    """(spec.network.index, spec.kubernetes) of any cluster.yaml on the host, however old or
    broken: subnet allocation and store pruning must not be blocked by another cluster's file."""
    try:
        return peek_text(path.read_text())
    except OSError:
        return None, None


def peek_text(text: str) -> tuple[int | None, str | None]:
    """peek() for a file already read (a copy on another host)."""
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError:
        return None, None
    spec = raw.get("spec") if isinstance(raw, dict) else None
    if not isinstance(spec, dict):
        return None, None
    net = spec.get("network")
    index = net.get("index") if isinstance(net, dict) else None
    k8s = spec.get("kubernetes")
    return (index if isinstance(index, int) else None, str(k8s) if k8s is not None else None)


def peek_multi_text(text: str) -> tuple[str | None, list[str]]:
    """(spec.network.range, the host names) of any cluster.yaml, as tolerant as peek()."""
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError:
        return None, []
    spec = raw.get("spec") if isinstance(raw, dict) else None
    if not isinstance(spec, dict):
        return None, []
    net, hosts = spec.get("network"), spec.get("hosts")
    rng = net.get("range") if isinstance(net, dict) else None
    names = [h["name"] for h in hosts or [] if isinstance(h, dict) and "name" in h]
    return (rng if isinstance(rng, str) else None, [str(n) for n in names])
