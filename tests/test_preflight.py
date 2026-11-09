from collections.abc import Callable
from pathlib import Path

import pytest

from tests.fixtures import argvs
from tk8s import model
from tk8s.create import preflight
from tk8s.create.preflight import PreflightError
from tk8s.host import FakeHost, Result
from tk8s.phases import Context, PhaseFailed, Runner


def good_host(host: FakeHost, uid: str = "1000") -> None:
    host.responses[("podman", "--version")] = Result(0, "podman version 5.4.2\n", "")
    host.responses[("stat", "-fc", "%T", "/sys/fs/cgroup")] = Result(0, "cgroup2fs\n", "")
    host.responses[("swapon",)] = Result(0, "", "")
    host.responses[("lsmod",)] = Result(0, "br_netfilter 32768 0\n", "")
    host.responses[("id", "-u")] = Result(0, f"{uid}\n", "")
    host.responses[("id", "-g")] = Result(0, "1000\n", "")
    host.responses[("id", "-un")] = Result(0, "student\n", "")
    host.dirs.add(Path("/run/systemd/system"))
    host_size(host, 8, 32873260)


def host_size(host: FakeHost, cpus: int, kb: int) -> None:
    host.responses[("nproc",)] = Result(0, f"{cpus}\n", "")
    host.files[Path("/proc/meminfo")] = f"MemTotal:       {kb} kB\nMemFree:        1 kB\n"


def test_good_host_passes_and_persists_sysctls(ctx: Context, host: FakeHost) -> None:
    good_host(host)
    Runner([preflight.PHASE]).run(ctx)
    a = [" ".join(x) for x in argvs(host)]
    assert (
        "sysctl -qw net.bridge.bridge-nf-call-iptables=0 net.bridge.bridge-nf-call-ip6tables=0"
    ) in a
    assert "sysctl -qw net.ipv4.ip_forward=1" in a
    conf = host.files[Path("/etc/sysctl.d/90-tk8s.conf")]
    assert "net.bridge.bridge-nf-call-iptables = 0" in conf and "net.ipv4.ip_forward = 1" in conf
    assert host.files[Path("/etc/modules-load.d/tk8s.conf")] == "br_netfilter\n"
    ok = [line for line in host.lines if line.startswith("  preflight ok: podman 5.4.2")]
    assert ok and ok[0].endswith(", host 8 cpu, 32102 MiB")


def test_data_tree_is_created_for_the_user(ctx: Context, host: FakeHost) -> None:
    good_host(host)
    preflight.data_dirs(ctx)
    made = [c for c in host.calls if c.argv[0] == "mkdir"]
    assert [c.argv[1] for c in made] == [
        str(ctx.paths.data_dir),
        str(ctx.paths.clusters_dir),
        str(ctx.paths.cni_dir),
        str(ctx.paths.images_dir),
        str(ctx.paths.cache_dir),
    ]
    assert all(c.sudo and c.argv[2] == "owner=1000:1000" for c in made)


def test_root_owned_dir_is_taken_over_another_users_is_refused(
    ctx: Context, host: FakeHost
) -> None:
    good_host(host)
    d = ctx.paths.clusters_dir
    host.dirs.add(d)
    host.unwritable.add(d)
    host.responses[("stat", "-c", "%u", str(d))] = Result(0, "0\n", "")
    preflight.data_dirs(ctx)
    assert ["chown", "1000:1000", str(d)] in argvs(host)
    host.calls.clear()
    host.responses[("stat", "-c", "%u", str(d))] = Result(0, "999\n", "")
    host.responses[("stat", "-c", "%U", str(d))] = Result(0, "someone\n", "")
    with pytest.raises(preflight.PreflightError, match=f"{d} is owned by someone, not student"):
        preflight.data_dirs(ctx)
    assert not any(c.argv[0] == "chown" for c in host.calls)


