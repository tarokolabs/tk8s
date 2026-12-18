from tk8s.create import kubeadm
from tk8s.host import FakeHost
from tk8s.phases import Context, Runner


def test_init_config_names_cluster_endpoint_and_sans(ctx: Context) -> None:
    text = kubeadm.render_init(ctx)
    assert 'kubernetesVersion: 1.37.4\ncontrolPlaneEndpoint: "api.demo.k8s:6443"' in text
    assert (
        "  certSANs:\n    - api.demo.k8s\n    - 172.22.0.253\n    - 172.22.0.1\n  extraArgs:"
        in text
    )
    assert "advertiseAddress: 172.22.0.1" in text and "name: demo-control-plane-1" in text
    assert "podSubnet: 10.244.0.0/21\n  serviceSubnet: 10.98.0.0/24" in text


def test_render_phase_writes_into_the_state_dir_mode_600(ctx: Context, host: FakeHost) -> None:
    Runner([kubeadm.PHASE], only="kubeadm/render").run(ctx)
    assert host.files[ctx.state_dir / "init-config.yaml"] == kubeadm.render_init(ctx)
    assert kubeadm.render_done(ctx)


import pytest  # noqa: E402

from tests.fixtures import ha_user, make_ctx, resolved  # noqa: E402
from tk8s import model  # noqa: E402
from tk8s.host import Result  # noqa: E402
from tk8s.paths import Paths  # noqa: E402
from tk8s.phases import PhaseFailed  # noqa: E402

KEY = "0123456789abcdef" * 4
INIT_OUT = (
    "[init] Using Kubernetes version: v1.37.4\n...\n"
    "  kubeadm join api.demo.k8s:6443 --token abc.def --discovery-token-ca-cert-hash sha256:1234 "
    f"\\\n\t--control-plane --certificate-key {KEY}\n"
)
ADMIN_CONF = (
    "apiVersion: v1\nkind: Config\nclusters:\n- cluster:\n    server: https://api.demo.k8s:6443\n"
    "  name: kubernetes\ncontexts:\n- context:\n    cluster: kubernetes\n"
    "    user: kubernetes-admin\n"
    "  name: kubernetes-admin@kubernetes\ncurrent-context: kubernetes-admin@kubernetes\n"
    "users:\n- name: kubernetes-admin\n  user:\n    client-key-data: S0VZ\n"
)


def initialised(host: FakeHost) -> None:
    host.responses[
        ("podman", "exec", "demo-control-plane-1", "test", "-f", "/etc/kubernetes/admin.conf")
    ] = Result(0, "", "")
    host.responses[
        ("podman", "exec", "demo-control-plane-1", "cat", "/etc/kubernetes/admin.conf")
    ] = Result(0, ADMIN_CONF, "")
    host.responses[("curl",)] = Result(0, "ok", "")


def test_init_runs_kubeadm_stores_the_key_and_waits_for_the_router(
    ctx: Context, host: FakeHost
) -> None:
    host.responses[("podman", "exec", "demo-control-plane-1", "test", "-f")] = Result(1, "", "")
    host.responses[("podman", "exec", "demo-control-plane-1", "kubeadm", "init")] = Result(
        0, INIT_OUT, ""
    )
    host.responses[("curl",)] = [Result(0, "", ""), Result(0, "ok", "")]
    kubeadm.init_run(ctx)
    init = next(c for c in host.calls if c.argv[3:5] == ["kubeadm", "init"])
    assert init.argv == [
        "podman",
        "exec",
        "demo-control-plane-1",
        "kubeadm",
        "init",
        "--config=/opt/taroko/init-config.yaml",
        "--upload-certs",
        "--ignore-preflight-errors=SystemVerification",
    ]
    assert init.sudo
    assert host.files[ctx.state_dir / ".certificate-key"] == "0123456789abcdef" * 4 + "\n"
    curls = [c.argv for c in host.calls if c.argv[0] == "curl"]
    assert curls and curls[0] == [
        "curl",
        "-sk",
        "--max-time",
        "3",
        "https://172.22.0.253:6443/readyz",
    ]
    assert "  demo-control-plane-1 initialized" in host.lines
    # a fresh init proved itself; only a resume asks whether an earlier init got to the end
    assert not any(c.argv[-2:] == ["configmap", "kubeadm-config"] for c in host.calls)


