"""Retries of the apiserver's transient errors during create: only the known messages, with a
k8s-style backoff; anything else fails on the first answer."""

import pytest

from tk8s import apiretry, verbs
from tk8s.create import addons, cni
from tk8s.create.kubeadm import kubectl
from tk8s.host import FakeHost, Result
from tk8s.phases import Context, PhaseFailed, Runner

from .test_cni import healthy, installs

ETCD = Result(1, "", "Error from server: etcdserver: request timed out\n")
OK = Result(0, "", "")
NOT_FOUND = Result(1, "", 'Error from server (NotFound): runtimeclasses "crun" not found\n')
APPLY = ("kubectl", "apply", "-f")
GET_CRUN = ("kubectl", "get", "runtimeclass", "crun")


@pytest.fixture
def rctx(ctx: Context) -> Context:
    """ctx as create makes it: transient errors retried, no waiting between the tries."""
    ctx.options.api_backoff = apiretry.Backoff(duration=0)
    return ctx


def kubectl_calls(host: FakeHost, prefix: tuple[str, ...]) -> int:
    return sum(1 for c in host.calls if tuple(c.argv[: len(prefix)]) == prefix)


def retry_lines(host: FakeHost) -> list[str]:
    return [line for line in host.lines if "retrying in" in line]


def test_backoff_doubles_up_to_the_cap() -> None:
    assert apiretry.Backoff(jitter=0).delays() == [2, 4, 8, 16]
    b = apiretry.Backoff(duration=1, factor=3, jitter=0, steps=4, cap=5)
    assert b.delays() == [1, 3, 5]
    assert apiretry.Backoff(steps=1).delays() == []


def test_backoff_jitter_only_adds_up_to_its_fraction() -> None:
    for _ in range(50):
        got = apiretry.Backoff(jitter=0.1).delays()
        for d, base in zip(got, [2, 4, 8, 16], strict=True):
            assert base <= d <= base * 1.1


@pytest.mark.parametrize(
    "stderr",
    [
        "Error from server: etcdserver: request timed out",
        'Get "https://10.0.0.1:6443/api": net/http: request canceled (Client.Timeout exceeded)',
        "The connection to the server 172.22.0.2:6443 was refused - did you specify the right "
        "host or port?: dial tcp 172.22.0.2:6443: connect: connection refused",
        'Get "https://172.22.0.2:6443/api": net/http: TLS handshake timeout',
        # as kubectl apply --server-side printed it when the VIP moved: klog lines, then the error
        'E1218 17:09:07.149838  922382 request.go:1198] "Unexpected error when reading response '
        'body" err="read tcp 172.22.1.254:47462->172.23.1.1:6443: read: connection reset by peer"\n'
        "unexpected error when reading response body. Please retry. Original error: read tcp "
        "172.22.1.254:47462->172.23.1.1:6443: read: connection reset by peer",
        "Error from server (ServiceUnavailable): the server is currently unable to handle the "
        "request",
    ],
)
def test_the_known_messages_are_transient(stderr: str) -> None:
    assert apiretry.transient(Result(1, "", stderr))


def test_other_failures_and_successes_are_not_transient() -> None:
    assert not apiretry.transient(Result(1, "", "error validating data: unknown field"))
    assert not apiretry.transient(NOT_FOUND)
    assert not apiretry.transient(Result(0, "connection refused", ""))  # success is success


def test_apply_retried_through_two_etcd_timeouts(rctx: Context, host: FakeHost) -> None:
    host.responses[APPLY] = [ETCD, ETCD, OK]
    host.responses[GET_CRUN] = [NOT_FOUND, OK]
    Runner([addons.RUNTIMECLASS]).run(rctx)
    assert kubectl_calls(host, APPLY) == 3
    lines = retry_lines(host)
    assert len(lines) == 2
    assert "etcdserver: request timed out" in lines[0] and "(2/5)" in lines[0]
    assert "(3/5)" in lines[1]


