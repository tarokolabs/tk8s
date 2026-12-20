# Your own Cilium and kubeadm settings

English | [繁體中文](customize.zh-TW.md)

## Cilium values

A cluster can carry extra Cilium Helm values, for the things a course wants to switch on (default-deny with `policyEnforcementMode`, WireGuard with `encryption.type`, Hubble metrics, the bandwidth manager, BGP control plane): `spec.cilium_values` in the definition file, dotted keys with scalar values, or `--cilium-set KEY=VALUE` on the command line (repeatable; over `-f` a flag's key wins, the file's other keys stay). Both are passed to `cilium install` after tkctl's own settings and recorded in `cluster.yaml` (`tkctl describe cluster` lists them):

```yaml
spec:
  cilium_values:
    policyEnforcementMode: always       # a string, passed with --set-string
    hubble.metrics.enabled: "{dns,drop}"  # {a,b} is Helm's list syntax, passed as is
    operator.replicas: 1                # integers and true/false keep their type (--set)
```

Rules:

- A value is a string, an integer or `true`/`false` (quote a version-like `"1.20"`, YAML would read it as 1.2); `--cilium-set` types `true`/`false` and plain integers and keeps the rest as strings (in a file YAML also reads `yes`/`on`, `010`, `0x10` as bool or int; quote what you mean as text).
- tkctl's own settings cannot be overridden (`routingMode`, `kubeProxyReplacement`, `ipam.*`, `cluster.*`, `clustermesh.*`, `l2announcements.*`, `gatewayAPI.*`, `ingressController.*`, the Hubble relay/UI switches, …): `create` refuses them by name, because the cluster, `verify` and Cluster Mesh rely on them.
- The chart does not reject a key it does not know, so a typo is silently a no-op: check with `kubectl -n kube-system get cm cilium-config -o yaml`.
- A value that makes the chart render an extra image (say `nodeinit.enabled`) needs the first `create` online, so its image gets pulled; `tkctl pull images` has no cluster and lists only tkctl's own.
- Changing the values of an existing cluster means recreating it (a resume with different values is refused), and `verify` checks tkctl's settings, not yours.

## kubeadm settings

A cluster can carry its own kubeadm settings, merged over the init configuration tkctl writes: `spec.kubeadm_config` in the definition file, keyed by kind, or `--kubeadm-config FILE` on the command line (a multi-document YAML file, each document matched by its `kind`; `apiVersion` may be left out). Over `-f` the file's documents are merged into the definition's by the same rules.

Three kinds are taken: `InitConfiguration`, `ClusterConfiguration` (`kubeadm.k8s.io/v1beta4`) and `KubeletConfiguration` (`kubelet.config.k8s.io/v1beta1`).

The settings are recorded in `cluster.yaml` (`tkctl describe cluster` lists them):

```yaml
spec:
  kubeadm_config:
    InitConfiguration:
      timeouts:
        kubernetesAPICall: 10m0s     # tkctl's default is 5m0s (kubeadm's own is 1m0s)
    ClusterConfiguration:
      apiServer:
        extraArgs:
          - name: event-ttl
            value: 2h
    KubeletConfiguration:
      maxPods: 200
```

Rules:

- Maps merge key by key. The `name`/`value` lists (`extraArgs`, `extraEnvs`, `extraVolumes`, `kubeletExtraArgs`) merge by `name`: yours replace tkctl's entries of the same name, the others stay. `apiServer.certSANs` is added to, not replaced. Any other value replaces tkctl's.
- tkctl's own fields cannot be overridden: the endpoint and the network (`controlPlaneEndpoint`, `networking`, `localAPIEndpoint`), the names and versions it sets (`clusterName`, `kubernetesVersion`), the runtime (`cgroupDriver`, `containerRuntimeEndpoint`), the images an offline create relies on (`imageRepository`, the etcd and DNS image fields), the kubelet's `authentication`/`authorization`, the node reservation `verify` checks (`kubeReserved`, `systemReserved`, `enforceNodeAllocatable`, `evictionHard.memory.available`), `skipPhases`, and the apiserver's audit log arguments and volumes.
- `InitConfiguration.nodeRegistration` and `patches` are refused as a whole: they would reach the first control plane only, since the other nodes join without them.
- A null or a value of another type where tkctl keeps its own entries (`apiServer`, `certSANs`, `extraArgs`, `extraVolumes`, `evictionHard`) is refused too. `create` refuses all of these by name.
- tkctl's other defaults, such as the timeouts and the other eviction thresholds, are yours to change.
- `JoinConfiguration` is refused. Nodes that join take `ClusterConfiguration` and `KubeletConfiguration` from the cluster (the `kubeadm-config` and `kubelet-config` ConfigMaps), so every node gets the same settings, also nodes added later with `tkctl add node`. The rest of a `JoinConfiguration` is about the joining node itself, which tkctl sets.
- Before `kubeadm init`, tkctl runs `kubeadm config validate` on the merged file in the first control plane: a misspelled or misplaced field stops the create there, with kubeadm's message. `--dry-run` does not run it.
- The settings apply at create only. Changing them for an existing cluster means recreating it (a resume with different settings is refused).