def test_init_is_skipped_when_admin_conf_exists_but_still_waits_for_the_router(
    ctx: Context, host: FakeHost
) -> None:
    initialised(host)
    kubeadm.init_run(ctx)
    assert not any(c.argv[3:5] == ["kubeadm", "init"] for c in host.calls)
    assert "  demo-control-plane-1 already initialized" in host.lines
    assert any(c.argv[0] == "curl" for c in host.calls)


def test_init_fails_when_kubeadm_fails_and_shows_the_tail(ctx: Context, host: FakeHost) -> None:
    host.responses[("podman", "exec", "demo-control-plane-1", "test", "-f")] = Result(1, "", "")
    host.responses[("podman", "exec", "demo-control-plane-1", "kubeadm", "init")] = Result(
        1, "line1\n" * 40 + "error execution phase preflight: boom\n", ""
    )
    with pytest.raises(PhaseFailed, match="error execution phase preflight: boom"):
        Runner([kubeadm.PHASE], only="kubeadm/init").run(ctx)


def test_init_fails_when_the_router_never_reports_healthy(ctx: Context, host: FakeHost) -> None:
    initialised(host)
    host.responses[("curl",)] = Result(0, "", "")
    with pytest.raises(
        PhaseFailed,
        match=r"the apiserver at 172\.22\.0\.253 \(via demo-router\) answered no readyz within "
        r"3 minutes \(podman exec demo-router /opt/vyatta/bin/vyatta-op-cmd-wrapper show haproxy\)",
    ):
        kubeadm.init_run(ctx)  # init is "done" (admin.conf exists) but still waits for the router


def test_kubeconfig_points_at_the_router_and_is_0600(ctx: Context, host: FakeHost) -> None:
    initialised(host)
    kubeadm.kubeconfig_run(ctx)
    write = next(
        c for c in host.calls if c.argv[:2] == ["write", str(ctx.state_dir / "kubeconfig")]
    )
    assert write.argv[2] == "mode=600"
    text = host.files[ctx.state_dir / "kubeconfig"]
    assert "server: https://172.22.0.253:6443" in text and "api.demo.k8s" not in text
    assert "name: demo\n" in text and "name: demo-admin\n" in text
    assert "current-context: demo\n" in text and "kubernetes-admin" not in text
    host.responses[("kubectl", "get", "--raw", "/readyz")] = Result(0, "ok", "")
    assert kubeadm.kubeconfig_done(ctx)


def test_init_leaves_no_kubeconfig_when_admin_conf_cannot_be_read(
    ctx: Context, host: FakeHost
) -> None:
    initialised(host)
    host.responses[
        ("podman", "exec", "demo-control-plane-1", "cat", "/etc/kubernetes/admin.conf")
    ] = Result(125, "", "container not running")
    with pytest.raises(
        PhaseFailed, match=r"could not read /etc/kubernetes/admin\.conf from demo-control-plane-1"
    ):
        Runner([kubeadm.PHASE], only="kubeadm/kubeconfig").run(ctx)
    assert ctx.state_dir / "kubeconfig" not in host.files
    assert not kubeadm.kubeconfig_done(ctx)


def test_kubeconfig_done_needs_a_non_empty_file_and_a_ready_apiserver(
    ctx: Context, host: FakeHost
) -> None:
    host.files[ctx.state_dir / "kubeconfig"] = ""
    assert not kubeadm.kubeconfig_done(ctx)
    host.files[ctx.state_dir / "kubeconfig"] = "kind: Config\n"
    host.responses[("kubectl", "get", "--raw", "/readyz")] = Result(1, "", "")
    assert not kubeadm.kubeconfig_done(ctx)
    host.responses[("kubectl", "get", "--raw", "/readyz")] = Result(0, "ok", "")
    assert kubeadm.kubeconfig_done(ctx)
    readyz = next(c for c in host.calls if c.argv[:3] == ["kubectl", "get", "--raw"])
    assert readyz.env == {"KUBECONFIG": str(ctx.state_dir / "kubeconfig")}


