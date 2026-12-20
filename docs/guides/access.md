# Reach a cluster

English | [繁體中文](access.zh-TW.md)

## kubeconfig

```bash
tkctl use cluster demo
```

Each cluster's kubeconfig is named after the cluster (cluster `<name>`, user `<name>-admin`, context `<name>`); `use cluster` merges it into `~/.kube/config` and makes it the current context, leaving the other clusters' entries alone, so `kubectl config use-context <name>` switches later; `delete cluster` removes its own entries.

tkctl does not touch anything in `~/.kube/config` that is not kubeconfig.

## From the host and other machines

On the host, LoadBalancer IPs (`.201`–`.219` of the node subnet), ClusterIPs and pod IPs are reachable directly, no port-forward.

Other machines on the same LAN add one route to the node subnet and the host forwards:

```bash
sudo ip route add 172.22.0.0/24 via <host IP>      # Linux; tkctl describe cluster prints the command with the addresses filled in
sudo route -n add 172.22.0.0/24 <host IP>          # macOS
route add 172.22.0.0 mask 255.255.255.0 <host IP>  # Windows
```

In a multi-host cluster the nodes and LoadBalancer IPs are on the LAN already, so any machine on it connects without a route; ClusterIPs are reachable only from the machine running tkctl (its routes unit points the routes into the cluster through the `tk8s-<name>` shim interface).

In a `--network-driver bridge` cluster only the LoadBalancer IPs are on the LAN (the hosts answer ARP for them); node addresses and ClusterIPs are reachable from the hosts only.

## Ingress

Every cluster runs Cilium's Ingress controller on the same Envoy that serves Gateway API: an `Ingress` without `ingressClassName` is served by IngressClass `cilium` (the default), and every Ingress shares one LoadBalancer address, that of `kube-system/cilium-ingress` (`tkctl describe cluster` shows it on the `ingress` line; on a single host it is usually `.201`, the first of the pool, taken at create).

## Hubble UI

Hubble relay and UI run too, as ClusterIP only:

```bash
cilium hubble ui                      # port-forwards the UI to http://localhost:12000 and opens the browser (--open-browser=false to only forward)
kubectl -n kube-system port-forward svc/hubble-ui 12000:80   # the same without the cilium CLI
```

`tkctl verify cluster` checks both (`[ingress]`, `[hubble]`). Clusters built before this version have neither; rebuild to get them.
