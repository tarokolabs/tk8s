# 架構

[English](architecture.md) | 繁體中文

tk8s 在一台（或同一個 L2 上的多台）Linux 主機上以 podman 容器作為節點建立 Kubernetes 叢集。這一頁說明它的組成與設計理由；用法從 [README](../../README.zh-TW.md) 開始。

## 兩層

| 層 | 負責 | 學員看到什麼 |
|---|---|---|
| `tkctl`（`src/tk8s/`） | 把旗標展開成 `cluster.yaml`，再逐個 phase 執行：網段分配、產生 unit、`kubeadm init` 與 `join`、cilium、addons、日常操作 | `--list-phases` 是流程；執行時每個 phase 一行，加 `-v` 每道指令一行 `$ …`，可以逐行重現 |
| Podman Quadlet | 每個節點一個 systemd 服務，一個叢集一個 target；主機重新開機後叢集自動啟動 | `systemctl status <叢集>.target` |

## phase

每個 phase 是 `Phase(name, summary, done, run, children)`：一行說明、`done()` 檢查主機判斷是否已完成、`run()` 執行。`Runner` 依序走過一棵樹，`done()` 為真就印 `already done` 跳過，所以中斷後再執行同一個指令，已完成的跳過、未完成的接著做。`create cluster` 完成的 phase 連同時間記入 `cluster.yaml` 的 `status`，`tkctl describe cluster` 的 `Status:` 列出來並指出下一步。

步驟的切法仿照 kubeadm 的 phase：preflight、plan、images、units、nodes、kubeadm（render、frr、init、kubeconfig、join）、cni、addons。

- `--phase P` 只執行一個 phase 或一棵子樹（`kubeadm`、`kubeadm/init`，只寫 `init` 也行）；`--skip-phases a,b` 跳過幾個。
- `--dry-run` 換成一個只印不做的 host，只執行 plan、units 與 kubeadm/render：印出解析後的 `cluster.yaml` 與會寫入主機的每個檔。
- `delete cluster`、`delete node` 的 phase 也是同一套，只是 `done()` 的意思是「該資源已不存在」；`get`、`describe`、`verify` 不寫 `status`。
- `add node` 沒有 `--phase`：它的 phase 是 create 的子集加 join，新增中斷後用 `tkctl join node` 完成後續步驟。
- 有跳過任何 phase 的叢集不標 Ready：`get clusters` 顯示 Creating，節點動詞會拒絕，再執行同一個 `create` 把跳過的做完才算完成。`--skip-phases cni,addons` 因此可以當「只到 kubeadm、CNI 自己裝」的練習環境，裝好 CNI 後叢集仍停在 Creating，這是刻意的。
- create 失敗或按 Ctrl-C 時，`Runner.failed_at` 記著停在哪個 phase，最後一行印出它和「重跑同一個指令會從那裡接著做」。重跑也一樣會失敗的不印：preflight、plan、dry run，以及跑完卻仍未完成的 phase（`NotDone`，那是 bug）。等待逾時是 `WaitTimeout`，印自己的提示（含 `TK_WAIT_SCALE`）。

### 等待與重試

- 等待一律走 `phases.py` 的 `wait_for`／`rounds_for`／`scaled`，上限寫成秒數，再乘 `TK_WAIT_SCALE`（預設 1）；逾時訊息的時間從實際上限算出來，不寫死。新的等待不要自己寫迴圈次數。
- `apiretry.py` 仿照 apimachinery 的 `wait.Backoff`（2、4、8、16 秒，加一點 jitter，共五次），只在 `create` 時重試 apiserver 的暫時性錯誤。只認 `TRANSIENT` 裡的已知訊息，而且只看輸出的最後一行，所以 manifest 寫錯、物件不存在會立刻失敗。`verify`、`describe` 等動詞不重試。

## 程式碼怎麼讀

