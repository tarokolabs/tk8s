import pytest

from tk8s.create import cilium_values as cv


def test_set_args_types_escaping_and_order() -> None:
    assert cv.set_args(None) == []
    assert cv.set_args({}) == []
    values: dict[str, cv.Value] = {
        "z.b": True, "a.n": 3, "m.s": "true", "l": "{dns,drop}", "c": "x,y\\z"
    }  # fmt: skip
    assert cv.set_args(values) == [
        "--set", "a.n=3",
        "--set-string", "c=x\\,y\\\\z",
        "--set", "l={dns,drop}",
        "--set-string", "m.s=true",
        "--set", "z.b=true",
    ]  # fmt: skip


def test_rejected_exact_prefix_and_ancestor() -> None:
    values: dict[str, str | int | bool] = {
        "routingMode": "tunnel",
        "cluster.id": 9,
        "ipam.mode": "x",
        "hubble": "y",
        "k8s": 1,
        "kubeProxyReplacementHealthzBindAddr": "0.0.0.0:1",
        "debug.enabled": True,
    }
    assert cv.rejected(values) == ["cluster.id", "hubble", "ipam.mode", "k8s", "routingMode"]
    assert cv.rejected({}) == []


def test_from_cli_types_and_errors() -> None:
    pairs = ["a=true", "b=False", "c=12", "d=1.20", "e=x=y", "a=false"]
    assert cv.from_cli(pairs) == {"a": False, "b": False, "c": 12, "d": "1.20", "e": "x=y"}
    for bad in ("novalue", "=v"):
        with pytest.raises(ValueError, match="KEY=VALUE"):
            cv.from_cli([bad])
