# 多主機的設計

[English](multi-host.md) | 繁體中文

`spec.hosts`（旗標 `--multi-host` 或 `--hosts`）存在的叢集把節點容器與 router 分散到多台主機上。叢集本身不變：同樣的 node image、Quadlet、kubeadm、Cilium、VyOS；變的是「每個容器在哪台主機」和「節點怎麼接上網路」。用法見[多主機叢集](../guides/multi-host.zh-TW.md)。

## 主機與位址的登記

`tkctl add host`／`add iprange` 寫進操作台的 `hosts.yaml`（`registry.py` 的 `model.Registry`，主機照登記順序，因為放置與 bridge 的網段跟著順序走）。

它只在 `create` 解析旗標時用到：`select` 展開成 `spec.hosts`，`take_addresses` 切出 `spec.network.range`（跳過各主機上所有 `cluster.yaml` 佔用的與 LAN 上會回應的），之後的流程只看 `cluster.yaml`。resume 沿用 `cluster.yaml` 裡的位址，不重新分配。

## 操作台與 ssh

跑 `tkctl` 的機器是操作台：`cluster.yaml` 正本、kubeconfig、`logs/`、`.certificate-key` 在它上面，`kubectl` 與 `cilium` CLI 在它上面跑。

對其他主機的每一道指令都是一次 `ssh`（`host.py` 的 `SshHost`，跟本機的 `Host` 同一組方法：`run` 是 `ssh <目標> '<指令>'`，`write` 是 `install -D -m <mode> /dev/stdin <路徑>` 從 stdin 餵內容，`read` 是 `cat`），印出來的 `$` 行就是可以貼回終端的 ssh 形式。

ssh 固定 `BatchMode=yes`（host key 未信任或金鑰被拒立刻以 255 失敗，不掛住）與 `ControlMaster=auto`／`ControlPersist=60`（一次 create 對一台主機要跑上百道指令，共用一條連線），socket 放 `$XDG_RUNTIME_DIR/tk8s/`（沒有就暫存目錄下的 `tk8s-<uid>`，必須是自己擁有、別人進不去的真目錄）。

`Context.hosts` 是名稱到 Host 的對照，`ctx.host_for(容器名)` 回它所在的主機；對容器做事的程式碼（`podman.exec_`、unit、`systemctl start`）用它，對主機本身做事的 phase（preflight、images、cni-plugins、nodes/up、delete 的大半）對每台各跑一次（`ctx.on(host)`）。

叢集跑起來後不依賴操作台：每台主機的 target 重開機自己起來；操作台掛了，把 `clusters/<名稱>/` 搬到別台一樣能管。操作台必須在同一個 L2（preflight 檢查），不能是 macOS。

## 網路：macvlan

單主機的 bridge 換成 Quadlet 的 `Driver=macvlan`，`parent` 是該主機預設路由出去的介面。plan 從每台的 `ip -j route show default` 與該介面的位址查出；網段與閘道必須一致，記進 `cluster.yaml`，preflight 每次比對。節點、router 拿 LAN 的位址，跟 LAN 上的一台 VM 沒兩樣。

