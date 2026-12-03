"""The user's own Cilium Helm values (spec.cilium_values, --cilium-set), next to tkctl's.

tkctl's settings in cni.tkctl_settings hold the cluster together: kube-proxy replacement, native
routing over the /21s, LB-IPAM with L2 announcements, the cluster identity Cluster Mesh keys on,
the Gateway API, Ingress and Hubble pieces verify checks. A user value that overrides one of them
would fail long after create, so those keys are refused in plan. Everything else goes to Helm as
written, after tkctl's own --set flags, and the same flags go to the install --dry-run that lists
the images (a value that adds an image gets it into the store that way).
"""

from collections.abc import Mapping, Sequence

Value = str | int | bool

# an entry ending in "." protects a whole subtree, any other entry is one exact key; a user key is
# also refused when it is an ancestor of a protected key (setting hubble=... as a whole)
PROTECTED: tuple[str, ...] = (
    "bpf.datapathMode",
    "bpf.masquerade",
    "bpf.lbExternalClusterIP",
    "cgroup.",
    "securityContext.privileged",
    "ipam.",
    "k8s.requireIPv4PodCIDR",
    "kubeProxyReplacement",
    "k8sServiceHost",
    "k8sServicePort",
    "l2announcements.",
    "routingMode",
    "autoDirectNodeRoutes",
    "directRoutingSkipUnreachable",
    "ipv4NativeRoutingCIDR",
    "cluster.",
    "clustermesh.",
    "gatewayAPI.",
    "ingressController.",
    "hubble.enabled",
    "hubble.relay.enabled",
    "hubble.ui.enabled",
    "hubble.peerService.",
)


def _protected(key: str) -> bool:
    for p in PROTECTED:
        if p.endswith("."):
            if key.startswith(p) or p.startswith(key + "."):
                return True
        elif key == p or p.startswith(key + "."):
            return True
    return False


def rejected(values: Mapping[str, Value]) -> list[str]:
    """The keys tkctl manages, sorted; empty when the values are all the user's to set."""
    return sorted(k for k in values if _protected(k))


def _helm(key: str, v: Value) -> list[str]:
    if isinstance(v, bool):
        return ["--set", f"{key}={str(v).lower()}"]
    if isinstance(v, int):
        return ["--set", f"{key}={v}"]
    if v.startswith("{") and v.endswith("}"):
        return ["--set", f"{key}={v}"]  # Helm's list syntax, {a,b}
    return ["--set-string", f"{key}={v.replace('\\', '\\\\').replace(',', '\\,')}"]


def set_args(values: Mapping[str, Value] | None) -> list[str]:
    """--set / --set-string flags for cilium install, sorted by key: bool and int typed, a
    string kept literal (so "true" stays a string), {a,b} passed through as a list."""
    if not values:
        return []
    out: list[str] = []
    for k in sorted(values):
        out += _helm(k, values[k])
    return out


def from_cli(pairs: Sequence[str]) -> dict[str, Value]:
    """--cilium-set KEY=VALUE, repeated: true/false and integers get their type, the rest stay
    strings (1.20 is a string); a later KEY wins."""
    out: dict[str, Value] = {}
    for pair in pairs:
        key, sep, raw = pair.partition("=")
        if not sep or not key:
            raise ValueError(f"wants KEY=VALUE, got {pair!r}")
        v: Value
        if raw in ("true", "false", "True", "False"):
            v = raw.lower() == "true"
        elif raw.lstrip("-").isdigit():
            v = int(raw)
        else:
            v = raw
        out[key] = v
    return out