```
src/tk8s/
  cli.py args.py verbs.py   # 參數解析、旗標驗證、每個動詞一個 cmd_*
  phases.py                 # Phase、Runner、Context、等待上限（wait_for、TK_WAIT_SCALE）
  apiretry.py               # create 期間 apiserver 暫時性錯誤的退避重試
  host.py                   # 執行指令與寫檔的唯一入口；DryRunHost 只印、FakeHost 給測試
  hosts.py registry.py      # 多主機：怎麼連到每台、讀它的 LAN；tkctl add host 與 add iprange 的登記
  podman.py                 # 問 podman 物件在不在、在節點容器裡跑指令：全 repo 只有這裡拼這些 argv
  model.py                  # cluster.yaml 的型別（pydantic，frozen，extra=forbid）
  paths.py versions.py      # 路徑與 versions.yaml
  datatree.py               # 建資料根目錄、檢查擁有者
  render.py                 # 填 templates/
  create/                   # create cluster 的 phase，一個 phase 一檔，__init__ 排順序；
                            # router.py 跟 router 說話、router_config.py 產 tkctl.boot 的區塊、router_state.py 讀容器與 VRRP 狀態
  node/                     # add.py、delete.py 一個動詞一檔，common.py 是兩者共用的函式
  mesh/                     # connect 與 disconnect
  lifecycle.py              # get、describe、stop、start、use
  describe_router.py describe_mesh.py  # describe 的 Router: 與 Mesh: 段
  kubeconfig.py             # 合進 ~/.kube/config 與從裡面移除
  delete.py                 # delete cluster
  images.py                 # 共用 image store
  verify/                   # verify cluster 的檢查，一個檢查一個函式，一個 [section] 一檔
templates/                  # 寫到主機上的檔，與實際內容只差 $變數
```

`create/` 的 phase 樹最大，一個檔案放不下，所以是一個目錄：`src/tk8s/create/<phase>.py` 從上讀到下就是那個 phase 的步驟，一個函式一步。`node/` 用同一個理由：add 與 join 重用 `create/` 的 units、kubeadm、nodes、addons 對單一節點重做建叢集的步驟，delete node 重用 `delete.py` 移除容器、volume 與 unit。

phase 是函式與 tuple，沒有 plugin 註冊、沒有 dispatch table；唯一的 class 階層是 `Host` 與它的 dry-run、ssh、測試版本。

## 網段

網段自動分配，每個叢集分配一個索引 N，彼此不重疊：

| 網段 | 範圍 | 固定位址 |
|---|---|---|
| 節點 | `172.22.N.0/24` | router `.253`（節點的預設閘道，`spec.network.router` 可改）、主機 bridge `.254`（router 的上游）、Cluster Mesh 的 apiserver `.200`、LoadBalancer 池 `.201`–`.219` |
| pod | `10.244.(8N).0/21` | |
| service | `10.98.N.0/24` | |

要自行指定就寫在 `spec.network`；與既有叢集重疊會被拒絕，`--allow-overlap` 允許。

### 主機到叢集的路由

`<名稱>-routes.service`：service 網段與整個 pod /21 經 control-plane-1，另外每個其他節點的 pod /24 直接指到那個節點（`cni/host-routes` 在節點 Ready 後讀 `spec.podCIDR` 記進 cluster.yaml 的 `pod_cidr`，`add node`／`delete node` 跟著更新）。

後者是因為 control-plane-1 的 Cilium 走 BPF host routing（netkit 必須），不會把 TCP 轉送給別的節點上的 pod：主機直接打 worker 上的 pod、以及兩個單主機叢集之間的 pod 流量（Cluster Mesh 的回程經主機）都靠這些 /24。

### 節點的預設路由

節點的預設路由指向 router，不是主機的 bridge：`.network` 設 `no_default_route=true`（netavark 2 只收 true/false，1.x 兩種都收）並以 `--route 0.0.0.0/0,<router>` 發給每個容器。

router 自己也會拿到那條指向自己的路由，而且 zebra 把它當 kernel route 壓過 VyOS 的 static default。所以 `router/scripts/vyos-postconfig-bootup.script` 做三件事：

- 開機時把這條路由刪掉，之後 zebra 才裝上指向 `.254` 的那條。
- 容器停止時 netavark 會再刪一次同一條路由，找不到就讓 unit 以失敗收場；所以腳本登記一個 transient unit，在關機時把它放回去。
- 關掉 router 的 ICMP redirect。主機 bridge 和節點在同一條 link 上，否則 router 轉送每個封包都會叫節點直接走 `.254`。

### MTU

節點與 router 用同一個 MTU，記在 `cluster.yaml` 的 `spec.network.mtu`：`plan` 讀主機預設路由那張網卡的 MTU（multi-host 取各主機 LAN 網卡中最小的；`--dry-run` 不問主機，假設 1500），`.network` 寫成 `mtu=`，`tkctl.boot` 寫進 router 的 `ethernet eth0`；定義檔可以自己指定。

