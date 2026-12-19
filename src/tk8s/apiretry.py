"""The apiserver's transient errors: a call that met one is tried again with a k8s-style
backoff (apimachinery's wait.Backoff: duration, factor, jitter, steps, cap).

Only the messages below count. A slow etcd, an apiserver that is restarting or a proxy that has
not caught up yet answers with one of them, and the same call succeeds a few seconds later;
anything else (a bad manifest, a missing object) fails on the first answer, so a mistake is never
dressed up as a long wait. Only the last line of the answer is read: kubectl prints discovery
warnings first (an APIService that is not ready yet: "the server is currently unable to handle
the request") and the error that decided the call last."""

import random
import time
from collections.abc import Callable
from dataclasses import dataclass

from .host import Result

TRANSIENT = (
    "etcdserver: request timed out",
    "Client.Timeout exceeded",
    "connection refused",
    # bgp mode: a control plane that withdraws the VIP moves its connections to another one, which
    # resets them; a proxy does the same when it drops a backend
    "connection reset by peer",
    "TLS handshake timeout",
    "the server is currently unable to handle the request",
)


@dataclass(frozen=True)
class Backoff:
    """steps attempts; the first wait is duration, each next one factor times longer, never over
    cap, plus up to jitter of itself at random."""

    duration: float = 2.0
    factor: float = 2.0
    jitter: float = 0.1
    steps: int = 5
    cap: float = 16.0

    def delays(self) -> list[float]:
        """The waits between the attempts: steps - 1 of them."""
        out: list[float] = []
        d = self.duration
        for _ in range(self.steps - 1):
            out.append(d + random.random() * self.jitter * d if self.jitter > 0 else d)
            d = min(d * self.factor, self.cap)
        return out


def transient(r: Result) -> str | None:
    """The known transient message a failed call answered with, or None."""
    if r.returncode == 0:
        return None
    lines = [line for line in (r.stderr or r.stdout).splitlines() if line.strip()]
    if not lines:
        return None
    return next((m for m in TRANSIENT if m in lines[-1]), None)


def retrying(
    attempt: Callable[[], Result],
    *,
    backoff: Backoff | None,
    what: str,
    say: Callable[[str], None],
) -> Result:
    """attempt() until it answers with anything but a transient error, at most backoff.steps
    times; the last answer either way. No backoff: one attempt."""
    if backoff is None:
        return attempt()
    delays = backoff.delays()
    for n, delay in enumerate(delays, start=2):
        r = attempt()
        message = transient(r)
        if message is None:
            return r
        say(f"  {what}: {message}; retrying in {delay:.0f} s ({n}/{backoff.steps})")
        time.sleep(delay)
    return attempt()
