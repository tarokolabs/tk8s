"""tkctl: kubectl-style verbs. Flags become a cluster definition, phases do the work."""

import argparse
import contextlib
import io
import os
import shutil
import sys
from pathlib import Path

from . import images, lifecycle, mesh, model, verify, versions
from .args import UsageError, add_create_flags
from .create.plan import PlanError
from .datatree import PreflightError
from .host import HostError
from .hosts import HostsError
from .phases import PhaseFailed, tk8s_version
from .registry import RegistryError
from .verbs import (
    HOME,
    cmd_add_node,
    cmd_cluster,
    cmd_connect,
    cmd_create,
    cmd_delete_cluster,
    cmd_delete_node,
    cmd_disconnect,
    cmd_get_clusters,
    cmd_images,
    cmd_join_node,
    cmd_registry,
    cmd_verify,
)

USAGE = """\
tkctl: create and manage tk8s Kubernetes clusters on one podman host or several (--multi-host).

Usage:
  tkctl [-v] <verb> <noun> ...   (-v, --verbose: also print each `$ command`; goes anywhere)
  tkctl create cluster [NAME] [flags]
  tkctl create cluster --list-phases
  tkctl delete cluster NAME [--yes] [--phase P] [--list-phases]
  tkctl get clusters
  tkctl describe cluster NAME [-o yaml]
  tkctl stop cluster NAME
  tkctl start cluster NAME
  tkctl use cluster NAME
  tkctl verify cluster NAME [--phase P] [--list-phases]
  tkctl connect cluster A B [C...]
                         (Cilium Cluster Mesh between clusters managed from this host; every
                         member is connected to every other)
  tkctl disconnect cluster A B
  tkctl add node CLUSTER --role worker|control-plane [--cpu N] [--memory SIZE] [--host NAME]
                         [--no-join]
  tkctl delete node CLUSTER NODE [--yes] [--phase P] [--list-phases]
  tkctl join node CLUSTER NODE
  tkctl add host NAME local|[USER@]HOST[:PORT]
                         (register a host for multi-host clusters, checked over ssh; `local` is
                         this host. Existing clusters do not change)
  tkctl get hosts
  tkctl delete host NAME
  tkctl add iprange A-B[,C-D]
                         (register addresses on the hosts' LAN that multi-host clusters may take)
  tkctl get ipranges
  tkctl delete iprange A-B[,C-D]
  tkctl pull images [--k8s VERSION] [--refresh]
                         (--refresh: pull the node image again even when its tag is present)
  tkctl get images [--k8s VERSION]
  tkctl delete images --k8s VERSION [--yes]
  tkctl version

Create flags:
  --control-planes N     control-plane nodes (default 1; odd, at most 5; every cluster has an
                         apiserver LB)
  --workers N            worker nodes (default 2)
  --cpu N                CPUs per node (default 2)
  --memory SIZE          memory per node, e.g. 4G or 4096M (default 4G)
  --k8s VERSION          Kubernetes version (default from versions.yaml)
  --gvisor               install the gVisor RuntimeClass (forces --datapath veth)
  --datapath MODE        cilium datapath: auto | netkit | veth (default auto)
  --cilium-set K=V       an extra Cilium Helm value (repeatable; true/false and integers typed,
                         the rest strings; tkctl's own settings cannot be overridden)
  --kubeadm-config FILE  kubeadm settings merged over tkctl's (InitConfiguration,
                         ClusterConfiguration, KubeletConfiguration; tkctl's own fields
                         cannot be overridden)
  --no-join              create the extra control planes but do not join them (HA exercise);
                         join later with: tkctl join node CLUSTER NODE
  --apiserver-lb proxy|bgp
                         how the apiserver is reached, with one control plane or several: proxy
                         (default; haproxy in the router) or bgp (an anycast VIP the control
                         planes announce to the router over BGP, ECMP and BFD)
  --routers N            router containers: 1 (default) or 2 (VRRP between them, the nodes'
                         gateway .253 floats; stop one with systemctl stop NAME-router-1.service)
  --multi-host           spread the nodes over every registered host (tkctl add host), all on
                         one LAN; control planes, workers and routers go round-robin. The
                         cluster's addresses come from the registered ones (tkctl add iprange)
  --hosts A,B            the same over these registered hosts only, in this order
  --ip-range POOL        give a multi-host cluster these LAN addresses instead: A-B segments,
                         comma-separated, the end may be a last octet (192.168.1.64-70,
                         192.168.1.80-89); router, nodes, the operator's shim, the 6th from
                         the end for Cluster Mesh, the last 5 as the LoadBalancer pool (one
                         goes to the shared Ingress entry at create).
                         With --network-driver bridge exactly 6: Cluster Mesh and the
                         LoadBalancer pool
  --network-driver macvlan|bridge
                         multi-host node network (default macvlan: every container on the LAN
                         with a MAC of its own; bridge: nodes behind each host's bridge, the
                         hosts route to each other and answer for the LoadBalancer addresses,
                         for a virtual switch that rejects other MACs, e.g. VMware without
                         MAC spoofing)
  --preset NAME          a named topology, printed expanded under [plan]; cannot be combined
                         with --control-planes/--workers/--apiserver-lb/--routers/--no-join/-f:
                           lab   --control-planes 1 --workers 2 --apiserver-lb proxy --routers 1
                           ha    --control-planes 3 --workers 3 --apiserver-lb bgp --routers 2
  -f FILE                cluster definition file; cannot be combined with topology flags
  --allow-overlap        allow subnets that overlap an existing cluster
  --dry-run              print the resolved cluster.yaml and generated files without changing
                         the host
  --phase P              run one phase (or one subtree, e.g. kubeadm) instead of all of them
  --skip-phases P,...    phases to skip

NAME must match ^[a-z][a-z0-9-]{0,15}$ (it becomes the DNS domain NAME.k8s).
Nouns are taken in the singular and the plural: get cluster is get clusters.
tkctl VERB NOUN --help prints the usage of that command alone.

Environment:
  TK_DATA_DIR            where clusters, CNI plugins and materials live (default /opt/taroko)
  TK_WULIN_DIR           teaching materials mounted into every node (default TK_DATA_DIR/wulin)
  TK_ASSUME_YES=1        skip confirmation prompts (same as --yes)
  TK_OFFLINE=1           never download: create and pull images fail on a missing image instead
                         of pulling
  TK_VERIFY_TIMEOUT      seconds to wait for each verify check (default 180, times TK_WAIT_SCALE)
  TK_WAIT_SCALE          multiply every wait limit (create, start, verify, node, mesh) by this
                         positive number, for slow machines (default 1)
"""