def ha_ctx(ctx: Context, host: FakeHost) -> Context:
    """demo with 3 control planes (the third deferred) and one worker."""
    ctx.cluster = resolved(ha_user())
    initialised(host)
    host.files[ctx.state_dir / "kubeconfig"] = "kind: Config\n"
    host.responses[("podman", "exec", "demo-control-plane-1", "kubeadm", "token", "create")] = (
        Result(
            0,
            "kubeadm join api.demo.k8s:6443 --token t.t "
            "--discovery-token-ca-cert-hash sha256:1\r\n",
            "",
        )
    )
    # Each node is not a Node object until its kubeadm join ran, then it is: the phase's done()
    # and join_run's own pre-check see "not found", join_node's wait after the join finds it.
    # The general prefix stays "not found" for anything else asking.
    for n in ctx.require_cluster().spec.nodes[1:]:
        host.responses[("kubectl", "get", "node", n.name)] = [
            Result(1, "", "not found"),
            Result(1, "", "not found"),
            Result(0, n.name, ""),
        ]
    host.responses[("kubectl", "get", "node")] = Result(1, "", "not found")
    return ctx


def test_join_joins_control_planes_and_workers_and_skips_deferred(
    ctx: Context, host: FakeHost
) -> None:
    ctx = ha_ctx(ctx, host)
    host.files[ctx.state_dir / ".certificate-key"] = "abcd\n"
    kubeadm.join_run(ctx)
    joins = [c for c in host.calls if c.argv[:2] == ["podman", "exec"] and "bash" in c.argv]
    cp2 = next(c for c in joins if c.argv[2] == "demo-control-plane-2")
    assert cp2.argv[3:5] == ["bash", "-c"]
    assert cp2.argv[5] == (
        "kubeadm join api.demo.k8s:6443 --token t.t --discovery-token-ca-cert-hash sha256:1 "
        "--control-plane --certificate-key abcd --apiserver-advertise-address 172.22.0.2 "
        "--ignore-preflight-errors=SystemVerification"
    )
    wk = next(c for c in joins if c.argv[2] == "demo-worker-1")
    assert wk.argv[5].endswith("sha256:1 --ignore-preflight-errors=SystemVerification")
    assert not any(c.argv[2] == "demo-control-plane-3" for c in joins)
    assert (
        "  demo-control-plane-3 left unjoined (join: false); join later with: "
        "tkctl join node demo demo-control-plane-3"
    ) in host.lines
    assert "  demo-control-plane-2 joined (control-plane)" in host.lines
    taints = [c.argv for c in host.calls if c.argv[:3] == ["kubectl", "taint", "node"]]
    assert [t[3] for t in taints] == [
        "demo-control-plane-1",
        "demo-control-plane-2",
        "demo-control-plane-3",
    ]
    kube = [c for c in host.calls if c.argv[0] == "kubectl"]
    assert all(c.env == {"KUBECONFIG": str(ctx.state_dir / "kubeconfig")} for c in kube)


def test_join_uploads_a_fresh_certificate_key_when_none_is_stored(
    ctx: Context, host: FakeHost
) -> None:
    ctx = ha_ctx(ctx, host)
    host.responses[
        ("podman", "exec", "demo-control-plane-1", "kubeadm", "init", "phase", "upload-certs")
    ] = Result(0, "[upload-certs] Using certificate key:\nffff\n", "")
    kubeadm.join_run(ctx)
    assert host.files[ctx.state_dir / ".certificate-key"] == "ffff\n"
    cp2 = next(c for c in host.calls if c.argv[:3] == ["podman", "exec", "demo-control-plane-2"])
    assert "--certificate-key ffff" in cp2.argv[5]


