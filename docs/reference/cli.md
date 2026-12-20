# Command reference

English | [繁體中文](cli.zh-TW.md)

kubectl style, verb first; `-v`/`--verbose` goes anywhere (prints every `$` command). The whole set:

```
tkctl create cluster [name] [--control-planes N] [--workers N] [--cpu N] [--memory SIZE]
                     [--k8s version] [--datapath auto|netkit|veth] [--gvisor] [--apiserver-lb proxy|bgp] [--no-join]
                     [--routers 1|2] [--multi-host | --hosts a,b] [--ip-range A-B] [--network-driver macvlan|bridge] [--preset lab|ha] [-f cluster.yaml]
                     [--cilium-set KEY=VALUE]... [--kubeadm-config FILE]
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

`tkctl --help` describes every flag; `tkctl VERB NOUN --help` prints the usage of that command alone.

## Names and nouns

Names match `^[a-z][a-z0-9-]{0,15}$` and are used for node names and the cluster's DNS domain (`<name>.k8s`).

Nouns work in the singular and the plural: `get cluster` is `get clusters`, `delete nodes` is `delete node`.

## Topology

### `--control-planes` and `--apiserver-lb`

`--control-planes` must be odd, at most 5; whatever the count, the apiserver entry is `api.<name>.k8s:6443`, served by the VyOS router at `.253`.

With `--apiserver-lb bgp` the entry is not the router itself but the VIP `172.23.N.1`: FRR on each control plane announces it only while its own apiserver is ready, the router does ECMP over the announcing control planes, and when an entire control plane goes away, BFD converges in about 1 s; the `Router:` section of `describe` lists the peers and the number of next hops.

### `--routers 2`

Two routers `<name>-router-1` (.251) and `-2` (.252) run VRRP; the nodes' gateway and the apiserver entry stay at `.253`, floating between them (failover about 3 s).

Stop one with `sudo systemctl stop <name>-router-1.service` (a router stopped with `podman stop` is restarted by systemd within seconds); while one is stopped, `add node`/`delete node` reload only the running one, and the stopped one picks up the new configuration when it returns.

The `Router:` section of `describe` lists both with their VRRP state, and `[router]` in `verify` adds a check that exactly one is MASTER and one BACKUP.

### `--multi-host` and `--hosts`

`--multi-host` spreads the cluster over every host registered with `tkctl add host`, `--hosts a,b` over some of them (see [Clusters over several hosts](../guides/multi-host.md)); `--ip-range` replaces the addresses taken from `tkctl add iprange`; in `-f` the hosts and addresses are `spec.hosts` and `spec.network.range`; `--network-driver macvlan|bridge` (`spec.network.driver`) means something only with multiple hosts.

### `--preset`

`--preset lab|ha` is a topology shorthand and `[plan]` prints the expanded flags; it cannot be combined with `--control-planes`, `--workers`, `--apiserver-lb`, `--routers`, `--no-join` or `-f`.

`ha` = `--control-planes 3 --workers 3 --apiserver-lb bgp --routers 2`, `lab` = the defaults `--control-planes 1 --workers 2 --apiserver-lb proxy --routers 1`.

## Nodes

### Size

`--memory` accepts `4G` and `4096M`, not `4Gi`.

A node's capacity is its `cpu`/`memory`; allocatable subtracts kubeReserved (cpu 500m, memory 512Mi) and evictionHard (memory 500Mi): a 2-core 4G node has 1500m/3084Mi, the same as a VM of that size running kubeadm.

Memory is at least 2G, and no node may exceed the host's cores or memory (preflight refuses).

The `node sizes` check of `verify` confirms these numbers. Clusters built before this version still report the whole host, `verify` prints SKIP for them; rebuild to change that.

### `--gvisor`

`--gvisor` needs the veth datapath and selects it, with `--datapath auto` too; an explicit `--datapath netkit` together with `--gvisor` is refused. It needs Kubernetes 1.37 or newer: the CRI-O of 1.36 cannot run gVisor.

## `connect` and `disconnect`

`connect cluster` joins two or more clusters into a Cilium Cluster Mesh and `disconnect cluster` separates a pair (see [Cluster Mesh](../guides/cluster-mesh.md)); both sides must have the same shape (both single-host, or both multi-host with the same driver, and the same hosts for bridge) and Cilium versions at most one minor apart; clusters built before this version have to be rebuilt to connect.

## Rerunning

`create` on a finished cluster is refused; `delete cluster` and `delete node` take `--phase` too, and rerunning after a failure halfway continues where it stopped.

`create` also retries the apiserver's known transient errors (connection refused, etcd timeouts) with a backoff.

## Environment variables

| Variable | Effect |
|---|---|
| `TK_DATA_DIR` | moves the data root (default `/opt/taroko`) |
| `TK_WULIN_DIR` | teaching materials mounted into every node (default `wulin` under the data root) |
| `TK_ASSUME_YES=1` | skips the confirmation prompts, the same as `--yes` |
| `TK_OFFLINE=1` | downloads no images, cilium CLI or CNI plugins; whatever is missing is an error |
| `TK_WAIT_SCALE=3` | gives every wait limit (the router's boot, the apiserver, cilium, nodes Ready, `verify`'s checks) three times as long on a slow machine; the messages name the limit that applied |
| `TK_VERIFY_TIMEOUT` | seconds to wait for each `verify` check (default 180, times `TK_WAIT_SCALE`) |

## Plugins

Any executable named `tkctl-<word>` on `PATH` becomes `tkctl <word>` (the same rule as kubectl plugins).
