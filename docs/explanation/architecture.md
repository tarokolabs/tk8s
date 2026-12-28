# Architecture

English | [繁體中文](architecture.zh-TW.md)

tk8s builds Kubernetes clusters with podman containers as the nodes, on one Linux host or several on the same L2 segment. This page explains what it is made of and why; for how to use it, start from the [README](../../README.md).

## Two layers

| Layer | Does | What a student sees |
|---|---|---|
| `tkctl` (`src/tk8s/`) | expands the flags into `cluster.yaml`, then runs phase by phase: subnet allocation, unit generation, `kubeadm init` and `join`, cilium, addons, day-to-day operations | `--list-phases` is the flow; a run prints one line per phase and, with `-v`, one `$ …` line per command, each of which can be replayed |
| Podman Quadlet | one systemd service per node, one target per cluster; clusters start by themselves after a host reboot | `systemctl status <cluster>.target` |

## Phases

A phase is `Phase(name, summary, done, run, children)`: a one-line description, a `done()` that looks at the host to decide whether the phase is finished, and a `run()` that does it. `Runner` walks the tree in order; when `done()` is true it prints `already done` and moves on, so rerunning the same command after an interruption skips what is finished and continues with the rest. The phases `create cluster` completes are recorded with their times in the `status` of `cluster.yaml`; `Status:` in `tkctl describe cluster` lists them and names the next step.

The steps are cut the way kubeadm cuts its phases: preflight, plan, images, units, nodes, kubeadm (render, frr, init, kubeconfig, join), cni, addons.

- `--phase P` runs one phase or one subtree (`kubeadm`, `kubeadm/init`, or just `init`); `--skip-phases a,b` skips some.
- `--dry-run` swaps in a host that prints instead of acting, and runs only plan, units and kubeadm/render: it prints the resolved `cluster.yaml` and every file that would be written to the host.
- `delete cluster` and `delete node` have phases of the same kind, except that `done()` means "this resource no longer exists"; `get`, `describe` and `verify` do not write `status`.
- `add node` has no `--phase`: its phases are a subset of create's plus the join, and after an interruption `tkctl join node` completes the remaining steps.
- A cluster with any phase skipped is not marked Ready: `get clusters` shows Creating, the node verbs refuse, and it is complete only once the same `create` has run the skipped phases. `--skip-phases cni,addons` therefore makes a practice environment that stops after kubeadm for installing your own CNI; the cluster stays Creating after the CNI is in, on purpose.
- When create fails or is stopped with Ctrl-C, `Runner.failed_at` remembers the phase it stopped in, and the last line names it and says that rerunning the same command continues from there. It is not printed where a rerun would fail the same way: preflight, plan, a dry run, and a phase that ran but still is not done (`NotDone`, a bug). A wait that times out is `WaitTimeout` and prints its own hint (`TK_WAIT_SCALE` included).

### Waiting and retrying

- Every wait goes through `wait_for`, `rounds_for` and `scaled` in `phases.py`. A limit is written in seconds and multiplied by `TK_WAIT_SCALE` (default 1); the time in a timeout message is computed from the actual limit, never hard-coded. A new wait should not invent its own round count.
- `apiretry.py` follows apimachinery's `wait.Backoff` (2, 4, 8 and 16 seconds with some jitter, five attempts) and retries the apiserver's transient errors during `create` only. It recognises only the known messages in `TRANSIENT`, and reads only the last line of the output, so a broken manifest or a missing object fails at once. `verify`, `describe` and the other verbs do not retry.

## Reading the code

