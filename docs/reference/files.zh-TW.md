# 主機上的檔案

[English](files.md) | 繁體中文

`TK_DATA_DIR` 換掉 `/opt/taroko` 整棵樹，只有 `tk8s/` 這份 checkout 例外，它的位置由 `install.sh` 的 `TK_INSTALL_DIR` 決定。tkctl 不在家目錄放設定；`tkctl use cluster` 會寫 `~/.kube/config`。

## 資料根目錄

```
/opt/taroko/
  hosts.yaml               # tkctl add host 與 add iprange 登記的主機與 LAN 位址
  clusters/<名稱>/
    cluster.yaml           # 解析後的叢集與它的 status
    kubeconfig
    init-config.yaml       # kubeadm 設定
    .certificate-key       # 給 control plane 加入用
    storage/               # PVC 資料
    logs/                  # cilium 指令的輸出與 apiserver 的稽核 log
    router/                # VyOS 的設定（tkctl.boot）與兩個開機腳本，依 cluster.yaml 產生；
                           # VyOS 自己寫的 config.boot 與 archive 也在這
    router-1/ router-2/    # --routers 2 時取代 router/，一台一個目錄
    nodes/<節點>/          # 節點掛進去的 meminfo、sys-cpu-<N>/ 與 sys-node/（只數得到數量的假 sysfs）、
                           # kubelet-reserved.conf、kubelet-config-dir.conf、kubepods-cpus.conf
  images/<K8s 版本>/       # 共用 image store，節點唯讀掛載；<版本>.conf 是它的 storage.conf
  cni/                     # CNI plugins，所有叢集共用
  cache/                   # 下載的檔案，例如 gVisor
  wulin/                   # 教材，掛進每個節點
  tk8s/                    # install.sh clone 的 repo
```

## systemd unit

| 路徑 | 內容 |
|---|---|
| `/etc/containers/systemd/<名稱>/` | Quadlet unit：`<名稱>.network`、router（`<名稱>-router.container`，或 `-router-1` 與 `-router-2`）、每個節點一個 `.container` |
| `/etc/systemd/system/<名稱>.target` | 整個叢集：`systemctl status <名稱>.target` |
| `/etc/systemd/system/<名稱>-routes.service` | 主機到 pod 與 service 網段的路由，跟 target 一起啟停。多主機用 macvlan 時只有操作台有，兼建 `tk8s-<名稱>` shim；用 `--network-driver bridge` 時每台主機都有 |
| `/etc/systemd/system/<名稱>-underlay.service` | `--network-driver bridge`，每台主機都有，容器之前跑：主機間路由、LoadBalancer 的 proxy ARP、nftables table |

## 主機設定

由 preflight 寫入，用得到才寫：

| 路徑 | 內容 |
|---|---|
| `/etc/sysctl.d/90-tk8s.conf` | `net.bridge.bridge-nf-call-iptables = 0`、`net.ipv4.ip_forward = 1` |
| `/etc/modules-load.d/tk8s.conf` | 開機時載入 `br_netfilter` |
| `/etc/NetworkManager/conf.d/90-tk8s.conf`、`/etc/systemd/network/90-tk8s-unmanaged.network` | 讓網路管理服務不碰 `tk8s-*` 介面（多主機） |
| `/etc/systemd/networkd.conf.d/90-tk8s.conf` | 讓 networkd 不刪 tkctl 的路由（`--network-driver bridge`） |

## 多主機

共用 ssh 連線的 socket 在 `$XDG_RUNTIME_DIR/tk8s/`。

多主機時每台主機都有這棵樹，但各放自己節點與 router 的檔；`cluster.yaml` 正本在操作台，其他主機是副本，kubeconfig 只在操作台。
