# Node image, router image and the shared image store

English | [繁體中文](node-image.zh-TW.md)

## Node image

Every node container runs `ghcr.io/tarokolabs/tk8s/node:v<K8s version>`. The recipe is in `images/node/`, based on `docker.io/library/debian:13-slim`:

- **systemd** as PID 1 (Podman sees `/sbin/init` and turns on its systemd mode), with the operating system tools kubeadm and the kubelet need, such as dbus, iptables, nftables and conntrack, plus nano, vim, ping, less, jq, tcpdump and strace.
- **CRI-O** from the official static bundle (`storage.googleapis.com/cri-o/artifacts/cri-o.amd64.<version>.tar.gz`). The `crio` table of `versions.yaml` decides the version by Kubernetes minor, and the download is checked against its `.sha256sum`. crun, conmon and runc are all in the bundle.
- **kubeadm, kubelet and kubectl** from `dl.k8s.io/release/v<version>/bin/linux/amd64/`, each checked against its `.sha256`. The kubelet unit and the kubeadm drop-in are the standard ones from the kubeadm documentation, with `--runtime-cgroups` pointing at `crio.service`. A node's `kubeReserved` is not in the image: tkctl mounts the kubelet drop-in, and the systemd drop-in that adds `--config-dir`, into the node (see [What a node sees as its size](architecture.md#what-a-node-sees-as-its-size)).
- **FRR** (Debian's `frr` package, 10.x) and `tk8s-apiserver-health.timer`, enabled only on the control planes of bgp mode (`tkctl` writes `/etc/frr/frr.conf` and `/etc/tk8s/vip` in `kubeadm/frr` and enables them). Both are disabled in the image, so workers and proxy clusters never touch them. The timer asks the local `/readyz` every second, puts the VIP on `lo` after 3 ok in a row and takes it off after 2 failures in a row; what FRR announces is the address on lo.
- **Not included**: containerd, preloaded container images (the cluster's come from the shared image store) and any component of kind. The image is about 671 MB.

Every component is a pinned artifact with a checksum, so rebuilding from the same `versions.yaml` a year later still gives the same CRI-O and Kubernetes. (Packages installed by apt follow Debian's point releases and are not pinned.)

When a node starts, `tk8s-node-init.service` does the two things kind's entrypoint used to do: it makes the root mount rshared, so that the kubelet's mounts propagate, and gives the node a `product_uuid` of its own (containers on one host see the host's DMI, and kubeadm requires it to be unique per node). `/etc/machine-id` is empty in the image; systemd generates it at the first boot and it stays in the node's `-etc` volume.

Short image names inside a node (`kubectl run --image=nginx`) always resolve to `docker.io`.

### Podman's systemd mode

When a container's entrypoint is `/sbin/init`, podman enters systemd mode by itself (`--systemd` detects by default, `always` forces it) and prepares what systemd assumes at boot but an ordinary container does not have:

- `/run`, `/run/lock`, `/tmp` and `/var/log/journal` are tmpfs mounts, where systemd writes sockets, PID files and the journal.
- The container's own cgroup subtree is mounted writable at `/sys/fs/cgroup` (with cgroup v2 this delegates the subtree to the container), which lets the systemd inside create a cgroup per unit. CRI-O uses the systemd cgroup driver and asks systemd for cgroups over sd-bus, which is why the image has dbus.
- The stop signal is `SIGRTMIN+3` (the image's `STOPSIGNAL`), on which systemd shuts down properly: the kubelet and CRI-O first, then itself. `StopTimeout=60` in `node.container` is the time for that; a SIGTERM without this signal would simply kill the node.
- The environment variable `container=podman` tells systemd that it is in a container, so it skips hardware units; udev, getty and apt's timers are masked in the image as well.

kind's nodes also run systemd as PID 1 but prepare all this in an entrypoint script of their own. Here podman does it, and the image keeps only `tk8s-node-init.service` for the two things podman does not do: the rshared root mount and the node's own `product_uuid`.

### Building your own

```bash
sudo podman build --build-arg VER=1.37.4 --build-arg CRIO=v1.37.5 \
  -t ghcr.io/tarokolabs/tk8s/node:v1.37.4 images/node
```

`tkctl pull images --k8s <version>` does the same by itself when the tag is not published. Building needs the minor given to `--k8s` to be in the `crio` table of `versions.yaml`; an image already on the host is exempt.

At every tag, the `release` workflow of CI builds the images of both supported versions from the same recipe and pushes them to GHCR, and the release notes list the digests.

## Shared image store

The images a cluster needs (control plane, Cilium, metrics-server, local-path, the test images of `verify`) are pulled once by the host into `/opt/taroko/images/<K8s version>/`. Every node container mounts that directory read-only at `/var/lib/containers/shared`, and CRI-O uses it as an additional image store: it looks for an image there first, and only when it is missing pulls it into the node's own `/var`.

- The first `tkctl create cluster` spends one download (about 2 GB, a minute or two); after that no cluster and no node downloads anything. Each `--k8s` version has a directory of its own.
- Offline, `TK_OFFLINE=1 tkctl create cluster` lists any missing image and never tries to download it; the steps are in [Create a cluster offline](../guides/offline.md). CI's e2e builds its clusters this way.
- Read-only is deliberate: there is no safe way for several CRI-Os to write one store (after an unclean node shutdown, `crio wipe` empties the whole storage directory). Images a student pulls with `kubectl run` go into the node's own volume and do not touch the shared directory.
- The list is not written by hand: `tkctl get images --k8s <version>` computes it from `versions.yaml`, `kubeadm config images list` in the node image, `cilium install --dry-run` and `manifests/`. That takes the node image and the cilium CLI, so `get images`, which only looks and never pulls, asks you to run `tkctl pull images` first when they are not on the host. The first two lines of its output are the state of the node and router images on the host, the rest is the store's list.
- The manifests applied from the host during a create are in the repo too: `scripts/vendor-manifests.sh` puts the Gateway API CRDs, the metrics-server manifest and Cilium's Helm chart into `manifests/` and is run again for a version bump, so the cilium CLI never downloads a chart from helm.cilium.io.
- Only tkctl writes this directory. `podman image prune` and `podman system reset` on the host work on `/var/lib/containers/storage` and do not affect it. Delete it with `tkctl delete images --k8s <version>`, which is refused while a cluster uses it.
- The node image has to be from the recipe of 2026-10 or later (the mount point `/var/lib/containers/shared`). `tkctl pull images --refresh` updates an older local copy, also when a tag is published again. An old image still builds clusters, without using the store.

## Router image

The router of every cluster runs `ghcr.io/tarokolabs/tk8s/router:<build number>`, whose recipe is in `images/router/`. VyOS has no container image that runs as is, only nightly ISOs, so the recipe takes `live/filesystem.squashfs` out of the ISO as the rootfs, masks auditd and rsyslog, which cannot start in a container, and sets `STOPSIGNAL SIGRTMIN+3` and `CMD /sbin/init`. It is about 1.8 GB.

`vyos` in `versions.yaml` is the build number, the nightly tag without `-rolling`, and `vyos_sha256` the checksum of the ISO. Every release moves to the latest nightly of the day; it is built together with the node images, pushed to GHCR, and its digest goes into the release notes. When the tag is not published, `tkctl pull images` builds it locally from the ISO (a 641 MB download, a few minutes). It runs from the host's podman storage and does not go into the shared store.