@pytest.mark.parametrize(
    ("break_it", "message"),
    [
        (
            lambda h: h.responses.update(
                {("podman", "--version"): Result(0, "podman version 4.9.3\n", "")}
            ),
            "podman 4.9.3 is too old",
        ),
        (
            lambda h: h.responses.update({("podman", "--version"): Result(127, "", "not found")}),
            "podman not found",
        ),
        (
            lambda h: h.responses.update(
                {("stat", "-fc", "%T", "/sys/fs/cgroup"): Result(0, "tmpfs\n", "")}
            ),
            "cgroup v2 is required",
        ),
        (
            lambda h: h.responses.update(
                {("swapon",): Result(0, "/dev/sda2 partition 2G 0B -1\n", "")}
            ),
            "swap is enabled",
        ),
        (lambda h: h.responses.update({("true",): Result(1, "", "")}), "sudo without a password"),
        (
            lambda h: h.responses.update({("curl", "--version"): Result(127, "", "")}),
            "curl not found",
        ),
    ],
)
def test_each_prerequisite_fails_by_name(
    ctx: Context, host: FakeHost, break_it: Callable[[FakeHost], None], message: str
) -> None:
    good_host(host)
    break_it(host)
    with pytest.raises(PhaseFailed, match=message):
        Runner([preflight.PHASE]).run(ctx)


def test_missing_br_netfilter_is_loaded(ctx: Context, host: FakeHost) -> None:
    good_host(host)
    host.responses[("lsmod",)] = Result(0, "overlay 1 0\n", "")
    Runner([preflight.PHASE]).run(ctx)
    assert ["modprobe", "br_netfilter"] in argvs(host)


def test_a_host_with_exactly_the_node_size_passes(ctx: Context, host: FakeHost) -> None:
    host_size(host, 2, 4 * 2**20)  # demo nodes are 2 cpu / 4g
    assert preflight.check_host_fits(ctx) == "host 2 cpu, 4096 MiB"


def test_a_host_one_core_short_names_the_node_and_both_numbers(
    ctx: Context, host: FakeHost
) -> None:
    host_size(host, 1, 4 * 2**20)
    with pytest.raises(
        PreflightError, match="node demo-control-plane-1 asks for 2 cpu, the host has 1"
    ):
        preflight.check_host_fits(ctx)


def test_a_host_one_kb_short_of_memory_is_refused(ctx: Context, host: FakeHost) -> None:
    host_size(host, 8, 4 * 2**20 - 1)
    with pytest.raises(PreflightError, match="asks for 4096 MiB memory, the host has 4095 MiB"):
        preflight.check_host_fits(ctx)


def test_an_unreadable_host_size_is_a_preflight_error_not_a_traceback(
    ctx: Context, host: FakeHost
) -> None:
    host.responses[("nproc",)] = Result(0, "\n", "")
    host.files[Path("/proc/meminfo")] = "MemTotal:       1 kB\n"
    with pytest.raises(PreflightError, match="cannot read the host's cpu count"):
        preflight.check_host_fits(ctx)
    host.responses[("nproc",)] = Result(0, "8\n", "")
    host.files[Path("/proc/meminfo")] = "MemFree:        1 kB\n"
    with pytest.raises(PreflightError, match="no MemTotal in /proc/meminfo"):
        preflight.check_host_fits(ctx)


# ---- several hosts

ROUTE_Q = ("ip", "-j", "route", "show", "default")
ADDR_Q = ("ip", "-j", "-4", "addr", "show", "dev", "ens18")
ROUTE = '[{"dst":"default","gateway":"192.168.1.1","dev":"ens18"}]'
ADDR = (
    '[{"ifname":"ens18","mtu":1500,"addr_info":[{"family":"inet","local":"192.168.1.230",'
    '"prefixlen":24,"scope":"global"}]}]'
)


def good_lan(host: FakeHost, kernel: str = "6.12.0", iface: str = "ens18") -> None:
    good_host(host)
    host.responses[ROUTE_Q] = Result(0, ROUTE.replace("ens18", iface), "")
    host.responses[("ip", "-j", "-4", "addr", "show", "dev", iface)] = Result(
        0, ADDR.replace("ens18", iface), ""
    )
    host.responses[("hostname",)] = Result(0, f"host-{id(host)}\n", "")
    host.responses[("uname", "-r")] = Result(0, f"{kernel}\n", "")
    host.responses[("arping",)] = Result(1, "", "")  # nobody answers
    host.responses[("xargs",)] = Result(123, "", "")  # nobody answers the parallel probe


