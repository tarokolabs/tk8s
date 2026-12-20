# 連進叢集

[English](access.md) | 繁體中文

## kubeconfig

```bash
tkctl use cluster demo
```

每個叢集的 kubeconfig 以叢集命名（cluster `<名稱>`、user `<名稱>-admin`、context `<名稱>`），`use cluster` 把它合進 `~/.kube/config` 並切成目前的 context，其他叢集的項目留著，之後用 `kubectl config use-context <名稱>` 切換；`delete cluster` 會把自己的項目拿掉。

`~/.kube/config` 裡不是 kubeconfig 的內容 tkctl 不會動。

## 從主機與其他機器

主機上 LoadBalancer IP（節點網段的 `.201`–`.219`）、ClusterIP 與 pod IP 直接可達，不需要 port-forward。

同一個區網的其他機器加一條到節點網段的路由即可，由主機轉送：

```bash
sudo ip route add 172.22.0.0/24 via <主機 IP>      # Linux；tkctl describe cluster 會印出填好位址的指令
sudo route -n add 172.22.0.0/24 <主機 IP>          # macOS
route add 172.22.0.0 mask 255.255.255.0 <主機 IP>  # Windows
```

多主機叢集的節點與 LoadBalancer IP 本來就在 LAN 上，區網內任何機器直接連得到，不用加路由；ClusterIP 只有操作台連得到（它的 routes unit 經 `tk8s-<名稱>` 這個 shim 介面把路由指進叢集）。

`--network-driver bridge` 的叢集只有 LoadBalancer IP 在 LAN 上（由主機回答 ARP），節點位址與 ClusterIP 只有主機連得到。

## Ingress

每個叢集都跑著 Cilium 的 Ingress controller，用的是供 Gateway API 使用的同一套 Envoy：不寫 `ingressClassName` 的 `Ingress` 由 IngressClass `cilium`（預設）服務，所有 Ingress 共用一個 LoadBalancer 位址，就是 `kube-system/cilium-ingress` 的（`tkctl describe cluster` 的 `ingress` 行；單主機通常是池的第一個 `.201`，建叢集時就拿走）。

## Hubble UI

Hubble 的 relay 與 UI 也在，只開 ClusterIP：

```bash
cilium hubble ui                      # 把 UI port-forward 到 http://localhost:12000 並開瀏覽器（--open-browser=false 只轉不開）
kubectl -n kube-system port-forward svc/hubble-ui 12000:80   # 沒有 cilium CLI 時一樣的事
```

`tkctl verify cluster` 兩個都檢查（`[ingress]`、`[hubble]`）。這版之前建的叢集兩者都沒有，重建才有。
