# Federate clusters (Cluster Mesh)

English | [繁體中文](cluster-mesh.zh-TW.md)

`connect` joins clusters managed from the same operator host into a Cilium Cluster Mesh: the pod networks reach each other, and once a Service of the same name is marked global, either cluster reaches the pods on both sides.

The use case is **blue-green cluster replacement** instead of in-place `kubeadm upgrade` (a new tk8s builds a new cluster, the workloads are deployed over, the entry point switches, the old cluster is deleted); the same mechanism serves cross-cluster HA and traffic splitting.

```bash
tkctl connect cluster a b           # connect them (three or more at once works too; a cluster joining an existing mesh connects to every member)
tkctl get clusters                  # MESH column: who it is connected to
tkctl describe cluster a            # Mesh: section: peers, backend counts on both sides of each global service, entry addresses
tkctl verify cluster a --phase mesh # every peer present, clustermesh status connected, the other side's pods reachable
tkctl disconnect cluster a b        # disconnect a pair; delete cluster disconnects first on its own
```

## Conditions

`connect` checks these and refuses with the reason:

- Both clusters Running.
- Both built with this version or later (Cilium's `cluster.name`/`cluster.id` must be set at install time, older clusters have to be rebuilt).
- The same shape (both single-host, or both multi-host with the same driver; mixing is unsupported: a single-host cluster's nodes sit behind the host's NAT where nodes on the LAN cannot reach them, and a bridge cluster's nodes are routed only by its hosts, so the hosts must match too).
- Cilium versions at most one minor apart (during a blue-green upgrade the old cluster's Cilium may well be one version behind).

## What `connect` does

- Every cluster's LB pool keeps one address for clustermesh-apiserver (`.200` on a single host, the sixth from the end of the pool on multiple hosts); it is installed only at `connect`.
- After connecting, `connect` probes the other side from both ends: nodes ping each other, pods hit the readiness endpoint of the remote coredns over HTTP (pods have no NET_RAW and cannot ping). A failed probe prints `FAIL` and exits 1, but the mesh is connected (the problem is in the network; `disconnect` undoes it).

## Global services

- Global services are native Cilium, tkctl neither wraps nor annotates them: add `service.cilium.io/global: "true"` to the Services of the same namespace and name on both sides (one side may have no pods, all traffic then goes to the other).
- `service.cilium.io/shared: "false"` keeps this side's backends from being shared.
- `service.cilium.io/affinity: local|remote|none` sets the preference.
- A Service with `externalTrafficPolicy: Local` entered through its LoadBalancer address or a NodePort uses only the node's own backends, never the other cluster's; ClusterIP inside the cluster is unaffected.

## DNS

Each cluster's domain is `<name>.k8s`; pods using short names (`echo`, `echo.default`, `echo.default.svc`) work on both sides, and workloads with the full FQDN hard-coded need the last label changed when they move clusters.

## External entry

- HTTP/HTTPS/gRPC go through Gateway API (one entry address per cluster, so switching clusters changes one address outside, and HTTPRoute weights are the tool for shifting traffic gradually).
- Non-HTTP goes through LoadBalancer Services.
- With an external load balancer in front, let it do L4 only and leave L7 to the Gateway in the cluster.
- `Ingress` objects work too, all on the one cilium-ingress address and without weights.
- Cilium's Gateway controller may not come back after cilium-operator restarts (upstream cilium/cilium#48083; the `cilium-operator` check of `verify` points it out), the fix is `kubectl -n kube-system rollout restart deploy/cilium-operator`.

tk8s provides no external LB or DNS; in a lab, clients switch to the new cluster's address themselves when the old one retires.

## Two clusters on one host

Single-host clusters (two clusters on the same host) connect too; that is how e2e tests it. If the host has Docker, which sets `FORWARD` to DROP, pod traffic between the two bridges is blocked; `connect`'s probe points it out, and `sudo iptables -I DOCKER-USER -j ACCEPT` lets it through.

## Blue-green upgrade

`a` is the old cluster, `b` the new one.

1. Build `b` with the new tk8s (same hosts, same LAN, a different index).
2. `tkctl connect cluster a b`; `Mesh:` in `describe cluster a` lists `b`.
3. Deploy the same manifests to `b` (`kubectl --context b apply`, a second Helm release, one more Argo CD destination); Services that must find each other across clusters get the global annotation on both sides.
4. Check the backend counts of every global service on both sides in `describe cluster a`; by now pods in `a` reach pods in `b` and vice versa.
5. External entry: add `b`'s Gateway (or LoadBalancer) address to the external LB's backends (copy it from `entrypoints:` in `describe cluster b`), give it part of the weight first if you want to shift gradually, then remove `a`'s once satisfied; with DNS do the same after lowering the TTL.
6. Scale `a`'s Deployments to 0 or delete them; global services let workloads not yet moved out of `a` keep finding the services that now run in `b`.
7. `tkctl disconnect cluster a b`, `tkctl delete cluster a` (delete disconnects first by itself).
