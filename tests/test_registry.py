"""The operator's registry: add/get/delete of hosts and ipranges, and what create takes of them."""

import json
from collections.abc import Sequence
from ipaddress import IPv4Address
from pathlib import Path

import pytest

from tests.fixtures import MULTI_YAML, make_ctx
from tk8s import hosts, model, registry
from tk8s.cli import main
from tk8s.host import FakeHost, Result
from tk8s.phases import Context
from tk8s.registry import RegistryError


class DiskHost(FakeHost):
    """Writes land on disk too: the registry is read back from the file."""

    def write(self, path: Path, content: str, *, sudo: bool = False, mode: int = 0o644) -> None:
        super().write(path, content, sudo=sudo, mode=mode)
        path.write_text(content)


def machine(address: str, gateway: str = "192.168.1.1", cls: type[FakeHost] = FakeHost) -> FakeHost:
    """A host that passes every prerequisite, on the /24 of its address."""
    route = [{"dst": "default", "gateway": gateway, "dev": "eth0"}]
    info = {"family": "inet", "local": address, "prefixlen": 24, "scope": "global"}
    h = cls()
    h.responses = {
        ("podman", "--version"): Result(0, "podman version 5.8.1\n", ""),
        ("stat", "-fc"): Result(0, "cgroup2fs\n", ""),
        ("ip", "-j", "route", "show", "default"): Result(0, json.dumps(route), ""),
        ("ip", "-j", "-4", "addr", "show"): Result(
            0, json.dumps([{"mtu": 1500, "addr_info": [info]}]), ""
        ),
    }
    h.dirs.add(Path("/run/systemd/system"))
    return h


@pytest.fixture
def lan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Context, dict[str, FakeHost]]:
    """The operator at .230 and the machines ssh reaches, by ssh target."""
    me = machine("192.168.1.230", cls=DiskHost)
    ctx = make_ctx(me, tmp_path, user=None, say=me.lines.append)
    far = {"tux@b": machine("192.168.1.231"), "c": machine("192.168.1.232")}

    def build(operator: object, want: Sequence[model.UserHost], **_: object) -> dict[str, object]:
        return {h.name: operator if h.ssh is None else far[h.ssh] for h in want}

    monkeypatch.setattr(hosts, "build", build)
    return ctx, far


def lines(ctx: Context) -> str:
    assert isinstance(ctx.host, FakeHost)
    return "\n".join(ctx.host.lines)


def test_hosts_are_kept_in_the_order_added(lan: tuple[Context, dict[str, FakeHost]]) -> None:
    ctx, _ = lan
    registry.add_host(ctx, "pve", "tux@b")
    registry.add_host(ctx, "a", "local")
    assert [(h.name, h.ssh) for h in registry.load(ctx.paths).hosts] == [
        ("pve", "tux@b"),
        ("a", None),
    ]
    assert "host pve added: tux@b, 192.168.1.231 on eth0, podman 5.8.1" in lines(ctx)
    registry.delete_host(ctx, "pve")
    registry.list_hosts(ctx)
    assert [h.name for h in registry.load(ctx.paths).hosts] == ["a"]
    assert "a     local  -" in lines(ctx)