KNOWN_VERBS = {
    "create",
    "delete",
    "get",
    "describe",
    "stop",
    "start",
    "use",
    "verify",
    "connect",
    "disconnect",
    "add",
    "join",
    "pull",
    "version",
}
NOUNS = {
    "create": {"cluster"},
    "verify": {"cluster"},
    "pull": {"images"},
    "get": {"clusters", "images", "hosts", "ipranges"},
    "delete": {"cluster", "node", "images", "host", "iprange"},
    "describe": {"cluster"},
    "stop": {"cluster"},
    "start": {"cluster"},
    "use": {"cluster"},
    "connect": {"cluster"},
    "disconnect": {"cluster"},
    "add": {"node", "host", "iprange"},
    "join": {"node"},
}


def known_noun(verb: str, word: str) -> str:
    """The noun as the verb spells it: singular and plural are the same resource, like kubectl
    (get cluster, delete nodes). Any other word comes back as it is."""
    other = word.removesuffix("s") if word.endswith("s") else f"{word}s"
    return other if other in NOUNS.get(verb, ()) else word


# ---- plugins (kubectl's rule: tkctl-<a>-<b> before tkctl-<a>, longest match; built-ins win)


def plugins_on_path() -> list[str]:
    found: set[str] = set()
    for d in os.environ.get("PATH", "").split(os.pathsep):
        try:
            entries = list(Path(d).iterdir())
        except OSError:
            continue
        for f in entries:
            if f.name.startswith("tkctl-") and f.is_file() and os.access(f, os.X_OK):
                found.add(f.name[len("tkctl-") :])
    return sorted(found)


