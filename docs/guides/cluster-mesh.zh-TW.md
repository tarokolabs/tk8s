# 聯邦（Cluster Mesh）

[English](cluster-mesh.md) | 繁體中文

`connect` 把同一台操作台管理的幾個叢集接成 Cilium Cluster Mesh：pod 網路互通，同名的 Service 標成 global 後，任一叢集都打得到兩邊的 pod。

用途是**藍綠換叢集**取代原地 `kubeadm upgrade`（新版 tk8s 建新叢集、workload 部署過去、入口切過去、舊的刪掉），同一套也給跨叢集的 HA 與分流。

```bash
tkctl connect cluster a b           # 接起來（也可以一次三個以上；接進已有 mesh 的叢集會跟每個成員都接上）
tkctl get clusters                  # MESH 欄：接了誰
tkctl describe cluster a            # Mesh: 段：peers、global service 兩邊的 backend 數、入口位址
tkctl verify cluster a --phase mesh # peers 都在、clustermesh status connected、對面的 pod 打得到
tkctl disconnect cluster a b        # 斷開一對；delete cluster 會自己先斷
```

## 條件

`connect` 會核對，不過就拒絕並說明：

- 兩個叢集都 Running。
- 都是這版之後建的（Cilium 的 `cluster.name`／`cluster.id` 裝的時候就要設好，之前建的要重建）。
- 同一種形態（都單主機或都多主機且同驅動，混接不支援：單主機的節點躲在主機的 NAT 後面，LAN 上的節點連不到它們；bridge 叢集的節點只有它的主機有路由，所以還要同一組主機）。
- Cilium 版本差不超過一個 minor（藍綠升版時舊叢集的 Cilium 本來就可能舊一版）。

## `connect` 做的事

- 每個叢集的 LB 池留了一個位址給 clustermesh-apiserver（單主機 `.200`，多主機池尾端倒數第 6 個），`connect` 時才會真的裝上去。
- `connect` 做完會從兩邊探測對面：節點之間 ping，pod 之間以 HTTP 打對面 coredns 的 readiness（pod 沒有 NET_RAW，不能 ping）；探測失敗會印 `FAIL` 並以結束碼 1 收場，但 mesh 已經接上（問題在網路，`disconnect` 可以還原）。

## global service

- global service 是 Cilium 原生的，tkctl 不包也不代標：兩邊同 namespace 同 name 的 Service 都加 `service.cilium.io/global: "true"`（一邊沒有 pod 也可以，流量就全去另一邊）。
- `service.cilium.io/shared: "false"` 讓這邊的 backend 不分享出去。
- `service.cilium.io/affinity: local|remote|none` 調偏好。
- `externalTrafficPolicy: Local` 的 Service 從 LoadBalancer 位址或 NodePort 進來只打本節點的 backend，對面永遠不算；叢集內用 ClusterIP 不受影響。

## DNS

每個叢集的 cluster domain 是 `<名稱>.k8s`，pod 用短名（`echo`、`echo.default`、`echo.default.svc`）兩邊都通；寫死完整 FQDN 的 workload 搬叢集要改最後一段。

## 對外入口

- HTTP/HTTPS/gRPC 走 Gateway API（一個叢集一個入口位址，換叢集時外面只改一個位址，HTTPRoute 的權重就是逐步切流量的工具）。
- 非 HTTP 走 LoadBalancer Service。
- 前面已有外部負載平衡器時讓它只做 L4，L7 交給叢集裡的 Gateway。
- `Ingress` 物件也能用，全部共用 cilium-ingress 那一個位址、沒有權重。
- Cilium 的 Gateway controller 在 cilium-operator 重啟後可能不回來（上游 cilium/cilium#48083，`verify` 的 `cilium-operator` 檢查會指出），復原是 `kubectl -n kube-system rollout restart deploy/cilium-operator`。

tk8s 不提供外部 LB 或 DNS；lab 裡退掉舊叢集時客戶端要自己改用新叢集的位址。

## 同一台主機上的兩個叢集

單主機之間（同一台主機的兩個叢集）也能接，e2e 就是這樣測的。主機若裝了 Docker，它把 `FORWARD` 預設 DROP，兩個 bridge 之間的 pod 流量會被擋，`connect` 的探測會指出，`sudo iptables -I DOCKER-USER -j ACCEPT` 放行。

## 藍綠升版

`a` 是舊叢集，`b` 是新叢集。

1. 用新版 tk8s 建 `b`（同一批主機、同一個 LAN、不同 index）。
2. `tkctl connect cluster a b`；`describe cluster a` 的 `Mesh:` 列出 `b`。
3. 同一套 manifest 部署到 `b`（`kubectl --context b apply`、Helm 的另一個 release、Argo CD 多一個 destination），要跨叢集互找的 Service 兩邊都加 global annotation。
4. `describe cluster a` 看每個 global service 兩邊的 backend 數；此時 `a` 的 pod 已經會打到 `b` 的 pod，反之亦然。
5. 外部入口：在外部 LB 把 `b` 的 Gateway（或 LoadBalancer）位址加進 backend（位址抄 `describe cluster b` 的 `entrypoints:`），要逐步切就先給一部分權重，確認後把 `a` 的拿掉；用 DNS 同理，先降 TTL。
6. `a` 的 Deployment 縮到 0 或刪掉；global service 讓 `a` 裡還沒搬的東西繼續找得到 `b` 的服務。
7. `tkctl disconnect cluster a b`、`tkctl delete cluster a`（delete 會自己先 disconnect）。
