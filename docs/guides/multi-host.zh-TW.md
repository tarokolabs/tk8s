# 多主機叢集

[English](multi-host.md) | 繁體中文

`--multi-host` 把節點容器與 router 分散到同一個 L2 的多台主機上，目的是沒有任何一台主機是單點。

跑 `tkctl` 的機器是操作台，`cluster.yaml` 與 kubeconfig 在它上面；對其他主機的每一道指令都走 ssh，`-v` 印出來的是 `$ ssh tux@192.168.1.231 'sudo -n podman …'`，一樣可以手動重現。

叢集跑起來後不依賴操作台：每台主機的 unit 重開機自己起來。

## 需求

每台主機都符合[單主機的需求](../../README.zh-TW.md#需求)，另外：

- 所有主機在同一個 L2 網段。
- 跑 `tkctl` 的機器能以金鑰 ssh 到每台並 `sudo -n`；ssh 登入的使用者用 POSIX shell（bash、sh）且 rc 檔不印東西（tkctl 讀的是指令輸出）。
- LAN 上保留一些位址給叢集（`tkctl add iprange`，可以不連續）。
- 主機有 `arping` 探測較快，沒有就用 ping。
- 虛擬交換器放行容器自己的 MAC（Proxmox／KVM／實體機都可以）。不放行的（VMware、Hyper-V、OpenStack 預設）用 [`--network-driver bridge`](#交換器不放行其他-mac-時)，主機要有 `nft`。

## 登記主機，再建叢集

主機與一段 LAN 位址登記一次，之後建叢集時直接用：

```bash
tkctl add host a local                       # 這台機器；名稱自己取
tkctl add host b tux@192.168.1.231           # [使用者@]主機[:port]，或 ~/.ssh/config 的別名
tkctl add host c 192.168.1.232
tkctl add iprange 192.168.1.64-99           # 主機的 LAN 上讓叢集使用的位址
tkctl get hosts                              # 每台主機上有哪些叢集
tkctl get ipranges                          # 還剩幾個位址

tkctl create cluster demo --multi-host       # 用全部登記的主機
tkctl create cluster demo2 --hosts a,b       # 只用這幾台
```

- `add host` 當場檢查建叢集會需要的東西：ssh、免密碼 sudo、podman 等前置條件，以及是否和第一台在同一個 LAN。
- `local` 是操作台自己。ssh 的金鑰、ProxyJump 等由 `~/.ssh/config` 管，host key 要先手動 ssh 一次信任。
- 登記資料在操作台的 `/opt/taroko/hosts.yaml`。
- 叢集把自己用的主機與位址記在自己的 `cluster.yaml`，所以多登記一台主機不會改變既有叢集（叢集建立後不能加主機，要重建）。
- 主機上還有叢集時 `delete host` 會拒絕；刪除登記不會動到主機本身。
- 主機的使用順序就是登記的順序，或 `--hosts` 寫的順序。

## 位址

- `create` 從登記的位址裡，依序拿沒有叢集佔用、LAN 上也沒人回應的：router、節點等各需要的數量見下面的切法，夠的話多留 4 個給 `add node`（bridge 固定 6 個）。
- 中斷後重跑沿用原本的位址。
- `--ip-range` 可以改為自己指定這個叢集的位址；`-f` 的定義檔把 `spec.hosts` 與 `spec.network.range` 寫完整，不看登記資料。

位址池不論來自登記或 `--ip-range`，都是一段或多段 `A-B` 以逗號分隔，結尾可以只寫最後一組（`192.168.1.64-70,192.168.1.80-89`）。池要在主機的網段內（網段、閘道、每台主機的介面由各自的預設路由查出），preflight 會對整個池 ARP 探測，有人在用就拒絕。池依固定順序切：

1. router 的浮動位址，也就是節點的閘道。
2. `--routers 2` 時，兩台 router 各一個。
3. 操作台若是節點主機，一個 shim。
4. 每個節點一個。
5. 中間剩下的留給 `add node`。
6. 池的最後 6 個：倒數第 6 個保留給 Cluster Mesh（clustermesh-apiserver 的位址），最後 5 個是 LoadBalancer 池。

`--network-driver bridge` 的池切法不同，見[下面](#交換器不放行其他-mac-時)。

## 放置

control plane 從第一台主機輪流、worker 接著輪、router 從第一台輪；`-f` 裡每個節點群組可寫 `host:` 固定在某台（省略或 `auto` 就輪流），router 用 `network.router_hosts`。

三台 control plane 放兩台主機時總有一台持有多數，那台掉了 apiserver 就停，`plan` 與 preflight 會印警告（不拒絕）。

## 節點網路

節點網路是 Quadlet 的 macvlan network（預設），節點與 router 拿 LAN 的位址、固定的 MAC；router 仍是節點的預設閘道（它扮演 ToR），再轉給 LAN 的閘道。

macvlan 讓主機自己連不到它上面的容器，所以操作台若同時是節點主機，會多一個 `tk8s-<名稱>` shim 介面；其他主機不需要。

`--network-driver bridge`（`-f` 寫 `spec.network.driver`）給虛擬交換器不放行「不是這張網卡的 MAC」的環境，見[下面](#交換器不放行其他-mac-時)；建立後不能改。

## 跨主機的 `--apiserver-lb bgp`

`--apiserver-lb bgp` 跨主機時流量是非對稱的（去程經 router、回程由 control plane 直接回），主機之間的路徑不能有做狀態追蹤的東西：hypervisor 的防火牆（Proxmox 開著 firewall 時要在每台 node 設 `nf_conntrack_allow_invalid: 1`）、stateful switch 都會把回程之後的封包當成不合法丟掉，症狀是 ping 與握手都通、第一個資料封包就卡住。

`--apiserver-lb proxy` 是 haproxy 終結連線，流量對稱，沒有這個前提。

## 日常操作

- 每台主機各有一份 `cluster.yaml` 副本（`status.operator` 記著操作台）；在不是操作台的主機上 `get clusters` 會列出它並標 `managed from <操作台>`，其他動詞拒絕。
- `tkctl stop`／`start`、`delete cluster`、`add node`（`--host` 指定主機）、`delete node`、`verify`（多一段 `[hosts]`）都支援多主機；沒有 `cluster.yaml` 的 `delete cluster` 只清操作台這台。

## 不支援

`--gvisor`、`spec.network.nodes`／`router` 明寫、建立後增減主機、不在同一個 L2 的操作台；`tkctl pull images` 一次只對一台主機（create 的 images phase 會對每台做）。

## 交換器不放行其他 MAC 時

VMware 的 port group 預設拒絕 MAC address changes 與 Forged transmits，Hyper-V 沒開 MAC spoofing、OpenStack 開著 port security 也一樣：macvlan 容器自己的 MAC 出不了 VM 的網卡，而用這些平台的人通常改不了這個設定。

`--network-driver bridge` 讓 LAN 上只出現主機的 MAC：

| 平台 | 用哪個 |
|---|---|
| Proxmox、KVM／libvirt、實體機、放行 MAC 的 vSwitch | `macvlan`（預設） |
| VMware（沒開 MAC address changes／Forged transmits）、Hyper-V（沒開 MAC spoofing）、OpenStack（port security） | `--network-driver bridge` |
| 公有雲（連交換器沒分配的 IP 都擋） | 兩種都不行，preflight 會說；改用每台一個單主機叢集 |

### 節點網段

節點留在各主機自己的 podman bridge 後面，每台主機一個網段：主機 k（叢集清單的第 k 個）是 `172.(23+k).N.0/24`（主機 1 是 `172.24.N.0/24`，最多 8 台），bridge `.254` 是節點的預設閘道，router `.253`，節點自 `.1` 起。

主機之間靜態路由互通，節點流量不 NAT（tkctl 在每台主機放一張自己的 nftables table `tk8s-<名稱>`，在 netavark 的 masquerade 之前替叢集內的目的位址綁一個不改位址的 NAT；節點連外還是從主機位址出去）。

這裡主機就是 ToR；單主機與 macvlan 由 router 扮演的閘道角色，在 bridge 模式由主機承擔。

### LoadBalancer 位址

位址池只放 LAN 位址給 LoadBalancer 與 Cluster Mesh 用：恰好 6 個，第 1 個給 clustermesh-apiserver、後 5 個是 LoadBalancer 池（建叢集時 Ingress 的共用入口先拿走 1 個）。

每台有節點的主機替這 6 個位址回 ARP（逐一的 proxy ARP 項目，不開介面層級的 `proxy_arp`），把它們路由進自己的節點；Cilium 對送到任何節點的 LoadBalancer 流量都處理，所以 LAN 上任何機器不加路由就連得到。

多台主機都回答，客戶端快取其中一台，那台掛了等 ARP 快取逾時換另一台（lab 實測：客戶端的 ARP 指著被停掉的主機時，LoadBalancer 中斷約 46 秒後自己切到活著的主機，主機回來後 60 秒內節點全部 Ready）。

主機活著但節點壞了它仍會回答、既有連線切主機會斷，這是 bridge 模式的 HA 程度。

`externalTrafficPolicy: Local` 的 Service 在這裡會退化（打到沒有 endpoint 的主機就被丟），Gateway API 與 Ingress 不受影響（Envoy 在每個節點都有）。

### apiserver 入口

每台主機一個 router（`<名稱>-router-k`，haproxy）當自己節點的 apiserver 入口：主機掛掉只影響它自己的節點。

操作台的 kubeconfig 指向操作台所在主機的 router（操作台不是節點主機時指主機 1 的）；`describe` 的 `Router:` 段列出每台的位址，apiserver 憑證涵蓋全部。

### 路由 unit

每台主機兩個路由 unit：`<名稱>-underlay.service` 在容器之前跑（到其他主機網段的路由、proxy ARP、nftables table——NAT 的綁定在連線第一個封包就決定，所以 table 得先在），`<名稱>-routes.service` 在節點之後跑（每個節點的 pod /24、pod 與 service 網段、LoadBalancer 位址經本地節點）。

沒有節點的主機（放置空著或 `delete node` 刪空）仍有網段、router 與路由，但不回 ARP，LB 流量交給第一台有節點的主機。

### preflight 多查的項目

preflight 多查：每台有 `nft`（套件 `nftables`）、沒有既有路由蓋到主機網段（Docker 預設的位址池也在 172.17–31）、`rp_filter` 是 1 時提醒、forward chain 有 policy drop（firewalld、Docker）時提醒要放行哪些網段。

主機 1 替池的第一個位址回 ARP、主機 2 ping 它，LAN 不承載未分配的位址（公有雲）就拒絕。

主機用 systemd-networkd 時，tkctl 多寫一個自己的 `/etc/systemd/networkd.conf.d/90-tk8s.conf`（`ManageForeignRoutes=no`）並在第一次寫入時重啟 networkd：networkd 預設會在重新設定介面時（`networkctl reload`、`netplan apply`）刪掉不是它設的路由，而 bridge 模式的主機路由就在 LAN 介面上（lab 實測被刷掉過一次，叢集的 etcd 立刻失去多數）。

### bridge 不支援的

`--apiserver-lb bgp`（anycast VIP 的封包會在 router 與替它轉送的主機之間繞圈）、`--routers 2`（每台已各有一個）、超過 8 台主機；Cluster Mesh 只能接同為 bridge 且主機集合相同的叢集。

為什麼這樣設計，見[多主機的設計](../explanation/multi-host.zh-TW.md)。
