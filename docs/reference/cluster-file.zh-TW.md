# 叢集定義檔

[English](cluster-file.md) | 繁體中文

要個別指定節點規格就寫定義檔，旗標在內部也是展開成這種格式（`tkctl describe cluster <名稱> -o yaml` 印的是展開後的 `cluster.yaml`，多了每個節點的位址與 `status`）：

```yaml
apiVersion: taroko.io/v1alpha1
kind: Cluster
metadata:
  name: tkdt
spec:
  kubernetes: "1.37.4"
  datapath: auto           # auto | netkit | veth
  gvisor: false
  cilium_values:           # 額外的 Cilium Helm 值，點號 key；tkctl 自己的設定受保護
    debug.enabled: true
  kubeadm_config:          # 以 kind 為鍵的 kubeadm 設定，合併到 tkctl 的上面；tkctl 自己的欄位受保護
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
      join: false            # 建立並啟動，但不加入叢集（預設 true）
  network:                   # 省略即自動分配
    nodes: 172.22.16.0/24
    router: 172.22.16.253    # router 的位址，預設 .253
    apiserver_lb: proxy      # 或 bgp
    mtu: 9000                # 節點與 router 的 MTU，預設沿用主機預設路由那張網卡的
```

多主機時多一段 `hosts`，`network` 改寫保留範圍（`nodes`、`router` 由 tkctl 從主機的 LAN 查出與切出，不能寫）：

```yaml
spec:
  hosts:
    - name: pve-a              # 沒有 ssh：操作台自己
    - name: pve-b
      ssh: tux@192.168.1.231   # [使用者@]主機[:port]
    - name: pve-c
      ssh: 192.168.1.232
  network:
    range: 192.168.1.64-70,192.168.1.80-89   # 可多段；driver: bridge 時恰好 6 個
    apiserver_lb: bgp
    routers: 2
    router_hosts: [pve-a, pve-b]   # 省略就輪流
    # driver: bridge               # 預設 macvlan；bridge 不能配 apiserver_lb: bgp 與 routers: 2
  nodes:
    - role: control-plane
      count: 3                 # 沒寫 host 就輪流：pve-a、pve-b、pve-c
    - role: worker
      count: 2
      host: pve-c              # 固定放這台
```

```bash
tkctl create cluster -f tkdt.yaml
```

## 與旗標併用

`-f` 描述整個拓樸，所以不能跟叢集名稱、`--preset`、`--control-planes`、`--workers`、`--cpu`、`--memory`、`--apiserver-lb`、`--routers`、`--multi-host`、`--hosts`、`--ip-range`、`--network-driver`、`--datapath`、`--no-join` 混用，`create` 會拒絕。`--k8s` 與 `--gvisor` 蓋過檔案；`--cilium-set` 與 `--kubeadm-config` [合併在檔案上面](../guides/customize.zh-TW.md)。

## 欄位

不認得的欄位會報錯。`metadata.name` 是叢集名稱，格式 `^[a-z][a-z0-9-]{0,15}$`。

### `spec`

| 欄位 | 預設 | 意義 |
|---|---|---|
| `kubernetes` | `versions.yaml` 的預設版 | Kubernetes 版本 |
| `cni` | `cilium` | 只有這個值 |
| `datapath` | `auto` | `auto`、`netkit` 或 `veth`；`auto` 在 kernel 6.8 以上是 netkit，其他情況與開 `gvisor` 時是 veth |
| `gvisor` | `false` | 多一個 `gvisor` RuntimeClass；多主機不支援 |
| `nodes` | 必填 | 節點群組的清單，見下 |
| `network` | 自動分配 | 見下 |
| `hosts` | 無 | 多主機叢集的主機，見下 |
| `cilium_values` | 無 | [額外的 Cilium Helm 值](../guides/customize.zh-TW.md#cilium-設定) |
| `kubeadm_config` | 無 | [以 kind 為鍵的 kubeadm 設定](../guides/customize.zh-TW.md#kubeadm-設定) |

### `spec.nodes[]`

每項是一組同規格節點。

| 欄位 | 預設 | 意義 |
|---|---|---|
| `role` | 必填 | `control-plane` 或 `worker`；control plane 總數要是奇數、最多 5 |
| `count` | `1` | 這組有幾個節點 |
| `name` | 自動編號 | 節點名稱 |
| `cpu` | `2` | 每個節點的 CPU 數 |
| `memory` | `4G` | 每個節點的記憶體，`4G` 或 `4096M`，至少 2G |
| `join` | `true` | `false` 只建立並啟動，不加入叢集 |
| `host` | `auto` | 多主機：這組固定放在這台；`auto` 是輪流 |

### `spec.network`

| 欄位 | 預設 | 意義 |
|---|---|---|
| `nodes` | 下一個沒人用的 N | 節點網段，`172.22.N.0/24`；只限單主機 |
| `router` | `.253` | router 的位址，節點網段的 `.220` 到 `.253`；只限單主機 |
| `apiserver_lb` | `proxy` | `proxy`（router 裡的 haproxy）或 `bgp`（anycast VIP） |
| `routers` | `1` | `1`，或 `2` 加 VRRP |
| `vip` | `172.23.N.1` | apiserver 的 VIP，`172.23.N.0/24` 裡的主機位址；只限 `bgp` |
| `mtu` | 主機網卡的 | 節點與 router 的 MTU，1280 到 16000 |
| `range` | 無 | 多主機：保留的 LAN 位址，`A-B[,C-D]`；有 `hosts` 時必填 |
| `router_hosts` | 輪流 | 多主機：每台 router 各寫一個主機名稱 |
| `driver` | `macvlan` | 多主機：`macvlan` 或 `bridge` |

### `spec.hosts[]`

| 欄位 | 預設 | 意義 |
|---|---|---|
| `name` | 必填 | `cluster.yaml` 與輸出裡這台主機的名稱 |
| `ssh` | 無 | `[使用者@]主機[:port]`；省略或 `local` 是操作台自己，最多一台 |

tkctl 自己保存的 `cluster.yaml` 另有 `status` 區塊；給 `-f` 的檔不能有。
