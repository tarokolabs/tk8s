# image 與離線使用

[English](offline.md) | 繁體中文

建叢集需要的全部 image（約 2 GB）由主機下載一次存入共用的 image store，之後每個叢集、每個節點都不再下載。

```bash
tkctl pull images                               # 預先下載，例如上課前；create 會自動做
tkctl create cluster --phase nodes/cni-plugins  # 預先安裝 CNI plugins，不建叢集
tkctl get images                                # 清單與是否已在 store（只看，不拉）
TK_OFFLINE=1 tkctl create cluster               # 離線環境：缺任何 image 就列出並結束，不嘗試下載
```

## 離線建叢集

1. 主機有網路時，執行 `tkctl pull images` 與 `tkctl create cluster --phase nodes/cni-plugins`（CNI plugins 不在 image store 裡）。
2. 離線時，執行 `TK_OFFLINE=1 tkctl create cluster`。

有兩件事仍需要網路：

- `--gvisor` 要下載 gVisor，目前不受 `TK_OFFLINE` 管。
- 讓 chart 多 render 出 image 的 [Cilium 設定](customize.zh-TW.md)：這種叢集第一次要在有網路時建。

多主機時，`tkctl pull images` 只處理執行它的那台主機；每台各跑一次，或在有網路時讓 `create` 對每台主機做。

store 的運作方式見[節點 image 與共用 image store](../explanation/node-image.zh-TW.md)。