def test_join_skips_nodes_already_in_the_cluster(ctx: Context, host: FakeHost) -> None:
    ctx = ha_ctx(ctx, host)
    host.files[ctx.state_dir / ".certificate-key"] = "abcd\n"
    host.responses[("kubectl", "get", "node", "demo-worker-1")] = Result(
        0, "demo-worker-1 Ready", ""
    )
    kubeadm.join_run(ctx)
    assert not any(c.argv[:3] == ["podman", "exec", "demo-worker-1"] for c in host.calls)
    assert "  demo-worker-1 already joined" in host.lines


def test_join_failure_shows_the_tail_and_names_the_node(ctx: Context, host: FakeHost) -> None:
    ctx = ha_ctx(ctx, host)
    host.files[ctx.state_dir / ".certificate-key"] = "abcd\n"
    host.responses[("podman", "exec", "demo-control-plane-2", "bash")] = Result(
        1, "x\n" * 30 + "error: boom\n", ""
    )
    with pytest.raises(PhaseFailed, match=r"demo-control-plane-2(.|\n)*error: boom"):
        Runner([kubeadm.PHASE], only="kubeadm/join").run(ctx)


def test_join_done_when_every_joining_node_is_in_the_cluster(ctx: Context, host: FakeHost) -> None:
    ctx = ha_ctx(ctx, host)
    assert not kubeadm.join_done(ctx)
    for n in ctx.require_cluster().spec.nodes[1:]:
        host.responses[("kubectl", "get", "node", n.name)] = Result(0, "x Ready", "")
    # the taint query, in front of ha_ctx's general "not found" prefix
    taint_query = ("kubectl", "get", "node", "demo-control-plane-1", "-o")
    host.responses = {taint_query: Result(0, "", ""), **host.responses}
    assert kubeadm.join_done(ctx)  # demo-control-plane-3 (join: false) is not required
    # a control plane still carrying the taint keeps the phase open
    host.responses[taint_query] = Result(0, "node-role.kubernetes.io/control-plane", "")
    assert not kubeadm.join_done(ctx)


def test_render_also_places_the_audit_policy_the_apiserver_mounts(
    ctx: Context, host: FakeHost
) -> None:
    """kube-apiserver's --audit-policy-file points at /opt/taroko/logs/apiserver/audit-policy.yaml,
    the state dir mounted into the node; without the file the apiserver crash-loops."""
    Runner([kubeadm.PHASE], only="kubeadm/render").run(ctx)
    policy = ctx.state_dir / "logs" / "apiserver" / "audit-policy.yaml"
    assert host.files[policy] == (ctx.paths.home / "manifests" / "audit-policy.yaml").read_text()
    assert kubeadm.render_done(ctx)
    del host.files[policy]
    assert not kubeadm.render_done(ctx)


def test_kubeconfig_waits_for_the_apiserver_through_the_router(
    ctx: Context, host: FakeHost
) -> None:
    """On a resume init is already done and skipped, so kubeconfig is the phase that must wait
    for the apiserver (a kubelet in CrashLoopBackOff brings it up seconds to minutes later)."""
    initialised(host)
    host.responses[("curl",)] = [Result(0, "", ""), Result(0, "", ""), Result(0, "ok", "")]
    kubeadm.kubeconfig_run(ctx)
    curls = [c for c in host.calls if c.argv[0] == "curl"]
    assert len(curls) == 3 and ctx.state_dir / "kubeconfig" in host.files
    host.calls.clear()
    host.responses[("curl",)] = Result(0, "", "")
    with pytest.raises(PhaseFailed, match="answered no readyz within 3 minutes"):
        kubeadm.kubeconfig_run(ctx)