def test_multi_host_preflight_checks_every_host_and_prints_one_line_each(
    multi_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = multi_ctx
    good_lans(hosts)
    Runner([preflight.PHASE]).run(ctx)
    out = "\n".join(hosts["a"].lines)
    for name in ("a", "b", "c"):
        assert f"  host {name}: preflight ok: podman 5.4.2" in out
    for h in hosts.values():
        assert ["sysctl", "-qw", "net.ipv4.ip_forward=1"] in argvs(h)
        assert Path("/etc/sysctl.d/90-tk8s.conf") in h.files
    # the pool was probed from the first host, every address, in one parallel run
    probe = next(c for c in hosts["a"].calls if c.argv[:1] == ["xargs"])
    probed = (probe.input or "").split()
    assert len(probed) == 17 and probed[0] == "192.168.1.64" and probed[-1] == "192.168.1.89"
    assert not any(c.argv[:1] in (["xargs"], ["arping"]) for c in hosts["b"].calls)
    assert "warning" not in out


def good_lans(hosts: dict[str, FakeHost]) -> None:
    """The three hosts of MULTI_YAML as preflight expects them (c reaches the LAN by eth0)."""
    for name, h in hosts.items():
        good_lan(h, iface="eth0" if name == "c" else "ens18")


def test_unreachable_host_is_named_with_the_ssh_advice(
    multi_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = multi_ctx
    good_lans(hosts)
    hosts["b"].responses[("true",)] = Result(255, "", "Host key verification failed.\n")
    with pytest.raises(
        PhaseFailed,
        match=r"host b: ssh failed \(Host key verification failed\.\); ssh to it once by hand",
    ):
        Runner([preflight.PHASE]).run(ctx)


def test_host_on_another_subnet_or_interface_is_refused(
    multi_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = multi_ctx
    good_lans(hosts)
    good_lan(hosts["c"], iface="eth9")
    with pytest.raises(
        PhaseFailed, match=r"host c: on 192.168.1.0/24 via eth9 .*, cluster.yaml says eth0"
    ):
        Runner([preflight.PHASE]).run(ctx)


def test_operator_off_the_lan_is_refused(
    multi_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = multi_ctx
    op = FakeHost()
    good_lan(op)
    op.responses[ADDR_Q] = Result(0, ADDR.replace("192.168.1.230", "10.0.0.5"), "")
    ctx.host = op
    good_lans(hosts)
    with pytest.raises(PhaseFailed, match="the operator host is not on the cluster's LAN"):
        Runner([preflight.PHASE]).run(ctx)


def test_same_named_foreign_cluster_on_a_host_is_refused(
    multi_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = multi_ctx
    good_lans(hosts)
    hosts["c"].dirs.add(Path("/etc/containers/systemd/demo"))  # units of another demo
    with pytest.raises(
        PhaseFailed, match=r"host c: a cluster named demo already exists there \(not managed"
    ):
        Runner([preflight.PHASE]).run(ctx)
    # our own copy there (a rerun) is fine
    ctx.save_cluster(ctx.require_cluster())
    Runner([preflight.PHASE]).run(ctx)


def test_addresses_in_use_are_listed_and_not_probed_on_a_rerun(
    multi_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = multi_ctx
    good_lans(hosts)
    taken = "Unicast reply from 192.168.1.80 [AA:BB:CC:DD:EE:FF]  0.6ms\n"
    hosts["a"].responses[("xargs",)] = Result(123, taken, "")
    with pytest.raises(
        PhaseFailed, match=r"addresses in use on the LAN: 192.168.1.80 \(AA:BB:CC:DD:EE:FF\)"
    ):
        Runner([preflight.PHASE]).run(ctx)
    hosts["b"].active.add("demo.target")  # a rerun: our own containers would answer
    Runner([preflight.PHASE]).run(ctx)


def test_network_manager_and_networkd_get_unmanaged_drop_ins(
    multi_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = multi_ctx
    good_lans(hosts)
    hosts["b"].dirs.add(Path("/etc/NetworkManager"))
    hosts["c"].active.add("systemd-networkd")
    Runner([preflight.PHASE]).run(ctx)
    nm = hosts["b"].files[Path("/etc/NetworkManager/conf.d/90-tk8s.conf")]
    assert "[keyfile]\nunmanaged-devices+=interface-name:tk8s-*\n" in nm
    assert ["nmcli", "general", "reload", "conf"] in argvs(hosts["b"])
    nd = hosts["c"].files[Path("/etc/systemd/network/90-tk8s-unmanaged.network")]
    assert "[Match]\nName=tk8s-*\n\n[Link]\nUnmanaged=yes\n" in nd
    assert ["networkctl", "reload"] in argvs(hosts["c"])
    assert Path("/etc/NetworkManager/conf.d/90-tk8s.conf") not in hosts["a"].files
    # a rerun finds the drop-ins as they are: no reload (networkd's drops the routes a bridge
    # cluster on the host put on the LAN interface)
    for h in hosts.values():
        h.calls.clear()
    Runner([preflight.PHASE]).run(ctx)
    assert ["networkctl", "reload"] not in argvs(hosts["c"])
    assert ["nmcli", "general", "reload", "conf"] not in argvs(hosts["b"])


def test_explicit_netkit_with_an_old_host_is_refused(
    multi_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = multi_ctx
    good_lans(hosts)
    good_lan(hosts["c"], kernel="6.1.0-30-amd64", iface="eth0")
    c = ctx.require_cluster()
    ctx.cluster = c.model_copy(update={"spec": c.spec.model_copy(update={"datapath": "netkit"})})
    with pytest.raises(
        PhaseFailed, match=r"host c: kernel 6\.1\.0-30-amd64 is too old for --datapath netkit"
    ):
        Runner([preflight.PHASE]).run(ctx)


def test_majority_warning_is_printed_by_preflight(
    multi_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = multi_ctx
    good_lans(hosts)
    c = ctx.require_cluster()
    moved = [
        n.model_copy(update={"host": "a"}) if n.name.endswith("plane-3") else n
        for n in c.spec.nodes
    ]
    ctx.cluster = c.model_copy(update={"spec": c.spec.model_copy(update={"nodes": moved})})
    Runner([preflight.PHASE]).run(ctx)
    assert (
        "  warning: host a holds 2 of 3 control planes; losing it stops the apiserver"
        in "\n".join(hosts["a"].lines)
    )


def test_single_host_preflight_output_is_unchanged(ctx: Context, host: FakeHost) -> None:
    good_host(host)
    Runner([preflight.PHASE]).run(ctx)
    assert host.lines[-1] == (
        "  preflight ok: podman 5.4.2, systemd, cgroup v2, swap off, host bridge-nf off, "
        "ip_forward on, " + str(ctx.paths.data_dir) + " owned by student, host 8 cpu, 32102 MiB"
    )
    assert not any(c.argv[:1] in (["arping"], ["uname"]) for c in host.calls)


def test_multi_host_preflight_checks_every_host_before_writing_anything(
    multi_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    """A refusal on host c must leave host a untouched: no sysctl file, no drop-in."""
    ctx, hosts = multi_ctx
    good_lans(hosts)
    hosts["c"].responses[("podman", "--version")] = Result(127, "", "")
    with pytest.raises(PhaseFailed, match="host c: podman not found"):
        Runner([preflight.PHASE]).run(ctx)
    assert Path("/etc/sysctl.d/90-tk8s.conf") not in hosts["a"].files
    assert not any(c.argv[:1] == ["sysctl"] for c in hosts["a"].calls)
    assert not any(c.argv[:1] == ["mkdir"] for c in hosts["a"].calls)


def test_same_named_interrupted_create_without_units_on_a_host_is_refused(
    multi_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = multi_ctx
    good_lans(hosts)
    other = model.dumps(ctx.require_cluster()).replace("operator: op", "operator: someone")
    hosts["c"].files[ctx.state_dir / "cluster.yaml"] = other  # no unit dir: plan died early there
    with pytest.raises(
        PhaseFailed, match=r"host c: a cluster named demo already exists there \(not managed"
    ):
        Runner([preflight.PHASE]).run(ctx)


# ---- driver bridge

NFT_OK = Result(0, "nftables v1.1.1 (Commodore Bullmoose)\n", "")
RULESET = (
    "table inet filter {\n\tchain forward {\n"
    "\t\ttype filter hook forward priority filter; policy accept;\n\t}\n}\n"
)


def bridge_lans(hosts: dict[str, FakeHost]) -> None:
    """The three hosts of BRIDGE_YAML as preflight expects them: nft there, nothing routed to
    the host subnets, rp_filter loose, no dropping forward chain, the LAN carrying the pool."""
    good_lans(hosts)
    subnets = {"a": "172.24.0.0/24", "b": "172.25.0.0/24", "c": "172.26.0.0/24"}
    for name, h in hosts.items():
        iface = "eth0" if name == "c" else "ens18"
        h.responses[("nft", "--version")] = NFT_OK
        h.responses[("nft", "list", "ruleset")] = Result(0, RULESET, "")
        h.responses[("sysctl", "-n", "net.ipv4.conf.all.rp_filter")] = Result(0, "0\n", "")
        h.responses[("sysctl", "-n", f"net.ipv4.conf.{iface}.rp_filter")] = Result(0, "0\n", "")
        h.responses[("ip", "-j", "route", "show", "root", subnets[name])] = Result(0, "[]\n", "")
        h.responses[("ip", "-j", "route", "show", "match", subnets[name])] = Result(0, "[]\n", "")
        h.responses[("ping",)] = Result(0, "2 packets transmitted, 2 received\n", "")


def test_bridge_preflight_passes_checks_the_lan_and_compares_the_lan_not_the_subnet(
    bridge_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = bridge_ctx
    bridge_lans(hosts)
    Runner([preflight.PHASE]).run(ctx)
    out = "\n".join(hosts["a"].lines)
    for name in ("a", "b", "c"):
        assert f"  host {name}: preflight ok: podman 5.4.2" in out
    assert "  LAN carry test: 192.168.1.70 held by host a, answered host b" in out
    a, b = argvs(hosts["a"]), argvs(hosts["b"])
    assert ["ip", "neigh", "replace", "proxy", "192.168.1.70", "dev", "ens18"] in a
    assert ["ip", "addr", "replace", "192.168.1.70/32", "dev", "lo"] in a
    assert ["ping", "-c", "2", "-W", "1", "192.168.1.70"] in b
    assert ["ip", "neigh", "del", "proxy", "192.168.1.70", "dev", "ens18"] in a
    assert ["ip", "addr", "del", "192.168.1.70/32", "dev", "lo"] in a
    probe = next(c for c in hosts["a"].calls if c.argv[:1] == ["xargs"])
    assert len((probe.input or "").split()) == 6
    assert "rp_filter is strict" not in out and "forward chain" not in out


def test_bridge_preflight_refuses_a_host_without_nft_or_with_the_subnet_routed(
    bridge_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = bridge_ctx
    bridge_lans(hosts)
    hosts["b"].responses[("nft", "--version")] = Result(127, "", "nft: command not found\n")
    with pytest.raises(
        PhaseFailed, match=r"host b: nft not found; driver bridge needs the nftables package"
    ):
        Runner([preflight.PHASE]).run(ctx)
    hosts["b"].responses[("nft", "--version")] = NFT_OK
    hosts["c"].responses[("ip", "-j", "route", "show", "root", "172.26.0.0/24")] = Result(
        0, '[{"dst":"172.26.0.0/24","dev":"docker0","protocol":"kernel"}]\n', ""
    )
    with pytest.raises(
        PhaseFailed, match=r"host c: 172.26.0.0/24 is already routed \(172.26.0.0/24 dev docker0\)"
    ):
        Runner([preflight.PHASE]).run(ctx)
    hosts["c"].responses[("ip", "-j", "route", "show", "root", "172.26.0.0/24")] = Result(
        0, "[]\n", ""
    )
    hosts["a"].responses[("ip", "-j", "route", "show", "match", "172.24.0.0/24")] = Result(
        0,
        '[{"dst":"default","gateway":"192.168.1.1","dev":"ens18"},{"dst":"172.16.0.0/12","dev":"tun0"}]\n',
        "",
    )
    with pytest.raises(
        PhaseFailed, match=r"host a: 172.24.0.0/24 is already routed \(172.16.0.0/12 dev tun0\)"
    ):
        Runner([preflight.PHASE]).run(ctx)


def test_bridge_preflight_warns_on_strict_rp_filter_and_a_dropping_forward_chain(
    bridge_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = bridge_ctx
    bridge_lans(hosts)
    hosts["b"].responses[("sysctl", "-n", "net.ipv4.conf.ens18.rp_filter")] = Result(0, "1\n", "")
    hosts["c"].responses[("nft", "list", "ruleset")] = Result(
        0,
        RULESET.replace("policy accept", "policy drop").replace("inet filter", "inet firewalld"),
        "",
    )
    Runner([preflight.PHASE]).run(ctx)
    out = "\n".join(hosts["a"].lines)
    assert (
        "  host b: rp_filter is strict (1); the cluster's routes keep replies on the interface "
        "they came in by, but a routing change on the host can drop them"
    ) in out
    assert (
        "  host c: a forward chain with policy drop (table inet firewalld); routed cluster "
        "traffic needs it to accept 172.24.0.0/13, 10.244.0.0/16 and 192.168.1.70-192.168.1.75"
    ) in out
    assert "host a: rp_filter" not in out and "host a: a forward" not in out


def test_bridge_preflight_lan_carry_failure_is_refused_and_cleaned_up(
    bridge_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = bridge_ctx
    bridge_lans(hosts)
    hosts["b"].responses[("ping",)] = Result(1, "2 packets transmitted, 0 received\n", "")
    with pytest.raises(
        PhaseFailed, match=r"the LAN does not carry frames for addresses the switch did not assign"
    ):
        Runner([preflight.PHASE]).run(ctx)
    a = argvs(hosts["a"])
    assert ["ip", "neigh", "del", "proxy", "192.168.1.70", "dev", "ens18"] in a
    assert ["ip", "addr", "del", "192.168.1.70/32", "dev", "lo"] in a


def test_bridge_preflight_lan_carry_test_cleans_up_when_its_own_setup_fails(
    bridge_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = bridge_ctx
    bridge_lans(hosts)
    hosts["a"].responses[("ip", "addr", "replace")] = Result(2, "", "RTNETLINK answers: x\n")
    with pytest.raises(PhaseFailed):
        Runner([preflight.PHASE]).run(ctx)
    a = argvs(hosts["a"])
    assert ["ip", "neigh", "del", "proxy", "192.168.1.70", "dev", "ens18"] in a
    assert not any(x[:1] == ["ping"] for x in argvs(hosts["b"]))


def test_bridge_preflight_on_a_rerun_skips_the_lan_test_and_allows_its_own_bridge_route(
    bridge_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    """The cluster already runs on host b: its proxy entries and its bridge's connected route
    are the cluster's own, not something to probe or refuse."""
    ctx, hosts = bridge_ctx
    bridge_lans(hosts)
    hosts["b"].active.add("demo.target")
    hosts["b"].podman.add("network:demo")
    hosts["b"].responses[("ip", "-j", "route", "show", "root", "172.25.0.0/24")] = Result(
        0, '[{"dst":"172.25.0.0/24","dev":"podman1","protocol":"kernel","scope":"link"}]\n', ""
    )
    Runner([preflight.PHASE]).run(ctx)
    assert not any(x[:3] == ["ip", "neigh", "replace"] for x in argvs(hosts["a"]))
    assert not any(x[:1] == ["ping"] for x in argvs(hosts["b"]))
    assert "LAN carry test" not in "\n".join(hosts["a"].lines)


def test_bridge_preflight_refuses_a_route_to_another_hosts_subnet_too(
    bridge_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    """Host a will route 172.25.0.0/24 to host b: something on a already owning it is a
    conflict as much as a's own subnet."""
    ctx, hosts = bridge_ctx
    bridge_lans(hosts)
    hosts["a"].responses[("ip", "-j", "route", "show", "match", "172.25.0.0/24")] = Result(
        0, '[{"dst":"172.25.0.0/16","dev":"docker0"}]\n', ""
    )
    with pytest.raises(PhaseFailed, match=r"host a: 172.25.0.0/24 is already routed \(172.25"):
        Runner([preflight.PHASE]).run(ctx)


def test_bridge_preflight_keeps_networkd_from_removing_foreign_routes(
    bridge_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    """networkctl reload (or any reconfiguration of the LAN interface) removes routes networkd
    did not configure: a bridge host that runs networkd gets a tkctl-owned networkd.conf
    drop-in, and networkd is restarted once, when the drop-in is new."""
    ctx, hosts = bridge_ctx
    bridge_lans(hosts)
    hosts["b"].active.add("systemd-networkd")
    Runner([preflight.PHASE]).run(ctx)
    conf = Path("/etc/systemd/networkd.conf.d/90-tk8s.conf")
    text = hosts["b"].files[conf]
    assert "[Network]\nManageForeignRoutes=no\nManageForeignRoutingPolicyRules=no\n" in text
    b = argvs(hosts["b"])
    assert ["systemctl", "restart", "systemd-networkd"] in b
    assert b.index(["systemctl", "restart", "systemd-networkd"]) < b.index(["networkctl", "reload"])
    assert conf not in hosts["a"].files and conf not in hosts["c"].files  # no networkd there
    hosts["b"].calls.clear()
    Runner([preflight.PHASE]).run(ctx)
    assert ["systemctl", "restart", "systemd-networkd"] not in argvs(hosts["b"])