def test_a_real_error_fails_on_the_first_answer(rctx: Context, host: FakeHost) -> None:
    host.responses[APPLY] = Result(1, "", 'error validating data: unknown field "spec.x"')
    host.responses[GET_CRUN] = NOT_FOUND
    with pytest.raises(PhaseFailed, match="error validating data"):
        Runner([addons.RUNTIMECLASS]).run(rctx)
    assert kubectl_calls(host, APPLY) == 1
    assert retry_lines(host) == []


def test_gives_up_after_five_attempts_with_the_last_answer(rctx: Context, host: FakeHost) -> None:
    host.responses[APPLY] = ETCD
    host.responses[GET_CRUN] = NOT_FOUND
    with pytest.raises(PhaseFailed, match="etcdserver: request timed out"):
        Runner([addons.RUNTIMECLASS]).run(rctx)
    assert kubectl_calls(host, APPLY) == 5
    assert len(retry_lines(host)) == 4


def test_a_done_check_rides_out_a_transient_error(rctx: Context, host: FakeHost) -> None:
    """Without the retry the check after run() reads the timeout as "not there" and the phase
    fails with "ran but is not done"."""
    host.responses[GET_CRUN] = [NOT_FOUND, ETCD, OK]
    Runner([addons.RUNTIMECLASS]).run(rctx)
    assert kubectl_calls(host, GET_CRUN) == 3


def test_outside_create_kubectl_answers_once(ctx: Context, host: FakeHost) -> None:
    """start and verify poll on their own, describe and delete must answer at once: only create
    retries."""
    host.responses[("kubectl", "get")] = Result(1, "", "connect: connection refused")
    assert kubectl(ctx, "get", "nodes").returncode == 1
    assert kubectl_calls(host, ("kubectl", "get")) == 1
    assert retry_lines(host) == []


def test_only_create_gets_a_backoff() -> None:
    assert verbs.make_context().options.api_backoff is None
    assert verbs.make_context(api_retry=True).options.api_backoff == apiretry.Backoff()


def test_a_discovery_warning_before_a_real_error_is_not_transient() -> None:
    """kubectl prints the discovery errors of an APIService that is not ready yet before the
    error that decided the call; only that last line counts."""
    stderr = (
        "E1218 memcache.go:265] couldn't get current server API group list: "
        "the server is currently unable to handle the request\n"
        'Error from server (NotFound): storageclasses.storage.k8s.io "local-path" not found\n'
    )
    assert not apiretry.transient(Result(1, "", stderr))
    assert apiretry.transient(Result(1, "", "warning: x\nError: TLS handshake timeout\n"))


def test_cilium_install_retried_as_an_upgrade_once_the_release_exists(
    rctx: Context, host: FakeHost
) -> None:
    """A transient failure part way through leaves a release behind: the retry asks again and
    upgrades it instead of installing a second time."""
    healthy(host, rctx)
    host.responses[("cilium", "install")] = Result(
        1,
        "",
        'Error: Kubernetes cluster unreachable: Get "https://x/version": TLS handshake timeout',
    )
    host.responses[("kubectl", "-n", "kube-system", "get", "secret")] = [
        OK,
        Result(0, "sh.helm.release.v1.cilium.v1 helm.sh/release.v1 1 1m\n", ""),
    ]
    cni.install_cilium(rctx)
    assert [a[1] for a in installs(host)] == ["install", "upgrade"]
    assert any("cilium install" in line for line in retry_lines(host))


def test_cilium_install_real_failure_is_not_retried(rctx: Context, host: FakeHost) -> None:
    healthy(host, rctx)
    host.responses[("cilium", "install")] = Result(1, "", "Error: chart requires kubeVersion")
    with pytest.raises(PhaseFailed, match="cilium install failed"):
        cni.install_cilium(rctx)
    assert len(installs(host)) == 1