def test_init_that_did_not_complete_is_refused_not_skipped(ctx: Context, host: FakeHost) -> None:
    """admin.conf exists after a kubeadm init that died in wait-control-plane; the cluster has no
    bootstrap token, no CoreDNS and an admin that cannot do anything. Say so instead of going on."""
    initialised(host)
    host.responses[("podman", "exec", "demo-control-plane-1", "kubectl")] = Result(
        1, "", "forbidden"
    )
    assert not kubeadm.init_done(ctx)
    with pytest.raises(PhaseFailed, match=r"kubeadm init on demo-control-plane-1 did not complete"):
        kubeadm.init_run(ctx)
    host.responses[("podman", "exec", "demo-control-plane-1", "kubectl")] = Result(
        0, "kubeadm-config", ""
    )
    assert kubeadm.init_done(ctx)
    host.calls.clear()
    kubeadm.init_run(ctx)
    assert "  demo-control-plane-1 already initialized" in host.lines


def test_init_already_done_waits_for_the_apiserver_before_judging_completion(
    ctx: Context, host: FakeHost
) -> None:
    """A resume right after a restart: admin.conf exists, the apiserver is still coming up. The
    completion check must come after the LB wait, or a healthy cluster is told to delete itself."""
    initialised(host)
    host.responses[("podman", "exec", "demo-control-plane-1", "kubectl")] = [
        Result(1, "", "connection refused"),
        Result(0, "kubeadm-config", ""),
    ]
    host.responses[("curl",)] = [Result(0, "", ""), Result(0, "ok", "")]
    assert not kubeadm.init_done(ctx)  # the blip
    kubeadm.init_run(ctx)  # waits for the LB, then finds the cluster bootstrapped
    assert "  demo-control-plane-1 already initialized" in host.lines
    curl_at = next(i for i, c in enumerate(host.calls) if c.argv[0] == "curl")
    cm_at = next(
        i
        for i, c in enumerate(host.calls)
        if c.argv[:4] == ["podman", "exec", "demo-control-plane-1", "kubectl"] and i > curl_at
    )
    assert curl_at < cm_at
    # one readyz wait (the blip, then ok), not one per branch
    assert len([c for c in host.calls if c.argv[:1] == ["curl"]]) == 2


def test_certificate_key_fresh_ignores_the_stored_key(ctx: Context, host: FakeHost) -> None:
    host.files[ctx.state_dir / ".certificate-key"] = "stale\n"
    host.responses[
        ("podman", "exec", "demo-control-plane-1", "kubeadm", "init", "phase", "upload-certs")
    ] = Result(0, "[upload-certs] Using certificate key:\nnewkey\n", "")
    assert kubeadm.certificate_key(ctx) == "stale"
    assert kubeadm.certificate_key(ctx, fresh=True) == "newkey"
    assert host.files[ctx.state_dir / ".certificate-key"] == "newkey\n"


def test_audit_policy_names_only_real_resources(ctx: Context) -> None:
    """A resource name the API does not have never matches a request; the apiserver loads the
    policy without complaint, so only a test notices."""
    import yaml

    policy = yaml.safe_load((ctx.paths.home / "manifests" / "audit-policy.yaml").read_text())
    known = {
        "": {"pods", "services", "secrets", "configmaps"},
        "apps": {"daemonsets", "deployments", "replicasets", "statefulsets"},
        "batch": {"jobs", "cronjobs"},
    }
    for rule in policy["rules"]:
        for entry in rule["resources"]:
            assert set(entry["resources"]) <= known[entry["group"]], entry


def test_bgp_init_config_puts_the_vip_in_the_sans_after_the_router(bgp_ctx: Context) -> None:
    text = kubeadm.render_init(bgp_ctx)
    assert (
        "  certSANs:\n    - api.demo.k8s\n    - 172.22.0.253\n    - 172.23.0.1\n"
        "    - 172.22.0.1\n    - 172.22.0.2\n    - 172.22.0.3\n  extraArgs:"
    ) in text
    assert 'controlPlaneEndpoint: "api.demo.k8s:6443"' in text


def test_bgp_kubeconfig_points_the_host_at_the_vip(bgp_ctx: Context, host: FakeHost) -> None:
    host.responses[
        ("podman", "exec", "demo-control-plane-1", "cat", "/etc/kubernetes/admin.conf")
    ] = Result(0, ADMIN_CONF, "")
    host.responses[("curl", "-sk", "--max-time", "3", "https://172.23.0.1:6443/readyz")] = Result(
        0, "ok", ""
    )
    kubeadm.kubeconfig_run(bgp_ctx)
    assert "server: https://172.23.0.1:6443\n" in host.files[bgp_ctx.state_dir / "kubeconfig"]
    assert ["curl", "-sk", "--max-time", "3", "https://172.23.0.1:6443/readyz"] in [
        c.argv for c in host.calls
    ]