def plugin_argv(argv: list[str]) -> list[str] | None:
    """The plugin to hand over to, with its arguments, or None when no plugin matches."""
    words: list[str] = []
    for a in argv:
        if a.startswith("-"):
            break
        words.append(a)
    for n in range(len(words), 0, -1):
        path = shutil.which("tkctl-" + "-".join(words[:n]))
        if path:
            return [path, *argv[n:]]
    return None


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="tkctl", add_help=False)
    sub = ap.add_subparsers(dest="verb")
    create = sub.add_parser("create", add_help=False).add_subparsers(dest="noun")
    # no abbreviations: --work for --workers would slip past the --preset and -f no-mixing rules
    add_create_flags(create.add_parser("cluster", add_help=False, allow_abbrev=False))
    v = sub.add_parser("verify", add_help=False).add_subparsers(dest="noun")
    vc = v.add_parser("cluster", add_help=False)
    vc.add_argument("name", nargs="?")
    vc.add_argument("--phase")
    vc.add_argument("--list-phases", action="store_true")
    for verb in ("pull", "get", "delete"):
        nouns = sub.add_parser(verb, add_help=False).add_subparsers(dest="noun")
        p = nouns.add_parser("images", add_help=False)
        p.add_argument("--k8s")
        if verb == "pull":
            p.add_argument("--refresh", action="store_true")
        if verb == "delete":
            p.add_argument("--yes", action="store_true")
        if verb == "get":
            for noun in ("clusters", "hosts", "ipranges"):
                nouns.add_parser(noun, add_help=False)
        if verb == "delete":
            nouns.add_parser("host", add_help=False).add_argument("name", nargs="?")
            nouns.add_parser("iprange", add_help=False).add_argument("range", nargs="?")
            dc = nouns.add_parser("cluster", add_help=False)
            dc.add_argument("name", nargs="?")
            dc.add_argument("--yes", action="store_true")
            dc.add_argument("--phase")
            dc.add_argument("--list-phases", action="store_true")
            dn = nouns.add_parser("node", add_help=False)
            dn.add_argument("cluster", nargs="?")
            dn.add_argument("node", nargs="?")
            dn.add_argument("--yes", action="store_true")
            dn.add_argument("--phase")
            dn.add_argument("--list-phases", action="store_true")
    add = sub.add_parser("add", add_help=False).add_subparsers(dest="noun")
    ah = add.add_parser("host", add_help=False)
    ah.add_argument("name", nargs="?")
    ah.add_argument("target", nargs="?")
    add.add_parser("iprange", add_help=False).add_argument("range", nargs="?")
    an = add.add_parser("node", add_help=False)
    an.add_argument("cluster", nargs="?")
    an.add_argument("--role")
    an.add_argument("--cpu", type=int)
    an.add_argument("--memory")
    an.add_argument("--host")
    an.add_argument("--no-join", action="store_true")
    jn = (
        sub.add_parser("join", add_help=False)
        .add_subparsers(dest="noun")
        .add_parser("node", add_help=False)
    )
    jn.add_argument("cluster", nargs="?")
    jn.add_argument("node", nargs="?")
    for verb in ("describe", "stop", "start", "use"):
        nouns = sub.add_parser(verb, add_help=False).add_subparsers(dest="noun")
        p = nouns.add_parser("cluster", add_help=False)
        p.add_argument("name", nargs="?")
        if verb == "describe":
            p.add_argument("-o", dest="output", choices=["yaml"])
    cc = (
        sub.add_parser("connect", add_help=False)
        .add_subparsers(dest="noun")
        .add_parser("cluster", add_help=False)
    )
    cc.add_argument("names", nargs="*")
    dc2 = (
        sub.add_parser("disconnect", add_help=False)
        .add_subparsers(dest="noun")
        .add_parser("cluster", add_help=False)
    )
    dc2.add_argument("a", nargs="?")
    dc2.add_argument("b", nargs="?")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    # Every [phase] and `$` line lands in a redirected log as it happens, not when the buffer fills.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    try:
        return _main(args)
    except BrokenPipeError:
        # The reader went away (`tkctl … | head`): nothing left to say, and stdout is pointed at
        # /dev/null so the interpreter does not complain about the flush at exit.
        with contextlib.suppress(OSError, ValueError, io.UnsupportedOperation):
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
    except KeyboardInterrupt as err:
        print("tkctl: interrupted", file=sys.stderr)
        hint = getattr(err, "hint", None)  # create: which phase to resume from
        if hint:
            print(hint, file=sys.stderr)
        return 130
    except UsageError as err:
        print(f"tkctl: {err}", file=sys.stderr)
        return 1
    except (
        model.ClusterFileError,
        PlanError,
        PhaseFailed,
        images.ImagesError,
        HostError,
        HostsError,
        RegistryError,
        PreflightError,
        verify.VerifyError,
        lifecycle.ClusterError,
        mesh.MeshError,
    ) as err:
        print(f"tkctl: {err}", file=sys.stderr)
        hint = getattr(err, "hint", None)  # create: which phase to resume from
        if hint:
            print(hint, file=sys.stderr)
        return 1


