# 建立叢集

[English](create-cluster.md) | 繁體中文

叢集可以用旗標、[定義檔](../reference/cluster-file.zh-TW.md)或 preset 描述。全部旗標見[指令參考](../reference/cli.zh-TW.md)。

## 常見的拓樸

名稱省略是 `tk8s`，一台 control plane、兩台 worker。

```bash
tkctl create cluster demo --workers 3                  # 名稱 demo，三台 worker
tkctl create cluster ha --control-planes 3              # 三台 control plane，HA
tkctl create cluster ha --control-planes 3 --no-join    # 額外的 control plane 建好但不加入，供 HA 練習
tkctl create cluster ha --control-planes 3 --apiserver-lb bgp # 同樣三台，apiserver 入口改走 BGP + ECMP 的 anycast VIP
tkctl create cluster ha --preset ha                      # 3 control plane + 3 worker、bgp、兩台 router；[plan] 會印出展開的旗標
tkctl create cluster demo --routers 2                    # 兩台 VyOS router 跑 VRRP，.253 在兩台之間漂移；停一台叢集照常
tkctl create cluster ha --preset ha --multi-host         # 用 tkctl add host 登記過的主機（見 multi-host.zh-TW.md）
                                                         # 節點、router 分散到三台主機（macvlan，節點拿 LAN 的位址），任一台主機掛掉叢集照常
tkctl create cluster vm --multi-host --network-driver bridge --control-planes 3 --workers 2
                                                         # 同上，但交換器不放行額外 MAC（VMware）：節點躲在各主機的 bridge 後面，主機之間路由互通
tkctl create cluster sandbox --gvisor                   # 多一個 gvisor 的 RuntimeClass
tkctl create cluster old --k8s 1.36.8                   # 次新版
tkctl create cluster big --cpu 4 --memory 8G
tkctl create cluster bare --skip-phases cni,addons    # 只做到 kubeadm，CNI 自己裝（叢集停在 Creating）
```

## 執行輸出

```
[preflight] check the host: podman, systemd, cgroup v2, swap, sudo, sysctls, data tree, node sizes
  preflight ok: podman 5.4.2, systemd, cgroup v2, swap off, host bridge-nf off, ip_forward on, /opt/taroko owned by student, host 8 cpu, 32102 MiB
[plan] resolve cluster.yaml: defaults, subnet, node names
  cluster demo: 1 control plane + 2 workers, K8s 1.37.4, subnet 172.22.0.0/24
[images] already done
[units] write the Quadlet units, the target, the routes and the LB config
  $ sudo -n install -D -m 644 /dev/stdin /etc/containers/systemd/demo/demo.network
  …
[kubeadm/init] kubeadm init on the first control plane
  $ sudo -n podman exec demo-control-plane-1 kubeadm init --config=/opt/taroko/init-config.yaml --upload-certs --ignore-preflight-errors=SystemVerification
  demo-control-plane-1 initialized
…
cluster demo is ready
```

每個 `[phase]` 一行，其下是結果行；加 `-v`（放哪裡都行，`tkctl -v create …`）會多印每道指令一行 `$ …`，貼回去就能重跑（上面的範例是 `-v` 的輸出；寫入檔案的內容用 `--dry-run` 看）。

`already done` 表示這一步先前已完成。

中斷或失敗後再執行同一個指令，已完成的跳過、未完成的接著做（create 失敗時最後一行會寫 `failed at [cni/install]; rerun the same command to resume from there`）。

`tkctl describe cluster demo` 的 `Status:` 列出哪些 phase 何時完成、下一步是什麼。

## phase

步驟的切法仿照 kubeadm 的 phase，`--phase`、`--skip-phases`、`--list-phases` 的用法也一樣：

```
$ tkctl create cluster --list-phases
preflight          check the host: podman, systemd, cgroup v2, swap, sudo, sysctls, data tree, node sizes
plan               resolve cluster.yaml: defaults, subnet, node names
images             pull every image the cluster needs into the shared store
units              write the Quadlet units, the target, the routes and the router config
nodes              start the nodes
  cni-plugins        install the CNI plugins the nodes mount
  up                 start the cluster target and wait for every node and the router
kubeadm            initialise the first control plane and join the others
  render             write the kubeadm init configuration into the state dir
  frr                bgp mode: FRR and the VIP health timer on every control plane
  init               kubeadm init on the first control plane
  kubeconfig         hand the host a kubeconfig that points at the router (proxy) or the VIP (bgp)
  join               join the other control planes and the workers
cni                install the CNI and wait for the nodes
  install            install the CNI (cilium: kube-proxy replacement, LB-IPAM, Gateway API, Ingress, Hubble)
  nodes-ready        wait for every node to be Ready
  host-routes        route each node's pod CIDR from the host straight to that node
addons             RuntimeClass, gVisor, metrics-server, local-path
  runtimeclass       RuntimeClass crun (CRI-O's default runtime)
  gvisor             gVisor into every node and RuntimeClass gvisor (only with --gvisor)
  metrics-server     metrics-server (kubectl top)
  local-path         local-path-provisioner with PV data under the state dir
```

`--phase kubeadm` 只執行那一棵子樹（`--phase init` 只執行那一步），`--skip-phases addons` 跳過，`--dry-run` 印出解析後的 `cluster.yaml`、全部 Quadlet unit 與 kubeadm 設定，不變更主機。

phase 怎麼判斷自己已完成，見[架構](../explanation/architecture.zh-TW.md)。