def test_bgp_wait_router_ready_names_the_bgp_command_on_timeout(
    bgp_ctx: Context, host: FakeHost
) -> None:
    host.responses[("curl", "-sk", "--max-time", "3", "https://172.23.0.1:6443/readyz")] = Result(
        7, "", ""
    )
    with pytest.raises(
        PhaseFailed,
        match=r"the apiserver at 172\.23\.0\.1 \(via demo-router\) answered no readyz within "
        r"3 minutes "
        r"\(podman exec demo-router vtysh -c 'show bgp summary'\)",
    ):
        kubeadm.wait_router_ready(bgp_ctx)


def test_kubectl_helper_names_the_cluster_kubeconfig_and_never_raises(
    ctx: Context, host: FakeHost
) -> None:
    host.responses[("kubectl", "get", "ns", "x")] = Result(1, "", "NotFound")
    r = kubeadm.kubectl(ctx, "get", "ns", "x")
    assert r.returncode == 1 and r.stderr == "NotFound"
    call = host.calls[-1]
    assert call.argv == ["kubectl", "get", "ns", "x"] and not call.sudo
    assert call.env == {"KUBECONFIG": str(ctx.state_dir / "kubeconfig")}
    kubeadm.kubectl(ctx, "apply", "-f", "-", input="kind: X\n")
    assert host.calls[-1].input == "kind: X\n"


# ---- several hosts


