#!/usr/bin/env bash
# Release notes for a tag from versions.yaml and the image digests CI produced.
#   release-notes.sh <tag> <digest-dir>   # prints Markdown
set -eu
tag=$1; digests=$2
cd "$(dirname "$(realpath "$0")")/.."
v() { sed -nE "s/^$1: *\"?([^\"]+)\"?.*/\1/p" versions.yaml; }
d=$(sed -nE 's/^  default: *"([^"]+)"/\1/p' versions.yaml); p=$(sed -nE 's/^  previous: *"([^"]+)"/\1/p' versions.yaml)
cat <<EOM
## 安裝

\`\`\`bash
curl -fsSL https://raw.githubusercontent.com/tarokolabs/tk8s/$tag/install.sh | TK_VERSION=$tag sh
tkctl create cluster
\`\`\`

需求與使用方式見 [README](https://github.com/tarokolabs/tk8s/blob/$tag/README.md)（[繁體中文版](https://github.com/tarokolabs/tk8s/blob/$tag/README.zh-TW.md)）。

## 本版 image 對照表

節點與 router image 由本 tag 的配方於 CI 建置（節點 tag 對應 K8s 版本，router tag 是 VyOS 的 nightly 建置編號；以 digest 引用可完全固定內容）。叢集內 image（toolbox、admin 等）屬教材範疇，由 [wulin](https://github.com/tarokolabs/wulin) 發佈。

| image | digest |
|---|---|
$(sort "$digests"/*.digest | awk '{printf "| `%s` | `%s` |\n", $1, $2}')

## 平台元件

| 元件 | 版本 |
|---|---|
| Kubernetes（kubeadm）| 最新與次新 minor：${d}、${p}（更舊版本可本地建置）|
| Container runtime | CRI-O（對齊 K8s minor；單一節點 image）|
| CNI | cilium $(v cilium)（kube-proxy replacement、LB-IPAM、L2 announcement、netkit/veth）|
| Gateway API | cilium 內建 controller（Gateway API $(v gateway_api)，experimental channel CRD）|
| Router | 每叢集一個 VyOS rolling $(v vyos) 容器：節點的預設閘道，也是 apiserver 的入口。\`proxy\`（預設）：\`load-balancing haproxy\`，TCP 檢查；\`--apiserver-lb bgp\`：每台 control plane 以 FRR 只在 apiserver ready 時宣告 VIP，router 做 ECMP，BFD 300 ms × 3 收斂；image 自本 tag 的配方建置 |
| Router HA | \`--routers 2\`：兩台 VyOS router 跑 VRRP，節點閘道與 apiserver 入口 \`.253\` 在兩台之間漂移（約 3 秒），一台停掉叢集照常（停一台用 \`systemctl stop <叢集>-router-1.service\`）；\`--preset ha\` = \`--control-planes 3 --workers 3 --apiserver-lb bgp --routers 2\`，\`--preset lab\` = 今天的預設，建立時印出展開的旗標（原 \`--mode\`）；單 router 叢集的 \`cluster.yaml\` 多一行 \`routers: 1\` |
| 旗標改名 | \`--mode\` → \`--preset\`、\`--ha\` → \`--apiserver-lb\`、\`--driver\` → \`--network-driver\`、\`create\` 的 \`--defer-join\` → \`--no-join\`；\`cluster.yaml\` 的 \`network.ha\` → \`network.apiserver_lb\`。舊名都不保留：自己的 \`-f\` 檔要改欄位名，之前版本建的叢集新版讀不了，請在升級前用舊版 \`tkctl delete cluster\` 刪掉，升級後重建（多主機叢集升級後才刪，只清得到操作台這一台） |
| 修正：節點的 Pod 擠在同兩顆 CPU | 同一台主機上所有節點的 Pod 一直只用得到 cpu0 起、與節點 \`cpu\` 數相同的那幾顆（預設 2 顆），其他核心閒著；8 核主機因此建不起 \`--preset ha\`。現在 Pod 可以用主機的每一顆 CPU，節點回報的容量不變，\`verify\` 多一項 \`node cpus\` 檢查。既有叢集要重建才有 |
| gVisor | \`--gvisor\` 恢復可用（v2026.10.13 到 v2026.12.3 建得起叢集，但 gVisor 的 Pod 起不來）；需要 Kubernetes 1.37 以上，1.36 會直接拒絕（CRI-O 1.36 跑不了 gVisor）；\`--datapath auto\` 搭 \`--gvisor\` 固定用 veth |
| 指令列 | 資源名稱單複數都可用（\`get cluster\`、\`delete nodes\`）；\`--help\` 可接在指令後面，只印那個指令的用法（\`tkctl create cluster --help\`）；\`-f\` 搭 \`--network-driver\`、\`--datapath\`、\`--no-join\` 會拒絕，之前是默默忽略 |
| 相容 | 叢集由建立時寫下的 \`cluster.yaml\` 描述；v2026.10.7 之前建立的（沒有 \`status\` 區塊）不再視為 Ready，\`create\` 也不會續跑它，請 \`tkctl delete cluster\` 後重建 |
| apiserver 入口 | \`api.<叢集>.k8s:6443\` 解析到 router（proxy）或 anycast VIP \`172.23.N.1\`（bgp）；\`--control-planes 3\` 以上多 control plane |
| 節點規格 | capacity 就是 \`cpu\`／\`memory\`，allocatable 再扣 kubeReserved 500m／512Mi 與 evictionHard 500Mi（2 核 4G → 1500m／3084Mi），和同規格的 VM 跑 kubeadm 一樣；記憶體至少 2G、節點不可超過主機；\`verify\` 的 \`node sizes\` 檢查這些數字；這版之前建的叢集仍回報整台主機，\`verify\` 對它們印 SKIP，重建即可 |
| 多主機的主機與位址先登記 | \`tkctl add host NAME local\|user@host\` 與 \`tkctl add iprange A-B\` 登記一次（當場檢查 ssh、前置條件與 LAN），之後 \`create cluster --multi-host\` 用全部主機、\`--hosts a,b\` 用其中幾台，叢集的 LAN 位址自動分配；\`get\`／\`delete\` 也有 \`hosts\`、\`ipranges\`。\`--hosts a=local,b=user@host\` 的舊寫法不再支援；\`-f\` 定義檔不變 |
| 多主機 | \`--multi-host\`：節點容器與 router 分散到同一個 L2 的多台主機（Quadlet macvlan，節點拿 LAN 的位址、固定 MAC），一個操作台透過 ssh 管全部，叢集不依賴操作台；control plane、worker、router 輪流分散（\`-f\` 可寫 \`host:\`），每台主機一個 \`tk8s-<叢集>\` shim 介面讓主機連得到自己的容器；\`add node --host\`、\`verify\` 的 \`[hosts]\`；池的最後 6 個是 Cluster Mesh 的 apiserver 位址加 5 個 LoadBalancer |
| 多主機 bridge 驅動 | \`--multi-host --network-driver bridge\`（\`spec.network.driver\`）：給不放行額外 MAC 的虛擬交換器（VMware port group 預設、Hyper-V 沒開 MAC spoofing、OpenStack port security）；節點留在各主機自己的 bridge（主機 k 的網段 \`172.(23+k).N.0/24\`），主機之間靜態路由互通、節點流量不 NAT（tkctl 自己的 nftables table \`tk8s-<叢集>\`），LoadBalancer 位址由主機以 proxy ARP 放上 LAN（恰好 6 個：1 個 Cluster Mesh、5 個 LoadBalancer，其中 1 個建叢集時給 Ingress 的共用入口），每台主機一個 haproxy router 當自己節點的 apiserver 入口；只支援 proxy 模式、單 router、最多 8 台；preflight 多查 nft、路由衝突、LAN 是否承載未分配位址（公有雲不行） |
| MTU | 節點與 router 用同一個 MTU：\`plan\` 記下主機預設路由那張網卡的（多主機取最小；jumbo frame 9000 也行）到 \`spec.network.mtu\`，寫進 \`.network\` 與 router 的 \`eth0\`；定義檔可自己指定（1280–16000）。之前 VyOS 把 \`eth0\` 停在 1500，bgp 模式在 MTU 9000 的主機上 TLS ClientHello 到 router 就被丟（#124）；這版之前建的叢集沒有這個欄位、檔案照舊，重建才套用 |
| netavark 2 | \`.network\` 的 \`no_default_route\` 寫成 \`true\`（netavark 2.x 只收 true／false，1.x 兩種都收），搭 netavark 2.x 的主機也能建叢集（#122） |
| 文件 | README 只留需求、安裝與第一個叢集，其餘移到 \`docs/\`：\`guides/\`（操作）、\`reference/\`（指令、定義檔、檔案位置）、\`explanation/\`（運作原理）；每頁英文為主，旁邊有繁體中文版 \`*.zh-TW.md\` |
| 元件升版（2026-12）| Kubernetes 1.37.4／1.36.8、CRI-O 1.37.5／1.36.10、Cilium 1.20.6（修 agent 重啟後兩個 Service 拿到同一個 ID、啟動時負載平衡的 BPF 狀態短暫被清掉、同一個 IP 對到大量主機名稱時 FQDN 處理停頓）、cilium-cli v0.20.3、CNI plugins v1.10.0（只在主機的 CNI 目錄還沒有 \`bridge\` 時下載，已裝過的主機留在原版）、local-path-provisioner v0.0.39、gVisor 退回 20261019.0（之後的版本在 CRI-O 上起不了 Pod，v2026.10.13 到 v2026.12.3 的 \`--gvisor\` 因此不能用）、VyOS 2026.12.15-0019、uv 0.14.0；Gateway API 留在 v1.6.3，是 Cilium 1.20 支援的版本；Kubernetes 1.38 等 CRI-O 1.38 發布 |
| Ingress 與 Hubble UI | 每個叢集預設帶 Cilium 的 Ingress controller（IngressClass \`cilium\` 為預設、所有 Ingress 共用 \`kube-system/cilium-ingress\` 一個 LoadBalancer 位址，重用 Gateway API 的 Envoy）與 Hubble relay + UI（\`cilium hubble ui\` 開 http://localhost:12000，不占 LoadBalancer 位址）；\`verify\` 多 \`[ingress]\`、\`[hubble]\`，\`describe\` 的 Addons 多兩行；這版之前建的叢集要重建才有 |
| 修正：只有 control plane 的叢集 | \`--workers 0\`（或定義檔只列 control-plane）在 v2026.12.1 建不起來：沒有節點要 join 時 join 階段整個跳過，control-plane 的 NoSchedule taint 沒拆，hubble-relay／hubble-ui 排不上去，cni/install 等 5 分鐘失敗。現在拆 taint 是 join 階段自己的完成條件，沒人要 join 也會做 |
| 自帶 Cilium 設定 | 定義檔 \`spec.cilium_values\`（點號 key，值是字串／整數／true-false，型別照 YAML）或 \`--cilium-set KEY=VALUE\`（可重複，疊在 -f 上）把額外的 Cilium Helm 值送進 \`cilium install\`，記進 \`cluster.yaml\`、\`describe\` 列出；tkctl 自己的設定（routingMode、ipam、cluster、clustermesh、gatewayAPI、ingressController、Hubble 開關等）會被指名拒絕，帶著不同的值 resume 也拒絕；會多 image 的值第一次 create 要在線上 |
| 自帶 kubeadm 設定 | 定義檔 \`spec.kubeadm_config\` 或 \`--kubeadm-config FILE\`（疊在 -f 上）：InitConfiguration、ClusterConfiguration、KubeletConfiguration 的欄位合併進 tkctl 產生的設定，\`kubeadm init\` 之前先用 \`kubeadm config validate\` 檢查（拼錯的欄位會指名）；ClusterConfiguration 與 KubeletConfiguration 也會到 join 的節點。tkctl 自己的欄位（版本、網路、憑證、audit、節點預留資源等）會被指名拒絕，JoinConfiguration 不收，帶著不同的設定 resume 也拒絕 |
| 慢的主機 | \`TK_WAIT_SCALE=3\` 把 tkctl 的每個等待上限乘上倍數（預設 1，可以是小數），逾時訊息印的是實際上限；Cilium 就緒改等 10 分鐘、router 開機與 apiserver 就緒改等 3 分鐘；kubeadm 的 \`kubernetesAPICall\`、\`etcdAPICall\` 放寬到 5 分鐘；\`create\` 期間 apiserver 的暫時性錯誤（連線被拒、etcd 逾時、TLS handshake timeout 等已知訊息）會退避重試 |
| 失敗後續做 | \`create\` 失敗或按 Ctrl-C 時，最後一行寫出停在哪個 phase：\`failed at [cni/install]; rerun the same command to resume from there\`；重跑同一道指令會跳過做完的、從那一步接著做，不用逐個指定 \`--phase\` |
| 聯邦（Cluster Mesh）| \`tkctl connect cluster A B [C...]\`／\`disconnect cluster A B\`：同一台操作台管理的叢集接成 Cilium Cluster Mesh，pod 互通，同 namespace 同 name 的 Service 加 \`service.cilium.io/global: "true"\` 後兩邊的 pod 都是 backend（藍綠換叢集取代原地升版；入口切換在外部 LB／DNS，tkctl 不搬 workload 也不搬位址）；\`get\` 的 MESH 欄、\`describe\` 的 Mesh 段（peers、global service 兩邊 backend 數、入口位址）、\`verify\` 的 \`[mesh]\`；要兩邊同形態（都單主機、或都多主機且同驅動；bridge 還要同一組主機）、Cilium 差不超過一個 minor；這版之前建的叢集要重建才能接；單主機的 LoadBalancer 池改為 \`.201\`–\`.219\`（\`.200\` 給 clustermesh-apiserver）|
| 主機路由 | 主機到每個 worker 的 pod /24 直接指到該節點（\`cni/host-routes\`，\`cluster.yaml\` 記 \`pod_cidr\`；之前經 control-plane-1 轉送時 TCP 不通）|
| kubeconfig | 每個叢集的 kubeconfig 以叢集命名（context \`<名稱>\`），\`use cluster\` 合進 \`~/.kube/config\` 不覆蓋其他叢集，\`delete cluster\` 拿掉自己的項目 |
| 輸出 | 預設只印 \`[phase]\` 行與結果行；\`-v\`／\`--verbose\`（放任何位置）加回每道 \`$ command\` 行；\`--quiet\` 移除 |
| RuntimeClass | crun（CRI-O 內建）；gVisor $(v gvisor)（\`--gvisor\`，建叢集時裝進節點）|
| 監控與儲存 | metrics-server $(v metrics_server)、local-path-provisioner $(v local_path_provisioner) |
| 工具 | uv $(v uv)（Python 3.14 與相依由它安裝）、kubectl ${d}（install.sh 下載）|
EOM