**位址**來自使用者保留的位址池 `spec.network.range`，一段或多段 `A-B`（存檔時寫成完整形式），依[固定順序](../guides/multi-host.zh-TW.md#位址)切：router 的浮動位址（`network.router`：節點的閘道、proxy 模式的 apiserver 入口、兩台 router 時的 VRRP 位址）、router-1 與 router-2、shim（`network.shim`）、依展開順序的節點，最後是 Cluster Mesh 與 LoadBalancer 池（Cilium 的 pool 一段一個 block）。pod、service 網段與 bgp 的 VIP 仍用叢集索引 N（`10.244.(8N).0/21`、`10.98.N.0/24`、`172.23.N.1`），索引以操作台上看得到的叢集決定（副本也算）。

**固定 MAC。** 每個容器的 MAC 由 IP 算出（`02:54:4b:` 加 IP 後三個 byte）：netavark 預設每次建容器都換 MAC，Quadlet 每次啟動都重建容器，固定 IP 換 MAC 會讓 LAN 上的 ARP cache 指到舊 MAC 直到過期。

**同一個 L2。** Cilium 的 native routing 加 `autoDirectNodeRoutes` 與 LoadBalancer 的 L2 announcement 都要求節點在同一個 L2，macvlan 剛好滿足；LoadBalancer 的 IP 因此 LAN 上任何機器都連得到。

**router** 仍是節點的預設閘道。它在這個架構裡扮演 ToR（閘道、haproxy 或 BGP 鄰居都是它），再轉給 LAN 的真閘道。bgp 模式的 VIP 路由因此不用改，主機的 `routes.service` 仍是 `VIP/32 via <router 浮動位址>`。

### 主機 shim

macvlan 的設計是 parent 介面與它的子介面互不相通：主機自己連不到它上面的節點與 router。需要從主機網路連叢集的只有操作台（kubectl、`/readyz`、verify 的 curl），所以只有「操作台同時是節點主機」時，它的 `<名稱>-routes.service`（樣板 `routes-macvlan.service`）才先建一個 macvlan 子介面 `tk8s-<名稱>`；叢集名稱超過 10 字取前 7 字加兩位 hash，塞進核心的 15 字上限。

- 子介面掛 `/32` 的 shim 位址，不是 LAN 的 prefix：parent 已經有一條 LAN 的 connected route，再掛一條會互相競爭。
- 到 `range` 的路由是 `dev tk8s-<名稱> src <shim 位址>`，pod、service、VIP 的路由也都從這個介面出去。
- 其他節點主機沒有 routes unit：tkctl 在它們上面只做 `podman exec`、`systemctl`、寫檔，不經網路。

用 systemd oneshot 而不是主機的網路服務（ifupdown、netplan、NetworkManager、networkd）：主機的網路服務不只一種、shim 的生命週期要跟叢集的 target 走、不碰主機管理員的設定檔。NetworkManager 與 systemd-networkd 會看到新介面，preflight 用它們各自的標準機制排除 `tk8s-*`：`/etc/NetworkManager/conf.d/90-tk8s.conf`（`unmanaged-devices=interface-name:tk8s-*`）與 `/etc/systemd/network/90-tk8s-unmanaged.network`（`Unmanaged=yes`），跟寫 sysctl drop-in 同一類事。

操作台不是節點主機時不需要 shim：它到 router 浮動位址走 LAN，只要一份一般的 `routes.service`（pod、service、VIP 三條路由）和一個只 Wants 它的 target，`nodes/up`、`start`、`stop`、`delete` 都把它當一台主機處理。pod／service 的路由跟單主機一樣經 control-plane-1，這是主機上的便利路徑（verify、使用者 curl ClusterIP），不是叢集運作的一部分。

## 網路：bridge，主機當 ToR

`spec.network.driver: bridge` 用在虛擬交換器不放行額外 MAC 的環境（VMware port group 預設、Hyper-V 沒開 MAC spoofing、OpenStack 的 port security）。

節點留在各主機自己的 podman bridge（`Driver=bridge`，`cluster-bridge.network`）。主機 k 的網段是 `172.(23+k).N.0/24`（`plan.host_subnet`）；單主機是 `172.22`、VIP 是 `172.23`，`172.24.0.0/13` 整塊留給這些主機網段，所以最多 8 台。bridge `.254` 是節點的預設閘道、router `.253`、節點自 `.1`。每台的網段、router、LAN 位址記在 `spec.hosts[].nodes`、`router`、`address`，LAN 本身記在 `network.lan` 與 `lan_gateway`（`network.nodes`、`gateway`、`router` 是主機 1 的，給不分主機的程式碼讀）。

### 主機之間的流量

每台主機有一條靜態路由到其他主機的網段，`via` 對方的 LAN 位址。

netavark 會把離開本網段的節點流量 masquerade 成主機位址。tkctl 在每台主機放一張 nftables table `tk8s-<名稱>`（`templates/nft.conf`），postrouting chain 掛在 `srcnat - 1`：對「來源是本主機節點網段、目的是 `172.24.0.0/13`、`172.23.0.0/16`、`10.244.0.0/16` 或本叢集的 LAN 池」下 `snat to ip saddr`。這是一個不改位址的 NAT 綁定；核心每條連線只做第一個，netavark 的 masquerade（priority 100）就碰不到這些連線。清單固定、與別的叢集無關，所以同主機上的兩個 bridge 叢集可以 mesh。

綁定由第一個封包決定，table 得在任何容器之前就在。所以路由 unit 拆成兩段，每台主機都有：

- `<名稱>-underlay.service`，`Before=` 本機所有容器：主機間路由、proxy ARP、`nft -f`。
- `<名稱>-routes.service`，`After=` 本機 router 與節點：每個節點的 pod /24（本地的 `via` 節點、遠端的 `via` 那台主機）、pod／service 的後援 `via` 第一個本地節點、LoadBalancer 位址的 `/32` 多 nexthop 經本地節點。不在清單裡的操作台也有，全部 `via` 主機。

Cilium 多設兩項。`directRoutingSkipUnreachable=true`：別台主機的節點不在同一個 L2，`autoDirectNodeRoutes` 跳過它們，流量走預設路由到主機、再照主機的 per-node 路由過去。`l2announcements.enabled=false`：宣告出不了主機的 bridge。

### LAN 上的 LoadBalancer 位址

由主機回 ARP。`--ip-range` 恰好 6 個 LAN 位址（1 個 clustermesh-apiserver、5 個 LB 池），每台有節點的主機對每個位址放 `ip neigh replace proxy <ip> dev <LAN 介面>`。逐一放而不開 `proxy_arp`，免得把 pod 網段也宣告出去。主機把每個位址 `/32` 路由進本地節點；Cilium 對送到任何節點的 LB VIP 都在 BPF 處理（externalTrafficPolicy Cluster；Local 會退化），回程來源是 LB 位址、MAC 是主機的。

多台回答、客戶端快取一台、逾時換台。lab 實測（2026-11-28，三台主機、客戶端的 ARP 快取指著被停掉的那台）：LoadBalancer 中斷 46 秒、23 個請求失敗後客戶端自己切到另一台；kubectl 與其他主機的節點全程照常；主機回來 60–75 秒內 5 個節點 Ready、verify 全 PASS。這不是服務感知的切換：主機活著但節點壞了仍回答，既有連線切主機會斷。

### router

每台主機一個 router（`<名稱>-router-k`），haproxy 後端是所有 control plane，跨主機經主機路由。每台節點的 `api.<名稱>.k8s` 指本機的 router；`Cluster.endpoint_ip` 是操作台所在主機的（不在清單時主機 1 的），憑證 SAN 涵蓋全部。VyOS 的 postconfig 腳本不再刪／補預設路由，因為 netavark 給的預設路由就是 `.254`。

兩種組合會拒絕。bgp 模式：router 把 VIP 的封包交給非 on-link 的下一跳要經主機，主機的 VIP 路由又指回 router，繞圈（解法是 VIP 掛 VyOS 的 lo 由 haproxy 終結，留給以後）。`routers: 2`：每台已各有一個。

### preflight

除了一般的檢查，preflight 多查 `nft`、既有路由是否蓋到主機網段（Docker 預設池在 172.17–31）、`rp_filter`（strict 可過但提醒）、forward chain 的 policy drop（提醒要放行什麼；tkctl 的 accept 壓不過別人 table 的 drop）。另外測 LAN 承不承載這些位址：主機 1 替池的第一個位址回 ARP 並以 `ip addr … dev lo` 持有它、主機 2 ping，公有雲在這裡被拒絕；續跑時跳過。

### networkd 與外來路由

bridge 的主機路由在 LAN 介面上，systemd-networkd 預設 `ManageForeignRoutes=yes`：任何重新設定該介面的動作（`networkctl reload`、`netplan apply`、networkd 重啟）都會把它們刷掉。lab 實測：第二個叢集的 preflight 寫 unmanaged drop-in 後跑 `networkctl reload`，第一個叢集在那台主機上到其他主機的路由消失，etcd 成員斷線、apiserver 失去多數。

所以 bridge 主機若跑 networkd，preflight 寫 tkctl 自己的 `/etc/systemd/networkd.conf.d/90-tk8s.conf`（`ManageForeignRoutes=no`、`ManageForeignRoutingPolicyRules=no`）並在第一次寫入時重啟 networkd，那時這台還沒有這個叢集的路由。之後 reload 與重啟都不再碰外來路由（lab 驗過）。`networkctl reload` 與 `nmcli general reload` 本身也改成只在 drop-in 內容改變時才跑。

macvlan 不受影響：它的路由在 Unmanaged 的 shim 上。NetworkManager 不會在 reload 時刪外部路由，重新啟用連線才會。

### 怎麼驗證

e2e 不跑 bridge：GitHub runner 在 Azure，雲的網路替所有位址回 ARP、也不承載未分配位址，LAN 部分必然失敗，多主機維持 lab 驗收。lab 驗證（2026-11-28，VM 3000 + 另一個 PVE 節點上的 CT）：proxy ARP 讓 CT 不加路由 ping 到主機替容器持有的位址；`snat to ip saddr` 在 netavark 1.14 的 nftables 驅動下確實壓掉 masquerade。

Cluster Mesh 只接同為 bridge 且主機集合相同（`spec.hosts[].address` 相同）的叢集。

## 每台主機的檔案

`clusters/<名稱>/` 在每台主機都存在，但各放自己需要的：

- `init-config.yaml` 與 audit policy 在 control-plane-1 所在主機（kubeadm init 從節點裡讀）。
- `router/`、`router-1/`、`router-2/` 在該台 router 所在主機，`nodes/<節點>/` 在節點所在主機。
- `storage/` 每台都有，因為 local-path 的 PV 是節點本地的。
- `cluster.yaml` 每台一份副本，操作台每次改動後重新複製。`status.operator` 記操作台的 hostname。

副本的用途：主機上的叢集索引分配、image store 的 prune（`tkctl delete images` 把它算進使用者）、名稱衝突檢查都是掃 `clusters/*/cluster.yaml` 決定的。在不是操作台的主機上 `get clusters` 列出它並標 `managed from <操作台>`，其他動詞拒絕。

`/etc/containers/systemd/<名稱>/` 每台只有自己的 `.network`（parent 不同）、節點與 router 的 `.container`；`<名稱>.target` 只 Wants 自己這台的 unit。image store 與 CNI plugins 每台各自 pull／下載；image 清單在操作台算一次，因為它需要 node image 與 cilium CLI。

## 續跑與副本的保護

中斷後再跑同一個 create 時，主機清單（名稱與 ssh）、每台的介面、放置、位址池都必須跟 `cluster.yaml` 一樣，否則拒絕（已寫到某台主機的 unit 不會被收回）。

`status.operator` 是操作台的 hostname，preflight 拒絕兩台主機同名（範本 clone 出來的 VM 常這樣）。

ssh 本身失敗（exit 255：沒路由、host key、金鑰）一律是錯誤，不會被當成「那台上面沒有東西」，所以某台主機斷線時 `delete cluster` 會停下來而不是跳過它。

## 放置與多數

control plane 從第一台主機輪流、worker 接著輪、router 從第一台輪，寫了 `host:`（或 `router_hosts`）的固定不佔輪流位置；`add node` 沒指定 `--host` 放節點最少的主機。

control plane 數不超過主機數時每台最多一台，任一台主機掉了叢集照常；主機比 control plane 少時總有一台持有多數，那台掉了 etcd 失去 quorum、apiserver 停，plan 與 preflight 印警告而不拒絕（兩台主機仍比一台好）。

`datapath: auto` 取所有主機最低的 kernel 決定（有一台低於 6.8 就全部 veth）；明寫 `netkit` 而某台太舊，preflight 拒絕並指名。

## bgp 模式的非對稱路徑

anycast VIP 的流量本來就是非對稱：節點送往 VIP 的封包經 router 的 ECMP 到某台 control plane，回覆從那台 control plane 直接回到節點，不經 router。單主機時一切在一台主機的 bridge 裡，沒有人在乎；跨主機時去程與回程走的是不同主機之間的線路，中間任何做 TCP 狀態追蹤的東西都會壞。

lab 的 Proxmox 開著防火牆（`bridge-nf-call-iptables=1`、`PVEFW-FORWARD` 的 `INVALID -j DROP`），router 所在的 hypervisor 只看到 SYN、沒看到從別台回去的 SYN-ACK，之後的 ACK 與資料全被丟掉，症狀是 ping 與握手都通、TLS 的第一個資料封包就卡在 FIN-WAIT-1；而且因為 ECMP 以來源位址 hash，剛好分到 router 同一台主機上的 control plane 的節點不會遇到。

解法在環境端：Proxmox 每台 node 設 host 防火牆選項 `nf_conntrack_allow_invalid: 1`（或關掉防火牆）；proxy 模式沒有這個前提（haproxy 終結連線，流量對稱）。

## 主機的核心參數

- **`rp_filter`**：shim 的來源位址是池裡的 `/32`，封包從 shim 出去、回覆從 parent 介面進來。主機若把 `rp_filter` 設成 1（RHEL 系的預設；Debian 是 0 或 2），回覆會被當成來源不對而丟掉。macvlan 時 preflight 沒有檢查這個，症狀是操作台 ping 容器卻收不到回覆，把該介面的 `net.ipv4.conf.<iface>.rp_filter` 設成 2 即可。
- **`arp_ignore`**：預設的 0 之下，同一台主機上 parent 與 shim 都會回答對方位址的 ARP（ARP flux），對 macvlan 沒有影響，但 `ip neigh` 看到 shim 位址對應 parent 的 MAC 不要意外。

## 看得到的現象與邊界

主機的 `eth0` 位址連不到自己這台的容器（操作台經 shim），容器也連不到主機的 `eth0` 位址。`lscpu`、`nproc` 等節點內的現象[同單主機](architecture.zh-TW.md#節點看到的規格)。`verify` 多一段 `[hosts]`（每台 ssh 可達、target active、shim 存在），單主機不印。

這版不支援：

- `--gvisor`（tarball 要送到每台）。
- `spec.network.nodes`、`router` 明寫。
- 建立後增減主機：`spec.hosts` 固定，要加主機就重建。
- 不在同一個 L2 的操作台。
- 把操作台搬到另一台**節點**主機，它需要 shim。搬到非節點的機器只要改 `status.operator` 並補上原操作台的 `ssh`。
- `tkctl pull images --hosts`：在每台主機各跑，或讓 create 的 images phase 做。

沒有 `cluster.yaml` 的 `delete cluster` 只認得操作台這台，其他主機要各自跑一次。