def test_a_host_that_cannot_run_a_cluster_is_refused(
    lan: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, far = lan
    registry.add_host(ctx, "a", "local")
    for name, target, why in (
        ("a", "c", "already registered"),
        ("z", "local", "already registered as host a"),
        ("B", "tux@b", "invalid host name"),
    ):
        with pytest.raises(RegistryError, match=why):
            registry.add_host(ctx, name, target)
    far["c"].responses[("podman", "--version")] = Result(0, "podman version 4.9.0\n", "")
    with pytest.raises(RegistryError, match=r"host c: podman 4\.9\.0 is too old"):
        registry.add_host(ctx, "c", "c")
    far["c"] = machine("10.0.0.5", gateway="10.0.0.1")
    with pytest.raises(RegistryError, match="every host must share one LAN"):
        registry.add_host(ctx, "c", "c")
    far["c"] = machine("192.168.1.230")
    with pytest.raises(RegistryError, match="same machine as host a"):
        registry.add_host(ctx, "c", "c")
    far["c"].responses = {("true",): Result(255, "", "Permission denied (publickey).")}
    with pytest.raises(hosts.HostsError, match="ssh failed"):
        registry.add_host(ctx, "c", "c")
    assert [h.name for h in registry.load(ctx.paths).hosts] == ["a"]


def test_ip_ranges_must_be_free_lan_addresses(lan: tuple[Context, dict[str, FakeHost]]) -> None:
    ctx, _ = lan
    registry.add_host(ctx, "a", "local")
    registry.add_ip_range(ctx, "192.168.1.64-70")
    for text, why in (
        ("192.168.1.70-80", "192.168.1.70 is already registered"),
        ("10.0.0.1-5", "outside the hosts' LAN"),
        ("192.168.1.1-5", "the gateway"),
        ("192.168.1.229-231", "host a's own address"),
        ("192.168.1.250-255", "the broadcast address"),
    ):
        with pytest.raises(RegistryError, match=why):
            registry.add_ip_range(ctx, text)
    registry.add_ip_range(ctx, "192.168.1.231")
    with pytest.raises(RegistryError, match="is in a registered iprange"):
        registry.add_host(ctx, "b", "tux@b")
    registry.delete_ip_range(ctx, "192.168.1.231")
    assert registry.load(ctx.paths).ip_ranges == ["192.168.1.64-192.168.1.70"]
    with pytest.raises(RegistryError, match="is not registered"):
        registry.delete_ip_range(ctx, "192.168.1.64-69")


def test_what_a_cluster_uses_shows_and_its_host_cannot_be_deleted(
    lan: tuple[Context, dict[str, FakeHost]],
) -> None:
    ctx, _ = lan
    registry.add_host(ctx, "a", "local")
    registry.add_ip_range(ctx, "192.168.1.64-100")
    state = ctx.paths.state_dir("demo")
    state.mkdir(parents=True)
    (state / "cluster.yaml").write_text(MULTI_YAML)  # hosts a, b, c; 17 addresses
    with pytest.raises(RegistryError, match="host a runs nodes of demo"):
        registry.delete_host(ctx, "a")
    registry.list_hosts(ctx)
    registry.list_ip_ranges(ctx)
    assert "a     local  demo" in lines(ctx)
    assert "192.168.1.64-192.168.1.100  20/37  demo (17)" in lines(ctx)


def test_addresses_already_in_use_are_said_when_the_range_is_added(
    lan: tuple[Context, dict[str, FakeHost]], monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, _ = lan
    registry.add_host(ctx, "a", "local")
    monkeypatch.setattr(
        hosts, "in_use", lambda *_: [("192.168.1.65", "aa"), ("192.168.1.66", "bb")]
    )
    registry.add_ip_range(ctx, "192.168.1.64-70")
    assert "2 of them are in use on the LAN now" in lines(ctx)
    assert "192.168.1.65-192.168.1.66" in lines(ctx)


def spec(workers: int = 2, driver: model.Driver | None = None) -> model.UserSpec:
    return model.UserSpec(
        nodes=[
            model.NodeGroup(role="control-plane"),
            model.NodeGroup(role="worker", count=workers),
        ],
        hosts=[model.UserHost(name="b", ssh="h")],
        network=model.UserNetwork(driver=driver),
    )


def ips(*last: int) -> set[IPv4Address]:
    return {IPv4Address(f"192.168.1.{n}") for n in last}


def test_addresses_in_use_are_skipped_whoever_holds_them() -> None:
    """need 10 (router, 3 nodes, 6 at the tail), 4 spare; .65 belongs to a stopped cluster, .66
    answers on the LAN."""
    said: list[str] = []
    reg = model.Registry(ip_ranges=["192.168.1.64-70", "192.168.1.80-99"])

    def busy(batch: Sequence[IPv4Address]) -> list[tuple[str, str]]:
        return [("192.168.1.66", "aa:bb")] if IPv4Address("192.168.1.66") in batch else []

    rng = registry.take_addresses(reg, spec(), ips(65), busy, said.append)
    assert rng == "192.168.1.64,192.168.1.67-192.168.1.70,192.168.1.80-192.168.1.88"
    assert said == ["  192.168.1.66 is in use on the LAN (aa:bb); skipped"]


def test_spare_addresses_are_dropped_before_a_cluster_is_refused() -> None:
    def take(text: str, s: model.UserSpec) -> str:
        reg = model.Registry(ip_ranges=[text])
        return registry.take_addresses(reg, s, set(), lambda _: [], print)

    assert take("192.168.1.64-73", spec()) == "192.168.1.64-192.168.1.73"  # exactly the need
    with pytest.raises(RegistryError, match="have 9 unused addresses, this cluster needs 10"):
        take("192.168.1.64-72", spec())
    assert take("192.168.1.64-99", spec(driver="bridge")) == "192.168.1.64-192.168.1.69"


def test_verbs_and_usage(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TK_DATA_DIR", str(tmp_path))
    for argv, said in (
        (["get", "hosts"], "no hosts (tkctl add host"),
        (["get", "iprange"], "no ipranges (tkctl add iprange"),
        (["add", "host", "a"], "usage: tkctl add host NAME local|[user@]host[:port]"),
        (["delete", "host"], "usage: tkctl delete host NAME"),
        (["add", "iprange"], "usage: tkctl add iprange A-B"),
        (["add", "iprange", "x"], "invalid iprange 'x'"),
        (["delete", "host", "a"], "host a is not registered"),
        (["create", "cluster", "--multi-host"], "no hosts are registered; add each one first"),
    ):
        main(argv)
        out = capsys.readouterr()
        assert said in out.out + out.err