兩邊都要寫：netavark 會讓沒指定 MTU 的網路沿用主機網卡的（jumbo frame 就是 9000），VyOS 卻把沒指定的 `eth0` 設成 1500。proxy 模式的連線終止在 router 上，看不出差別；bgp 模式的 router 只轉送，主機與 control plane 協商出 8960 的 MSS，超過 1500 的封包到 router 就被丟掉，TLS 的 ClientHello 送不到 apiserver（[#124](https://github.com/tarokolabs/tk8s/issues/124)）。

接續中斷的 create 沿用 `cluster.yaml` 記的值，因為 podman 不會改既有網路的 MTU；這之前建的叢集 `cluster.yaml` 沒有 `mtu`，檔案照舊產生，要刪除重建才會套用。

## 狀態目錄與 unit

每個檔案的位置見[主機上的檔案](../reference/files.zh-TW.md)。第一次建立 `/opt/taroko` 需要 sudo，之後歸使用者擁有。

節點容器由 Quadlet 管理，每次啟停會重建；節點必須保留的 `/var`、`/etc`、`/usr/local/bin` 放在每節點的 named volume（`<節點>-var`、`-etc`、`-usr-local-bin`），`delete` 會一併移除。

`cluster.yaml` 的 `status` 區塊（`phase: Creating|Ready`、`completed:` 每個 phase 的完成時間、`tk8s:` 建立時的 tk8s 版本）由 tkctl 寫，`-f` 的檔不能有。沒有 `status` 的 `cluster.yaml`（v2026.10.7 之前建的叢集）tkctl 不再讀 `.create-complete` 標記來判 Ready：`get clusters` 列為 Creating，`create` 拒絕把它當成中斷的建立來續跑（續跑會依今天的旗標重算拓樸並覆寫檔案）；請刪除後重建。

## 節點看到的規格

`--cpus`／`--memory` 只會進 podman 的 cgroup，kubelet 不看 cgroup：它內建的 cAdvisor 從 `/proc/meminfo` 的 `MemTotal` 算記憶體、數 `/sys/devices/system/node/node*/cpu[0-9]*` 有幾個目錄算 CPU，兩條路在容器裡看到的都是主機。

少了修正，節點會回報整台主機的 capacity，排程器照那個數字塞 pod，kubepods.slice 的 memory.max 被設成主機值，pod 加總撞到的是容器 cgroup 的 kernel OOM，`evictionHard` 以主機容量計算永遠不會先出手。上游沒有要修（cadvisor PR #2699 被拒、kubernetes #120832 not-planned、kind #877 凍結）。

tkctl 用每節點一份、依 cluster.yaml 產生的檔案處理，放在 `nodes/<節點>/`，由節點的 Quadlet unit bind mount 進去：

- **`meminfo`** 蓋在 `/proc/meminfo` 上，只有 `MemTotal`（節點的記憶體）與 `SwapTotal: 0` 兩行，cAdvisor 只讀這兩行。capacity 的記憶體因此等於 `memory`。
- **`sys-cpu-<N>/`** 蓋在 `/sys/devices/system/cpu` 上，**`sys-node/`** 蓋在 `/sys/devices/system/node` 上：前者有 `cpu0`…`cpu<N-1>` 幾個沒有 `topology` 的目錄，後者沒有任何 `node*`。cAdvisor 找不到 NUMA node 就改數 cpu 目錄，讀不到 topology 就回報「N 顆、沒有編號」，capacity 的 CPU 因此等於 `cpu`。**不能給編號**：kubelet（CPU manager 為 `none`）每次啟動都把它知道的編號寫進 `kubepods.slice` 的 cpuset，假的 `cpu0`、`cpu1` 若帶 topology，同一台主機上所有節點、所有叢集的 pod 就全擠在那兩顆；事後再改回來，kubelet 一重啟又會寫回去。用量由 podman 的 `--cpus` 限制，跑在哪一顆不管。目錄名帶數量，續跑時改了 `cpu` 就掛另一個目錄，不會多算到舊的。
- **`kubepods-cpus.conf`** 掛到 `/etc/systemd/system/kubepods.slice.d/`，內容是 `AllowedCPUs=0-8191`。沒有編號時 kubelet 不設 cpuset，systemd 也就不替 kubepods 開 cpuset controller，每次開機 kubelet 第一次啟動都會因 `missing controllers: cpuset` 失敗、10 秒後才重來。寫一個比任何主機都大的範圍只為了打開 controller：核心不收超出主機的範圍，等於不限制，節點的 journal 會留幾行 `Failed to set 'cpuset.cpus'`，可以忽略。
- **`kubelet-reserved.conf`** 掛到 `/etc/kubernetes/kubelet.conf.d/`，kubelet 用 `--config-dir` 把它疊在 kubeadm 產生的 `/var/lib/kubelet/config.yaml` 之上。內容只有 `kubeReserved: cpu 500m、memory 512Mi`。kubelet 自己把 kubepods.slice 的 memory.max 設成 capacity − 512Mi，並把 `evictionHard` 的 `memory.available: 500Mi` 複製成看 kubepods cgroup 的 `allocatableMemory.available` 訊號，所以 pod 吃到快滿時先被驅逐，不等 kernel OOM。沒有 systemReserved：capacity 已經是節點規格，再扣「主機減節點」會讓保留量大於 capacity，kubelet 拒絕啟動。
- **`kubelet-config-dir.conf`** 是加上 `--config-dir` 旗標的 systemd drop-in（`/etc/systemd/system/kubelet.service.d/20-tk8s-config-dir.conf`）。它用掛的，不放在 image 裡：放 image 的話，舊叢集上 `add node` 的新節點會拿到指向不存在目錄的旗標而起不來，而且 `node:v<版本>` 這個 tag 會浮動，主機上是哪一版 image 無從得知。

結果就是 `kubectl describe node` 長得和一台同規格的 VM 一樣：capacity 2／4Gi、allocatable 1500m／3084Mi。`verify` 的 `node sizes` 同時比 capacity 與 allocatable：哪一層沒掛上（例如有人手改了 unit）都會露餡；`node cpus` 比 kubepods 與節點可用的 CPU，pod 被綁住就會失敗。

幾個看得到的現象：

- 節點內 `nproc` 與 `/proc/cpuinfo` 仍是主機核數：那些路徑太多東西在讀，不蓋。
- `free` 的 total 是節點規格、used 等於 total、available 0，因為假檔只有 MemTotal。看資源用 `kubectl top node` 或 cgroup 檔。
- eviction manager 每 10 秒看一次。pod 每秒長好幾百 MiB 時，500Mi 的門檻幾秒就被衝過，仍是 kernel OOM 殺 pod。

這版之前建的叢集（cluster.yaml 的 `status` 沒有 `node_capacity: true`）完全不受影響：units phase 對它們產生的 unit 和以前一樣，`add node`、`delete node`、`start` 都不會動它們，`verify` 的 `node sizes` 印 SKIP。要新行為就重建。

## router 與 apiserver 的入口

每個叢集有一個 VyOS 容器跟節點一起啟停：`<名稱>-router`，位址 `.253`。它是節點的預設閘道（連外流量經它轉給主機 bridge `.254`），也是 apiserver 的負載平衡：`load-balancing haproxy` 在 6443 接連線，對 `cluster.yaml` 裡的每一台 control plane 做 TCP 檢查、round-robin、TLS passthrough。

`controlPlaneEndpoint` 與憑證都是 `api.<名稱>.k8s:6443`：每個節點把這個名字指到 `.253`（kubelet、Cilium 都走它），主機的 kubeconfig 直接寫 `.253`。這是 kubeadm 文件所畫的 HA 拓樸：一個 load balancer 在 control plane 前面，所有客戶端都連它。

### 套用設定

tkctl 渲染的是 `tkctl.boot`；VyOS 開機前的 `vyos-preconfig-bootup.script` 把它複製成 `config.boot` 並補上 VyOS 自己產生的版本註腳，沒有這行 VyOS 會對檔案跑一輪 migration（加區塊、改寫檔案）。

新增或刪除 control plane 時 tkctl 重新產生 `tkctl.boot`，以 `vbash` 做同一件事再 `load`、`commit`，VyOS 套用差異，既有連線不中斷（也因此 backend 轉 DOWN 時既有連線不會像 HAProxy 的 `shutdown-sessions` 那樣被切斷，要等 client 自己發現）。

VyOS 的 `commit` 結束碼不可靠（沒有變更回 1、失敗反而回 0），所以 tkctl 等到 `show haproxy` 列出的 backend 正好是 cluster.yaml 的 control plane 才算完成，node add/delete 重跑時也以此判斷 router 是否已更新。

刪除 control plane 時，`kubeadm reset` 讓那台的 apiserver 消失後 router 還會把新連線送過去幾秒（haproxy 的 check 約 6 秒才標 DOWN；bgp 模式要等 health timer 撤回），所以 `delete node` 先等 router 不再列它（`show haproxy` 的 backend 離開 UP，或 VIP 路由的 next hop 少了它），再 `kubectl delete node`。

`sudo podman exec -it <名稱>-router vbash` 進去就是 VyOS 的 CLI：`show configuration`、`show haproxy`、`show ip route`。

### 為什麼是 TCP 檢查

VyOS 的 haproxy 整合沒有 `check-ssl`，設 `ssl` 會把流量也包進 TLS、破壞 passthrough，`http-check` 又只能明文，所以打 `/readyz` 的健康檢查做不到。應用層的健康檢查本來就是負載平衡器而不是 router 的功能，雲端給 apiserver 的 NLB 也是 TCP 檢查。

代價是 apiserver 起來但還沒 ready 的那幾秒流量仍會送過去，client 的重試會蓋掉；CP 停掉約 6 秒才標 DOWN。

### 跟 VIP 的差別

沒有 ARP、沒有 lease、沒有 static pod。單 control plane 的叢集也走同一條路，所以 `verify` 的 `[router]` 每個叢集都會檢查。pod 內不需要也無法解析 `api.<名稱>.k8s`（叢集內的 CoreDNS 擁有這個網域）：pod 走 `kubernetes` Service 的 ClusterIP。

### bgp 模式（`--apiserver-lb bgp`）

同一個 VyOS 容器，換一份 `tkctl.boot`：沒有 haproxy，`protocols bgp`（AS 65000，每台 control plane 一個 eBGP neighbor，AS 65001，`maximum-paths ebgp 8`）加 `protocols bfd`（300 ms × 3）。

`api.<名稱>.k8s` 解析到 VIP `172.23.N.1`，刻意放在另一個 /16：在節點網段裡的位址節點會直接 ARP，就看不到路由。主機的 `<名稱>-routes.service` 多一條 `VIP/32 via .253`，kubeconfig 直接寫 VIP。

**宣告。** 每台 control plane 裡跑 node image 內建的 FRR（`kubeadm/frr` 寫 `/etc/frr/frr.conf`、`/etc/tk8s/vip`，啟用 `frr.service` 與 `tk8s-apiserver-health.timer`）。`/etc/frr/frr.conf` 由 tkctl 從 `templates/node/frr.conf` 算出來，每次 `kubeadm/frr` 都比對整份內容、不同就重寫，所以在節點裡手改會在下一次 create、add node 或 join node 時被蓋回去。

timer 每秒打本機 `/readyz`：連續 3 次 ok 才把 VIP 放到 `lo`，連續 2 次不是 ok 才拿掉，一次慢回應或 refused 不動它（每次變動都會讓 router 的 ECMP 重算 hash）；探測失敗、撤回、宣告都寫進節點的 journal（`journalctl -u tk8s-apiserver-health`），級距夠不夠寬看那裡。

FRR 的 `redistribute connected route-map vip-only` 加 `neighbor … route-map vip-only out` 只宣告那個 /32，所以宣告與撤回就是 `ip addr show lo` 的一個位址。router 對所有宣告中的 control plane 做 ECMP（`show ip route 172.23.N.1`），每台 control plane 連 VIP 連到的是自己（lo 的本機路由優先，anycast 的正常行為）。

**收斂。** 不同的故障，收斂方式不同：

- apiserver 掛但節點活著：timer 連續兩次探測失敗後撤回，約 2 秒（探測掛住不回應時約 3 秒）。
- 整台 control plane 無聲消失：BFD 約 1 秒判定鄰居死亡（只靠 BGP timers 3/9 要 9 秒）。
- `podman stop` 這種優雅停止：FRR 送 cease，0.3 秒撤回。

憑證 SAN 同時含 `.253` 與 VIP。`verify` 的 `[router]` 在這個模式檢查每台已加入的 control plane Established、ECMP 的 next hop 數（也就是正在宣告 VIP 的 control plane 數）等於已加入的 control plane 數、BFD 全 up。

router 另有一條 `reject` 的 static route 指向 VIP（distance 254，BGP 的 20 會壓過它）：沒有任何 control plane 宣告時，client 立刻收到 unreachable，而不是封包在 router 與主機之間繞到 TTL 耗盡。

**ECMP 固有的代價。** control plane 加入、離開或撤回時 next hop 群組重算 hash，既有連到 VIP 的連線有一部分會被送到另一台、收到 RST 重連；kubectl 與各元件的 client 會自己重連，但 bgp 模式不像 proxy 模式那樣保證既有連線不受影響。

### 兩台 router（`--routers 2`）

`spec.network.routers: 2`（旗標 `--routers 2`，`--preset ha` 也是）把 router 變成兩台：`<名稱>-router-1`（`.251`，VRRP priority 200）與 `<名稱>-router-2`（`.252`，priority 100），各自一個 Quadlet 與狀態目錄（`router-1/`、`router-2/`），同一份 `tkctl.boot` 樣板只差自己的位址、host-name 與 VRRP 區塊。

`.253` 不再是哪一台的位址，而是 VyOS `high-availability vrrp group tk8s` 的浮動位址（vrid 10、advertise-interval 用預設 1 秒、multicast），所以節點的閘道、`api.<名稱>.k8s` 的解析、主機到 VIP 的路由在一台或兩台時完全相同；`cluster.yaml` 一律寫 `routers:`（單 router 是 `routers: 1`）。

兩種模式都支援：

- **proxy**：兩台各自一份完整的 haproxy 設定（server 清單相同，綁 0.0.0.0:6443），誰持有 `.253` 誰在服務，切換時既有連線斷一次、client 重連。
- **bgp**：每台 control plane 的 `frr.conf` 對兩台 router 各一個 neighbor 與 BFD peer，兩台各自學到 VIP 的 ECMP，router 之間不需要 iBGP。主機的 `VIP/32 via .253` 走浮動位址，所以 VIP 的可用性也受 VRRP 的切換時間限制。

**切換時間**，以 100 ms 的 ping 實測：

| 事件 | 主機 → VIP | 節點 → 外網 |
|---|---|---|
| `systemctl stop`：keepalived 離開前宣告讓位，BACKUP 立刻接手 | 掉 0 個 | 掉 2 個 |
| 被強殺（`podman stop -t 0`、程序崩潰）：BACKUP 等 3 次沒收到心跳才接手，約 3.3 秒 | 掉 33 個 | 掉 33 個 |

VyOS 的 `advertise-interval` 只收整數秒（1–255），1 秒 × 3 就是這個地板；對比之下 bgp 模式的 VIP 撤回在 1 秒內。

preempt 開著：router-1 回來就搶回 MASTER，但帶 `preempt-delay 10`。剛開機的 router-1 若立刻拿回 `.253`，它的 BGP 還要幾秒才學到 VIP，這段時間 host→VIP 只會撞到 `reject` 那條；延遲讓 BGP 先收斂再接手。實測 `systemctl start` 後 VyOS 約 17 秒開完、先是 BACKUP，再過十幾秒成為 MASTER（交接那一拍兩台會短暫都顯示 BACKUP），從 start 起 60 秒 host→VIP 0 掉包。停掉 BACKUP 那台什麼都不會發生。

其他數字：`--preset ha`（8 個容器）建叢集 3 分 31 秒；add control plane 71 秒、delete 24 秒（兩台 router 都重載）；`tkctl stop`／`start` 回來 33 秒。

**停一台。** Quadlet 的 unit 有 `Restart=always`，`podman stop <名稱>-router-1` 幾秒後 systemd 就把它拉回來；要讓它停著是 `sudo systemctl stop <名稱>-router-1.service`，回來是 `systemctl start`（`describe` 的 `stop:` 行寫的就是這個）。

一台停著時 `add node`／`delete node` 只重載跑著的那台（`podman container inspect` 說不在跑的跳過，並印一行說它開機時會拿到新的 `tkctl.boot`：開機腳本每次都把 `tkctl.boot` 蓋成 `config.boot`）；兩台都不在跑才失敗。delete control plane 等每一台跑著的 router 都不再送連線給它。

`verify` 的 `[router]` 每台一行，另加一行 VRRP：剛好一台 MASTER、一台 BACKUP，誰是 MASTER 不管；停著的那台就是 FAIL。create 的 `nodes/up` 與 `kubeadm/init` 仍等兩台都好。

## 多主機

多主機叢集用同樣的 node image、Quadlet、kubeadm、Cilium 與 VyOS，變的是每個容器在哪台主機、節點怎麼接上網路：見[多主機的設計](multi-host.zh-TW.md)。

## Ingress 與 Hubble UI

兩者都是 cni 階段 `cilium install` 的 `--set`，沒有新 phase、沒有旗標、沒有 `cluster.yaml` 欄位。

**Ingress**：`ingressController.enabled=true`、`default=true`（IngressClass `cilium` 標成預設，教材的 `Ingress` 不用寫 `ingressClassName`）、`loadbalancerMode=shared`（全叢集一個 `kube-system/cilium-ingress` LoadBalancer Service，所有 Ingress 共用那個位址；`dedicated` 每個 Ingress 一個位址，bridge 驅動的 5 個撐不住）。

- 這個 Service 的 `externalTrafficPolicy` 留 chart 預設的 `Cluster`：它的 EndpointSlice 只有一個假 endpoint（192.192.192.192），設成 `Local` 時沒有任何節點算「有本地 endpoint」，L2 announcer 就不宣告它的位址（lab 實測：位址配到了、ARP 沒人回）。Gateway 的 Service 處境相同（operator 只在有 TCPRoute 時才把後端 pod IP 鏡射進去），所以 Gateway API 的 Service 也用 `Cluster`：tkctl 設 `gatewayAPI.externalTrafficPolicy=Cluster`。設 `Local` 時，只有 HTTP 路由的 Gateway 拿得到位址卻從不被宣告；verify 現在會在掛上 TCPRoute 之前，先確認有節點持有它的 L2 lease。
- 資料面就是 Gateway API 用的 `cilium-envoy` DaemonSet，沒有新 image；流量進到哪個節點就交給那個節點自己的 Envoy（`cilium-dbg service list` 看到的後端是 `127.0.0.1:<proxy port>`），不跨節點、不 SNAT，客戶端 IP 一樣看得到。
- 代價是 `default-pool` 在 cni 階段就被拿走 1 個位址（單主機 `.201`–`.219` 剩 18，bridge 的 5 個剩 4）。

**Hubble**：agent 端本來就開著（每個 cilium agent 收自己節點的 flow），`hubble.relay.enabled=true`、`hubble.ui.enabled=true` 補上 relay 與 UI 兩個 Deployment，relay↔agent 的 mTLS 憑證由 helm 產生（離線可用）。UI 只開 ClusterIP，不占 LoadBalancer 位址，`cilium hubble ui` port-forward 到 `localhost:12000`。三個 image（hubble-relay、hubble-ui、hubble-ui-backend）由 `images.py` 的 `cilium install --dry-run` 帶同樣兩條 `--set` 列出來，`tkctl pull images` 收進 store，離線建叢集才不會在 `cilium status --wait` 卡住。

`verify` 的 `[ingress]` 用 Gateway 檢查建的 echo 後端套一份不寫 class 的 Ingress，等 status 出現共用位址後從主機 curl；`[hubble]` 等兩個 Deployment Available，再從任一 agent 的 `hubble status` 讀 `Current/Max Flows`（有千分位逗號）判斷 > 0。`describe` 的 Addons 段多 `ingress`（位址，或 `pending`／`not installed`）與 `hubble-ui` 兩行。

## 自帶 Cilium 設定

`spec.cilium_values`（`--cilium-set` 疊在上面，同 key 旗標勝）是使用者自己的 Helm 值，型別照 YAML 保留（str／int／bool，不收 float）。`create/cilium_values.py` 是唯一的邏輯所在：

- `set_args` 把它們排序後接在 `tkctl_settings` 之後：bool／int 走 `--set`、字串走 `--set-string` 保字面、`{a,b}` 原樣當 list，字串裡的 `\` 與 `,` 跳脫。
- `rejected` 用 `PROTECTED` 清單（結尾 `.` 是前綴、其餘精確，另外擋「祖先 key」如整個 `hubble`）在 plan 的 `validate` 擋掉 tkctl 自己的 key。`tests/test_cni.py` 釘住 `tkctl_settings` 的每個 key 都在清單裡。
- 同一組 `--set` 也進 `images.py` 的 `cilium install --dry-run`，所以會多 image 的值在 create 的 images 階段就列出來（`tkctl pull images` 沒有叢集，帶不到）。
- resume 時 `cluster.yaml` 的值與定義檔不同會被 plan 拒絕：cni 階段只在沒做完時重跑，改值不是每個叢集都會套到。
- `describe` 在 `Kubernetes:` 行後列出它們，字串加引號，分得出 `"true"` 與 `true`。

cilium-cli 的 `--set` 整個透傳給 Helm（VM 實測，不先按逗號切）；chart 的 schema 沒有 `additionalProperties: false`，拼錯的 key 不會報錯。

## 自帶 kubeadm 設定

`spec.kubeadm_config`（`--kubeadm-config FILE` 以同一套規則合併在上面）是使用者自己的 InitConfiguration、ClusterConfiguration、KubeletConfiguration 欄位，以 kind 為鍵。`create/kubeadm_config.py` 是唯一的邏輯所在：

- `render` 先照樣板產生 init 設定，`apply` 再把使用者的欄位合併進去；沒有自帶設定時，檔案一個字都不變。map 逐層合併；各元件的 `extraArgs`、`extraEnvs`、`extraVolumes` 以 `name` 對應，`certSANs` 是附加，其他 list 整個取代。
- `rejected` 用 `PROTECTED`、`PROTECTED_NAMES`、`PROTECTED_MOUNTS` 在 plan 擋掉 tkctl 自己的欄位（叢集、`verify` 或其他 phase 依賴它們），`STRUCTURE` 擋掉型別不對、會把 tkctl 的值整段清掉的寫法（例如 `apiServer: null`）。
- `JoinConfiguration` 不收。join 的節點從 `kubeadm-config`、`kubelet-config` 兩個 ConfigMap 拿到 ClusterConfiguration 與 KubeletConfiguration；InitConfiguration 只影響第一台 control plane。
- `kubeadm init` 之前在節點裡跑 `kubeadm config validate`，拼錯的欄位在這裡停下；續跑一個做到一半的 init 時不再驗。
- init 只讀一次設定，所以 resume 時設定不同會被 plan 拒絕。

tkctl 自己的 init 設定把 `kubernetesAPICall`、`etcdAPICall` 兩個 timeouts 放寬到 5 分鐘，使用者可以覆蓋。

## Cluster Mesh

`tkctl connect cluster` 用的是 Cilium Cluster Mesh，建叢集時就備好兩件事：

- cilium 裝的時候帶 `cluster.name=<名稱>`、`cluster.id=<index + 1>`（Cilium 要 1–255，tk8s 的 index 從 0 起）、`ipv4NativeRoutingCIDR=10.244.0.0/16`。前兩個事後改要重啟全部 workload，所以這版之前建的叢集沒有 `status.cluster_id`，`connect` 拒絕並要求重建。第三個是 native routing 下 Cluster Mesh 的要求：涵蓋所有叢集的 pod 網段，`bpf.masquerade` 才不會把跨叢集的 pod 流量 SNAT 成節點位址。cni phase 把 `cluster_id` 與裝的 Cilium 版本記進 `status`。
- 兩個 LB-IPAM 池，由 tkctl 依 cluster.yaml 生成（`manifests/cilium-lb.yaml` 只剩 L2 policy）：`default-pool` 是 `lb_range`，selector 排除名為 `clustermesh-apiserver` 的 Service；`mesh-pool` 只有 `network.mesh` 那一個位址，selector 只配 `kube-system/clustermesh-apiserver`。位址在 plan 就切好（單主機 `.200`，多主機池尾端倒數第 6 個），`cilium clustermesh enable` 建出 Service 時自動拿到，不用事後 patch。

`connect` 的步驟：

1. 核對：都是 Running、有 cluster_id、同形態、id 不同、Cilium 差 ≤ 1 minor。
2. 每個叢集 `cilium clustermesh enable --service-type LoadBalancer`，等 Service 拿到保留位址。
3. 一次 `cilium clustermesh connect --connection-mode mesh --allow-mismatching-ca`：每個叢集保留自己的 CA，對方的加進信任清單。`KUBECONFIG` 以冒號串起每個叢集的檔，context 名就是叢集名。
4. 每個叢集 `clustermesh status --wait`。
5. 兩兩探測：control-plane-1 容器 ping 對面的，短命 busybox pod 以 HTTP 打對面 coredns 的 `8181/ready`（pod 沒有 NET_RAW）。
6. `status.mesh` 記在每個叢集，多主機的副本一起。

接進已有 mesh 的叢集會把它跟每個成員都接上，mesh 永遠是完全圖。

`disconnect` 跑 `cilium clustermesh disconnect`、兩邊拿掉記錄；對面的 cluster.yaml 已經不在時，改從這邊的 `cilium-clustermesh` secret 刪掉它的 key。`delete cluster` 的第一個 phase `mesh` 先對每個 peer 做這件事，連不上的 peer 只在這邊忘掉並警告。

### 為什麼單主機與多主機不能互接

單主機的節點在主機 bridge 後面，出 LAN 被 podman 的 NAT 換成主機位址，LAN 上的節點也沒有路由回到 bridge 網段，而 Cluster Mesh 要節點位址原樣互通、pod 對 pod 不 SNAT；同一台主機上的 macvlan 節點與主機 bridge 又是隔開的。

### 為什麼不搬 LoadBalancer 位址

Cilium 與 K8s 都沒有「把一個 LB 位址從這個叢集搬到那個叢集」的機制，要做得自己發明一層（L2 宣告的 selector、每位址一個池、GitOps 會還原的 label），而 Cilium 縮小一個池會讓池裡所有 Service 重配位址（cilium/cilium#40358）。入口位址本來就該由外部 LB 或 DNS 指，所以每個叢集各有自己的入口，切換在外面做。

## 主機的 sysctl

前置檢查會把主機的 `net.bridge.bridge-nf-call-iptables` 設為 0 並寫入 `/etc/sysctl.d/90-tk8s.conf`：節點之間的橋接流量不經主機 iptables，否則裝了 Docker 的主機（FORWARD 預設 DROP）會擋掉 pod 到其他節點的流量。

`net.ipv4.ip_forward` 也在同一個檔設為 1：節點的網路命名空間建立時複製主機的這個值，未啟用時 kubeadm 的 preflight 會在節點裡失敗。

## sudo 用在哪

只用在必要處：`podman` 與 `systemctl`（節點是系統層級的 Quadlet unit）、寫 `/etc` 的 unit 與 sysctl 檔、寫 `/usr/local/bin`、第一次建立 `/opt/taroko`、刪叢集時移除節點以 root 寫下的資料。加 `-v` 時每一道都以 `$ sudo -n …` 印出。
