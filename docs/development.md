# Development

English | [繁體中文](development.zh-TW.md)

```bash
git clone https://github.com/tarokolabs/tk8s.git && cd tk8s
uv sync                       # Python 3.14, the dependencies, the development tools (pytest, ruff, mypy)
uv run pytest -q              # unit and flow tests, all on FakeHost, done in seconds
uv run ruff check . && uv run ruff format --check . && uv run mypy src tests
uv run tkctl create cluster --dry-run
```

Clone anywhere, run `uv sync`, then use `uv run tkctl …`. `tkctl` finds the repo (templates, manifests, `versions.yaml`) from its own location, and no profile needs sourcing.

## Rules for tests

- No fake executables and no monkeypatching of `subprocess`. Tests use `FakeHost`, which records every command and every file written and answers questions such as `systemctl is-active` and `podman … exists`.
- Every phase has three cases: fresh, already done, and resumed after an interruption.
- `tests/golden/` is the complete `--dry-run` output of two topologies. Say why when you update it (`UPDATE_GOLDEN=1 uv run pytest tests/test_golden.py` regenerates it).
- The `e2e` workflow checks on real hosts: at every push to `main` and every tag, it builds a cluster with each of two Kubernetes versions on a GitHub runner, offline, with everything in `verify` passing and no image downloaded by a node. A PR runs only `ci` (lint and pytest); to run e2e on a PR branch use `gh workflow run e2e.yaml --ref <branch>`.

Two lines are not crossed without discussing it first: `subprocess` outside `src/tk8s/host.py` (the only exception today is the `git describe` in `phases.py` that finds the version), and conditions or loops in templates. There is no hard limit on the length of a module or function: split one when it has become hard to read, not because it is long (three hosts together in `host.py`, and `units.render` listing every file in one go, are deliberate).

## Documentation

English is the primary version, and every page has a Taiwan Traditional Chinese translation next to it, `<page>.zh-TW.md`; change one and change the other. Put new content where a reader would look for it:

| Directory | Holds |
|---|---|
| `README.md` | requirements, installation, the first cluster, the index of the documentation; keep it around 100 lines |
| `docs/guides/` | one task per page, as steps |
| `docs/reference/` | for looking things up: every command, flag, field and path |
| `docs/explanation/` | why it works the way it does |

`tests/test_docs.py` pins the rest: every page has its translation, the two link each other and have the same structure of headings and code blocks; links resolve; a translated page links to translated pages; every page is reachable from the README; the command table is the set of verbs in `tkctl --help`; the phase tree is the output of `--list-phases`, word for word.

## Versions

`main` is the development line; for a stable version use the tag of the latest [Release](https://github.com/tarokolabs/tk8s/releases) (`TK_VERSION=<tag> sh install.sh`). Tags look like `vYYYY.M.N`.

Supported are **the latest Kubernetes minor and the one before it**, today 1.37.x and 1.36.x, pinned in `versions.yaml` together with the patches of Kubernetes and CRI-O. CI builds a cluster with each and runs `tkctl verify cluster`. Older versions can be given with `--k8s`: published tags are downloaded; for an unpublished one the minor has to be in the `crio` table of `versions.yaml` to be built locally, which is outside the main support.

The versions and checksums of `uv` and `kubectl` are in `versions.yaml` too, and `install.sh` downloads accordingly.

## Differences from v1

The last version of the v1 generation (`kto`, `conf/`) is [v2026.9.1](https://github.com/tarokolabs/tk8s/releases/tag/v2026.9.1), no longer maintained. v1 clusters are not converted: back them up or remove them with the tools of v2026.9.1, and back up the PVC data in `storage/` before recreating.

- No `conf/*.conf`: the topology comes from flags or `-f`, and subnets are allocated automatically.
- No short commands like `kto` and `kls`, and no noun-first form like `tkctl cluster create`.
- No profile to source, and no need for `bc`, `jq`, `envsubst` or `nc`.
- systemd manages the nodes and clusters start after a host reboot; v1 needed a manual `kci`.
- Several control planes really join; the apiserver entry is the cluster's VyOS router, not a VIP (v1 used kube-vip).
- No more macvlan nodes outside, `tkport` DNAT annotations, `route-add` or `expose`; use a LoadBalancer or a Gateway to expose something.
- Only systemd hosts; Alpine is out of scope. Nodes have CRI-O only, with no containerd variant.

## Earlier generations

This repo was once the VMware Workstation + Talos Linux generation (VMTK2024). Its last state is kept at the tag [`pre-restructure-2026-07-29`](https://github.com/tarokolabs/tk8s/tree/pre-restructure-2026-07-29).
