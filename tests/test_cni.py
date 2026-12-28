from pathlib import Path

import pytest
import yaml

from tk8s import model
from tk8s.create import cni
from tk8s.host import FakeHost, Result
from tk8s.phases import Context, PhaseFailed, Runner


def healthy(host: FakeHost, ctx: Context) -> None:
    host.files[ctx.state_dir / "kubeconfig"] = "kind: Config\n"
    host.files[ctx.state_dir / "cluster.yaml"] = model.dumps(ctx.require_cluster())
    host.responses[("uname", "-r")] = Result(0, "6.12.0-1-amd64\n", "")
    host.responses[("kubectl", "-n", "kube-system", "get", "ds", "cilium")] = Result(1, "", "")
    host.responses[("kubectl", "get", "ciliumloadbalancerippool")] = Result(1, "", "")
    host.responses[("kubectl", "-n", "kube-system", "get", "secret")] = Result(0, "", "")
    host.responses[("kubectl", "get", "nodes", "--no-headers")] = Result(
        0,
        "demo-control-plane-1 Ready control-plane 1m v1.37.4\n"
        "demo-worker-1 Ready <none> 1m v1.37.4\n",
        "",
    )


def installs(host: FakeHost) -> list[list[str]]:
    return [
        c.argv
        for c in host.calls
        if c.argv[:1] == ["cilium"] and c.argv[1] in ("install", "upgrade")
    ]


def test_auto_datapath_is_netkit_on_a_recent_kernel(ctx: Context, host: FakeHost) -> None:
    host.responses[("uname", "-r")] = Result(0, "6.12.0-1-amd64\n", "")
    assert cni.resolve_datapath(ctx) == "netkit"
    host.responses[("uname", "-r")] = Result(0, "6.1.0-25-amd64\n", "")
    assert cni.resolve_datapath(ctx) == "veth"
    c = ctx.require_cluster()
    ctx.cluster = c.model_copy(update={"spec": c.spec.model_copy(update={"datapath": "veth"})})
    host.responses[("uname", "-r")] = Result(0, "6.12.0\n", "")
    assert cni.resolve_datapath(ctx) == "veth"


def test_cilium_install_argv_carries_every_setting(ctx: Context) -> None:
    argv = cni.cilium_install_argv(ctx, "install", "netkit")
    v = ctx.versions.cilium
    assert argv[:3] == ["cilium", "install", "--version"] and argv[3] == v
    chart = ctx.paths.home / "manifests" / f"cilium-{v}"
    assert argv[argv.index("--chart-directory") + 1] == str(chart)
    joined = " ".join(argv)
    for s in (
        "--set bpf.datapathMode=netkit",
        "--set cgroup.autoMount.enabled=false --set cgroup.hostRoot=/sys/fs/cgroup",
        "--set securityContext.privileged=true",
        "--set ipam.mode=kubernetes --set k8s.requireIPv4PodCIDR=true "
        "--set ipam.operator.clusterPoolIPv4MaskSize=24",
        "--set kubeProxyReplacement=true --set k8sServiceHost=api.demo.k8s "
        "--set k8sServicePort=6443",
        "--set l2announcements.enabled=true",
        "--set routingMode=native --set autoDirectNodeRoutes=true "
        "--set ipv4NativeRoutingCIDR=10.244.0.0/16",
        "--set cluster.name=demo --set cluster.id=1",
        "--set bpf.masquerade=true",
        "--set bpf.lbExternalClusterIP=true",
        "--set gatewayAPI.enabled=true --set gatewayAPI.externalTrafficPolicy=Cluster",
        "--set ingressController.enabled=true --set ingressController.default=true "
        "--set ingressController.loadbalancerMode=shared "
        "--set hubble.relay.enabled=true --set hubble.ui.enabled=true "
        "--set hubble.peerService.clusterDomain=demo.k8s",
    ):
        assert s in joined, s
    # the shared cilium-ingress Service has only a dummy endpoint, so with externalTrafficPolicy
    # Local no node would announce its address (seen on the lab); it keeps the chart's Cluster
    assert "ingressController.service.externalTrafficPolicy" not in joined