def test_multi_host_render_writes_the_init_config_on_the_first_control_planes_host(
    multi_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = multi_ctx
    c = ctx.require_cluster()
    moved = [
        n.model_copy(update={"host": "b"}) if n.name.endswith("plane-1") else n
        for n in c.spec.nodes
    ]
    ctx.cluster = c.model_copy(update={"spec": c.spec.model_copy(update={"nodes": moved})})
    assert not kubeadm.render_done(ctx)
    Runner([kubeadm.PHASE], only="kubeadm/render").run(ctx)
    assert ctx.state_dir / "init-config.yaml" in hosts["b"].files
    assert ctx.state_dir / "init-config.yaml" not in hosts["a"].files
    policy, _ = kubeadm.audit_policy(ctx)
    assert policy in hosts["b"].files and policy not in hosts["a"].files
    assert kubeadm.render_done(ctx)
    text = hosts["b"].files[ctx.state_dir / "init-config.yaml"]
    assert "advertiseAddress: 192.168.1.68" in text and "    - 192.168.1.64\n" in text


def test_multi_host_join_runs_on_each_nodes_host_with_one_token(
    multi_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, hosts = multi_ctx
    hosts["a"].responses[
        ("podman", "exec", "demo-control-plane-1", "kubeadm", "token", "create")
    ] = Result(0, "kubeadm join api.demo.k8s:6443 --token t --discovery-token-ca-cert-hash h\n", "")
    hosts["a"].files[ctx.state_dir / ".certificate-key"] = "abcd\n"
    for n in ctx.require_cluster().spec.nodes[1:]:  # not joined, then joined
        hosts["a"].responses[("kubectl", "get", "node", n.name)] = [
            Result(1, "", "not found"),
            Result(0, n.name, ""),
        ]
    for name, h in hosts.items():
        for n in ctx.require_cluster().spec.nodes[1:]:
            if n.host == name:
                h.responses[("podman", "exec", n.name, "bash", "-c")] = Result(0, "", "")
    kubeadm.join_run(ctx)
    joins = {
        name: [c.argv[2] for c in h.calls if c.argv[:2] == ["podman", "exec"] and "bash" in c.argv]
        for name, h in hosts.items()
    }
    assert joins == {
        "a": ["demo-worker-1"],
        "b": ["demo-control-plane-2", "demo-worker-2"],
        "c": ["demo-control-plane-3"],
    }
    cp2 = next(
        c
        for c in hosts["b"].calls
        if c.argv[:3] == ["podman", "exec", "demo-control-plane-2"] and "bash" in c.argv
    )
    assert (
        "--control-plane --certificate-key abcd --apiserver-advertise-address 192.168.1.69"
        in cp2.argv[-1]
    )


def test_bridge_cert_sans_cover_every_router(
    bridge_ctx: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, _ = bridge_ctx
    text = kubeadm.render_init(ctx)
    for ip in ("172.24.0.253", "172.25.0.253", "172.26.0.253", "172.24.0.1", "172.26.0.1"):
        assert f"    - {ip}\n" in text


def test_join_untaints_a_lone_control_plane_even_with_nothing_to_join(
    paths: Paths, host: FakeHost
) -> None:
    """--workers 0: nothing joins, but the taint still has to go, or hubble-relay and hubble-ui
    (and anything the course schedules) never land, and cni/install waits for them in vain."""
    user = model.UserCluster(
        metadata=model.Metadata(name="demo"),
        spec=model.UserSpec(nodes=[model.NodeGroup(role="control-plane")]),
    )
    ctx = make_ctx(host, paths.data_dir, user=user)
    taint_query = (
        "kubectl", "get", "node", "demo-control-plane-1", "-o", "jsonpath={.spec.taints[*].key}",
    )  # fmt: skip
    host.responses[taint_query] = Result(0, "node-role.kubernetes.io/control-plane", "")
    assert not kubeadm.join_done(ctx)
    kubeadm.join_run(ctx)
    assert not any(c.argv[:2] == ["podman", "exec"] for c in host.calls)  # no token, no join
    taints = [c.argv for c in host.calls if c.argv[:3] == ["kubectl", "taint", "node"]]
    assert taints == [
        ["kubectl", "taint", "node", "demo-control-plane-1",
         "node-role.kubernetes.io/control-plane:NoSchedule-"]
    ]  # fmt: skip
    host.responses[taint_query] = Result(0, "", "")
    assert kubeadm.join_done(ctx)


def test_init_validates_the_config_before_kubeadm_init(ctx: Context, host: FakeHost) -> None:
    host.responses[("podman", "exec", "demo-control-plane-1", "test", "-f")] = Result(1, "", "")
    host.responses[("podman", "exec", "demo-control-plane-1", "kubeadm", "init")] = Result(
        0, INIT_OUT, ""
    )
    host.responses[("curl",)] = Result(0, "ok", "")
    kubeadm.init_run(ctx)
    a = [c.argv for c in host.calls]
    validate = [
        "podman",
        "exec",
        "demo-control-plane-1",
        "kubeadm",
        "config",
        "validate",
        "--config=/opt/taroko/init-config.yaml",
    ]
    assert validate in a
    assert a.index(validate) < next(i for i, x in enumerate(a) if x[3:5] == ["kubeadm", "init"])


def test_an_invalid_config_stops_before_kubeadm_init(ctx: Context, host: FakeHost) -> None:
    host.responses[("podman", "exec", "demo-control-plane-1", "test", "-f")] = Result(1, "", "")
    host.responses[("podman", "exec", "demo-control-plane-1", "kubeadm", "config")] = Result(
        1, "", 'strict decoding error: unknown field "maxPod"\n'
    )
    with pytest.raises(
        PhaseFailed,
        match=r"(?s)kubeadm config validate on demo-control-plane-1 failed"
        r'.*spec\.kubeadm_config.*unknown field "maxPod"',
    ):
        kubeadm.init_run(ctx)
    assert not any(c.argv[3:5] == ["kubeadm", "init"] for c in host.calls)


def test_a_resumed_init_does_not_validate_again(ctx: Context, host: FakeHost) -> None:
    initialised(host)
    kubeadm.init_run(ctx)
    assert not any(c.argv[3:5] == ["kubeadm", "config"] for c in host.calls)
