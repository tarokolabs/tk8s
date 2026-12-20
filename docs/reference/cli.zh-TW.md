# 指令參考

[English](cli.md) | 繁體中文

kubectl 風格，動詞在前，`-v`／`--verbose` 可以加在任何位置（多印每道 `$` 指令）。全部如下：

```
tkctl create cluster [名稱] [--control-planes N] [--workers N] [--cpu N] [--memory SIZE]
                     [--k8s 版本] [--datapath auto|netkit|veth] [--gvisor] [--apiserver-lb proxy|bgp] [--no-join]
                     [--routers 1|2] [--multi-host | --hosts a,b] [--ip-range A-B] [--network-driver macvlan|bridge] [--preset lab|ha] [-f cluster.yaml]
                     [--cilium-set KEY=VALUE]... [--kubeadm-config FILE]
                     [--allow-overlap] [--dry-run] [--phase P] [--skip-phases P,...] [--list-phases]
tkctl delete cluster <名稱> [--yes] [--phase P] [--list-phases]
tkctl get clusters
tkctl describe cluster <名稱> [-o yaml]
tkctl stop cluster <名稱>
tkctl start cluster <名稱>
tkctl use cluster <名稱>
tkctl verify cluster <名稱> [--phase P] [--list-phases]
tkctl connect cluster <a> <b> [<c>...]
tkctl disconnect cluster <a> <b>
tkctl add node <叢集> --role worker|control-plane [--cpu N] [--memory SIZE] [--host 名稱] [--no-join]
tkctl join node <叢集> <節點>
tkctl delete node <叢集> <節點> [--yes] [--phase P] [--list-phases]
tkctl add host <名稱> local|[使用者@]主機[:port]
tkctl get hosts
tkctl delete host <名稱>
tkctl add iprange A-B[,C-D]
tkctl get ipranges
tkctl delete iprange A-B[,C-D]
tkctl pull images [--k8s 版本] [--refresh]
tkctl get images [--k8s 版本]
tkctl delete images --k8s 版本 [--yes]
tkctl version
```

`tkctl --help` 說明每個旗標；`tkctl 動詞 名詞 --help` 只印那個指令的用法。

## 名稱與資源

名稱格式 `^[a-z][a-z0-9-]{0,15}$`，用於節點名稱與叢集 DNS 網域（`<名稱>.k8s`）。

資源名稱單複數都可以：`get cluster` 等同 `get clusters`，`delete nodes` 等同 `delete node`。

## 拓樸

### `--control-planes` 與 `--apiserver-lb`

`--control-planes` 要是奇數、最多 5；不論幾台，apiserver 的入口都是 `api.<名稱>.k8s:6443`，由 `.253` 的 VyOS router 服務。

`--apiserver-lb bgp` 時入口不是 router 本身而是 VIP `172.23.N.1`：每台 control plane 的 FRR 只在自己的 apiserver ready 時宣告它，router 對宣告中的 control plane 做 ECMP，整台 control plane 消失靠 BFD 約 1 秒收斂；`describe` 的 `Router:` 段列出 peers 與 next hop 數。

### `--routers 2`

兩台 router `<名稱>-router-1`（.251）與 `-2`（.252）跑 VRRP，節點的閘道與 apiserver 入口仍是 `.253`，在兩台之間漂移（切換約 3 秒）。

停一台用 `sudo systemctl stop <名稱>-router-1.service`（`podman stop` 幾秒後會被 systemd 拉回來）；一台停著時 `add node`／`delete node` 只重載跑著的那台，停著的回來時自己拿到新設定。

`describe` 的 `Router:` 段列出兩台與 VRRP 狀態，`verify` 的 `[router]` 多一行檢查剛好一台 MASTER、一台 BACKUP。

### `--multi-host` 與 `--hosts`

`--multi-host` 把叢集分散到 `tkctl add host` 登記的每台主機，`--hosts a,b` 只用其中幾台（見[多主機叢集](../guides/multi-host.zh-TW.md)）；`--ip-range` 取代從 `tkctl add iprange` 拿的位址；`-f` 的主機與位址寫在 `spec.hosts` 與 `spec.network.range`；`--network-driver macvlan|bridge`（`spec.network.driver`）只在多主機有意義。

### `--preset`

`--preset lab|ha` 是拓樸縮寫，`[plan]` 會印出展開的旗標；不能跟 `--control-planes`、`--workers`、`--apiserver-lb`、`--routers`、`--no-join`、`-f` 混用。

`ha` = `--control-planes 3 --workers 3 --apiserver-lb bgp --routers 2`，`lab` = 預設的 `--control-planes 1 --workers 2 --apiserver-lb proxy --routers 1`。

## 節點

### 規格

`--memory` 接受 `4G`、`4096M`，`4Gi` 不行。

節點的 capacity 就是它的 `cpu`／`memory`，allocatable 是再扣掉 kubeReserved（cpu 500m、memory 512Mi）與 evictionHard（memory 500Mi）：2 核 4G 的節點是 1500m／3084Mi，和一台同規格的 VM 跑 kubeadm 一樣。

記憶體至少 2G，任一節點不能超過主機的核數或記憶體（preflight 會拒絕）。

`verify` 的 `node sizes` 檢查這些數字。這版之前建的叢集仍回報整台主機，`verify` 對它們印 SKIP；要改過來就重建。

### `--gvisor`

`--gvisor` 需要 veth datapath，會自動選（`--datapath auto` 也一樣）；明確指定 `--datapath netkit` 加 `--gvisor` 會被拒絕。需要 Kubernetes 1.37 以上：1.36 的 CRI-O 跑不了 gVisor。

## `connect` 與 `disconnect`

`connect cluster` 把兩個以上的叢集接成 Cilium Cluster Mesh，`disconnect cluster` 斷開一對（見[聯邦](../guides/cluster-mesh.zh-TW.md)）；兩邊要同一種形態（同為單主機、或同為多主機且同驅動；bridge 還要同一組主機）、Cilium 差不超過一個 minor，這版之前建的叢集要重建才能接。

## 重跑

已完成的叢集再 `create` 會被拒絕；`delete cluster`、`delete node` 也有 `--phase`，中途失敗再執行一次會接續。

`create` 遇到 apiserver 已知的暫時性錯誤（連線被拒、etcd 逾時等）也會退避重試。

## 環境變數

| 變數 | 作用 |
|---|---|
| `TK_DATA_DIR` | 變更資料根目錄（預設 `/opt/taroko`） |
| `TK_WULIN_DIR` | 掛進每個節點的教材（預設是資料根目錄下的 `wulin`） |
| `TK_ASSUME_YES=1` | 略過確認，等同 `--yes` |
| `TK_OFFLINE=1` | 不下載 image、cilium CLI 與 CNI plugins，缺了就報錯 |
| `TK_WAIT_SCALE=3` | 在慢的機器上把每個等待上限（router 開機、apiserver、cilium、節點 Ready、`verify` 的各項檢查）拉長成三倍，錯誤訊息會寫出實際的上限 |
| `TK_VERIFY_TIMEOUT` | `verify` 每項檢查等幾秒（預設 180，再乘 `TK_WAIT_SCALE`） |

## Plugin

`PATH` 上任何叫 `tkctl-<名字>` 的執行檔會變成 `tkctl <名字>`（規則同 kubectl 的 plugin）。
