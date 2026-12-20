# 新增與刪除節點

[English](nodes.md) | 繁體中文

```bash
tkctl add node demo --role worker                        # demo-worker-3
tkctl add node demo --role control-plane --cpu 4         # demo-control-plane-2
tkctl add node demo --role worker --no-join              # 建立並啟動，但不加入叢集
tkctl add node demo --role worker --host c               # 多主機叢集：放到主機 c（省略就放節點最少的那台）
tkctl join node demo demo-worker-4                       # 對它執行 kubeadm join
tkctl delete node demo demo-worker-3                     # drain、停止、移除容器與 volume、自 cluster.yaml 移除
```

新節點的編號是同角色現有最大編號加一。`--no-join` 建的 control plane 也是用 `join node` 加入。
