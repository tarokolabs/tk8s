"""nodefs: the files that make a node's kubelet see the cpu and memory cluster.yaml asked for.

podman's --cpus/--memory only set the container's cgroup. The kubelet sizes the node through
cAdvisor, which never looks at the cgroup: memory is MemTotal from /proc/meminfo, the cpu count is
what sysfs lists. So a node reported the whole host, the scheduler overcommitted it and eviction
never fired before the kernel's OOM killer.

Rendered here per node and bind-mounted by the node's Quadlet unit:
- meminfo over /proc/meminfo: MemTotal is the node's memory (the two lines cAdvisor reads).
- sys-cpu-<n> over /sys/devices/system/cpu and sys-node over /sys/devices/system/node: n cpus to
  count and nothing to identify them by. With no node* to walk, cAdvisor counts the cpuN
  directories; with no topology in them it reports no cpu ids. The ids matter: the kubelet writes
  every id it knows into kubepods.slice's cpuset on each start, so a cpu0..n-1 that looks real pins
  the pods of every node on the host to the same n cpus. How much a node may use is podman's
  --cpus, on whichever cpus are free.
- kubepods-cpus.conf, a drop-in of kubepods.slice. Without ids the kubelet sets no cpuset, systemd
  then leaves the cpuset controller off and the first kubelet start of every boot fails ("missing
  controllers: cpuset"). Asking for a range turns it on; this one is wider than any host, so it
  limits nothing (the kernel refuses a cpu it does not have, systemd logs that and goes on).
- kubelet-reserved.conf into the kubelet's --config-dir: kubeReserved alone. With capacity now the
  node's own size there is nothing to put in systemReserved; the kubelet turns the reservation into
  the kubepods cgroup limit and the allocatable eviction signal itself.
- kubelet-config-dir.conf, the systemd drop-in that adds --config-dir to the kubelet's command line.
"""

from pathlib import Path

from .. import model

KUBE_RESERVED_CPU_MILLI = 500
KUBE_RESERVED_MEMORY = 512 * 2**20
EVICTION_MEMORY = 500 * 2**20  # evictionHard memory.available in templates/init-config.yaml

MEMINFO_MOUNT = "/proc/meminfo"
SYS_CPU_MOUNT = "/sys/devices/system/cpu"
SYS_NODE_MOUNT = "/sys/devices/system/node"
DROP_IN_MOUNT = "/etc/kubernetes/kubelet.conf.d/10-tk8s-reserved.conf"
CONFIG_DIR_MOUNT = "/etc/systemd/system/kubelet.service.d/20-tk8s-config-dir.conf"
KUBEPODS_MOUNT = "/etc/systemd/system/kubepods.slice.d/50-tk8s-cpus.conf"

KUBEPODS_CPUS = (
    "# tkctl: keeps the cpuset controller on for kubepods; wider than any host, so no limit\n"
    "[Slice]\n"
    "AllowedCPUs=0-8191\n"
)

DROP_IN = (
    "apiVersion: kubelet.config.k8s.io/v1beta1\n"
    "kind: KubeletConfiguration\n"
    "kubeReserved:\n"
    f"  cpu: {KUBE_RESERVED_CPU_MILLI}m\n"
    f"  memory: {KUBE_RESERVED_MEMORY // 2**20}Mi\n"
)


# The kubelet learns --config-dir from a systemd drop-in mounted next to kubeadm's 10-kubeadm.conf,
# not from the image: an image flag would point at a directory that does not exist on a node whose
# /etc volume was filled from the image without the mount (add node on a cluster from before), and
# the floating node:v<k8s> tag makes "which image is this host running" unknowable.
CONFIG_DIR_DROP_IN = (
    "# tkctl: the kubelet also reads /etc/kubernetes/kubelet.conf.d (kubeReserved)\n"
    "[Service]\n"
    'Environment="KUBELET_CONFIG_ARGS=--config=/var/lib/kubelet/config.yaml '
    '--config-dir=/etc/kubernetes/kubelet.conf.d"\n'
)


def memory_bytes(memory: str) -> int:
    """podman's size: <n>g is n GiB, <n>m is n MiB."""
    n, unit = int(memory[:-1]), memory[-1].lower()
    return n * (2**30 if unit == "g" else 2**20)


def node_dir(state: Path, name: str) -> Path:
    return state / "nodes" / name


def _sys_cpu(dir: Path, cpus: int) -> Path:
    """Named after the count: a resume with another cpu mounts another directory, and no cpuN of
    the old one is left to be counted."""
    return dir / f"sys-cpu-{cpus}"


def files(dir: Path, node: model.Node) -> dict[Path, str]:
    """Every file under the node's directory, in write order."""
    kb = memory_bytes(node.memory) // 1024
    cpu = _sys_cpu(dir, node.cpu)
    cpus = "0\n" if node.cpu == 1 else f"0-{node.cpu - 1}\n"
    return {
        dir / "meminfo": f"MemTotal: {kb} kB\nSwapTotal: 0 kB\n",
        dir / "kubelet-reserved.conf": DROP_IN,
        dir / "kubelet-config-dir.conf": CONFIG_DIR_DROP_IN,
        dir / "kubepods-cpus.conf": KUBEPODS_CPUS,
        dir / "sys-node" / "possible": "0\n",
        cpu / "online": cpus,
        cpu / "possible": cpus,
        cpu / "present": cpus,
        **{cpu / f"cpu{i}" / "online": "1\n" for i in range(node.cpu)},
    }


def mounts(dir: Path, node: model.Node) -> str:
    """The Volume= lines of the node's unit, each on a new line (the template's $node_mounts)."""
    return (
        f"\nVolume={dir}/meminfo:{MEMINFO_MOUNT}:ro"
        f"\nVolume={_sys_cpu(dir, node.cpu)}:{SYS_CPU_MOUNT}:ro"
        f"\nVolume={dir}/sys-node:{SYS_NODE_MOUNT}:ro"
        f"\nVolume={dir}/kubelet-reserved.conf:{DROP_IN_MOUNT}:ro"
        f"\nVolume={dir}/kubelet-config-dir.conf:{CONFIG_DIR_MOUNT}:ro"
        f"\nVolume={dir}/kubepods-cpus.conf:{KUBEPODS_MOUNT}:ro"
    )


# ---- what the kubelet reports, for verify

_SUFFIX = {"Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40}


def cpu_milli(q: str) -> int:
    """A Kubernetes cpu quantity in millicores: "2" -> 2000, "1500m" -> 1500."""
    return int(q[:-1]) if q.endswith("m") else int(q) * 1000


def quantity_bytes(q: str) -> int:
    """A Kubernetes memory quantity in bytes: 4Gi, 3084Mi, 32873260Ki or plain bytes."""
    for suffix, mult in _SUFFIX.items():
        if q.endswith(suffix):
            return int(q[: -len(suffix)]) * mult
    return int(q)


def expected_allocatable(node: model.Node) -> tuple[int, int]:
    """(cpu millicores, memory bytes) the kubelet should report as allocatable."""
    return (
        node.cpu * 1000 - KUBE_RESERVED_CPU_MILLI,
        memory_bytes(node.memory) - KUBE_RESERVED_MEMORY - EVICTION_MEMORY,
    )
