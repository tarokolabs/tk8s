# Clusters over several hosts

English | [繁體中文](multi-host.zh-TW.md)

`--multi-host` spreads the node containers and the routers over several hosts on the same L2 so that no single host is a single point of failure.

The machine running `tkctl` is the operator host: `cluster.yaml` and the kubeconfig live there, and every command for another host goes over ssh. `-v` prints them as `$ ssh tux@192.168.1.231 'sudo -n podman …'`, reproducible by hand like everything else.

Once up, the cluster does not depend on the operator host: each host's units start on their own after a reboot.

## Requirements

Every host meets the [single-host requirements](../../README.md#requirements), and:

- All hosts sit on the same L2 segment.
- The machine running `tkctl` can ssh to each with a key and `sudo -n`; the ssh user runs a POSIX shell (bash, sh) whose rc files print nothing (tkctl reads command output).
- Some LAN addresses are reserved for the clusters (`tkctl add iprange`, need not be contiguous).
- `arping` on the hosts makes probing faster; ping is used otherwise.
- The virtual switch lets the containers' own MACs through (Proxmox, KVM and bare metal all do). Where it does not (VMware, Hyper-V, OpenStack by default) use [`--network-driver bridge`](#when-the-switch-rejects-other-macs), which needs `nft` on the hosts.

## Register the hosts, then create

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

- `add host` checks what a create would trip over later: ssh, passwordless sudo, podman and the other prerequisites, and that the host shares a LAN with the first one.
- `local` is the operator host itself. ssh keys, ProxyJump and the like are handled by `~/.ssh/config`; ssh each host once by hand first so its host key is trusted.
- The registry is `/opt/taroko/hosts.yaml` on the operator host.
- A cluster records its hosts and addresses in its own `cluster.yaml`, so registering another host changes no existing cluster (hosts cannot be added to a cluster; recreate it).
- `delete host` is refused while a cluster runs on the host, and changes nothing on the host itself.
- Hosts are used in the order they were added, or in the order `--hosts` gives.

## Addresses

- `create` takes the first registered addresses that no cluster holds and nothing on the LAN answers for: one per router, node and so on as below, plus 4 spare for `add node` when there are enough (bridge: exactly 6).
- A resumed create keeps the addresses it has.
- `--ip-range` gives a cluster its own addresses instead, and `-f` files name `spec.hosts` and `spec.network.range` in full, without the registry.

A pool, registered or given with `--ip-range`, is one or more `A-B` ranges separated by commas, where the end of each range may give only its last octet (`192.168.1.64-70,192.168.1.80-89`). It must lie in the hosts' subnet (subnet, gateway and each host's interface come from its default route), and preflight ARP-probes the whole pool and refuses if anything answers. It is cut in a fixed order:

1. The router's floating address, the nodes' gateway.
2. With `--routers 2`, one for each router.
3. A shim address, if the operator host also runs nodes.
4. One per node.
5. Whatever is left here is for `add node`.
6. The last 6 of the pool: the sixth from the end is kept for Cluster Mesh (the clustermesh-apiserver address), the last 5 are the LoadBalancer pool.

