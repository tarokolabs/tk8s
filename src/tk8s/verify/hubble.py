"""[hubble]: hubble-relay and hubble-ui Available, and an agent holding flows (health probes and
cilium-health keep every agent's buffer non-empty, so this holds for --phase hubble alone too)."""

import re

from .report import Report

# `hubble status` inside the agent: "Current/Max Flows: 4,095/4,095 (100.00%)", thousands separated
FLOWS = re.compile(r"Current/Max Flows:\s*([\d,]+)/")


def check_hubble(r: Report) -> None:
    rc, _ = r.kubectl(
        "-n", "kube-system", "get", "deploy", "hubble-relay", "-o", "jsonpath={.metadata.name}"
    )
    if rc != 0:  # a cluster from before relay and UI were installed
        r.skip("hubble", "cluster created before Hubble relay and UI (recreate it)")
        return
    rc, _ = r.kubectl(
        "-n",
        "kube-system",
        "wait",
        "deploy/hubble-relay",
        "deploy/hubble-ui",
        "--for=condition=Available",
        f"--timeout={r.timeout}s",
    )
    if rc != 0:
        r.ng("hubble", "hubble-relay or hubble-ui not Available")
        return
    # any one agent will do: each collects its own node's flows. On a Degraded multi-host cluster
    # kubectl may pick the agent on the dead host; that is an exec failure, not "no flows".
    rc, out = r.kubectl(
        "-n",
        "kube-system",
        "exec",
        "ds/cilium",
        f"--request-timeout={r.timeout}s",
        "-c",
        "cilium-agent",
        "--",
        "hubble",
        "status",
    )
    if rc != 0:
        r.ng("hubble flows", "hubble status failed in the agent (kubectl exec)")
        return
    m = FLOWS.search(out)
    current = int(m.group(1).replace(",", "")) if m else 0
    if current > 0:
        r.ok(f"hubble: relay and ui available, agent holds {current} flows")
    else:
        r.ng("hubble flows", "agent reports no flows")
