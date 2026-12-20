# Multi-host design

English | [繁體中文](multi-host.zh-TW.md)

A cluster with `spec.hosts` (the flags `--multi-host` or `--hosts`) spreads its node containers and routers over several hosts. The cluster itself is the same: the same node image, Quadlet, kubeadm, Cilium and VyOS. What changes is which host each container is on and how the nodes attach to the network. For how to use it, see [Clusters over several hosts](../guides/multi-host.md).

## Registering hosts and addresses

`tkctl add host` and `add iprange` write `hosts.yaml` on the operator host (`registry.py`, `model.Registry`). Hosts keep the order they were added in, because placement and the subnets of bridge follow it.

The registry is used only when `create` parses its flags: `select` expands into `spec.hosts`, and `take_addresses` cuts out `spec.network.range`, skipping what any `cluster.yaml` on the hosts holds and what answers on the LAN. Everything after that looks at `cluster.yaml` only. A resume keeps the addresses in `cluster.yaml` and allocates nothing.

## The operator host and ssh

The machine running `tkctl` is the operator host. It has the original `cluster.yaml`, the kubeconfig, `logs/` and `.certificate-key`, and `kubectl` and the `cilium` CLI run on it.

Every command for another host is one `ssh`. `SshHost` in `host.py` has the same methods as the local `Host`: `run` is `ssh <target> '<command>'`, `write` is `install -D -m <mode> /dev/stdin <path>` with the content on stdin, `read` is `cat`. The printed `$` lines are the ssh form and can be pasted into a terminal.

ssh always runs with `BatchMode=yes` (an untrusted host key or a refused key fails at once with 255 instead of hanging) and `ControlMaster=auto`, `ControlPersist=60`, since a create runs hundreds of commands on a host and they share one connection. The socket is in `$XDG_RUNTIME_DIR/tk8s/`, or without it `tk8s-<uid>` under the temporary directory, which must be a real directory that you own and nobody else can enter.

`Context.hosts` maps names to Hosts and `ctx.host_for(container)` returns the host a container is on. Code that acts on a container (`podman.exec_`, units, `systemctl start`) uses it; phases that act on the hosts themselves (preflight, images, cni-plugins, nodes/up, most of delete) run once per host (`ctx.on(host)`).

Once up, the cluster does not depend on the operator host: the target on every host starts by itself after a reboot, and when the operator host is lost, moving `clusters/<name>/` to another machine is enough to manage the cluster from there. The operator host has to be on the same L2 segment (preflight checks) and cannot run macOS.

## The macvlan network

The bridge of a single host becomes a Quadlet `Driver=macvlan` whose `parent` is the interface the host's default route leaves by. plan asks every host with `ip -j route show default` and that interface's address; subnet and gateway must agree, the result is recorded in `cluster.yaml` and preflight compares it each time. Nodes and routers get LAN addresses, no different from a VM on the LAN.