def test_lb_pool_manifest_has_a_pool_for_the_mesh_and_keeps_it_out_of_the_default_pool(
    ctx: Context,
) -> None:
    docs = list(yaml.safe_load_all(cni.lb_pool_manifest(ctx)))
    pools = {d["metadata"]["name"]: d for d in docs if d["kind"] == "CiliumLoadBalancerIPPool"}
    assert pools["default-pool"]["spec"]["blocks"] == [
        {"start": "172.22.0.201", "stop": "172.22.0.219"}
    ]
    expr = pools["default-pool"]["spec"]["serviceSelector"]["matchExpressions"]
    assert expr == [
        {
            "key": "io.kubernetes.service.name",
            "operator": "NotIn",
            "values": ["clustermesh-apiserver"],
        }
    ]
    assert pools["mesh-pool"]["spec"]["blocks"] == [
        {"start": "172.22.0.200", "stop": "172.22.0.200"}
    ]
    assert pools["mesh-pool"]["spec"]["serviceSelector"]["matchLabels"] == {
        "io.kubernetes.service.namespace": "kube-system",
        "io.kubernetes.service.name": "clustermesh-apiserver",
    }
    assert [d["kind"] for d in docs] == [
        "CiliumLoadBalancerIPPool",
        "CiliumLoadBalancerIPPool",
        "CiliumL2AnnouncementPolicy",
    ]


def test_lb_pool_manifest_without_a_mesh_address_is_the_old_single_pool(ctx: Context) -> None:
    c = ctx.require_cluster()
    net = c.spec.network.model_copy(update={"mesh": None, "lb_range": "172.22.0.200-172.22.0.219"})
    ctx.cluster = c.model_copy(update={"spec": c.spec.model_copy(update={"network": net})})
    docs = list(yaml.safe_load_all(cni.lb_pool_manifest(ctx)))
    pools = [d for d in docs if d["kind"] == "CiliumLoadBalancerIPPool"]
    assert len(pools) == 1 and "serviceSelector" not in pools[0]["spec"]
    assert pools[0]["spec"]["blocks"] == [{"start": "172.22.0.200", "stop": "172.22.0.219"}]


def test_record_cni_writes_cluster_id_and_cilium_version(ctx: Context, host: FakeHost) -> None:
    cni.record_cni(ctx, "veth")
    c = model.load_text(host.files[ctx.state_dir / "cluster.yaml"])
    assert c.spec.datapath_resolved == "veth"
    assert c.status is not None and c.status.cluster_id == 1
    assert c.status.cilium == ctx.versions.cilium


def test_healthy_cilium_path(ctx: Context, host: FakeHost) -> None:
    healthy(host, ctx)
    cni.install_cilium(ctx)
    a = [c.argv for c in host.calls]
    assert ["kubectl", "-n", "kube-system", "delete", "ds", "kube-proxy", "--ignore-not-found"] in a
    gw = ctx.versions.gateway_api.lstrip("v")
    crds = str(ctx.paths.home / "manifests" / f"gateway-api.{gw}.yaml")
    assert ["kubectl", "apply", "--server-side", "-f", crds] in a
    assert installs(host)[0][1] == "install"
    assert ["cilium", "status", "--wait", "--wait-duration", "600s"] in a
    pool = next(c for c in host.calls if c.argv == ["kubectl", "apply", "-f", "-"])
    assert pool.input is not None and "start: 172.22.0.201" in pool.input
    assert [
        "kubectl",
        "wait",
        "gatewayclass",
        "cilium",
        "--for=condition=Accepted",
        "--timeout=120s",
    ] in a
    assert f"  cilium {ctx.versions.cilium} ok (install)" in host.lines
    assert "  LB-IPAM pool 172.22.0.201-172.22.0.219" in host.lines
    saved = model.load_text(host.files[ctx.state_dir / "cluster.yaml"])
    assert saved.spec.datapath_resolved == "netkit"
    kube = [
        c
        for c in host.calls
        if c.argv[0] == "kubectl"
        or c.argv[:2] in (["cilium", "install"], ["cilium", "upgrade"], ["cilium", "status"])
    ]
    assert all(c.env.get("KUBECONFIG") == str(ctx.state_dir / "kubeconfig") for c in kube)
    assert not any("raw.githubusercontent.com" in " ".join(c.argv) for c in host.calls)


def test_cilium_never_ready_fails_by_name(ctx: Context, host: FakeHost) -> None:
    healthy(host, ctx)
    host.responses[("cilium", "status")] = Result(1, "", "waiting for cilium")
    with pytest.raises(PhaseFailed, match="cilium did not become ready within 10 minutes"):
        Runner([cni.PHASE], only="cni/install").run(ctx)


def test_gatewayclass_not_accepted_fails_by_name(ctx: Context, host: FakeHost) -> None:
    healthy(host, ctx)
    host.responses[("kubectl", "wait", "gatewayclass")] = Result(1, "", "timed out")
    with pytest.raises(PhaseFailed, match="GatewayClass cilium was not accepted within 2 minutes"):
        Runner([cni.PHASE], only="cni/install").run(ctx)


