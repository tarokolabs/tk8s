# Cluster definition file

English | [繁體中文](cluster-file.zh-TW.md)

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

## With other flags

`-f` describes the whole topology, so `create` refuses it together with a cluster name, `--preset`, `--control-planes`, `--workers`, `--cpu`, `--memory`, `--apiserver-lb`, `--routers`, `--multi-host`, `--hosts`, `--ip-range`, `--network-driver`, `--datapath` or `--no-join`. `--k8s` and `--gvisor` override the file; `--cilium-set` and `--kubeadm-config` are [merged over it](../guides/customize.md).

## Fields

An unknown field is an error. `metadata.name` is the cluster name, `^[a-z][a-z0-9-]{0,15}$`.

### `spec`

| Field | Default | Meaning |
|---|---|---|
| `kubernetes` | the default in `versions.yaml` | Kubernetes version |
| `cni` | `cilium` | the only value |
| `datapath` | `auto` | `auto`, `netkit` or `veth`; `auto` is netkit on kernel 6.8 or newer, veth otherwise and with `gvisor` |
| `gvisor` | `false` | adds the `gvisor` RuntimeClass; not with several hosts |
| `nodes` | required | list of node groups, below |
| `network` | allocated | below |
| `hosts` | none | the hosts of a multi-host cluster, below |
| `cilium_values` | none | [extra Cilium Helm values](../guides/customize.md#cilium-values) |
| `kubeadm_config` | none | [kubeadm settings by kind](../guides/customize.md#kubeadm-settings) |

### `spec.nodes[]`

Each entry is a group of identical nodes.

| Field | Default | Meaning |
|---|---|---|
| `role` | required | `control-plane` or `worker`; the control planes add up to an odd number, at most 5 |
| `count` | `1` | nodes in the group |
| `name` | numbered | the node's name |
| `cpu` | `2` | CPUs per node |
| `memory` | `4G` | memory per node, `4G` or `4096M`, at least 2G |
| `join` | `true` | `false` creates and starts the nodes without joining them |
| `host` | `auto` | several hosts: pin the group to this host; `auto` is round-robin |

### `spec.network`

| Field | Default | Meaning |
|---|---|---|
| `nodes` | next free N | node subnet, `172.22.N.0/24`; single host only |
| `router` | `.253` | the router's address, `.220` to `.253` of the node subnet; single host only |
| `apiserver_lb` | `proxy` | `proxy` (haproxy in the router) or `bgp` (an anycast VIP) |
| `routers` | `1` | `1`, or `2` with VRRP |
| `vip` | `172.23.N.1` | the apiserver VIP, a host address in `172.23.N.0/24`; `bgp` only |
| `mtu` | the host NIC's | MTU of the nodes and the router, 1280 to 16000 |
| `range` | none | several hosts: the reserved LAN addresses, `A-B[,C-D]`; required with `hosts` |
| `router_hosts` | round-robin | several hosts: one host name per router |
| `driver` | `macvlan` | several hosts: `macvlan` or `bridge` |

### `spec.hosts[]`

| Field | Default | Meaning |
|---|---|---|
| `name` | required | what `cluster.yaml` and the output call the host |
| `ssh` | none | `[user@]host[:port]`; omitted or `local` is the operator host, at most one |

The `cluster.yaml` tkctl keeps also has a `status` block; a file given to `-f` may not have one.
