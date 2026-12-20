# Create a cluster

English | [繁體中文](create-cluster.zh-TW.md)

A cluster is described by flags, by a [definition file](../reference/cluster-file.md), or by a preset. Every flag is in the [command reference](../reference/cli.md).

## Common topologies

The name defaults to `tk8s`, with one control plane and two workers.

```bash
tkctl create cluster demo --workers 3                  # named demo, three workers
tkctl create cluster ha --control-planes 3              # three control planes, HA
tkctl create cluster ha --control-planes 3 --no-join    # the extra control planes are built but not joined, for HA exercises
tkctl create cluster ha --control-planes 3 --apiserver-lb bgp # the same three, but the apiserver entry is an anycast VIP over BGP + ECMP
tkctl create cluster ha --preset ha                      # 3 control planes + 3 workers, bgp, two routers; [plan] prints the expanded flags
tkctl create cluster demo --routers 2                    # two VyOS routers running VRRP, .253 floats between them; stop one and the cluster carries on
tkctl create cluster ha --preset ha --multi-host         # over the hosts registered with tkctl add host (see multi-host.md)
                                                         # nodes and routers spread over three hosts (macvlan, the nodes take LAN addresses); the cluster carries on if any one host dies
tkctl create cluster vm --multi-host --network-driver bridge --control-planes 3 --workers 2
                                                         # as above, but the switch rejects extra MACs (VMware): the nodes sit behind each host's bridge, the hosts route between them
tkctl create cluster sandbox --gvisor                   # adds a gvisor RuntimeClass
tkctl create cluster old --k8s 1.36.8                   # the previous minor
tkctl create cluster big --cpu 4 --memory 8G
tkctl create cluster bare --skip-phases cni,addons    # stop after kubeadm and install your own CNI (the cluster stays Creating)
```

## What it prints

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

One line per `[phase]`, result lines below it. `-v` (anywhere on the command line, `tkctl -v create …`) adds a `$ …` line for every command, which you can paste back to rerun it (the sample above is `-v` output; see what gets written to files with `--dry-run`).

`already done` marks a step finished earlier.

Rerun the same command after an interruption or a failure and the finished steps are skipped while the rest continues (a failed create ends with `failed at [cni/install]; rerun the same command to resume from there`).

`Status:` in `tkctl describe cluster demo` lists which phases finished when and what comes next.

## Phases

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

How a phase decides that it is done: [Architecture](../explanation/architecture.md).