def test_nodes_never_ready_fails_by_name(ctx: Context, host: FakeHost) -> None:
    healthy(host, ctx)
    host.responses[("kubectl", "get", "nodes", "--no-headers")] = Result(
        0,
        "demo-control-plane-1 Ready control-plane 1m v1.37.4\n"
        "demo-worker-1 NotReady <none> 1m v1.37.4\n",
        "",
    )
    with pytest.raises(PhaseFailed, match="nodes are not Ready after 5 minutes"):
        Runner([cni.PHASE], only="cni/nodes-ready").run(ctx)


def test_rerun_after_timeout_upgrades_and_applies_the_pool(ctx: Context, host: FakeHost) -> None:
    healthy(host, ctx)
    host.responses[("kubectl", "-n", "kube-system", "get", "ds", "cilium")] = Result(
        0, "cilium", ""
    )
    host.responses[("kubectl", "-n", "kube-system", "get", "secret")] = Result(
        0, "sh.helm.release.v1.cilium.v1 helm.sh/release.v1 1 1m\n", ""
    )
    assert not cni.install_done(ctx)  # DaemonSet present, pool missing: not done
    cni.install_cilium(ctx)
    assert installs(host)[0][1] == "upgrade"
    assert f"  cilium {ctx.versions.cilium} ok (upgrade)" in host.lines
    host.responses[("kubectl", "get", "ciliumloadbalancerippool")] = Result(0, "default-pool", "")
    assert cni.install_done(ctx)


def test_datapath_resolved_is_written_once(ctx: Context, host: FakeHost) -> None:
    healthy(host, ctx)
    cni.install_cilium(ctx)
    cni.install_cilium(ctx)
    assert host.files[ctx.state_dir / "cluster.yaml"].count("datapath_resolved") == 1


def test_nodes_ready_is_not_done_when_kubectl_fails(ctx: Context, host: FakeHost) -> None:
    healthy(host, ctx)
    host.responses[("kubectl", "get", "nodes", "--no-headers")] = Result(1, "", "refused")
    assert not cni.nodes_ready_done(ctx)
    with pytest.raises(PhaseFailed, match="nodes are not Ready after 5 minutes"):
        Runner([cni.PHASE], only="cni/nodes-ready").run(ctx)