```
src/tk8s/
  cli.py args.py verbs.py   # argument parsing, flag checks, one cmd_* per verb
  phases.py                 # Phase, Runner, Context, wait limits (wait_for, TK_WAIT_SCALE)
  apiretry.py               # backoff for the apiserver's transient errors during create
  host.py                   # the only way to run commands and write files; DryRunHost prints, FakeHost is for tests
  hosts.py registry.py      # several hosts: reaching them and reading their LAN; tkctl add host and add iprange
  podman.py                 # is this podman object there, run this in a node container: the only place that builds those argv
  model.py                  # the types of cluster.yaml (pydantic, frozen, extra=forbid)
  paths.py versions.py      # paths, and versions.yaml
  datatree.py               # creates the data root and checks who owns it
  render.py                 # fills in templates/
  create/                   # the phases of create cluster, one file each, ordered in __init__;
                            # router.py talks to the router, router_config.py builds the blocks of tkctl.boot, router_state.py reads container and VRRP state
  node/                     # add.py and delete.py, one verb each; common.py is what they share
  mesh/                     # connect and disconnect
  lifecycle.py              # get, describe, stop, start, use
  describe_router.py describe_mesh.py  # the Router: and Mesh: sections of describe
  kubeconfig.py             # merging into and removing from ~/.kube/config
  delete.py                 # delete cluster
  images.py                 # the shared image store
  verify/                   # the checks of verify cluster, one function each, one [section] per file
templates/                  # the files written to the host, $variables aside exactly as they end up
```

`create/` has the largest phase tree, too much for one file, so it is a directory: reading `src/tk8s/create/<phase>.py` from top to bottom is reading the steps of that phase, one function per step. `node/` follows the same reasoning: add and join reuse the units, kubeadm, nodes and addons of `create/` to redo the create steps for a single node, and delete node reuses `delete.py` to remove containers, volumes and units.

A phase is functions and tuples, with no plugin registry and no dispatch table; the only class hierarchy is `Host` with its dry-run, ssh and test variants.

## Subnets

Subnets are allocated automatically. Every cluster gets an index N, and no two overlap:

| Subnet | Range | Fixed addresses |
|---|---|---|
| nodes | `172.22.N.0/24` | router `.253` (the nodes' default gateway, `spec.network.router` changes it), host bridge `.254` (the router's upstream), the Cluster Mesh apiserver `.200`, LoadBalancer pool `.201`–`.219` |
| pods | `10.244.(8N).0/21` | |
| services | `10.98.N.0/24` | |

To choose your own, write it in `spec.network`; an overlap with an existing cluster is refused unless `--allow-overlap` is given.

### Routes from the host

`<name>-routes.service` routes the service subnet and the whole pod /21 through control-plane-1, and the pod /24 of every other node straight to that node. (`cni/host-routes` reads `spec.podCIDR` once the nodes are Ready and records it as `pod_cidr` in cluster.yaml; `add node` and `delete node` keep it current.)

The per-node routes exist because Cilium on control-plane-1 uses BPF host routing (netkit requires it) and does not forward TCP to pods on other nodes. The host reaching a pod on a worker, and pod traffic between two single-host clusters (the return path of Cluster Mesh goes through the host), both depend on these /24s.

### The nodes' default route

The nodes' default route points at the router, not at the host bridge: `.network` sets `no_default_route=true` (netavark 2 takes only true/false, 1.x takes both spellings) and `--route 0.0.0.0/0,<router>` is given to every container.

The router gets that route to itself too, and zebra, treating it as a kernel route, prefers it over VyOS's static default. `router/scripts/vyos-postconfig-bootup.script` therefore does three things:

- At boot it deletes the route, after which zebra installs the one through `.254`.
- When the container stops, netavark deletes the same route again, and not finding it ends the unit as failed; so the script registers a transient unit that puts the route back at shutdown.
- It turns off the router's ICMP redirects. The host bridge and the nodes are on one link, so otherwise every packet the router forwards would tell the node to go to `.254` directly.

### MTU

The nodes and the router use one MTU, recorded as `spec.network.mtu` in `cluster.yaml`. `plan` reads it from the NIC of the host's default route (with several hosts, the smallest of their LAN NICs; `--dry-run` does not ask the host and assumes 1500), `.network` gets it as `mtu=` and `tkctl.boot` writes it on the router's `ethernet eth0`; a definition file can set its own.

Both sides have to be written: netavark lets a network without an MTU follow the host NIC's (9000 with jumbo frames), while VyOS sets an unspecified `eth0` to 1500. In proxy mode connections terminate on the router and the difference does not show. In bgp mode the router only forwards: the host and the control plane negotiate an MSS of 8960, packets over 1500 are dropped at the router, and the TLS ClientHello never reaches the apiserver ([#124](https://github.com/tarokolabs/tk8s/issues/124)).

