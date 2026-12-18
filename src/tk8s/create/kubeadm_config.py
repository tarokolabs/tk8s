"""The user's own kubeadm configuration (spec.kubeadm_config, --kubeadm-config), merged over the
init configuration tkctl renders.

Only kubeadm init reads it: ClusterConfiguration lands in the kubeadm-config ConfigMap and
KubeletConfiguration in kubelet-config, so every node that joins later gets the same. tkctl's own
fields hold the cluster together (the endpoint, the network, the node names, the runtime, the
images an offline create relies on, the audit log) and are refused by name in plan. tkctl's
defaults (the timeouts, the eviction thresholds) are only defaults: a user value replaces them.
"""

import copy
import json
from collections.abc import Mapping
from typing import Any

import yaml

from ..model import KubeadmConfig

# a dotted path protects itself and everything under it; a user value is also refused when it
# would replace a protected path as a whole (dns: null)
PROTECTED: dict[str, tuple[str, ...]] = {
    "InitConfiguration": (
        "localAPIEndpoint",
        # the first control plane's own: the name, the runtime, IfNotPresent for the preloaded
        # images, taints tkctl removes itself; and a kubelet flag or a patch here would reach that
        # one node only (the others join without it), so none of it is the user's
        "nodeRegistration",
        "patches",
        "certificateKey",  # tkctl keeps the one --upload-certs prints
        "skipPhases",  # tkctl tells a finished init by what its last phases leave behind
        "dryRun",
    ),
    "ClusterConfiguration": (
        "clusterName",
        "kubernetesVersion",  # spec.kubernetes
        "controlPlaneEndpoint",
        "networking",  # spec.network
        "certificatesDir",
        "imageRepository",
        "etcd.external",
        "etcd.local.dataDir",
        "etcd.local.imageRepository",
        "etcd.local.imageTag",
        "dns.imageRepository",
        "dns.imageTag",
        "dns.disabled",
    ),
    "KubeletConfiguration": (
        "cgroupDriver",
        "containerRuntimeEndpoint",
        "clusterDomain",
        "clusterDNS",
        "staticPodPath",
        "authentication",  # metrics-server and kubeadm rely on the webhook
        "authorization",
        # allocatable: verify checks it against tkctl's reservation, and kubeReserved comes from
        # a drop-in on every node that would win over a value here anyway
        "kubeReserved",
        "systemReserved",
        "enforceNodeAllocatable",
        "evictionHard.memory.available",
    ),
}
# what tkctl's own entries sit in: a user value there must keep the type (a null or a scalar
# would drop tkctl's entries with it)
STRUCTURE: dict[str, dict[str, type]] = {
    "ClusterConfiguration": {
        "apiServer": dict,
        "apiServer.extraArgs": list,
        "apiServer.extraVolumes": list,
        "apiServer.certSANs": list,
    },
    "KubeletConfiguration": {"evictionHard": dict, "evictionSoft": dict},
}
# where tkctl's own volumes are mounted in the apiserver
PROTECTED_MOUNTS = ("/opt/taroko", "/etc/localtime")
# entries of a name-keyed list that are tkctl's: the apiserver's audit log
PROTECTED_NAMES: dict[tuple[str, str], tuple[str, ...]] = {
    ("ClusterConfiguration", "apiServer.extraArgs"): ("audit-",),
    ("ClusterConfiguration", "apiServer.extraVolumes"): ("audit-logs", "host-localtime"),
}
_COMPONENTS = ("apiServer", "controllerManager", "scheduler", "etcd.local")
# v1beta4's name/value lists: merged by name, the user's entries replace every tkctl entry of the
# same name (a flag may repeat)
BY_NAME: dict[str, frozenset[str]] = {
    "ClusterConfiguration": frozenset(
        f"{c}.{f}" for c in _COMPONENTS for f in ("extraArgs", "extraEnvs", "extraVolumes")
    ),
}
APPENDED: dict[str, frozenset[str]] = {"ClusterConfiguration": frozenset({"apiServer.certSANs"})}


def _structure(kind: str, doc: Mapping[str, Any]) -> list[str]:
    """Paths where a user value would replace a map or list of tkctl's with something else."""
    bad: set[str] = set()
    for path, want in STRUCTURE.get(kind, {}).items():
        parts = path.split(".")
        cur: Any = doc
        for i, part in enumerate(parts):
            if part not in cur:
                break
            v = cur[part]
            expected = want if i == len(parts) - 1 else dict
            if not isinstance(v, expected):
                bad.add(f"{kind}.{'.'.join(parts[: i + 1])}")
                break
            cur = v
    return sorted(bad)


