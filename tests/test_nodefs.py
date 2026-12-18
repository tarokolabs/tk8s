"""The files a sized node mounts over /proc/meminfo, the cpu and node directories of
sysfs, and the systemd and kubelet drop-ins, rendered from its cpu and memory alone."""

from ipaddress import IPv4Address
from pathlib import Path

from tk8s import model
from tk8s.create import nodefs

D = Path("/opt/taroko/clusters/demo/nodes/demo-worker-1")


def node(cpu: int, memory: str) -> model.Node:
    return model.Node(
        role="worker", name="demo-worker-1", ip=IPv4Address("172.22.0.2"), cpu=cpu, memory=memory
    )


def test_memory_bytes_follows_podman_binary_units() -> None:
    assert nodefs.memory_bytes("4g") == 4 * 2**30
    assert nodefs.memory_bytes("4096m") == 4 * 2**30
    assert nodefs.memory_bytes("6G") == 6 * 2**30


def test_files_are_the_meminfo_the_drop_ins_and_the_fake_sysfs() -> None:
    f = nodefs.files(D, node(2, "4g"))
    assert [str(p.relative_to(D)) for p in f] == [
        "meminfo",
        "kubelet-reserved.conf",
        "kubelet-config-dir.conf",
        "kubepods-cpus.conf",
        "sys-node/possible",
        "sys-cpu-2/online",
        "sys-cpu-2/possible",
        "sys-cpu-2/present",
        "sys-cpu-2/cpu0/online",
        "sys-cpu-2/cpu1/online",
    ]
    assert f[D / "meminfo"] == "MemTotal: 4194304 kB\nSwapTotal: 0 kB\n"
    assert f[D / "kubelet-reserved.conf"] == (
        "apiVersion: kubelet.config.k8s.io/v1beta1\nkind: KubeletConfiguration\n"
        "kubeReserved:\n  cpu: 500m\n  memory: 512Mi\n"
    )
    assert f[D / "kubelet-config-dir.conf"] == (
        "# tkctl: the kubelet also reads /etc/kubernetes/kubelet.conf.d (kubeReserved)\n"
        "[Service]\n"
        'Environment="KUBELET_CONFIG_ARGS=--config=/var/lib/kubelet/config.yaml '
        '--config-dir=/etc/kubernetes/kubelet.conf.d"\n'
    )
    assert f[D / "kubepods-cpus.conf"].endswith("\n[Slice]\nAllowedCPUs=0-8191\n")
    assert f[D / "sys-cpu-2/online"] == "0-1\n"


def test_m_sized_memory_renders_the_same_kb() -> None:
    assert nodefs.files(D, node(2, "4096m"))[D / "meminfo"].startswith("MemTotal: 4194304 kB\n")


def test_the_cpus_can_be_counted_but_not_identified() -> None:
    """cAdvisor counts the cpuN directories only while there is no node* to walk, and reports no
    cpu ids only while none of them has a topology; with ids the kubelet pins kubepods to them."""
    for cpu in (1, 2, 33):
        paths = [p.relative_to(D) for p in nodefs.files(D, node(cpu, "64g"))]
        assert not [p for p in paths if p.parts[0] == "sys-node" and p.parts[1].startswith("node")]
        assert not [p for p in paths if "topology" in p.parts]
        dirs = {p.parts[1] for p in paths if p.parts[0] == f"sys-cpu-{cpu}" and len(p.parts) == 3}
        assert dirs == {f"cpu{i}" for i in range(cpu)}
    assert nodefs.files(D, node(1, "2g"))[D / "sys-cpu-1/online"] == "0\n"
    assert nodefs.files(D, node(33, "64g"))[D / "sys-cpu-33/online"] == "0-32\n"


def test_mounts_are_six_volume_lines_each_on_its_own_line() -> None:
    assert nodefs.mounts(D, node(2, "4g")) == (
        f"\nVolume={D}/meminfo:/proc/meminfo:ro"
        f"\nVolume={D}/sys-cpu-2:/sys/devices/system/cpu:ro"
        f"\nVolume={D}/sys-node:/sys/devices/system/node:ro"
        f"\nVolume={D}/kubelet-reserved.conf"
        ":/etc/kubernetes/kubelet.conf.d/10-tk8s-reserved.conf:ro"
        f"\nVolume={D}/kubelet-config-dir.conf"
        ":/etc/systemd/system/kubelet.service.d/20-tk8s-config-dir.conf:ro"
        f"\nVolume={D}/kubepods-cpus.conf"
        ":/etc/systemd/system/kubepods.slice.d/50-tk8s-cpus.conf:ro"
    )


def test_quantities_and_expected_allocatable() -> None:
    assert nodefs.cpu_milli("2") == 2000 and nodefs.cpu_milli("1500m") == 1500
    assert nodefs.quantity_bytes("4Gi") == 4 * 2**30
    assert nodefs.quantity_bytes("3084Mi") == 3084 * 2**20
    assert nodefs.quantity_bytes("32873260Ki") == 32873260 * 1024
    assert nodefs.quantity_bytes("123") == 123
    assert nodefs.expected_allocatable(node(2, "4g")) == (1500, 3084 * 2**20)
    assert nodefs.expected_allocatable(node(4, "6g")) == (3500, 5132 * 2**20)
