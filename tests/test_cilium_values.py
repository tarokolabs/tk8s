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


def test_set_args_treats_only_a_plain_brace_list_as_a_list() -> None:
    # Helm reads a leading { as a list even under --set-string, and a list with = inside could
    # smuggle a second key past the protection: anything but {a,b} is a plain string, escaped
    assert cv.set_args({"k": "{x},routingMode=tunnel", "m": "{foo", "n": "a {b} c"}) == [
        "--set-string", "k=\\{x}\\,routingMode=tunnel",
        "--set-string", "m=\\{foo",
        "--set-string", "n=a {b} c",
    ]  # fmt: skip


def test_render_is_the_yaml_the_user_would_write() -> None:
    assert [cv.render(v) for v in (True, 7, "true", "x", "中")] == [
        "true", "7", '"true"', '"x"', '"中"'
    ]  # fmt: skip
    assert cv.render_all({"b": True, "a": "1.20"}) == 'a: "1.20", b: true'
    assert cv.render_all(None) == "none"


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
    with pytest.raises(ValueError, match=r"key 'a\[0\]\.b' is not a dotted Helm path"):
        cv.from_cli(["a[0].b=1"])


def test_from_cli_integers_follow_helm_not_python() -> None:
    # Helm keeps 007 and --5 as strings; int() would take the first and crash on the second
    assert cv.from_cli(["a=007", "b=--5", "c=-5", "d=0", "e=²"]) == {
        "a": "007", "b": "--5", "c": -5, "d": 0, "e": "²"
    }  # fmt: skip