def _usage_of(verb: str) -> str:
    return {
        "pull": "usage: tkctl pull images [--k8s VERSION] [--refresh]",
        "get": "usage: tkctl get clusters | tkctl get images [--k8s VERSION]",
        "delete": "usage: tkctl delete cluster NAME [--yes] | tkctl delete node CLUSTER NODE "
        "[--yes] | tkctl delete images --k8s VERSION [--yes]",
        "create": "usage: tkctl create cluster [NAME] [flags]",
        "verify": "usage: tkctl verify cluster NAME [--phase P]",
        "describe": "usage: tkctl describe cluster NAME [-o yaml]",
        "stop": "usage: tkctl stop cluster NAME",
        "start": "usage: tkctl start cluster NAME",
        "use": "usage: tkctl use cluster NAME",
        "connect": "usage: tkctl connect cluster A B [C...]",
        "disconnect": "usage: tkctl disconnect cluster A B",
        "add": "usage: tkctl add node CLUSTER --role worker|control-plane "
        "[--cpu N] [--memory SIZE] [--host NAME] [--no-join]",
        "join": "usage: tkctl join node CLUSTER NODE",
    }[verb]


def command_help(args: list[str]) -> str:
    """--help after a verb: its entries of USAGE, narrowed to the noun when there is one, and
    the flags section for create."""
    verb = args[0]
    noun = next((x for x in args[1:] if x in NOUNS.get(verb, ())), None)
    entries: list[str] = []
    for line in USAGE.split("Usage:\n")[1].split("\n\n")[0].splitlines():
        if line.startswith("  tkctl "):
            entries.append(line)
        else:  # the rest of the entry above
            entries[-1] += f"\n{line}"
    mine = [e for e in entries if e.split()[1] == verb and noun in (None, e.split()[2])]
    out = "Usage:\n" + "\n".join(mine) + "\n"
    if verb == "create":
        out += "\nCreate flags:\n" + USAGE.split("Create flags:\n")[1].split("\nEnvironment:")[0]
    return out.rstrip("\n") + "\n"


def _main(args: list[str]) -> int:
    if not args or args[0] in ("-h", "--help", "help"):
        print(USAGE, end="")
        plugins = plugins_on_path()
        if plugins:
            print(f"Plugins found on PATH: {' '.join(plugins)}   (tkctl <plugin> ...)")
        return 0 if args else 1
    # -v anywhere on the line (before or after the verb); a plugin's own -v is its business
    verbose = any(x in ("-v", "--verbose") for x in args)
    stripped = [x for x in args if x not in ("-v", "--verbose")]
    if stripped and stripped[0] in KNOWN_VERBS:
        args = stripped
    else:
        verbose = False
    verb = args[0]
    if verb in KNOWN_VERBS and len(args) > 1:
        args = [verb, known_noun(verb, args[1]), *args[2:]]
    if verb in KNOWN_VERBS and any(x in ("-h", "--help") for x in args):
        print(command_help(args), end="")
        return 0
    if verb == "version":
        print(f"tkctl {tk8s_version(HOME)}")
        print(f"kubernetes default {versions.load(HOME / 'versions.yaml').kubernetes.default}")
        return 0
    if verb not in KNOWN_VERBS:
        plugin = plugin_argv(args)
        if plugin is not None:  # the plugin replaces tkctl, with the caller's whole environment
            os.execvp(plugin[0], plugin)
        raise UsageError(f"unknown command '{verb}' (see tkctl --help)")
    noun = args[1] if len(args) > 1 else ""
    if noun not in NOUNS[verb]:
        raise UsageError(_usage_of(verb))
    try:
        a = build_parser().parse_args(args)
    except SystemExit as err:  # argparse already printed "unrecognized arguments: ..."
        return int(err.code or 1)
    a.verbose = verbose
    if a.verb == "create" and a.noun == "cluster":
        return cmd_create(a, args)
    if a.verb == "verify" and a.noun == "cluster":
        return cmd_verify(a)
    if a.verb == "get" and a.noun == "clusters":
        return cmd_get_clusters()
    if a.verb == "delete" and a.noun == "cluster":
        return cmd_delete_cluster(a)
    if a.verb == "add" and a.noun == "node":
        return cmd_add_node(a)
    if a.verb == "join" and a.noun == "node":
        return cmd_join_node(a)
    if a.verb == "delete" and a.noun == "node":
        return cmd_delete_node(a)
    if a.verb in ("describe", "stop", "start", "use") and a.noun == "cluster":
        return cmd_cluster(a.verb, a)
    if a.verb == "connect" and a.noun == "cluster":
        return cmd_connect(a)
    if a.verb == "disconnect" and a.noun == "cluster":
        return cmd_disconnect(a)
    if a.noun in ("host", "hosts", "iprange", "ipranges"):
        return cmd_registry(a.verb, a.noun, a)
    if a.noun == "images":
        return cmd_images(a.verb, a)
    raise UsageError(f"unknown command '{' '.join(args[:2])}' (see tkctl --help)")