A resumed create keeps the value in `cluster.yaml`, because podman does not change the MTU of an existing network. Clusters built before this have no `mtu` in `cluster.yaml` and their files are generated as before; delete and recreate one to apply it.

## State directory and units

Where every file lives is listed in [Files on the host](../reference/files.md). Creating `/opt/taroko` the first time needs sudo; after that it belongs to the user.

Quadlet manages the node containers and recreates them at every start. What a node has to keep (`/var`, `/etc`, `/usr/local/bin`) is in named volumes per node (`<node>-var`, `-etc`, `-usr-local-bin`), which `delete` removes too.

The `status` block of `cluster.yaml` (`phase: Creating|Ready`, `completed:` with the time of every phase, `tk8s:` the version that created it) is written by tkctl and not allowed in a `-f` file. For a `cluster.yaml` without `status` (clusters built before v2026.10.7) tkctl no longer reads the `.create-complete` marker to call it Ready: `get clusters` lists it as Creating, and `create` refuses to resume it as an interrupted build, since a resume would recompute the topology from today's flags and overwrite the files. Delete and recreate such a cluster.

## What a node sees as its size

`--cpus` and `--memory` only reach podman's cgroup, and the kubelet does not look at cgroups. Its built-in cAdvisor computes memory from `MemTotal` in `/proc/meminfo` and CPUs by counting the directories matching `/sys/devices/system/node/node*/cpu[0-9]*`; inside a container both show the host.