With `--network-driver bridge` the pool is cut differently, see [below](#when-the-switch-rejects-other-macs).

## Placement

Control planes round-robin from the first host, workers continue the round, routers round-robin from the first host; in `-f` each node group can pin `host:` (omitted or `auto` means round-robin), routers use `network.router_hosts`.

With three control planes on two hosts one host always holds the majority and the apiserver stops when it dies; `plan` and preflight warn (without refusing).

## Node network

The node network is a Quadlet macvlan network (the default): nodes and routers take LAN addresses with fixed MACs; the router is still the nodes' default gateway (it plays the ToR) and forwards to the LAN gateway.

Macvlan keeps a host from reaching its own containers, so when the operator host also runs nodes it gets an extra `tk8s-<name>` shim interface; other hosts need none.

`--network-driver bridge` (`spec.network.driver` in `-f`) is for virtual switches that reject frames from MACs that are not the NIC's own, see [below](#when-the-switch-rejects-other-macs); it cannot be changed after creation.

## `--apiserver-lb bgp` across hosts

With `--apiserver-lb bgp` across hosts the traffic is asymmetric (requests go through the router, replies come straight from the control plane), so nothing on the path between the hosts may track connection state: a hypervisor firewall (with Proxmox's firewall on, set `nf_conntrack_allow_invalid: 1` on every Proxmox node) or a stateful switch drops everything after the reply as invalid. The symptom is that ping and the handshake work and the first data packet hangs.

`--apiserver-lb proxy` terminates connections in haproxy, the traffic is symmetric, and there is no such requirement.

## Day-to-day

- Every host keeps a copy of `cluster.yaml` (`status.operator` records the operator host); on a host that is not the operator, `get clusters` lists the cluster marked `managed from <operator>` and the other verbs refuse.
- `tkctl stop`/`start`, `delete cluster`, `add node` (`--host` picks the host), `delete node` and `verify` (with an extra `[hosts]` section) all work across hosts; a `delete cluster` without a `cluster.yaml` cleans the operator host only.

## Not supported

`--gvisor`, an explicit `spec.network.nodes`/`router`, adding or removing hosts after creation, an operator host on another L2; `tkctl pull images` works on one host at a time (the images phase of create does every host).

## When the switch rejects other MACs

VMware port groups reject MAC address changes and forged transmits by default, and so do Hyper-V without MAC spoofing and OpenStack with port security on: a macvlan container's own MAC never leaves the VM's NIC, and the people using these platforms usually cannot change that setting.

`--network-driver bridge` puts only the hosts' MACs on the LAN:

| Platform | Use |
|---|---|
| Proxmox, KVM/libvirt, bare metal, a vSwitch that lets MACs through | `macvlan` (default) |
| VMware (MAC address changes/forged transmits off), Hyper-V (MAC spoofing off), OpenStack (port security) | `--network-driver bridge` |
| Public cloud (even IPs the switch did not assign are blocked) | neither works, preflight says so; use one single-host cluster per machine instead |

### Node subnets

The nodes stay behind each host's own podman bridge, one subnet per host: host k (the k-th in the cluster's list) gets `172.(23+k).N.0/24` (host 1 is `172.24.N.0/24`, up to 8 hosts), the bridge at `.254` is the nodes' default gateway, the router is `.253`, the nodes start at `.1`.

The hosts route to each other with static routes and node traffic is not NATed (tkctl installs its own nftables table `tk8s-<name>` on every host, which binds an address-preserving NAT for cluster destinations ahead of netavark's masquerade; nodes still leave for the internet from the host's address).

Here the host is the ToR: the gateway role the router plays on a single host and with macvlan falls to the host in bridge mode.

### LoadBalancer addresses

The pool holds LAN addresses for LoadBalancer and Cluster Mesh only: exactly 6, the first for clustermesh-apiserver, the other 5 for the LoadBalancer pool (the shared Ingress entry takes one of them at create).

Every host with nodes answers ARP for these 6 addresses (per-address proxy ARP entries, not the interface-level `proxy_arp`) and routes them into its own nodes; Cilium handles LoadBalancer traffic arriving at any node, so any machine on the LAN connects without a route.

Several hosts answer, a client caches one of them, and when that host dies the client moves to another once its ARP cache times out (measured in the lab: with the client's ARP pointing at the host that was shut down, the LoadBalancer was out for about 46 s before the client switched to a live host on its own; after the host came back every node was Ready within 60 s).

A host whose nodes are broken but which is itself alive still answers, and existing connections break when the client switches hosts: that is the level of HA bridge mode gives.

Services with `externalTrafficPolicy: Local` degrade here (traffic landing on a host with no endpoint is dropped); Gateway API and Ingress are unaffected (Envoy runs on every node).

### apiserver entry

One router per host (`<name>-router-k`, haproxy) serves as the apiserver entry for that host's nodes, so a dead host affects only its own nodes.

The operator's kubeconfig points at the router on the operator's host (host 1's when the operator runs no nodes); the `Router:` section of `describe` lists every host's address and the apiserver certificate covers them all.

### Route units

Two route units per host: `<name>-underlay.service` runs before the containers (routes to the other hosts' subnets, proxy ARP, the nftables table: a NAT binding is decided by a connection's first packet, so the table must be there first), `<name>-routes.service` runs after the nodes (each node's pod /24, the pod and service ranges, the LoadBalancer addresses via the local nodes).

A host without nodes (placement left it empty, or `delete node` emptied it) still has its subnet, router and routes but does not answer ARP; LB traffic falls to the first host with nodes.

### Extra preflight checks

Preflight also checks that every host has `nft` (package `nftables`), that no existing route covers a host subnet (Docker's default address pools are in 172.17–31 too), warns when `rp_filter` is 1 and when the forward chain has policy drop (firewalld, Docker), naming the ranges to allow.

Host 1 answers ARP for the first pool address and host 2 pings it, refusing where the LAN does not carry unassigned addresses (public cloud).

On hosts running systemd-networkd, tkctl writes its own `/etc/systemd/networkd.conf.d/90-tk8s.conf` (`ManageForeignRoutes=no`) and restarts networkd the first time it writes it: by default networkd removes routes it did not create whenever an interface is reconfigured (`networkctl reload`, `netplan apply`), and bridge mode's host routes sit on the LAN interface (the lab saw them wiped once, and the cluster's etcd lost its majority at once).

### Not supported with bridge

`--apiserver-lb bgp` (anycast VIP packets would loop between a router and the host that forwards for it), `--routers 2` (every host already has one), more than 8 hosts; Cluster Mesh connects only clusters that are also bridge and on the same set of hosts.

Why it is built this way: [Multi-host design](../explanation/multi-host.md).
