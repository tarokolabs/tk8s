# Taroko Kubernetes

[English](README.md) | 繁體中文

在一台或多台 Linux 主機上，以 podman 容器作為節點建立多節點 Kubernetes 叢集。一道指令完成建立，不需要事先修改任何設定檔。

> **這個 repo 只有平台本身。** 教材、工作負載與技術文件在 [tarokolabs/wulin](https://github.com/tarokolabs/wulin)。
> `main` 是開發分支；穩定版用最新 [Release](https://github.com/tarokolabs/tk8s/releases) 的 tag。

## 需求

| 項目 | 說明 |
|---|---|
| OS | Linux x86_64，**systemd**（Debian 13、Ubuntu 24.04、Fedora 等） |
| 容器引擎 | **podman ≥ 5.4** |
| cgroup | v2 |
| swap | 關閉：`sudo swapoff -a`，並註解 `/etc/fstab` 的 swap 行 |
| 權限 | `sudo` 免密碼；加 `-v` 時每一道 sudo 指令執行時都會印出 |
| 網路 | 第一次需要對外連線，下載約 3 GB（含 router image）；之後建叢集不需要網路 |
| 其他 | `curl`、`git` |
| 多主機 | 另有條件，見[多主機叢集](docs/guides/multi-host.zh-TW.md) |

## 安裝

```bash
curl -fsSL https://raw.githubusercontent.com/tarokolabs/tk8s/main/install.sh | sh
```

指定版本：`curl -fsSL https://raw.githubusercontent.com/tarokolabs/tk8s/v2026.10.9/install.sh | TK_VERSION=v2026.10.9 sh`。

`install.sh` 可重複執行：檢查前置條件，下載 `uv` 與 `kubectl` 到 `/usr/local/bin`，clone 到 `/opt/taroko/tk8s`，把 Python 3.14 與相依套件安裝到 `/opt/taroko/tk8s/.venv/`，把 `tkctl` 連結到 `/usr/local/bin`。不需要 source 任何 profile。

## 建第一個叢集

```bash
tkctl create cluster
```

約三分鐘後印出 `cluster tk8s is ready`。接著：

```bash
tkctl use cluster tk8s      # 合進 ~/.kube/config 並切成目前的 context（原檔留在 ~/.kube/config.bak）
kubectl get nodes
```

名稱省略是 `tk8s`，節點是 `tk8s-control-plane-1`、`tk8s-worker-1`、`tk8s-worker-2`，另有一個 VyOS 的 `tk8s-router`：節點的預設閘道，也是 apiserver 的負載平衡。

其他拓樸：

```bash
tkctl create cluster demo --workers 3                  # 名稱 demo，三台 worker
tkctl create cluster ha --preset ha                      # 3 control plane + 3 worker、bgp、兩台 router；[plan] 會印出展開的旗標
tkctl create cluster old --k8s 1.36.8                   # 次新版
tkctl create cluster big --cpu 4 --memory 8G
```

中斷或失敗後再執行同一個指令：已完成的跳過，未完成的接著做。

## 日常操作

```bash
tkctl get clusters                 # 全部叢集：節點數、版本、狀態、網段
tkctl describe cluster demo        # 節點、位址、Status、Router、供其他機器連線的路由指令
tkctl verify cluster demo          # 逐項 PASS/FAIL/SKIP，任一 FAIL 結束碼 1
tkctl stop cluster demo            # 停止所有節點，狀態與資料保留
tkctl start cluster demo           # 啟動，等節點回報 Ready（最多約 7 分鐘），列出每個節點的狀態
tkctl delete cluster demo          # 連同狀態目錄與 PVC 資料一併刪除
```

主機重新開機後叢集自動啟動，不需要 `start`。

## 文件

| 我想要 | 頁面 |
|---|---|
| 選拓樸、看懂輸出、只跑某個 phase | [建立叢集](docs/guides/create-cluster.zh-TW.md) |
| 新增或刪除節點 | [新增與刪除節點](docs/guides/nodes.zh-TW.md) |
| 從其他機器連進叢集、用 Ingress 或 Hubble UI | [連進叢集](docs/guides/access.zh-TW.md) |
| 把叢集分散到多台主機 | [多主機叢集](docs/guides/multi-host.zh-TW.md) |
| 把叢集接起來，或藍綠換叢集 | [聯邦](docs/guides/cluster-mesh.zh-TW.md) |
| 自帶 Cilium 或 kubeadm 設定 | [自帶設定](docs/guides/customize.zh-TW.md) |
| 預先準備 image，或離線使用 | [image 與離線使用](docs/guides/offline.zh-TW.md) |

**參考**：[指令、旗標與環境變數](docs/reference/cli.zh-TW.md)、[叢集定義檔](docs/reference/cluster-file.zh-TW.md)、[主機上的檔案](docs/reference/files.zh-TW.md)。

**運作原理**：[架構](docs/explanation/architecture.zh-TW.md)、[多主機的設計](docs/explanation/multi-host.zh-TW.md)、[節點 image 與共用 image store](docs/explanation/node-image.zh-TW.md)。

**開發 tk8s**：[開發](docs/development.zh-TW.md)，包含測試、CI、版本政策、與 v1 的差異。

## 想參與

- 發現問題、想提需求 → 開 [issue](https://github.com/tarokolabs/tk8s/issues/new)
- 還不確定要不要做、想討論方向 → 開 [Discussion](https://github.com/tarokolabs/tk8s/discussions)
- **不確定該開哪個 → 開 issue 就好**，維護者會幫你轉

進度看 [Taroko Roadmap](https://github.com/orgs/tarokolabs/projects/1)。

## 授權

本專案採 **GPL-2.0-or-later**（GNU GPL v2，或依你的選擇任何更新版本），見 [LICENSE](LICENSE)。
