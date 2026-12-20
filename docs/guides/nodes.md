# Add and remove nodes

English | [繁體中文](nodes.zh-TW.md)

```bash
tkctl add node demo --role worker                        # demo-worker-3
tkctl add node demo --role control-plane --cpu 4         # demo-control-plane-2
tkctl add node demo --role worker --no-join              # create and start it, but do not join the cluster
tkctl add node demo --role worker --host c               # multi-host cluster: put it on host c (default: the host with the fewest nodes)
tkctl join node demo demo-worker-4                       # run kubeadm join on it
tkctl delete node demo demo-worker-3                     # drain, stop, remove the container and volumes, drop it from cluster.yaml
```

A new node takes the highest existing number of its role plus one. Control planes built with `--no-join` are joined with `join node` too.
