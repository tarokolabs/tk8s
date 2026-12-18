"""[ingress]: an Ingress without ingressClassName, served through the shared cilium-ingress
address, reachable from the host."""

import time

from ..render import template
from .report import NS, Report


def check_ingress(r: Report) -> None:
    """The echo backend comes from check_gateway: without it there is nothing to route to, and the
    Gateway check has already said why. A cluster from before the Ingress controller has no
    cilium-ingress Service; that is a SKIP with the recreate hint, as node-sizes does."""
    rc, _ = r.kubectl(
        "-n", "kube-system", "get", "svc", "cilium-ingress", "-o", "jsonpath={.metadata.name}"
    )
    if rc != 0:
        r.skip("Ingress", "cluster created before the Ingress controller (recreate it)")
        return
    if not r.gateway_ip:
        r.skip("Ingress", "needs the echo backend the Gateway check could not bring up")
        return
    c = r.ctx.require_cluster()
    r.kubectl(
        "apply",
        "-n",
        NS,
        "-f",
        "-",
        input=template(r.ctx.paths.home, "verify/ingress.yaml", cluster=c.name),
    )

    def addr() -> str:
        # shared mode: every Ingress reports cilium-ingress's address, which the operator fills
        # in only once LB-IPAM has given that Service one (after the pool, on a fresh cluster)
        _, out = r.kubectl(
            "get",
            "ingress",
            "-n",
            NS,
            "echo",
            "-o",
            "jsonpath={.status.loadBalancer.ingress[0].ip}",
        )
        return out.strip()

    r.poll(r.timeout // 5, lambda: bool(addr()))
    ip = addr()
    if not ip:
        r.ng("Ingress address", "cilium-ingress has no LoadBalancer IP")
        return
    host = ""
    # the route is programmed a little after the address, as with the Gateway
    for _ in range(r.tries(6)):
        host = r.ctx.host.run(
            [
                "curl",
                "-s",
                "-m",
                "8",
                "-H",
                f"Host: ingress.{c.name}.test",
                f"http://{ip}/hostname",
            ],
            capture=True,
            check=False,
        ).stdout
        if host:
            break
        time.sleep(r.ctx.options.poll_slow)
    if host:
        r.ok(f"Ingress reachable from host ({ip}, backend {host})")
    else:
        r.ng("Ingress from host", f"no response from http://{ip}/")
