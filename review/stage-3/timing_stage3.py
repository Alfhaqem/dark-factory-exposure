"""Reviewer timing run for Exposure stage 3 (world_3): plays one full quarter of a profile from
`challenges/exposure/test/world_3.py` against a running container and reports the loss, the
slowest request, and the slowest request of each kind.

    python timing_stage3.py <base_url> <seed> <default|largest> <standard|shared|staggered>
"""
import collections
import pathlib
import re
import sys
import time

SIM = pathlib.Path("/home/alfhaqem/Projects/Dark Factory Hackathon/starfield-buildathon-2026/challenges/exposure/test")
sys.path.insert(0, str(SIM))
import world_1 as w1  # noqa: E402
import world_3 as w  # noqa: E402

KNOWN = {"releases", "advisories", "exploited", "deployments", "scans", "changes", "plans",
         "exposures", "summary", "health", "tokens", "_test", "export", "import", "reset",
         "yanks", "freezes"}


def kind(method: str, url: str) -> str:
    path = url.split("?", 1)[0].split("://", 1)[-1].split("/", 1)[-1]
    parts = [p if p in KNOWN else "{id}" for p in path.split("/")]
    return f"{method} /" + "/".join(parts)


base, seed, size, profile = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
quarter = (w.make_quarter(seed, profile=profile) if size == "default"
           else w.make_quarter(seed, profile=profile, **w.largest(profile)))

h = w1.Http(base)
times = collections.defaultdict(list)
orig_send = h.client.send


def timed_send(request, **kwargs):
    t0 = time.perf_counter()
    response = orig_send(request, **kwargs)
    times[kind(request.method, str(request.url))].append(time.perf_counter() - t0)
    return response


h.client.send = timed_send
p = w.World(quarter, h, 3)
r = p.play()
w.audit(p)

print(f"size={size} profile={profile} seed={seed} calls={h.calls} loss={r.loss}")
print(f"overall slowest={max(v for vs in times.values() for v in vs):.4f}s")
for k in sorted(times):
    vs = times[k]
    print(f"  {k:<45} n={len(vs):>6}  max={max(vs):.4f}s  mean={sum(vs)/len(vs):.4f}s")