def test_auto_datapath_takes_the_lowest_kernel(
    multi_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = multi_ctx
    for h, rel in zip(hosts.values(), ("6.12.0", "6.1.0-30-amd64", "6.8.0"), strict=True):
        h.responses[("uname", "-r")] = Result(0, f"{rel}\n", "")
    assert cni.resolve_datapath(ctx) == "veth"
    hosts["b"].responses[("uname", "-r")] = Result(0, "6.8.0\n", "")
    assert cni.resolve_datapath(ctx) == "netkit"


def test_cilium_outputs_land_under_the_clusters_logs(ctx: Context, host: FakeHost) -> None:
    healthy(host, ctx)
    cni.install_cilium(ctx)
    logs = ctx.state_dir / "logs"
    assert logs / "cilium.out" in host.files and logs / "cilium-status.out" in host.files
    # nothing lands straight in /tmp (pytest's own tmp_path may live under /tmp on Linux)
    assert not any(p.parent == Path("/tmp") for p in host.files)


POD_CIDRS = (
    "demo-control-plane-1 10.244.0.0/24\ndemo-worker-1 10.244.1.0/24\ndemo-worker-2 10.244.2.0/24\n"
)


def test_host_routes_phase_records_pod_cidrs_and_rewrites_the_routes_unit(
    ctx: Context, host: FakeHost
) -> None:
    host.responses[("kubectl", "get", "nodes", "-o", f"jsonpath={cni.POD_CIDRS}")] = Result(
        0, POD_CIDRS, ""
    )
    assert not cni.host_routes_done(ctx)
    Runner([cni.PHASE], only="cni/host-routes").run(ctx)
    saved = model.load_text(host.files[ctx.state_dir / "cluster.yaml"])
    assert [str(n.pod_cidr) for n in saved.spec.nodes] == [
        "10.244.0.0/24",
        "10.244.1.0/24",
        "10.244.2.0/24",
    ]
    unit = host.files[ctx.paths.systemd_dir / "demo-routes.service"]
    assert "ExecStart=ip route replace 10.244.2.0/24 via 172.22.0.3\n" in unit
    a = [c.argv for c in host.calls]
    reload_ = a.index(["systemctl", "daemon-reload"])
    assert reload_ < a.index(["systemctl", "restart", "demo-routes.service"])
    assert "  host routes: demo-worker-1 10.244.1.0/24, demo-worker-2 10.244.2.0/24" in host.lines
    assert cni.host_routes_done(ctx)


def test_host_routes_phase_is_not_done_while_a_node_has_no_cidr_yet(
    ctx: Context, host: FakeHost
) -> None:
    host.responses[("kubectl", "get", "nodes", "-o", f"jsonpath={cni.POD_CIDRS}")] = Result(
        0, "demo-control-plane-1 10.244.0.0/24\ndemo-worker-1 \n", ""
    )
    with pytest.raises(PhaseFailed, match=r"demo-worker-1 has no pod CIDR yet"):
        Runner([cni.PHASE], only="cni/host-routes").run(ctx)


def test_host_routes_refuses_a_pod_cidr_outside_the_clusters_pod_subnet(
    ctx: Context, host: FakeHost
) -> None:
    """What the apiserver reports becomes a host route: only a /24 inside the cluster's own
    pod subnet is accepted."""
    host.responses[("kubectl", "get", "nodes", "-o", f"jsonpath={cni.POD_CIDRS}")] = Result(
        0, "demo-control-plane-1 10.244.0.0/24\ndemo-worker-1 192.168.1.0/24\n", ""
    )
    with pytest.raises(
        PhaseFailed, match=r"demo-worker-1 reports pod CIDR 192.168.1.0/24 outside 10.244.0.0/21"
    ):
        Runner([cni.PHASE], only="cni/host-routes").run(ctx)
    assert "pod_cidr" not in host.files.get(ctx.state_dir / "cluster.yaml", "")


def test_bridge_cilium_skips_unreachable_direct_routes_and_announces_nothing(
    bridge_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, _ = bridge_ctx
    argv = cni.cilium_install_argv(ctx, "install", "netkit")
    assert "directRoutingSkipUnreachable=true" in argv
    assert "l2announcements.enabled=false" in argv and "l2announcements.enabled=true" not in argv
    assert "ingressController.loadbalancerMode=shared" in argv and "hubble.ui.enabled=true" in argv
    assert "hubble.peerService.clusterDomain=demo.k8s" in argv
    assert "autoDirectNodeRoutes=true" in argv
    docs = list(yaml.safe_load_all(cni.lb_pool_manifest(ctx)))
    assert [d["kind"] for d in docs] == ["CiliumLoadBalancerIPPool", "CiliumLoadBalancerIPPool"]
    assert docs[0]["spec"]["blocks"] == [{"start": "192.168.1.71", "stop": "192.168.1.75"}]
    assert docs[1]["spec"]["blocks"] == [{"start": "192.168.1.70", "stop": "192.168.1.70"}]


def test_every_tkctl_setting_is_protected(
    ctx: Context, bridge_ctx: tuple[Context, dict[str, FakeHost]]
) -> None:
    from tk8s.create import cilium_values as cv

    cases: list[tuple[Context, cni.Datapath]] = [(ctx, "netkit"), (bridge_ctx[0], "veth")]
    for c, dp in cases:
        keys = {s.split("=", 1)[0] for s in cni.tkctl_settings(c, dp)}
        assert cv.rejected({k: "x" for k in keys}) == sorted(keys)


def test_user_cilium_values_follow_tkctls_in_the_argv(ctx: Context) -> None:
    c = ctx.require_cluster()
    spec = c.spec.model_copy(
        update={"cilium_values": {"debug.enabled": True, "podAnnotations.x": "true"}}
    )
    ctx.cluster = c.model_copy(update={"spec": spec})
    argv = cni.cilium_install_argv(ctx, "install", "netkit")
    assert argv[-4:] == ["--set", "debug.enabled=true", "--set-string", "podAnnotations.x=true"]
    assert argv.index("hubble.peerService.clusterDomain=demo.k8s") < argv.index(
        "debug.enabled=true"
    )


def test_cilium_waits_ten_minutes_scaled(ctx: Context, host: FakeHost) -> None:
    healthy(host, ctx)
    ctx.options.wait_scale = 2
    host.responses[("cilium", "status")] = Result(1, "", "timeout")
    with pytest.raises(PhaseFailed, match="cilium did not become ready within 20 minutes"):
        cni.install_cilium(ctx)
    status = next(c.argv for c in host.calls if c.argv[:2] == ["cilium", "status"])
    assert status[-2:] == ["--wait-duration", "1200s"]


def test_gatewayclass_wait_is_scaled(ctx: Context, host: FakeHost) -> None:
    healthy(host, ctx)
    ctx.options.wait_scale = 1.5
    host.responses[("kubectl", "wait", "gatewayclass")] = Result(1, "", "timed out")
    with pytest.raises(PhaseFailed, match="GatewayClass cilium was not accepted within 3 minutes"):
        cni.install_cilium(ctx)
    wait = next(c.argv for c in host.calls if c.argv[:2] == ["kubectl", "wait"])
    assert "--timeout=180s" in wait