def _mounts(kind: str, doc: Mapping[str, Any]) -> list[str]:
    """User volumes mounted where tkctl's are (the audit log, the clock)."""
    if kind != "ClusterConfiguration":
        return []
    vols = (
        (doc.get("apiServer") or {}).get("extraVolumes")
        if isinstance(doc.get("apiServer"), dict)
        else None
    )
    if not isinstance(vols, list):
        return []
    return [
        f"{kind}.apiServer.extraVolumes[{v.get('name')}]"
        for v in vols
        if isinstance(v, dict) and str(v.get("mountPath", "")).rstrip("/") in PROTECTED_MOUNTS
    ]


def _leaves(d: Mapping[str, Any], prefix: str = "") -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    for k, v in d.items():
        path = f"{prefix}{k}"
        if isinstance(v, dict) and v:
            out += _leaves(v, path + ".")
        else:
            out.append((path, v))
    return out


def _named_protected(kind: str, path: str, v: Any) -> list[str]:
    guard = PROTECTED_NAMES.get((kind, path))
    if guard is None or not isinstance(v, list):
        return []
    names = [e.get("name") for e in v if isinstance(e, dict)]
    return [
        f"{kind}.{path}[{n}]"
        for n in names
        if isinstance(n, str)
        and any(n == g or (g.endswith("-") and n.startswith(g)) for g in guard)
    ]


def rejected(cfg: KubeadmConfig | None) -> list[str]:
    """The fields tkctl manages, kind.path, sorted; empty when all are the user's to set."""
    out: set[str] = set()
    for kind, doc in (cfg or {}).items():
        for path, v in _leaves(doc):
            # an empty map adds nothing; any other value at an ancestor (null, a scalar) would
            # replace the protected field with it
            replaces = v != {}
            hit = any(
                path == p or path.startswith(p + ".") or (replaces and p.startswith(path + "."))
                for p in PROTECTED.get(kind, ())
            )
            if hit:
                out.add(f"{kind}.{path}")
            out.update(_named_protected(kind, path, v))
        out.update(_structure(kind, doc))
        out.update(_mounts(kind, doc))
    return sorted(out)


def merge(kind: str, base: Mapping[str, Any], over: Mapping[str, Any]) -> dict[str, Any]:
    """over merged into a copy of base: maps recursively, the name-keyed lists by name,
    certSANs added to, any other value replaced."""
    return _merge(kind, base, over, "")


def _merge(
    kind: str, base: Mapping[str, Any], over: Mapping[str, Any], prefix: str
) -> dict[str, Any]:
    out = copy.deepcopy(dict(base))
    for k, v in over.items():
        path = f"{prefix}{k}"
        old = out.get(k)
        if isinstance(v, dict) and isinstance(old, dict):
            out[k] = _merge(kind, old, v, path + ".")
        elif isinstance(v, list) and isinstance(old, list) and path in BY_NAME.get(kind, ()):
            names = {e.get("name") for e in v if isinstance(e, dict)}
            kept = [e for e in old if not (isinstance(e, dict) and e.get("name") in names)]
            out[k] = kept + copy.deepcopy(v)
        elif isinstance(v, list) and isinstance(old, list) and path in APPENDED.get(kind, ()):
            out[k] = old + [x for x in v if x not in old]
        else:
            out[k] = copy.deepcopy(v)
    return out


def apply(text: str, cfg: KubeadmConfig | None) -> str:
    """The rendered init configuration with the user's documents merged in; the text untouched
    when there are none."""
    if not cfg:
        return text
    header = "".join(line + "\n" for line in text.splitlines() if line.startswith("#"))
    documents = [
        merge(d["kind"], d, cfg[d["kind"]]) if d["kind"] in cfg else d
        for d in yaml.safe_load_all(text)
    ]
    return header + yaml.safe_dump_all(
        documents, sort_keys=False, default_flow_style=False, width=1000, allow_unicode=True
    )


def _canonical(cfg: KubeadmConfig | None) -> str:
    """Types kept apart (True is not 1: kubeadm got true for one and 1 for the other)."""
    return json.dumps(cfg or {}, sort_keys=True, default=str)


def same(a: KubeadmConfig | None, b: KubeadmConfig | None) -> bool:
    return _canonical(a) == _canonical(b)


def describe(cfg: KubeadmConfig | None) -> list[str]:
    """The user's documents as YAML, two spaces in; none without any."""
    if not cfg:
        return []
    text = yaml.safe_dump(cfg, sort_keys=True, default_flow_style=False, allow_unicode=True)
    return [f"  {line}" for line in text.splitlines()]