**Addresses** come from the pool the user reserved, `spec.network.range`, one or more `A-B` ranges (saved in full form), cut in a [fixed order](../guides/multi-host.md#addresses): the router's floating address (`network.router`: the nodes' gateway, the apiserver entry in proxy mode, the VRRP address with two routers), router-1 and router-2, the shim (`network.shim`), the nodes in the order they expand, and at the end Cluster Mesh and the LoadBalancer pool (one block per range in the Cilium pool). The pod and service subnets and the bgp VIP still use the cluster index N (`10.244.(8N).0/21`, `10.98.N.0/24`, `172.23.N.1`), which is decided by the clusters visible on the operator host, copies included.

**Fixed MACs.** The MAC of a container is computed from its IP (`02:54:4b:` and the last three bytes). By default netavark picks a new MAC whenever a container is created, and Quadlet recreates containers at every start; a fixed IP with a changing MAC would leave ARP caches on the LAN pointing at the old one until they expire.

**One L2 segment.** Cilium's native routing with `autoDirectNodeRoutes` and the L2 announcement of LoadBalancers both need the nodes on one L2 segment, which macvlan provides; a LoadBalancer IP is therefore reachable from any machine on the LAN.

**The router** is still the nodes' default gateway. It plays the ToR here (gateway, haproxy or BGP neighbor) and forwards to the LAN's real gateway. The VIP route of bgp mode therefore needs no change: the host's `routes.service` still has `VIP/32 via <the router's floating address>`.

### The host shim

By design a macvlan parent interface and its children cannot reach each other, so a host cannot reach the nodes and routers on it. The only host that has to reach the cluster over its own network is the operator host (kubectl, `/readyz`, the curls of verify). So only when the operator host also runs nodes does its `<name>-routes.service` (template `routes-macvlan.service`) first build a macvlan child `tk8s-<name>`; a cluster name over 10 characters is cut to 7 plus a two-digit hash to fit the kernel's limit of 15.

- The child has the shim address as a `/32`, not with the LAN's prefix: the parent already has a connected route for the LAN, and a second would compete with it.
- The routes to `range` are `dev tk8s-<name> src <shim address>`, and those to pods, services and the VIP leave by this interface too.
- Other node hosts have no routes unit; tkctl only runs `podman exec` and `systemctl` and writes files there, none of which uses the network.

It is a systemd oneshot rather than the host's network service (ifupdown, netplan, NetworkManager, networkd) because there is more than one such service, the shim has to live and die with the cluster's target, and the administrator's configuration files are left alone. NetworkManager and systemd-networkd do see the new interface, so preflight excludes `tk8s-*` by each one's standard mechanism: `/etc/NetworkManager/conf.d/90-tk8s.conf` (`unmanaged-devices=interface-name:tk8s-*`) and `/etc/systemd/network/90-tk8s-unmanaged.network` (`Unmanaged=yes`), the same kind of thing as its sysctl drop-in.

An operator host that runs no nodes needs no shim: it reaches the router's floating address over the LAN. It needs only an ordinary `routes.service` (three routes: pods, services, VIP) and a target that Wants nothing else; `nodes/up`, `start`, `stop` and `delete` all treat it as one of the hosts. The pod and service routes go through control-plane-1 as on a single host. They are a convenience on the host (verify, a user's curl to a ClusterIP), not part of how the cluster works.

## The bridge network: the host as ToR

`spec.network.driver: bridge` is for virtual switches that do not let extra MACs through (VMware port groups by default, Hyper-V without MAC spoofing, OpenStack port security).

The nodes stay in each host's own podman bridge (`Driver=bridge`, `cluster-bridge.network`). Host k has the subnet `172.(23+k).N.0/24` (`plan.host_subnet`); a single host uses `172.22` and the VIP `172.23`, and the whole of `172.24.0.0/13` is left for these host subnets, hence at most 8 hosts. The bridge at `.254` is the nodes' default gateway, the router is `.253`, the nodes start at `.1`. Each host's subnet, router and LAN address are recorded in `spec.hosts[].nodes`, `router` and `address`, the LAN itself in `network.lan` and `lan_gateway` (`network.nodes`, `gateway` and `router` are host 1's, for code that does not distinguish hosts).

### Traffic between hosts

Each host has a static route to every other host's subnet, `via` that host's LAN address.

netavark would masquerade node traffic leaving its subnet to the host's address. tkctl puts an nftables table `tk8s-<name>` (`templates/nft.conf`) on every host, whose postrouting chain hooks at `srcnat - 1`: for traffic from this host's node subnet to `172.24.0.0/13`, `172.23.0.0/16`, `10.244.0.0/16` or the cluster's LAN pool it does `snat to ip saddr`. That is a NAT binding that changes no address; the kernel makes only the first binding per connection, so netavark's masquerade (priority 100) never touches these connections. The list is fixed and independent of other clusters, so two bridge clusters on the same hosts can mesh.

A binding is decided by the first packet, so the table has to exist before any container does. That is why there are two route units, on every host:

- `<name>-underlay.service`, `Before=` every local container: routes between hosts, proxy ARP, `nft -f`.
- `<name>-routes.service`, `After=` the local router and nodes: each node's pod /24 (`via` the node when local, `via` its host when remote), a fallback for pods and services `via` the first local node, and the LoadBalancer addresses as `/32`s with several next hops through the local nodes. An operator host outside the list has it too, with everything `via` the hosts.

Cilium gets two more settings. `directRoutingSkipUnreachable=true`: nodes on other hosts are not on the same L2 segment, so `autoDirectNodeRoutes` skips them and their traffic takes the default route to the host and then the host's per-node routes. `l2announcements.enabled=false`: an announcement would not leave the host's bridge.

### LoadBalancer addresses on the LAN

The hosts answer ARP for them. `--ip-range` is exactly 6 LAN addresses (one for clustermesh-apiserver, 5 for the LoadBalancer pool), and every host with nodes puts `ip neigh replace proxy <ip> dev <LAN interface>` for each. They are added one by one rather than with `proxy_arp`, which would announce the pod subnets too. The host routes each as a `/32` into its local nodes; Cilium handles a LoadBalancer VIP arriving at any node in BPF (externalTrafficPolicy Cluster; Local degrades), and replies have the LoadBalancer address as source with the host's MAC.

Several hosts answer, a client caches one and changes when the entry expires. Measured in the lab on 2026-11-28 with three hosts and the client's ARP cache pointing at the one that was shut down: the LoadBalancer was out for 46 seconds and 23 requests failed before the client moved to another host; kubectl and the nodes on the other hosts were unaffected throughout; within 60–75 seconds of the host coming back all 5 nodes were Ready and verify passed. The switch is not service-aware: a host that is alive with broken nodes still answers, and existing connections break when the client changes hosts.

### Routers

Every host has a router, `<name>-router-k`, whose haproxy backends are all the control planes, those on other hosts reached through the host routes. Each node resolves `api.<name>.k8s` to the router on its own host. `Cluster.endpoint_ip` is the router on the operator host, or host 1's when the operator is not in the list, and the certificate's SANs cover them all. VyOS's postconfig script no longer deletes and restores the default route, because the one netavark gives is already `.254`.

Two combinations are refused. bgp mode: to hand a VIP packet to a next hop that is not on-link the router has to go through the host, and the host's VIP route points back at the router, a loop (putting the VIP on VyOS's lo and terminating it in haproxy would solve this, left for later). `routers: 2`: every host has one already.

### Preflight

Beyond the usual checks, preflight looks at `nft`, at existing routes that cover a host subnet (Docker's default pools are in 172.17–31), at `rp_filter` (strict works, with a notice) and at a policy drop in the forward chain (a notice saying what to allow, since tkctl's accept cannot override a drop in someone else's table). It also tests whether the LAN carries the addresses: host 1 answers ARP for the first pool address and holds it with `ip addr … dev lo`, and host 2 pings it. Public clouds are refused here. A resume skips this test.

### networkd and foreign routes

Bridge mode's host routes are on the LAN interface, and systemd-networkd defaults to `ManageForeignRoutes=yes`: anything that reconfigures the interface (`networkctl reload`, `netplan apply`, restarting networkd) wipes them. Seen in the lab: the preflight of a second cluster wrote the unmanaged drop-in and ran `networkctl reload`; the first cluster's routes to the other hosts disappeared on that host, the etcd members lost contact and the apiserver lost its majority.

So on a bridge host that runs networkd, preflight writes tkctl's own `/etc/systemd/networkd.conf.d/90-tk8s.conf` (`ManageForeignRoutes=no`, `ManageForeignRoutingPolicyRules=no`) and restarts networkd the first time it writes it, when the host has no routes of this cluster yet. After that neither a reload nor a restart touches foreign routes (verified in the lab). `networkctl reload` and `nmcli general reload` themselves now run only when a drop-in's content changed.

macvlan is not affected, since its routes are on the Unmanaged shim. NetworkManager does not remove external routes on a reload, only when a connection is activated again.

### How it is tested

e2e does not run bridge. GitHub's runners are in Azure, where the network answers ARP for every address and does not carry unassigned ones, so the LAN part could only fail; clusters over several hosts are accepted in the lab. Verified there on 2026-11-28 (VM 3000 and a CT on another PVE node): with proxy ARP the CT pinged, without any route, an address a host held for a container, and `snat to ip saddr` does override the masquerade of netavark 1.14's nftables driver.

Cluster Mesh connects only clusters that are also bridge and on the same hosts (equal `spec.hosts[].address`).

## Files on each host

`clusters/<name>/` exists on every host, each holding only what it needs:

- `init-config.yaml` and the audit policy on the host of control-plane-1 (kubeadm init reads them from the node).
- `router/`, `router-1/`, `router-2/` on the host of that router, `nodes/<node>/` on the host of the node.
- `storage/` on every host, since local-path volumes are local to the node.
- A copy of `cluster.yaml` on every host, copied again after each change. `status.operator` records the operator's hostname.

The copies matter because allocating a cluster index, pruning the image store (`tkctl delete images` counts them as users) and checking for name conflicts all scan `clusters/*/cluster.yaml`. On a host that is not the operator, `get clusters` lists the cluster marked `managed from <operator>` and the other verbs refuse.

`/etc/containers/systemd/<name>/` on a host has only its own `.network` (the parent differs) and the `.container` of its nodes and routers, and `<name>.target` Wants only the units of that host. Every host pulls into its own image store and downloads its own CNI plugins; the image list is computed once, on the operator host, because it needs the node image and the cilium CLI.

## Resuming, and guarding the copies

When the same create is run again after an interruption, the host list (names and ssh), every host's interface, the placement and the pool must all match `cluster.yaml`, otherwise it is refused: units already written to a host would not be taken back.

`status.operator` is a hostname, so preflight refuses two hosts with the same one, which VMs cloned from a template often have.

A failure of ssh itself (exit 255: no route, host key, key refused) is always an error and never read as "nothing on that host", so when a host is unreachable `delete cluster` stops instead of skipping it.

## Placement and the majority

Control planes go round-robin from the first host, workers continue the round, routers go round-robin from the first host. Anything with `host:` (or `router_hosts`) is pinned and takes no turn. `add node` without `--host` picks the host with the fewest nodes.

With no more control planes than hosts, each host has at most one and the cluster survives losing any host. With fewer hosts than control planes, some host always holds the majority, and when it goes etcd loses its quorum and the apiserver stops; plan and preflight warn rather than refuse, since two hosts are still better than one.

`datapath: auto` is decided by the oldest kernel among the hosts (one below 6.8 means veth everywhere). With an explicit `netkit`, preflight refuses a host that is too old and names it.

## The asymmetric path of bgp mode

Traffic to an anycast VIP is asymmetric by nature: a packet from a node to the VIP goes through the router's ECMP to some control plane, and the reply goes from that control plane straight to the node, not through the router. On a single host everything is inside one bridge and nobody minds. Across hosts the two directions use different links, and anything in between that tracks TCP state breaks it.

The lab's Proxmox had its firewall on (`bridge-nf-call-iptables=1`, `INVALID -j DROP` in `PVEFW-FORWARD`). The hypervisor under the router saw the SYN but not the SYN-ACK returning from another host, and dropped every ACK and data packet after it. The symptom: ping and the handshake work, and TLS hangs on its first data packet in FIN-WAIT-1. And because ECMP hashes by source address, a node that happened to get the control plane on the router's own host never saw it.

The fix is in the environment: set the host firewall option `nf_conntrack_allow_invalid: 1` on every Proxmox node, or turn the firewall off. proxy mode has no such requirement, since haproxy terminates the connection and the traffic is symmetric.

## The hosts' kernel parameters

- **`rp_filter`**: the shim's source address is a `/32` from the pool, and packets leave by the shim while replies come in by the parent. On a host with `rp_filter` 1 (the default in the RHEL family; Debian has 0 or 2) the replies are dropped as coming from the wrong side. Preflight does not check this with macvlan. The symptom is that the operator host sends pings to a container and gets no reply; setting `net.ipv4.conf.<iface>.rp_filter` to 2 fixes it.
- **`arp_ignore`**: with 0, the default, parent and shim on one host both answer ARP for each other's address (ARP flux). This does not affect macvlan, but do not be surprised when `ip neigh` shows the parent's MAC for the shim's address.

## What you will notice, and the limits

The host's own `eth0` address cannot reach the containers on that host (the operator host goes through the shim), and the containers cannot reach it either. What `lscpu` and `nproc` show inside a node is the same as [on a single host](architecture.md#what-a-node-sees-as-its-size). `verify` has an extra `[hosts]` section (every host reachable over ssh, its target active, the shim present) that a single host does not print.

Not supported in this version:

- `--gvisor` (the tarball would have to reach every host).
- An explicit `spec.network.nodes` or `router`.
- Adding or removing hosts after creation: `spec.hosts` is fixed, recreate the cluster.
- An operator host on another L2 segment.
- Moving the operator to another **node** host, which would need a shim. Moving it to a machine that runs no nodes only takes changing `status.operator` and filling in the old operator's `ssh`.
- `tkctl pull images --hosts`: run it on each host, or let the images phase of create do it.

A `delete cluster` without a `cluster.yaml` knows only the operator host; run it once on each of the others.
