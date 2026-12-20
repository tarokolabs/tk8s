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
| Privileges | passwordless `sudo`; `-v` prints every sudo command as it runs |
| Network | internet access the first time, about 3 GB of downloads (router image included); later clusters need no network |
| Other | `curl`, `git` |
| Several hosts | more conditions, see [Clusters over several hosts](docs/guides/multi-host.md) |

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

The name defaults to `tk8s`; the nodes are `tk8s-control-plane-1`, `tk8s-worker-1` and `tk8s-worker-2`, plus a VyOS `tk8s-router`: the nodes' default gateway and the apiserver load balancer.

A few other topologies:

```bash
tkctl create cluster demo --workers 3                  # named demo, three workers
tkctl create cluster ha --preset ha                      # 3 control planes + 3 workers, bgp, two routers; [plan] prints the expanded flags
tkctl create cluster old --k8s 1.36.8                   # the previous minor
tkctl create cluster big --cpu 4 --memory 8G
```

After an interruption or a failure, rerun the same command: finished steps are skipped and the rest continues.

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

## Documentation

| I want to | Page |
|---|---|
| choose a topology, read the output, run single phases | [Create a cluster](docs/guides/create-cluster.md) |
| add or remove nodes | [Add and remove nodes](docs/guides/nodes.md) |
| reach a cluster from other machines, use Ingress or Hubble UI | [Reach a cluster](docs/guides/access.md) |
| spread a cluster over several hosts | [Clusters over several hosts](docs/guides/multi-host.md) |
| connect clusters, or replace one blue-green | [Federate clusters](docs/guides/cluster-mesh.md) |
| set my own Cilium or kubeadm options | [Your own settings](docs/guides/customize.md) |
| prepare images ahead, or work offline | [Images and offline use](docs/guides/offline.md) |

**Reference**: [commands, flags and environment variables](docs/reference/cli.md), [cluster definition file](docs/reference/cluster-file.md), [files on the host](docs/reference/files.md).

**How it works**: [architecture](docs/explanation/architecture.md), [multi-host design](docs/explanation/multi-host.md), [node image and the shared image store](docs/explanation/node-image.md).

**Working on tk8s**: [development](docs/development.md) covers tests, CI, the version policy and the differences from v1.

## Contributing

- Found a problem or want a feature → open an [issue](https://github.com/tarokolabs/tk8s/issues/new)
- Not sure it should be done, want to discuss direction → open a [Discussion](https://github.com/tarokolabs/tk8s/discussions)
- **Not sure which → just open an issue**, the maintainers will move it

Progress is on the [Taroko Roadmap](https://github.com/orgs/tarokolabs/projects/1).

## License

**GPL-2.0-or-later** (GNU GPL v2, or at your option any later version), see [LICENSE](LICENSE).