Left alone, a node reports the capacity of the whole host and the scheduler fills it with pods accordingly. The memory.max of kubepods.slice is set to the host's value, so what the pods hit together is the kernel's OOM killer on the container's cgroup, and `evictionHard`, computed from the host's capacity, never acts first. Upstream will not change this (cadvisor PR #2699 rejected, kubernetes #120832 not planned, kind #877 frozen).

tkctl solves it with files generated per node from cluster.yaml, kept in `nodes/<node>/` and bind-mounted by the node's Quadlet unit:

- **`meminfo`** covers `/proc/meminfo` with two lines, `MemTotal` (the node's memory) and `SwapTotal: 0`, the only two cAdvisor reads. The memory capacity therefore equals `memory`.
- **`sys-cpu-<N>/`** covers `/sys/devices/system/cpu` and **`sys-node/`** covers `/sys/devices/system/node`. The first holds directories `cpu0`…`cpu<N-1>` without `topology`, the second no `node*` at all. Finding no NUMA node, cAdvisor counts the cpu directories instead; unable to read a topology it reports "N CPUs, no ids", so the CPU capacity equals `cpu`. **Ids must not be given**: the kubelet (CPU manager `none`) writes the ids it knows into the cpuset of `kubepods.slice` at every start, so a fake `cpu0` and `cpu1` with a topology would squeeze the pods of every node of every cluster on the host onto those two CPUs, and correcting it afterwards lasts until the kubelet restarts. How much a node uses is limited by podman's `--cpus`; which CPU it runs on is left alone. The directory name carries the count, so a resume with another `cpu` mounts another directory and never counts the old one.
- **`kubepods-cpus.conf`** is mounted into `/etc/systemd/system/kubepods.slice.d/` and says `AllowedCPUs=0-8191`. Without ids the kubelet sets no cpuset, so systemd does not enable the cpuset controller for kubepods, and at every boot the kubelet's first start fails with `missing controllers: cpuset` and comes back 10 seconds later. A range larger than any host is written just to enable the controller: the kernel does not accept a range beyond the host, which amounts to no limit. The node's journal keeps a few `Failed to set 'cpuset.cpus'` lines that can be ignored.
- **`kubelet-reserved.conf`** is mounted into `/etc/kubernetes/kubelet.conf.d/`; with `--config-dir` the kubelet layers it over the `/var/lib/kubelet/config.yaml` kubeadm wrote. It holds only `kubeReserved: cpu 500m, memory 512Mi`. The kubelet sets the memory.max of kubepods.slice to capacity − 512Mi itself, and copies `memory.available: 500Mi` of `evictionHard` into the `allocatableMemory.available` signal, which watches the kubepods cgroup, so pods are evicted when memory is nearly used up instead of waiting for the kernel's OOM killer. There is no systemReserved: the capacity is already the node's size, and subtracting "host minus node" on top would reserve more than the capacity, which the kubelet refuses to start with.
- **`kubelet-config-dir.conf`** is the systemd drop-in that adds the `--config-dir` flag (`/etc/systemd/system/kubelet.service.d/20-tk8s-config-dir.conf`). It is mounted rather than built into the image: from the image, a new node added to an old cluster would get a flag pointing at a directory that is not there and not start, and since the tag `node:v<version>` floats, there is no telling which build a host has.

The result is that `kubectl describe node` looks like a VM of that size: capacity 2 / 4Gi, allocatable 1500m / 3084Mi. The `node sizes` check of `verify` compares both capacity and allocatable, so a layer that is not mounted (someone edited a unit by hand) shows up; `node cpus` compares the CPUs of kubepods with those available to the node and fails when pods are pinned.

Some things you will notice:

- `nproc` and `/proc/cpuinfo` inside a node still show the host's cores; too much reads those paths to cover them.
- `free` shows the node's size as total, used equal to total and available 0, because the fake file has only MemTotal. Use `kubectl top node` or the cgroup files for usage.
- The eviction manager looks every 10 seconds. A pod growing by several hundred MiB a second passes the 500Mi threshold within seconds and is still killed by the kernel.

Clusters built before this version (no `node_capacity: true` in the `status` of cluster.yaml) are not affected at all: the units phase generates the same units for them as before, `add node`, `delete node` and `start` leave them alone, and `node sizes` in `verify` prints SKIP. Recreate the cluster for the new behaviour.

## The router and the apiserver entry

Every cluster has a VyOS container, `<name>-router` at `.253`, that starts and stops with the nodes. It is the nodes' default gateway (outbound traffic goes through it to the host bridge `.254`) and the apiserver's load balancer: `load-balancing haproxy` accepts connections on 6443 and, for every control plane in `cluster.yaml`, does TCP checks, round-robin and TLS passthrough.

`controlPlaneEndpoint` and the certificate both use `api.<name>.k8s:6443`. Every node resolves that name to `.253` (the kubelet and Cilium use it), and the host's kubeconfig has `.253` directly. This is the HA topology drawn in the kubeadm documentation: a load balancer in front of the control planes, and every client connecting to it.

### Applying a configuration

What tkctl renders is `tkctl.boot`. Before VyOS boots, `vyos-preconfig-bootup.script` copies it to `config.boot` and adds the version footer VyOS generates itself; without that line VyOS runs a migration over the file, adding blocks and rewriting it.

When a control plane is added or removed, tkctl regenerates `tkctl.boot`, does the same thing through `vbash`, then `load` and `commit`. VyOS applies the difference and existing connections survive. (For the same reason, connections to a backend that goes DOWN are not cut the way HAProxy's `shutdown-sessions` would; the client has to notice.)

The exit code of VyOS's `commit` is unreliable (1 for no change, and 0 on failure), so tkctl considers it done when the backends in `show haproxy` are exactly the control planes of cluster.yaml. A rerun of node add or delete uses the same test to see whether the router is up to date.

When a control plane is deleted, `kubeadm reset` takes its apiserver away while the router still sends it new connections for a few seconds (haproxy's check needs about 6 s to mark it DOWN; in bgp mode the health timer has to withdraw). So `delete node` first waits until the router no longer lists it (its backend in `show haproxy` has left UP, or the VIP route has lost its next hop) and then runs `kubectl delete node`.

`sudo podman exec -it <name>-router vbash` opens the VyOS CLI: `show configuration`, `show haproxy`, `show ip route`.

### Why a TCP check

VyOS's haproxy integration has no `check-ssl`, setting `ssl` would wrap the traffic in TLS too and break the passthrough, and `http-check` is plain text only, so a health check against `/readyz` is not possible. Application-level health checks are a load balancer's job rather than a router's anyway, and the NLBs clouds put in front of an apiserver do TCP checks too.

The price: in the few seconds when an apiserver is up but not ready it still receives traffic, which client retries cover, and a stopped control plane takes about 6 seconds to be marked DOWN.

### Compared with a VIP

There is no ARP, no lease and no static pod. A cluster with one control plane takes the same path, so `[router]` in `verify` checks every cluster. Pods do not need to resolve `api.<name>.k8s` and cannot, since the cluster's CoreDNS owns that domain: pods use the ClusterIP of the `kubernetes` Service.

### bgp mode (`--apiserver-lb bgp`)

The same VyOS container with another `tkctl.boot`: no haproxy, but `protocols bgp` (AS 65000, one eBGP neighbor per control plane, AS 65001, `maximum-paths ebgp 8`) and `protocols bfd` (300 ms × 3).

`api.<name>.k8s` resolves to the VIP `172.23.N.1`, deliberately in another /16: for an address inside the node subnet the nodes would ARP directly and never see the route. The host's `<name>-routes.service` has one more route, `VIP/32 via .253`, and the kubeconfig has the VIP directly.

**Announcing.** Every control plane runs the FRR built into the node image (`kubeadm/frr` writes `/etc/frr/frr.conf` and `/etc/tk8s/vip`, and enables `frr.service` and `tk8s-apiserver-health.timer`). tkctl computes `/etc/frr/frr.conf` from `templates/node/frr.conf`, and each `kubeadm/frr` compares the whole file and rewrites it when it differs, so an edit made inside a node is overwritten by the next create, add node or join node.

The timer asks the local `/readyz` every second. Three ok in a row put the VIP on `lo`; two failures in a row take it off; a single slow or refused answer changes nothing, because every change makes the router rehash its ECMP. Failed probes, withdrawals and announcements go to the node's journal (`journalctl -u tk8s-apiserver-health`), which is where to look when judging whether the margins are wide enough.

FRR's `redistribute connected route-map vip-only` with `neighbor … route-map vip-only out` announces that /32 only, so announcing and withdrawing is one address in `ip addr show lo`. The router does ECMP over every announcing control plane (`show ip route 172.23.N.1`); a control plane that connects to the VIP reaches itself (the local route on lo wins, normal for anycast).

**Convergence.** The two kinds of failure converge differently:

- The apiserver is down but the node is alive: the timer withdraws after two failed probes, about 2 seconds (about 3 when the probe hangs without an answer).
- The whole control plane disappears silently: BFD declares the neighbor dead in about 1 second (BGP timers of 3/9 alone would take 9).
- A graceful stop such as `podman stop`: FRR sends a cease and the route is withdrawn in 0.3 seconds.

The certificate's SANs include both `.253` and the VIP. In this mode `[router]` in `verify` checks that every joined control plane is Established, that the number of ECMP next hops (the control planes announcing the VIP) equals the number of joined control planes, and that every BFD session is up.

The router also has a static `reject` route for the VIP (distance 254, beaten by BGP's 20): when no control plane announces it, clients get unreachable at once instead of their packets circling between the router and the host until the TTL runs out.

**The price of ECMP.** When a control plane joins, leaves or withdraws, the next-hop group is rehashed and some of the existing connections to the VIP land on another control plane, get a RST and reconnect. kubectl and the components reconnect on their own, but bgp mode does not promise what proxy mode does, that existing connections are unaffected.

### Two routers (`--routers 2`)

`spec.network.routers: 2` (the flag `--routers 2`, also part of `--preset ha`) makes two routers: `<name>-router-1` (`.251`, VRRP priority 200) and `<name>-router-2` (`.252`, priority 100), each with its own Quadlet unit and state directory (`router-1/`, `router-2/`). Their `tkctl.boot` comes from one template and differs only in the address, the host-name and the VRRP block.

`.253` is then no router's own address but the floating address of VyOS's `high-availability vrrp group tk8s` (vrid 10, the default advertise-interval of 1 second, multicast). The nodes' gateway, what `api.<name>.k8s` resolves to and the host's route to the VIP are therefore identical with one router or two. `cluster.yaml` always has `routers:` (`routers: 1` for a single router).

Both modes work:

- **proxy**: both routers hold a complete haproxy configuration (the same server list, bound to 0.0.0.0:6443) and whoever has `.253` serves; a switch breaks existing connections once and clients reconnect.
- **bgp**: the `frr.conf` of every control plane has a neighbor and a BFD peer for each router, both learn the VIP's ECMP on their own, and no iBGP is needed between them. The host's `VIP/32 via .253` uses the floating address, so the availability of the VIP is also bound by the VRRP switch time.

**Switch time**, measured with a 100 ms ping:

| Event | host → VIP | node → internet |
|---|---|---|
| `systemctl stop`: keepalived announces that it leaves and the BACKUP takes over at once | 0 lost | 2 lost |
| killed (`podman stop -t 0`, a crash): the BACKUP waits for 3 missed heartbeats, about 3.3 s | 33 lost | 33 lost |

VyOS takes only whole seconds for `advertise-interval` (1–255), so 1 second × 3 is the floor; by comparison a VIP withdrawal in bgp mode takes less than a second.

Preempt is on, so router-1 takes MASTER back when it returns, but with `preempt-delay 10`: a freshly booted router-1 that took `.253` at once would need a few more seconds for its BGP to learn the VIP, and until then host→VIP would hit only the `reject` route. The delay lets BGP converge first. Measured: after `systemctl start` VyOS boots in about 17 seconds, is BACKUP first and MASTER some ten seconds later (for a moment during the handover both may show BACKUP), with 0 packets lost host→VIP in the 60 seconds from the start. Stopping the BACKUP changes nothing.

Other numbers: creating `--preset ha` (8 containers) 3 min 31 s; adding a control plane 71 s, deleting one 24 s (both routers reload); `tkctl stop` and `start` back in 33 s.

**Stopping one.** The Quadlet unit has `Restart=always`, so systemd brings back a router stopped with `podman stop <name>-router-1` within seconds. To keep it stopped use `sudo systemctl stop <name>-router-1.service`, and `systemctl start` to bring it back (the `stop:` line of `describe` says the same).

While one is stopped, `add node` and `delete node` reload only the running one. A router that `podman container inspect` says is not running is skipped, with a line saying it will get the new `tkctl.boot` when it boots, because the boot script always copies `tkctl.boot` over `config.boot`; only with both stopped does the command fail. Deleting a control plane waits until every running router has stopped sending it connections.

`[router]` in `verify` has a line per router and one for VRRP: exactly one MASTER and one BACKUP, whichever it is; a stopped router is a FAIL. `nodes/up` and `kubeadm/init` of create still wait for both.

## Several hosts

A cluster over several hosts uses the same node image, Quadlet, kubeadm, Cilium and VyOS. What changes is which host each container is on and how the nodes attach to the network: see [Multi-host design](multi-host.md).

## Ingress and Hubble UI

Both are `--set`s of the `cilium install` in the cni phase: no phase, no flag and no `cluster.yaml` field of their own.

**Ingress** is `ingressController.enabled=true`, `default=true` (IngressClass `cilium` is the default, so the course material's `Ingress` needs no `ingressClassName`) and `loadbalancerMode=shared`: one `kube-system/cilium-ingress` LoadBalancer Service for the cluster, whose address every Ingress shares. `dedicated` would take an address per Ingress, more than the 5 of the bridge driver can bear.

- The Service keeps the chart's default `externalTrafficPolicy`, `Cluster`. Its EndpointSlice has a single fake endpoint (192.192.192.192), so with `Local` no node would count as having a local endpoint and the L2 announcer would not announce the address (seen in the lab: the address was assigned and nobody answered ARP for it). A Gateway's Service is in the same position (the operator mirrors backend pod IPs into it only for a TCPRoute), so the Gateway API Services are `Cluster` too: tkctl sets `gatewayAPI.externalTrafficPolicy=Cluster`. Under `Local` an HTTP-only Gateway got an address and was never announced; verify now checks that a node holds its L2 lease before any TCPRoute is attached.
- The data plane is the `cilium-envoy` DaemonSet Gateway API already uses, with no new image. Traffic is handed to the Envoy of whichever node it arrives at (the backend in `cilium-dbg service list` is `127.0.0.1:<proxy port>`), without crossing nodes and without SNAT, so the client IP is visible.
- The price is one address of `default-pool`, taken in the cni phase: 18 left of `.201`–`.219` on a single host, 4 of 5 with bridge.

**Hubble** is already on in the agents, each receiving the flows of its own node. `hubble.relay.enabled=true` and `hubble.ui.enabled=true` add the relay and UI Deployments; helm generates the mTLS certificates between relay and agents, so it works offline. The UI is ClusterIP only and takes no LoadBalancer address; `cilium hubble ui` port-forwards it to `localhost:12000`. Its three images (hubble-relay, hubble-ui, hubble-ui-backend) are listed by the `cilium install --dry-run` of `images.py`, given the same two `--set`s, and `tkctl pull images` puts them in the store; otherwise an offline create would hang in `cilium status --wait`.

`[ingress]` in `verify` applies an Ingress without a class in front of the echo backend the Gateway checks created, waits for the shared address in its status and curls it from the host. `[hubble]` waits for both Deployments to be Available, then reads `Current/Max Flows` (with thousands separators) from `hubble status` in any agent and expects more than 0. The Addons section of `describe` gets two lines, `ingress` (the address, or `pending` or `not installed`) and `hubble-ui`.

## Your own Cilium values

`spec.cilium_values` (with `--cilium-set` layered on top, the flag winning on the same key) are the user's own Helm values, in the types YAML gave them (str, int, bool; no float). All the logic is in `create/cilium_values.py`:

- `set_args` puts them, sorted, after `tkctl_settings`: bool and int through `--set`, strings through `--set-string` to keep them literal, `{a,b}` as is for a list, `\` and `,` in strings escaped.
- `rejected` refuses tkctl's own keys in `validate` of plan, by the `PROTECTED` list (a trailing `.` is a prefix, anything else exact, and an ancestor key such as the whole of `hubble` is caught too). `tests/test_cni.py` pins that every key of `tkctl_settings` is on the list.
- The same `--set`s go into the `cilium install --dry-run` of `images.py`, so a value that adds an image has it listed in the images phase of create (`tkctl pull images` has no cluster and cannot).
- On a resume, plan refuses values that differ between `cluster.yaml` and the definition: the cni phase reruns only while unfinished, so a changed value would not reach every cluster.
- `describe` lists them after the `Kubernetes:` line, strings quoted so that `"true"` and `true` can be told apart.

cilium-cli passes `--set` to Helm untouched (tested on a VM: it does not split at commas first), and the chart's schema has no `additionalProperties: false`, so a misspelled key raises no error.

## Your own kubeadm settings

`spec.kubeadm_config` (with `--kubeadm-config FILE` merged on top by the same rules) holds the user's own InitConfiguration, ClusterConfiguration and KubeletConfiguration fields, keyed by kind. All the logic is in `create/kubeadm_config.py`:

- `render` first produces the init configuration from the template, then `apply` merges the user's fields in; without any, the file does not change by a character. Maps merge level by level; the components' `extraArgs`, `extraEnvs` and `extraVolumes` match by `name`; `certSANs` is appended to; any other list is replaced as a whole.
- `rejected` refuses tkctl's own fields in plan through `PROTECTED`, `PROTECTED_NAMES` and `PROTECTED_MOUNTS` (the cluster, `verify` or other phases rely on them), and `STRUCTURE` refuses a value of the wrong type that would wipe out tkctl's (`apiServer: null`, for example).
- `JoinConfiguration` is not taken. Joining nodes get ClusterConfiguration and KubeletConfiguration from the `kubeadm-config` and `kubelet-config` ConfigMaps; InitConfiguration affects the first control plane only.
- Before `kubeadm init`, `kubeadm config validate` runs inside the node, and a misspelled field stops there; resuming a half-finished init does not validate again.
- init reads the configuration once, so plan refuses a resume with different settings.

tkctl's own init configuration relaxes the `kubernetesAPICall` and `etcdAPICall` timeouts to 5 minutes; the user can override them.

## Cluster Mesh

`tkctl connect cluster` uses Cilium Cluster Mesh. Every cluster is prepared for it when it is created:

- cilium is installed with `cluster.name=<name>`, `cluster.id=<index + 1>` (Cilium wants 1–255, tk8s's index starts at 0) and `ipv4NativeRoutingCIDR=10.244.0.0/16`. Changing the first two later means restarting every workload, so clusters built before this version have no `status.cluster_id` and `connect` refuses them and asks for a rebuild. The third is what Cluster Mesh requires with native routing: it covers the pod subnets of every cluster, so that `bpf.masquerade` does not SNAT pod traffic between clusters to a node address. The cni phase records `cluster_id` and the installed Cilium version in `status`.
- tkctl generates two LB-IPAM pools from cluster.yaml (`manifests/cilium-lb.yaml` holds only the L2 policy). `default-pool` is `lb_range`, with a selector that excludes the Service named `clustermesh-apiserver`; `mesh-pool` has only the `network.mesh` address, with a selector that matches only `kube-system/clustermesh-apiserver`. plan sets the address aside (`.200` on a single host, the sixth from the end of the pool on several), so the Service `cilium clustermesh enable` creates gets it automatically and needs no patch.

`connect` then goes through these steps:

1. Check: both Running, with a cluster_id, the same shape, different ids, Cilium at most one minor apart.
2. `cilium clustermesh enable --service-type LoadBalancer` on every cluster, and wait for the Service to get the reserved address.
3. One `cilium clustermesh connect --connection-mode mesh --allow-mismatching-ca`: every cluster keeps its own CA and trusts the others'. `KUBECONFIG` joins the clusters' files with colons, and the context names are the cluster names.
4. `clustermesh status --wait` on each.
5. Probe every pair: the control-plane-1 container pings the other side's, and a short-lived busybox pod asks the other coredns for `8181/ready` over HTTP, since pods have no NET_RAW.
6. Record `status.mesh` in every cluster, the copies on other hosts included.

A cluster that joins an existing mesh is connected to every member; a mesh is always a full graph.

`disconnect` runs `cilium clustermesh disconnect` and removes the record on both sides; when the other side's cluster.yaml is gone, it removes its key from this side's `cilium-clustermesh` secret instead. The first phase of `delete cluster`, `mesh`, does this for every peer; a peer it cannot reach is forgotten on this side only, with a warning.

### Why single-host and multi-host clusters cannot connect

A single-host cluster's nodes sit behind the host bridge. Leaving for the LAN, podman's NAT rewrites them to the host's address, and nodes on the LAN have no route back into the bridge subnet, whereas Cluster Mesh needs node addresses to pass unchanged and pod-to-pod traffic without SNAT. macvlan nodes and the host bridge on the same host are isolated from each other as well.

### Why LoadBalancer addresses do not move

Neither Cilium nor Kubernetes has a mechanism for moving a LoadBalancer address from one cluster to another. It would take a layer of our own (selectors on the L2 announcement, a pool per address, labels GitOps would revert), and shrinking a Cilium pool makes every Service in it get a new address (cilium/cilium#40358). An entry address should be pointed to by an external LB or DNS anyway, so every cluster has its own entry and the switch happens outside.

## The host's sysctls

Preflight sets the host's `net.bridge.bridge-nf-call-iptables` to 0 and writes it to `/etc/sysctl.d/90-tk8s.conf`: bridged traffic between nodes then skips the host's iptables. Otherwise a host with Docker (FORWARD defaults to DROP) would block pods from reaching other nodes.

It sets `net.ipv4.ip_forward` to 1 in the same file: a node's network namespace copies the host's value when it is created, and without it kubeadm's preflight fails inside the node.

## Where sudo is used

Only where needed: `podman` and `systemctl` (the nodes are system-level Quadlet units), writing unit and sysctl files under `/etc`, writing `/usr/local/bin`, creating `/opt/taroko` the first time, and removing what the nodes wrote as root when a cluster is deleted. With `-v` each one is printed as `$ sudo -n …`.
