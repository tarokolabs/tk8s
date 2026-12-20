# Files on the host

English | [繁體中文](files.zh-TW.md)

`TK_DATA_DIR` moves everything under `/opt/taroko` except the checkout in `tk8s/`, whose place is `TK_INSTALL_DIR` of `install.sh`. tkctl keeps no configuration under your home directory; `tkctl use cluster` writes `~/.kube/config`.

## Data root

```
/opt/taroko/
  hosts.yaml               # hosts and LAN addresses from tkctl add host and add iprange
  clusters/<name>/
    cluster.yaml           # the resolved cluster and its status
    kubeconfig
    init-config.yaml       # the kubeadm configuration
    .certificate-key       # for joining control planes
    storage/               # PVC data
    logs/                  # output of the cilium commands and the apiserver's audit log
    router/                # the VyOS configuration (tkctl.boot) and two boot scripts, generated from
                           # cluster.yaml; VyOS writes its own config.boot and archive here
    router-1/ router-2/    # instead of router/ with --routers 2
    nodes/<node>/          # mounted into the node: meminfo, sys-cpu-<N>/ and sys-node/ (a fake sysfs with
                           # nothing but a CPU count), kubelet-reserved.conf, kubelet-config-dir.conf, kubepods-cpus.conf
  images/<K8s version>/    # shared image store, mounted read-only into the nodes; <version>.conf is its storage.conf
  cni/                     # CNI plugins, shared by every cluster
  cache/                   # downloads, such as gVisor
  wulin/                   # teaching materials, mounted into every node
  tk8s/                    # the checkout install.sh makes
```

## systemd units

| Path | What |
|---|---|
| `/etc/containers/systemd/<name>/` | Quadlet units: `<name>.network`, the router (`<name>-router.container`, or `-router-1` and `-router-2`), one `.container` per node |
| `/etc/systemd/system/<name>.target` | the whole cluster: `systemctl status <name>.target` |
| `/etc/systemd/system/<name>-routes.service` | routes from the host to the pod and service ranges, started and stopped with the target. With macvlan over several hosts only the operator host has it, and it also builds the `tk8s-<name>` shim; with `--network-driver bridge` every host has it |
| `/etc/systemd/system/<name>-underlay.service` | `--network-driver bridge`, on every host, before the containers: inter-host routes, proxy ARP for the LoadBalancer addresses, the nftables table |

## Host settings

Written by preflight, only where they apply:

| Path | What |
|---|---|
| `/etc/sysctl.d/90-tk8s.conf` | `net.bridge.bridge-nf-call-iptables = 0`, `net.ipv4.ip_forward = 1` |
| `/etc/modules-load.d/tk8s.conf` | loads `br_netfilter` at boot |
| `/etc/NetworkManager/conf.d/90-tk8s.conf`, `/etc/systemd/network/90-tk8s-unmanaged.network` | keep the network managers off the `tk8s-*` interfaces (several hosts) |
| `/etc/systemd/networkd.conf.d/90-tk8s.conf` | keeps networkd from removing tkctl's routes (`--network-driver bridge`) |

## Several hosts

The sockets of the shared ssh connections are in `$XDG_RUNTIME_DIR/tk8s/`.

With multiple hosts every host has this tree but holds only the files of its own nodes and router; the authoritative `cluster.yaml` is on the operator host, the other hosts keep copies, and the kubeconfig exists only on the operator host.
