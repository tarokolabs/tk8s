# 自帶 Cilium 與 kubeadm 設定

[English](customize.md) | 繁體中文

## Cilium 設定

叢集可以帶額外的 Cilium Helm 值，給教材想打開的功能（`policyEnforcementMode` 的 default-deny、`encryption.type` 的 WireGuard、Hubble metrics、bandwidth manager、BGP control plane）：定義檔的 `spec.cilium_values`（點號 key、純量值），或命令列的 `--cilium-set KEY=VALUE`（可重複；與 `-f` 同用時旗標的 key 勝出，檔案裡其他 key 留著）。兩者都在 tkctl 自己的設定之後送給 `cilium install`，並記進 `cluster.yaml`（`tkctl describe cluster` 列出來）：

```yaml
spec:
  cilium_values:
    policyEnforcementMode: always       # 字串，用 --set-string 傳
    hubble.metrics.enabled: "{dns,drop}"  # {a,b} 是 Helm 的 list 寫法，原樣傳
    operator.replicas: 1                # 整數與 true/false 保留型別（--set）
```

規則：

- 值是字串、整數或 `true`／`false`（像版本號的 `"1.20"` 要加引號，YAML 會把它讀成 1.2）；`--cilium-set` 對 `true`／`false` 與一般整數一樣轉型，其餘留字串（在檔案裡 YAML 還會把 `yes`／`on`、`010`、`0x10` 讀成 bool 或整數；要當文字的加引號）。
- tkctl 自己的設定不能蓋（`routingMode`、`kubeProxyReplacement`、`ipam.*`、`cluster.*`、`clustermesh.*`、`l2announcements.*`、`gatewayAPI.*`、`ingressController.*`、Hubble relay／UI 的開關等）：`create` 會指名拒絕，因為叢集、`verify` 與 Cluster Mesh 都靠它們。
- chart 不會拒絕它不認得的 key，拼錯只是默默沒效果：用 `kubectl -n kube-system get cm cilium-config -o yaml` 確認。
- 會讓 chart 多 render 出 image 的值（例如 `nodeinit.enabled`）第一次 `create` 要有網路，image 才拉得到；`tkctl pull images` 沒有叢集，只列 tkctl 自己的。
- 要改既有叢集的值得重建（帶著不同的值 resume 會被拒絕），`verify` 驗的是 tkctl 的設定，不是你的。

## kubeadm 設定

叢集可以帶自己的 kubeadm 設定，合併到 tkctl 產生的 init 設定上：定義檔的 `spec.kubeadm_config`（以 kind 為鍵），或命令列的 `--kubeadm-config FILE`（多文件 YAML，每份用 `kind` 對應；`apiVersion` 可以省略）。與 `-f` 同用時，檔案的內容用同一套規則合併到定義檔的上面。

收三種 kind：`InitConfiguration`、`ClusterConfiguration`（`kubeadm.k8s.io/v1beta4`）與 `KubeletConfiguration`（`kubelet.config.k8s.io/v1beta1`）。

設定會記進 `cluster.yaml`（`tkctl describe cluster` 列出來）：

```yaml
spec:
  kubeadm_config:
    InitConfiguration:
      timeouts:
        kubernetesAPICall: 10m0s     # tkctl 預設 5m0s（kubeadm 自己的預設是 1m0s）
    ClusterConfiguration:
      apiServer:
        extraArgs:
          - name: event-ttl
            value: 2h
    KubeletConfiguration:
      maxPods: 200
```

規則：

- map 逐鍵合併。`name`／`value` 串列（`extraArgs`、`extraEnvs`、`extraVolumes`、`kubeletExtraArgs`）依 `name` 合併：你的取代 tkctl 同名的項目，其他的留著。`apiServer.certSANs` 是附加，不是取代。其他值直接取代 tkctl 的。
- tkctl 自己的欄位不能蓋：端點與網路（`controlPlaneEndpoint`、`networking`、`localAPIEndpoint`）、它設定的名稱與版本（`clusterName`、`kubernetesVersion`）、runtime（`cgroupDriver`、`containerRuntimeEndpoint`）、離線建叢集要靠的 image 設定（`imageRepository`、etcd 與 DNS 的 image 欄位）、kubelet 的 `authentication`／`authorization`、`verify` 會檢查的節點保留量（`kubeReserved`、`systemReserved`、`enforceNodeAllocatable`、`evictionHard.memory.available`）、`skipPhases`，以及 apiserver 稽核 log 的參數與 volume。
- `InitConfiguration.nodeRegistration` 與 `patches` 整個不收：它們只會作用在第一個 control plane，其他節點 join 時不會帶到。
- 在 tkctl 放自己項目的地方（`apiServer`、`certSANs`、`extraArgs`、`extraVolumes`、`evictionHard`）給 null 或別的型別，也會被拒絕。這些 `create` 都會指名拒絕。
- tkctl 其他的預設值（例如 timeouts、其他 eviction 門檻）可以改。
- `JoinConfiguration` 會被拒絕。join 的節點會從叢集取得 `ClusterConfiguration` 與 `KubeletConfiguration`（`kubeadm-config` 與 `kubelet-config` 兩個 ConfigMap），所以每個節點的設定都一樣，之後用 `tkctl add node` 加的節點也是。`JoinConfiguration` 其餘的內容是 join 節點自己的東西，由 tkctl 設定。
- `kubeadm init` 之前，tkctl 會在第一個 control plane 裡對合併後的檔案跑 `kubeadm config validate`：欄位拼錯或放錯位置，create 就停在這裡，並印出 kubeadm 的訊息。`--dry-run` 不會跑這一步。
- 設定只在 create 時生效。要改既有叢集的設定得重建（帶著不同的設定 resume 會被拒絕）。
