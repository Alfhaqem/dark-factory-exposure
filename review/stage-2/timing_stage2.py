"""Reviewer timing run for Exposure stage 2 (world_2): plays one full quarter from the simulator
`challenges/exposure/test/world_2.py` against a running container and reports the loss, the
slowest request, and the slowest request of each kind.

    python timing_stage1.py <base_url> <seed> <default|largest>

Run from the simulator's venv with the simulator's test folder importable; see the reviewer
notes in review/stage-1/README-timing.md.
"""
import collections
import pathlib
import re
import sys
import time

SIM = pathlib.Path("/home/alfhaqem/Projects/Dark Factory Hackathon/starfield-buildathon-2026/challenges/exposure/test")
sys.path.insert(0, str(SIM))
import world_1 as w1  # noqa: E402
import world_2 as w  # noqa: E402

KNOWN = {"releases", "advisories", "exploited", "deployments", "scans", "changes", "plans",
         "exposures", "summary", "health", "tokens", "_test", "export", "import", "reset",
         "advisories"}


def kind(method: str, url: str) -> str:
    path = url.split("?", 1)[0].split("://", 1)[-1].split("/", 1)[-1]
    parts = [p if p in KNOWN else "{id}" for p in path.split("/")]
    return f"{method} /" + "/".join(parts)


base, seed, size = sys.argv[1], int(sys.argv[2]), sys.argv[3]
quarter = w.make_quarter(seed) if size == "default" else w.make_quarter(seed, **w1.largest())

h = w1.Http(base)
times = collections.defaultdict(list)
orig_send = h.client.send


def timed_send(request, **kwargs):
    t0 = time.perf_counter()
    response = orig_send(request, **kwargs)
    elapsed = time.perf_counter() - t0
    times[kind(request.method, str(request.url))].append(elapsed)
    return response


h.client.send = timed_send
p = w.World(quarter, h, 2)
r = p.play()
w.audit(p)

print(f"size={size} seed={seed} calls={h.calls} loss={r.loss}")
print(f"overall slowest={max(v for vs in times.values() for v in vs):.4f}s")
for k in sorted(times):
    vs = times[k]
    print(f"  {k:<45} n={len(vs):>6}  max={max(vs):.4f}s  mean={sum(vs)/len(vs):.4f}s")
