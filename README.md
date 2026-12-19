# Taroko Kubernetes

English | [繁體中文](README.zh-TW.md)

Multi-node Kubernetes clusters on one or more Linux hosts, with podman containers as the nodes. One command builds a cluster; there is no configuration file to edit first.

> **This repo is the platform only.** Course material, workloads and technical write-ups live in [tarokolabs/wulin](https://github.com/tarokolabs/wulin).
> `main` is the development branch; for a stable version use the tag of the latest [Release](https://github.com/tarokolabs/tk8s/releases).

## Requirements

| Item | Notes |
|---|---|
| OS | Linux x86_64 with **systemd** (Debian 13, Ubuntu 24.04, Fedora, …) |
| Container engine | **podman ≥ 5.4** |
| cgroup | v2 |
| swap | off: `sudo swapoff -a`, and comment out the swap line in `/etc/fstab` |
| Privileges | passwordless `sudo`; every sudo command is printed as it runs |
| Network | internet access the first time, about 3 GB of downloads (router image included); later clusters need no network |
| Other | `curl`, `git` |
| Multiple hosts (`--multi-host`) | every host meets the above and sits on the same L2 segment; the machine running `tkctl` can ssh to each with a key and `sudo -n`; the ssh user runs a POSIX shell (bash, sh) whose rc files print nothing (tkctl reads command output); some LAN addresses are reserved for the clusters (`tkctl add iprange`, need not be contiguous); `arping` on the hosts makes probing faster, ping is used otherwise. The virtual switch must let the containers' own MACs through (Proxmox, KVM and bare metal all do); where it does not (VMware, Hyper-V, OpenStack by default) use `--network-driver bridge`, which needs `nft` on the hosts |

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/tarokolabs/tk8s/main/install.sh | sh
```

A specific version: `curl -fsSL https://raw.githubusercontent.com/tarokolabs/tk8s/v2026.10.9/install.sh | TK_VERSION=v2026.10.9 sh`.

`install.sh` can be rerun: it checks the prerequisites, downloads `uv` and `kubectl` into `/usr/local/bin`, clones into `/opt/taroko/tk8s`, installs Python 3.14 and the dependencies into `/opt/taroko/tk8s/.venv/` and links `tkctl` into `/usr/local/bin`. No profile needs sourcing.

## Your first cluster

```bash
tkctl create cluster
```

About three minutes later it prints `cluster tk8s is ready`. Then:

```bash
tkctl use cluster tk8s      # merge into ~/.kube/config and make it the current context (the old file stays as ~/.kube/config.bak)
kubectl get nodes
```

The name defaults to `tk8s`; the nodes are `tk8s-control-plane-1`, `tk8s-worker-1` and `tk8s-worker-2`, plus a VyOS `tk8s-router`: the nodes' default gateway and the apiserver load balancer. Other common topologies:

```bash
tkctl create cluster demo --workers 3                  # named demo, three workers
tkctl create cluster ha --control-planes 3              # three control planes, HA
tkctl create cluster ha --control-planes 3 --no-join    # the extra control planes are built but not joined, for HA exercises
tkctl create cluster ha --control-planes 3 --apiserver-lb bgp # the same three, but the apiserver entry is an anycast VIP over BGP + ECMP
tkctl create cluster ha --preset ha                      # 3 control planes + 3 workers, bgp, two routers; [plan] prints the expanded flags
tkctl create cluster demo --routers 2                    # two VyOS routers running VRRP, .253 floats between them; stop one and the cluster carries on
tkctl create cluster ha --preset ha --multi-host         # over the hosts registered with tkctl add host (see "Multiple hosts")
                                                         # nodes and routers spread over three hosts (macvlan, the nodes take LAN addresses); the cluster carries on if any one host dies
tkctl create cluster vm --multi-host --network-driver bridge --control-planes 3 --workers 2
                                                         # as above, but the switch rejects extra MACs (VMware): the nodes sit behind each host's bridge, the hosts route between them
tkctl create cluster sandbox --gvisor                   # adds a gvisor RuntimeClass
tkctl create cluster old --k8s 1.36.8                   # the previous minor
tkctl create cluster big --cpu 4 --memory 8G
tkctl create cluster bare --skip-phases cni,addons    # stop after kubeadm and install your own CNI (the cluster stays Creating)
```

### What it prints

```
[preflight] check the host: podman, systemd, cgroup v2, swap, sudo, sysctls, data tree, node sizes
  preflight ok: podman 5.4.2, systemd, cgroup v2, swap off, host bridge-nf off, ip_forward on, /opt/taroko owned by student, host 8 cpu, 32102 MiB
[plan] resolve cluster.yaml: defaults, subnet, node names
  cluster demo: 1 control plane + 2 workers, K8s 1.37.4, subnet 172.22.0.0/24
[images] already done
[units] write the Quadlet units, the target, the routes and the LB config
  $ sudo -n install -D -m 644 /dev/stdin /etc/containers/systemd/demo/demo.network
  …
[kubeadm/init] kubeadm init on the first control plane
  $ sudo -n podman exec demo-control-plane-1 kubeadm init --config=/opt/taroko/init-config.yaml --upload-certs --ignore-preflight-errors=SystemVerification
  demo-control-plane-1 initialized
…
cluster demo is ready
```

One line per `[phase]`, result lines below it. `-v` (anywhere on the command line, `tkctl -v create …`) adds a `$ …` line for every command, which you can paste back to rerun it (the sample above is `-v` output; see what gets written to files with `--dry-run`); `already done` marks a step finished earlier. Rerun the same command after an interruption or a failure and the finished steps are skipped while the rest continues (a failed create ends with `failed at [cni/install]; rerun the same command to resume from there`); `Status:` in `tkctl describe cluster demo` lists which phases finished when and what comes next.

The steps are cut the way kubeadm cuts its phases, and `--phase`, `--skip-phases` and `--list-phases` work the same way:

```
$ tkctl create cluster --list-phases
preflight          check the host: podman, systemd, cgroup v2, swap, sudo, sysctls, data tree, node sizes
plan               resolve cluster.yaml: defaults, subnet, node names
images             pull every image the cluster needs into the shared store
units              write the Quadlet units, the target, the routes and the router config
nodes              start the nodes
  cni-plugins        install the CNI plugins the nodes mount
  up                 start the cluster target and wait for every node and the router
kubeadm            initialise the first control plane and join the others
  render             write the kubeadm init configuration into the state dir
  frr                bgp mode: FRR and the VIP health timer on every control plane
  init               kubeadm init on the first control plane
  kubeconfig         hand the host a kubeconfig that points at the router (proxy) or the VIP (bgp)
  join               join the other control planes and the workers
cni                install the CNI and wait for the nodes
  install            install the CNI (cilium: kube-proxy replacement, LB-IPAM, Gateway API, Ingress, Hubble)
  nodes-ready        wait for every node to be Ready
  host-routes        route each node's pod CIDR from the host straight to that node
addons             RuntimeClass, gVisor, metrics-server, local-path
  runtimeclass       RuntimeClass crun (CRI-O's default runtime)
  gvisor             gVisor into every node and RuntimeClass gvisor (only with --gvisor)
  metrics-server     metrics-server (kubectl top)
  local-path         local-path-provisioner with PV data under the state dir
```

`--phase kubeadm` runs only that subtree (`--phase init` only that step), `--skip-phases addons` skips one, and `--dry-run` prints the resolved `cluster.yaml`, every Quadlet unit and the kubeadm configuration without touching the host.

## Day-to-day

```bash
tkctl get clusters                 # every cluster: node count, version, status, subnet
tkctl describe cluster demo        # nodes, addresses, Status, Router, the route command for other machines
tkctl verify cluster demo          # PASS/FAIL/SKIP per check, exit code 1 on any FAIL
tkctl stop cluster demo            # stop every node, state and data stay
tkctl start cluster demo           # start and wait for the nodes to report Ready (up to about 7 minutes), listing each node's status
tkctl delete cluster demo          # remove it along with the state directory and the PVC data
```

Clusters start by themselves after a host reboot; no `start` needed.

### Adding and removing nodes

```bash
tkctl add node demo --role worker                        # demo-worker-3
tkctl add node demo --role control-plane --cpu 4         # demo-control-plane-2
tkctl add node demo --role worker --no-join              # create and start it, but do not join the cluster
tkctl add node demo --role worker --host c               # multi-host cluster: put it on host c (default: the host with the fewest nodes)
tkctl join node demo demo-worker-4                       # run kubeadm join on it
tkctl delete node demo demo-worker-3                     # drain, stop, remove the container and volumes, drop it from cluster.yaml
```

A new node takes the highest existing number of its role plus one. Control planes built with `--no-join` are joined with `join node` too.

### Images

Every image a cluster needs (about 2 GB) is downloaded once by the host into a shared image store; no cluster or node downloads it again.

```bash
tkctl pull images                               # download ahead of time, e.g. before a class; create does it anyway
tkctl create cluster --phase nodes/cni-plugins  # install the CNI plugins ahead of time, without a cluster
tkctl get images                                # the list and whether each is in the store (looks only, pulls nothing)
TK_OFFLINE=1 tkctl create cluster               # offline: list any missing image and stop, never try to download
```

### Reaching the cluster from the host and other machines

On the host, LoadBalancer IPs (`.201`–`.219` of the node subnet), ClusterIPs and pod IPs are reachable directly, no port-forward. Other machines on the same LAN add one route to the node subnet and the host forwards:

```bash
sudo ip route add 172.22.0.0/24 via <host IP>      # Linux; tkctl describe cluster prints the command with the addresses filled in
sudo route -n add 172.22.0.0/24 <host IP>          # macOS
route add 172.22.0.0 mask 255.255.255.0 <host IP>  # Windows
```

In a multi-host cluster the nodes and LoadBalancer IPs are on the LAN already, so any machine on it connects without a route; ClusterIPs are reachable only from the machine running tkctl (its routes unit points the routes into the cluster through the `tk8s-<name>` shim interface). In a `--network-driver bridge` cluster only the LoadBalancer IPs are on the LAN (the hosts answer ARP for them); node addresses and ClusterIPs are reachable from the hosts only.

### Ingress and Hubble UI

Every cluster runs Cilium's Ingress controller on the same Envoy that serves Gateway API: an `Ingress` without `ingressClassName` is served by IngressClass `cilium` (the default), and every Ingress shares one LoadBalancer address, that of `kube-system/cilium-ingress` (`tkctl describe cluster` shows it on the `ingress` line; on a single host it is usually `.201`, the first of the pool, taken at create). Hubble relay and UI run too, as ClusterIP only:

```bash
cilium hubble ui                      # port-forwards the UI to http://localhost:12000 and opens the browser (--open-browser=false to only forward)
kubectl -n kube-system port-forward svc/hubble-ui 12000:80   # the same without the cilium CLI
```

`tkctl verify cluster` checks both (`[ingress]`, `[hubble]`). Clusters built before this version have neither; rebuild to get them.

### Your own Cilium values

A cluster can carry extra Cilium Helm values, for the things a course wants to switch on (default-deny with `policyEnforcementMode`, WireGuard with `encryption.type`, Hubble metrics, the bandwidth manager, BGP control plane): `spec.cilium_values` in the definition file, dotted keys with scalar values, or `--cilium-set KEY=VALUE` on the command line (repeatable; over `-f` a flag's key wins, the file's other keys stay). Both are passed to `cilium install` after tkctl's own settings and recorded in `cluster.yaml` (`tkctl describe cluster` lists them):

```yaml
spec:
  cilium_values:
    policyEnforcementMode: always       # a string, passed with --set-string
    hubble.metrics.enabled: "{dns,drop}"  # {a,b} is Helm's list syntax, passed as is
    operator.replicas: 1                # integers and true/false keep their type (--set)
```

Rules: a value is a string, an integer or `true`/`false` (quote a version-like `"1.20"`, YAML would read it as 1.2); `--cilium-set` types `true`/`false` and plain integers and keeps the rest as strings (in a file YAML also reads `yes`/`on`, `010`, `0x10` as bool or int; quote what you mean as text). tkctl's own settings cannot be overridden (`routingMode`, `kubeProxyReplacement`, `ipam.*`, `cluster.*`, `clustermesh.*`, `l2announcements.*`, `gatewayAPI.*`, `ingressController.*`, the Hubble relay/UI switches, …): `create` refuses them by name, because the cluster, `verify` and Cluster Mesh rely on them. The chart does not reject a key it does not know, so a typo is silently a no-op: check with `kubectl -n kube-system get cm cilium-config -o yaml`. A value that makes the chart render an extra image (say `nodeinit.enabled`) needs the first `create` online, so its image gets pulled; `tkctl pull images` has no cluster and lists only tkctl's own. Changing the values of an existing cluster means recreating it (a resume with different values is refused), and `verify` checks tkctl's settings, not yours.

### Your own kubeadm settings

A cluster can carry its own kubeadm settings, merged over the init configuration tkctl writes: `spec.kubeadm_config` in the definition file, keyed by kind, or `--kubeadm-config FILE` on the command line (a multi-document YAML file, each document matched by its `kind`; `apiVersion` may be left out). Over `-f` the file's documents are merged into the definition's by the same rules. Three kinds are taken: `InitConfiguration`, `ClusterConfiguration` (`kubeadm.k8s.io/v1beta4`) and `KubeletConfiguration` (`kubelet.config.k8s.io/v1beta1`). The settings are recorded in `cluster.yaml` (`tkctl describe cluster` lists them):

```yaml
spec:
  kubeadm_config:
    InitConfiguration:
      timeouts:
        kubernetesAPICall: 10m0s     # tkctl's default is 5m0s (kubeadm's own is 1m0s)
    ClusterConfiguration:
      apiServer:
        extraArgs:
          - name: event-ttl
            value: 2h
    KubeletConfiguration:
      maxPods: 200
```

Rules:

- Maps merge key by key. The `name`/`value` lists (`extraArgs`, `extraEnvs`, `extraVolumes`, `kubeletExtraArgs`) merge by `name`: yours replace tkctl's entries of the same name, the others stay. `apiServer.certSANs` is added to, not replaced. Any other value replaces tkctl's.
- tkctl's own fields cannot be overridden: the endpoint and the network (`controlPlaneEndpoint`, `networking`, `localAPIEndpoint`), the names and versions it sets (`clusterName`, `kubernetesVersion`), the runtime (`cgroupDriver`, `containerRuntimeEndpoint`), the images an offline create relies on (`imageRepository`, the etcd and DNS image fields), the kubelet's `authentication`/`authorization`, the node reservation `verify` checks (`kubeReserved`, `systemReserved`, `enforceNodeAllocatable`, `evictionHard.memory.available`), `skipPhases`, and the apiserver's audit log arguments and volumes. `InitConfiguration.nodeRegistration` and `patches` are refused as a whole: they would reach the first control plane only, since the other nodes join without them. A null or a value of another type where tkctl keeps its own entries (`apiServer`, `certSANs`, `extraArgs`, `extraVolumes`, `evictionHard`) is refused too. `create` refuses all of these by name. tkctl's other defaults, such as the timeouts and the other eviction thresholds, are yours to change.
- `JoinConfiguration` is refused. Nodes that join take `ClusterConfiguration` and `KubeletConfiguration` from the cluster (the `kubeadm-config` and `kubelet-config` ConfigMaps), so every node gets the same settings, also nodes added later with `tkctl add node`. The rest of a `JoinConfiguration` is about the joining node itself, which tkctl sets.
- Before `kubeadm init`, tkctl runs `kubeadm config validate` on the merged file in the first control plane: a misspelled or misplaced field stops the create there, with kubeadm's message. `--dry-run` does not run it.
- The settings apply at create only. Changing them for an existing cluster means recreating it (a resume with different settings is refused).

### Multiple hosts

Register the hosts and some LAN addresses once, then ask for them when creating a cluster:

```bash
tkctl add host a local                       # this machine; NAME is yours to choose
tkctl add host b tux@192.168.1.231           # [user@]host[:port], or an alias of ~/.ssh/config
tkctl add host c 192.168.1.232
tkctl add iprange 192.168.1.64-99           # addresses on the hosts' LAN that clusters may take
tkctl get hosts                              # which clusters run on each
tkctl get ipranges                          # how many addresses are free

tkctl create cluster demo --multi-host       # over every registered host
tkctl create cluster demo2 --hosts a,b       # over these only
```

`--multi-host` spreads the node containers and the routers over several hosts on the same L2 so that no single host is a single point of failure. The machine running `tkctl` is the operator host: `cluster.yaml` and the kubeconfig live there, and every command for another host goes over ssh. `-v` prints them as `$ ssh tux@192.168.1.231 'sudo -n podman …'`, reproducible by hand like everything else. Once up, the cluster does not depend on the operator host: each host's units start on their own after a reboot.

- `add host` checks what a create would trip over later: ssh, passwordless sudo, podman and the other prerequisites, and that the host shares a LAN with the first one. `local` is the operator host itself. ssh keys, ProxyJump and the like are handled by `~/.ssh/config`; ssh each host once by hand first so its host key is trusted. The registry is `/opt/taroko/hosts.yaml` on the operator host.
- A cluster records its hosts and addresses in its own `cluster.yaml`, so registering another host changes no existing cluster (hosts cannot be added to a cluster; recreate it). `delete host` is refused while a cluster runs on the host, and changes nothing on the host itself.
- Hosts are used in the order they were added, or in the order `--hosts` gives.
- `create` takes the first registered addresses that no cluster holds and nothing on the LAN answers for: one per router, node and so on as below, plus 4 spare for `add node` when there are enough (bridge: exactly 6). A resumed create keeps the addresses it has. `--ip-range` gives a cluster its own addresses instead, and `-f` files name `spec.hosts` and `spec.network.range` in full, without the registry.
- The pool, registered or given with `--ip-range`, is one or more `A-B` ranges separated by commas, where the end of each range may give only its last octet (`192.168.1.64-70,192.168.1.80-89`). The pool is cut in a fixed order: the first address is the router's floating address (the nodes' gateway), then with `--routers 2` one for each router, then a shim address if the operator host also runs nodes, then one per node, and the last 6 of the pool: the sixth from the end is kept for Cluster Mesh (the clustermesh-apiserver address), the last 5 are the LoadBalancer pool, and whatever is left in between is for `add node`. Preflight ARP-probes the whole pool and refuses if anything answers; the pool must lie in the hosts' subnet (subnet, gateway and each host's interface come from its default route).
- Placement: control planes round-robin from the first host, workers continue the round, routers round-robin from the first host; in `-f` each node group can pin `host:` (omitted or `auto` means round-robin), routers use `network.router_hosts`. With three control planes on two hosts one host always holds the majority and the apiserver stops when it dies; `plan` and preflight warn (without refusing).
- The node network is a Quadlet macvlan network (the default): nodes and routers take LAN addresses with fixed MACs; the router is still the nodes' default gateway (it plays the ToR) and forwards to the LAN gateway. macvlan keeps a host from reaching its own containers, so when the operator host also runs nodes it gets an extra `tk8s-<name>` shim interface; other hosts need none.
- `--network-driver bridge` (`spec.network.driver` in `-f`) is for virtual switches that reject frames from MACs that are not the NIC's own, see the next section; it cannot be changed after creation.
- With `--apiserver-lb bgp` across hosts the traffic is asymmetric (requests go through the router, replies come straight from the control plane), so nothing on the path between the hosts may track connection state: a hypervisor firewall (with Proxmox's firewall on, set `nf_conntrack_allow_invalid: 1` on every Proxmox node) or a stateful switch drops everything after the reply as invalid. The symptom is that ping and the handshake work and the first data packet hangs. `--apiserver-lb proxy` terminates connections in haproxy, the traffic is symmetric, and there is no such requirement.
- Every host keeps a copy of `cluster.yaml` (`status.operator` records the operator host); on a host that is not the operator, `get clusters` lists the cluster marked `managed from <operator>` and the other verbs refuse.
- `tkctl stop`/`start`, `delete cluster`, `add node` (`--host` picks the host), `delete node` and `verify` (with an extra `[hosts]` section) all work across hosts; a `delete cluster` without a `cluster.yaml` cleans the operator host only.
- Not supported: `--gvisor`, an explicit `spec.network.nodes`/`router`, adding or removing hosts after creation, an operator host on another L2; `tkctl pull images` works on one host at a time (the images phase of create does every host).

### Multiple hosts: `--network-driver bridge`

VMware port groups reject MAC address changes and forged transmits by default, and so do Hyper-V without MAC spoofing and OpenStack with port security on: a macvlan container's own MAC never leaves the VM's NIC, and the people using these platforms usually cannot change that setting. `--network-driver bridge` puts only the hosts' MACs on the LAN:

| Platform | Use |
|---|---|
| Proxmox, KVM/libvirt, bare metal, a vSwitch that lets MACs through | `macvlan` (default) |
| VMware (MAC address changes/forged transmits off), Hyper-V (MAC spoofing off), OpenStack (port security) | `--network-driver bridge` |
| Public cloud (even IPs the switch did not assign are blocked) | neither works, preflight says so; use one single-host cluster per machine instead |

- The nodes stay behind each host's own podman bridge, one subnet per host: host k (the k-th in the cluster's list) gets `172.(23+k).N.0/24` (host 1 is `172.24.N.0/24`, up to 8 hosts), the bridge at `.254` is the nodes' default gateway, the router is `.253`, the nodes start at `.1`. The hosts route to each other with static routes and node traffic is not NATed (tkctl installs its own nftables table `tk8s-<name>` on every host, which binds an address-preserving NAT for cluster destinations ahead of netavark's masquerade; nodes still leave for the internet from the host's address). Here the host is the ToR: the gateway role the router plays on a single host and with macvlan falls to the host in bridge mode.
- The pool holds LAN addresses for LoadBalancer and Cluster Mesh only: exactly 6, the first for clustermesh-apiserver, the other 5 for the LoadBalancer pool (the shared Ingress entry takes one of them at create). Every host with nodes answers ARP for these 6 addresses (per-address proxy ARP entries, not the interface-level `proxy_arp`) and routes them into its own nodes; Cilium handles LoadBalancer traffic arriving at any node, so any machine on the LAN connects without a route. Several hosts answer, a client caches one of them, and when that host dies the client moves to another once its ARP cache times out (measured in the lab: with the client's ARP pointing at the host that was shut down, the LoadBalancer was out for about 46 s before the client switched to a live host on its own; after the host came back every node was Ready within 60 s). A host whose nodes are broken but which is itself alive still answers, and existing connections break when the client switches hosts: that is the level of HA bridge mode gives. Services with `externalTrafficPolicy: Local` degrade here (traffic landing on a host with no endpoint is dropped); Gateway API and Ingress are unaffected (Envoy runs on every node).
- One router per host (`<name>-router-k`, haproxy) serves as the apiserver entry for that host's nodes, so a dead host affects only its own nodes. The operator's kubeconfig points at the router on the operator's host (host 1's when the operator runs no nodes); the `Router:` section of `describe` lists every host's address and the apiserver certificate covers them all.
- Two route units per host: `<name>-underlay.service` runs before the containers (routes to the other hosts' subnets, proxy ARP, the nftables table: a NAT binding is decided by a connection's first packet, so the table must be there first), `<name>-routes.service` runs after the nodes (each node's pod /24, the pod and service ranges, the LoadBalancer addresses via the local nodes). A host without nodes (placement left it empty, or `delete node` emptied it) still has its subnet, router and routes but does not answer ARP; LB traffic falls to the first host with nodes.
- Preflight also checks that every host has `nft` (package `nftables`), that no existing route covers a host subnet (Docker's default address pools are in 172.17–31 too), warns when `rp_filter` is 1 and when the forward chain has policy drop (firewalld, Docker), naming the ranges to allow; host 1 answers ARP for the first pool address and host 2 pings it, refusing where the LAN does not carry unassigned addresses (public cloud). On hosts running systemd-networkd, tkctl writes its own `/etc/systemd/networkd.conf.d/90-tk8s.conf` (`ManageForeignRoutes=no`) and restarts networkd the first time it writes it: by default networkd removes routes it did not create whenever an interface is reconfigured (`networkctl reload`, `netplan apply`), and bridge mode's host routes sit on the LAN interface (the lab saw them wiped once, and the cluster's etcd lost its majority at once).
- Not supported: `--apiserver-lb bgp` (anycast VIP packets would loop between a router and the host that forwards for it), `--routers 2` (every host already has one), more than 8 hosts; Cluster Mesh connects only clusters that are also bridge and on the same set of hosts.

### Federation (Cluster Mesh)

`connect` joins clusters managed from the same operator host into a Cilium Cluster Mesh: the pod networks reach each other, and once a Service of the same name is marked global, either cluster reaches the pods on both sides. The use case is **blue-green cluster replacement** instead of in-place `kubeadm upgrade` (a new tk8s builds a new cluster, the workloads are deployed over, the entry point switches, the old cluster is deleted); the same mechanism serves cross-cluster HA and traffic splitting.

```bash
tkctl connect cluster a b           # connect them (three or more at once works too; a cluster joining an existing mesh connects to every member)
tkctl get clusters                  # MESH column: who it is connected to
tkctl describe cluster a            # Mesh: section: peers, backend counts on both sides of each global service, entry addresses
tkctl verify cluster a --phase mesh # every peer present, clustermesh status connected, the other side's pods reachable
tkctl disconnect cluster a b        # disconnect a pair; delete cluster disconnects first on its own
```

- Conditions (`connect` checks them and refuses with the reason): both clusters Running; both built with this version or later (Cilium's `cluster.name`/`cluster.id` must be set at install time, older clusters have to be rebuilt); the same shape (both single-host, or both multi-host with the same driver; mixing is unsupported: a single-host cluster's nodes sit behind the host's NAT where nodes on the LAN cannot reach them, and a bridge cluster's nodes are routed only by its hosts, so the hosts must match too); Cilium versions at most one minor apart (during a blue-green upgrade the old cluster's Cilium may well be one version behind).
- Every cluster's LB pool keeps one address for clustermesh-apiserver (`.200` on a single host, the sixth from the end of the pool on multiple hosts); it is installed only at `connect`.
- After connecting, `connect` probes the other side from both ends: nodes ping each other, pods hit the readiness endpoint of the remote coredns over HTTP (pods have no NET_RAW and cannot ping). A failed probe prints `FAIL` and exits 1, but the mesh is connected (the problem is in the network; `disconnect` undoes it).
- Global services are native Cilium, tkctl neither wraps nor annotates them: add `service.cilium.io/global: "true"` to the Services of the same namespace and name on both sides (one side may have no pods, all traffic then goes to the other); `service.cilium.io/shared: "false"` keeps this side's backends from being shared; `service.cilium.io/affinity: local|remote|none` sets the preference. A Service with `externalTrafficPolicy: Local` entered through its LoadBalancer address or a NodePort uses only the node's own backends, never the other cluster's; ClusterIP inside the cluster is unaffected.
- DNS: each cluster's domain is `<name>.k8s`; pods using short names (`echo`, `echo.default`, `echo.default.svc`) work on both sides, and workloads with the full FQDN hard-coded need the last label changed when they move clusters.
- External entry: HTTP/HTTPS/gRPC go through Gateway API (one entry address per cluster, so switching clusters changes one address outside, and HTTPRoute weights are the tool for shifting traffic gradually); non-HTTP goes through LoadBalancer Services; with an external load balancer in front, let it do L4 only and leave L7 to the Gateway in the cluster. `Ingress` objects work too, all on the one cilium-ingress address and without weights. Cilium's Gateway controller may not come back after cilium-operator restarts (upstream cilium/cilium#48083; the `cilium-operator` check of `verify` points it out), the fix is `kubectl -n kube-system rollout restart deploy/cilium-operator`.
- Single-host clusters (two clusters on the same host) connect too; that is how e2e tests it. If the host has Docker, which sets `FORWARD` to DROP, pod traffic between the two bridges is blocked; `connect`'s probe points it out, and `sudo iptables -I DOCKER-USER -j ACCEPT` lets it through.
- tk8s provides no external LB or DNS; in a lab, clients switch to the new cluster's address themselves when the old one retires.

A blue-green upgrade, step by step (`a` old, `b` new):

1. Build `b` with the new tk8s (same hosts, same LAN, a different index).
2. `tkctl connect cluster a b`; `Mesh:` in `describe cluster a` lists `b`.
3. Deploy the same manifests to `b` (`kubectl --context b apply`, a second Helm release, one more Argo CD destination); Services that must find each other across clusters get the global annotation on both sides.
4. Check the backend counts of every global service on both sides in `describe cluster a`; by now pods in `a` reach pods in `b` and vice versa.
5. External entry: add `b`'s Gateway (or LoadBalancer) address to the external LB's backends (copy it from `entrypoints:` in `describe cluster b`), give it part of the weight first if you want to shift gradually, then remove `a`'s once satisfied; with DNS do the same after lowering the TTL.
6. Scale `a`'s Deployments to 0 or delete them; global services let workloads not yet moved out of `a` keep finding the services that now run in `b`.
7. `tkctl disconnect cluster a b`, `tkctl delete cluster a` (delete disconnects first by itself).

## Cluster definition file

Write a definition file to size nodes individually; the flags expand into this format internally (`tkctl describe cluster <name> -o yaml` prints the expanded `cluster.yaml`, plus each node's address and `status`):

```yaml
apiVersion: taroko.io/v1alpha1
kind: Cluster
metadata:
  name: tkdt
spec:
  kubernetes: "1.37.4"
  datapath: auto           # auto | netkit | veth
  gvisor: false
  cilium_values:           # extra Cilium Helm values, dotted keys; tkctl's own settings are protected
    debug.enabled: true
  kubeadm_config:          # kubeadm settings by kind, merged over tkctl's; tkctl's own fields are protected
    KubeletConfiguration:
      maxPods: 200
  nodes:
    - role: control-plane
      cpu: 4
      memory: 4G
    - role: worker
      count: 3
      cpu: 4
      memory: 4G
    - role: worker
      name: tkdt-worker-big
      cpu: 8
      memory: 16G
    - role: control-plane
      count: 2
      join: false            # create and start, but do not join the cluster (default true)
  network:                   # omit for automatic allocation
    nodes: 172.22.16.0/24
    router: 172.22.16.253    # the router's address, default .253
    apiserver_lb: proxy      # or bgp
    mtu: 9000                # the nodes' and the router's MTU, default: the host's default-route NIC's
```

With multiple hosts there is a `hosts` section and `network` gives the reserved range instead (`nodes` and `router` are derived from the hosts' LAN by tkctl and cannot be written):

```yaml
spec:
  hosts:
    - name: pve-a              # no ssh: the operator host itself
    - name: pve-b
      ssh: tux@192.168.1.231   # [user@]host[:port]
    - name: pve-c
      ssh: 192.168.1.232
  network:
    range: 192.168.1.64-70,192.168.1.80-89   # several ranges allowed; exactly 6 addresses with driver: bridge
    apiserver_lb: bgp
    routers: 2
    router_hosts: [pve-a, pve-b]   # omitted: round-robin
    # driver: bridge               # default macvlan; bridge cannot go with apiserver_lb: bgp or routers: 2
  nodes:
    - role: control-plane
      count: 3                 # no host: round-robin over pve-a, pve-b, pve-c
    - role: worker
      count: 2
      host: pve-c              # pinned to this host
```

```bash
tkctl create cluster -f tkdt.yaml
```

Each `nodes` entry is a group of identical nodes; `count` defaults to 1 and `name` to automatic numbering. `-f` cannot be combined with `--control-planes`, `--workers`, `--cpu` or `--memory`.

## Commands

kubectl style, verb first; `-v`/`--verbose` goes anywhere (prints every `$` command). The whole set:

```
tkctl create cluster [name] [--control-planes N] [--workers N] [--cpu N] [--memory SIZE]
                     [--k8s version] [--datapath auto|netkit|veth] [--gvisor] [--apiserver-lb proxy|bgp] [--no-join]
                     [--routers 1|2] [--multi-host | --hosts a,b] [--ip-range A-B] [--network-driver macvlan|bridge] [--preset lab|ha] [-f cluster.yaml]
                     [--allow-overlap] [--dry-run] [--phase P] [--skip-phases P,...] [--list-phases]
tkctl delete cluster <name> [--yes] [--phase P] [--list-phases]
tkctl get clusters
tkctl describe cluster <name> [-o yaml]
tkctl stop cluster <name>
tkctl start cluster <name>
tkctl use cluster <name>
tkctl verify cluster <name> [--phase P] [--list-phases]
tkctl connect cluster <a> <b> [<c>...]
tkctl disconnect cluster <a> <b>
tkctl add node <cluster> --role worker|control-plane [--cpu N] [--memory SIZE] [--host name] [--no-join]
tkctl join node <cluster> <node>
tkctl delete node <cluster> <node> [--yes] [--phase P] [--list-phases]
tkctl add host <name> local|[user@]host[:port]
tkctl get hosts
tkctl delete host <name>
tkctl add iprange A-B[,C-D]
tkctl get ipranges
tkctl delete iprange A-B[,C-D]
tkctl pull images [--k8s version] [--refresh]
tkctl get images [--k8s version]
tkctl delete images --k8s version [--yes]
tkctl version
```

A few rules:

- Names match `^[a-z][a-z0-9-]{0,15}$` and are used for node names and the cluster's DNS domain (`<name>.k8s`).
- `--control-planes` must be odd, at most 5; whatever the count, the apiserver entry is `api.<name>.k8s:6443`, served by the VyOS router at `.253`. With `--apiserver-lb bgp` the entry is not the router itself but the VIP `172.23.N.1`: FRR on each control plane announces it only while its own apiserver is ready, the router does ECMP over the announcing control planes, and when an entire control plane goes away, BFD converges in about 1 s; the `Router:` section of `describe` lists the peers and the number of next hops.
- `--routers 2`: two routers `<name>-router-1` (.251) and `-2` (.252) run VRRP; the nodes' gateway and the apiserver entry stay at `.253`, floating between them (failover about 3 s). Stop one with `sudo systemctl stop <name>-router-1.service` (a router stopped with `podman stop` is restarted by systemd within seconds); while one is stopped, `add node`/`delete node` reload only the running one, and the stopped one picks up the new configuration when it returns. The `Router:` section of `describe` lists both with their VRRP state, and `[router]` in `verify` adds a check that exactly one is MASTER and one BACKUP.
- `--multi-host` spreads the cluster over every host registered with `tkctl add host`, `--hosts a,b` over some of them (see "Multiple hosts"); `--ip-range` replaces the addresses taken from `tkctl add iprange`; in `-f` the hosts and addresses are `spec.hosts` and `spec.network.range`; `--network-driver macvlan|bridge` (`spec.network.driver`) means something only with multiple hosts.
- `connect cluster` joins two or more clusters into a Cilium Cluster Mesh and `disconnect cluster` separates a pair (see "Federation"); both sides must have the same shape (both single-host, or both multi-host with the same driver, and the same hosts for bridge) and Cilium versions at most one minor apart; clusters built before this version have to be rebuilt to connect.
- Nouns work in the singular and the plural: `get cluster` is `get clusters`, `delete nodes` is `delete node`.
- `--preset lab|ha` is a topology shorthand and `[plan]` prints the expanded flags; it cannot be combined with `--control-planes`, `--workers`, `--apiserver-lb`, `--routers`, `--no-join` or `-f`. `ha` = `--control-planes 3 --workers 3 --apiserver-lb bgp --routers 2`, `lab` = the defaults `--control-planes 1 --workers 2 --apiserver-lb proxy --routers 1`.
- `--gvisor` needs the veth datapath and selects it, with `--datapath auto` too; an explicit `--datapath netkit` together with `--gvisor` is refused. It needs Kubernetes 1.37 or newer: the CRI-O of 1.36 cannot run gVisor.
- `--memory` accepts `4G` and `4096M`, not `4Gi`.
- A node's capacity is its `cpu`/`memory`; allocatable subtracts kubeReserved (cpu 500m, memory 512Mi) and evictionHard (memory 500Mi): a 2-core 4G node has 1500m/3084Mi, the same as a VM of that size running kubeadm. Memory is at least 2G, and no node may exceed the host's cores or memory (preflight refuses). The `node sizes` check of `verify` confirms these numbers. Clusters built before this version still report the whole host, `verify` prints SKIP for them; rebuild to change that.
- Each cluster's kubeconfig is named after the cluster (cluster `<name>`, user `<name>-admin`, context `<name>`); `use cluster` merges it into `~/.kube/config` and makes it the current context, leaving the other clusters' entries alone, so `kubectl config use-context <name>` switches later; `delete cluster` removes its own entries. tkctl does not touch anything in `~/.kube/config` that is not kubeconfig.
- `create` on a finished cluster is refused; `delete cluster` and `delete node` take `--phase` too, and rerunning after a failure halfway continues where it stopped.
- Environment variables all carry the `TK_` prefix: `TK_DATA_DIR` moves the data root (default `/opt/taroko`), `TK_ASSUME_YES=1` equals `--yes`, `TK_OFFLINE=1` downloads no images, cilium CLI or CNI plugins, `TK_WAIT_SCALE=3` gives every wait limit (the router's boot, the apiserver, cilium, nodes Ready, `verify`'s checks) three times as long on a slow machine; the messages name the limit that applied. `create` also retries the apiserver's known transient errors (connection refused, etcd timeouts) with a backoff. `tkctl --help` has the full list.
- Any executable named `tkctl-<word>` on `PATH` becomes `tkctl <word>` (the same rule as kubectl plugins).

## Layout on disk

```
/opt/taroko/clusters/<name>/     # cluster.yaml, kubeconfig, storage/ (PVC data), logs/
/opt/taroko/images/<K8s version>/   # shared image store
/opt/taroko/clusters/<name>/router/  # the VyOS configuration (tkctl.boot), generated from cluster.yaml
/opt/taroko/cni/                 # CNI plugins
/opt/taroko/clusters/<name>/nodes/<node>/  # the meminfo, cpu count and kubelet settings mounted into the node
/etc/containers/systemd/<name>/  # Quadlet units of the nodes and the router; systemctl status <name>.target
/etc/systemd/system/<name>-routes.service  # routes from the host to the pod/service ranges; with multiple hosts only the operator host has it, and it also builds the tk8s-<name> macvlan shim
/etc/systemd/system/<name>-underlay.service  # --network-driver bridge: on every host, runs before the containers: inter-host routes, proxy ARP for the LoadBalancer addresses, the nftables table
```

With multiple hosts every host has this tree but holds only the files of its own nodes and router; the authoritative `cluster.yaml` is on the operator host, the other hosts keep copies, and the kubeconfig exists only on the operator host.

## Further reading

- [Architecture](docs/architecture.md): how phases run, a tour of the code, subnets, the state directory, the router and the apiserver entry, the host's sysctls and sudo.
- [Node image and the shared image store](docs/node-image.md): what the node and router images contain, building your own, why the store is read-only.
- [Development](docs/development.md): test conventions, CI, the version policy, differences from v1.

## Contributing

- Found a problem or want a feature → open an [issue](https://github.com/tarokolabs/tk8s/issues/new)
- Not sure it should be done, want to discuss direction → open a [Discussion](https://github.com/tarokolabs/tk8s/discussions)
- **Not sure which → just open an issue**, the maintainers will move it

Progress is on the [Taroko Roadmap](https://github.com/orgs/tarokolabs/projects/1).

## License

**GPL-2.0-or-later** (GNU GPL v2, or at your option any later version), see [LICENSE](LICENSE).
