# Images and offline use

English | [繁體中文](offline.zh-TW.md)

Every image a cluster needs (about 2 GB) is downloaded once by the host into a shared image store; no cluster or node downloads it again.

```bash
tkctl pull images                               # download ahead of time, e.g. before a class; create does it anyway
tkctl create cluster --phase nodes/cni-plugins  # install the CNI plugins ahead of time, without a cluster
tkctl get images                                # the list and whether each is in the store (looks only, pulls nothing)
TK_OFFLINE=1 tkctl create cluster               # offline: list any missing image and stop, never try to download
```

## Create a cluster offline

1. While the host is online, run `tkctl pull images` and `tkctl create cluster --phase nodes/cni-plugins` (the CNI plugins are not in the image store).
2. Offline, run `TK_OFFLINE=1 tkctl create cluster`.

Two things need the network anyway:

- `--gvisor` downloads gVisor, which `TK_OFFLINE` does not govern yet.
- [Cilium values](customize.md) that make the chart render an extra image: create such a cluster once online.

On several hosts, `tkctl pull images` fills the store of the host it runs on; run it on each, or let `create` do every host while online.

How the store works: [Node image and the shared image store](../explanation/node-image.md).
