"""Reviewer acceptance checks for Exposure stage 2 (reviewer-written from the stage-2 spec and
the room decisions E1 to E10). Stage-1 regression is run separately with
review/stage-1/test_stage1_reviewer.py against the same BASE_URL.

    BASE_URL=http://127.0.0.1:PORT python -m pytest -q review/stage-2/test_stage2_reviewer.py

Every test resets the service first. Dashboard (browser) checks live in test_dashboard_reviewer.py.
"""
import os
import uuid

import httpx
import pytest

BASE = os.environ["BASE_URL"].rstrip("/")
FEED, SCANNER, OPS = "feed-token", "scanner-token", "ops-token"
T1, T2 = "team-token-t1", "team-token-t2"

FLEET = {
    "teams": [{"team_id": "t1", "token": T1}, {"team_id": "t2", "token": T2}],
    "deployments": [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 5, "windows": [0, 3]},
        {"deployment_id": "d3", "team_id": "t1", "criticality": 1, "windows": [0, 1, 2, 3, 4, 5, 6]},
    ],
    "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS,
}


def req(method, path, token=None, json=None, key="auto", timeout=5):
    headers = {}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if key == "auto":
        key = str(uuid.uuid4())
    if key is not None:
        headers["Idempotency-Key"] = key
    return httpx.request(method, BASE + path, headers=headers, json=json, timeout=timeout)


def post(token, path, body, key="auto"):
    return req("POST", path, token, json=body, key=key)


def get(token, path):
    return req("GET", path, token, key=None)


def reset(body=None):
    r = req("POST", "/_test/reset", json=FLEET if body is None else body, key=None, timeout=10)
    assert r.status_code == 204, (r.status_code, r.text)


@pytest.fixture(autouse=True)
def fresh():
    reset()
    yield


def release(eco, pkg, ver, day=0, token=FEED):
    body = {"package": pkg, "version": ver, "day": day}
    if eco is not None:
        body["ecosystem"] = eco
    return post(token, "/releases", body)


def advisory(aid, eco, pkg, ranges, sev=75, lik=100, day=0):
    body = {"advisory_id": aid, "package": pkg, "ranges": ranges, "severity": sev,
            "likelihood": lik, "day": day}
    if eco is not None:
        body["ecosystem"] = eco
    return post(FEED, "/advisories", body)


def scan(dep, day, pkgs, token=SCANNER):
    entries = []
    for p in pkgs:
        entry = {"package": p[1], "version": p[2]}
        if p[0] is not None:
            entry["ecosystem"] = p[0]
        entries.append(entry)
    return post(token, f"/deployments/{dep}/scans", {"day": day, "packages": entries})


def exposed_advisories(dep="d1"):
    r = get(OPS, "/exposures")
    assert r.status_code == 200, r.text
    return {e["advisory_id"] for e in r.json()["exposures"] if e["deployment_id"] == dep}


# ---------- S2-1, S2-2, S2-3: ecosystems and record shapes ----------

def test_S2_1_a_package_is_its_ecosystem_and_name():
    assert release("wren", "libz", "1.0.0").status_code == 201
    assert release("crane", "libz", "1.0").status_code == 201
    assert release(None, "libz", "1.0.0").status_code == 201   # plain
    assert release("wren", "libz", "1.0.0").status_code == 409  # same package twice


def test_S2_2_ecosystem_defaults_to_plain_and_unknown_is_422():
    r = release(None, "libz", "1.0.0")
    assert r.status_code == 201
    assert r.json()["release"].get("ecosystem") == "plain"
    assert release("pip", "libz", "1.0.0").status_code == 422
    assert release("PLAIN", "libz", "1.0.0").status_code == 422
    assert advisory("A1", "pip", "libz", [{"introduced": None, "fixed": None}]).status_code == 422
    release("wren", "libz", "1.0.0")
    assert scan("d1", 0, [("pip", "libz", "1.0.0")]).status_code == 422


def test_S2_3_records_carry_their_ecosystem():
    r = release("heron", "libz", "2.0")
    assert r.json()["release"]["ecosystem"] == "heron"
    a = advisory("A1", "heron", "libz", [{"introduced": None, "fixed": "2.1"}], day=0)
    assert a.status_code == 201 and a.json()["advisory"]["ecosystem"] == "heron"
    s = scan("d1", 0, [("heron", "libz", "2.0")])
    assert s.status_code == 200
    pk = s.json()["deployment"]["packages"]
    assert pk == [{"ecosystem": "heron", "package": "libz", "version": "2.0"}]
    e = get(OPS, "/exposures").json()["exposures"]
    assert e and e[0]["ecosystem"] == "heron" and e[0]["package"] == "libz"
    release("heron", "libz", "2.1")
    p = post(OPS, "/plans", {"day": 0, "slots": 3}).json()["plan"]
    assert p["upgrades"] and all(u.get("ecosystem") == "heron" for u in p["upgrades"])
    assert post(FEED, "/yanks", {"ecosystem": "heron", "package": "libz", "version": "2.0",
                                "day": 0}).json()["yank"]["ecosystem"] == "heron"


def test_S2_4_deployment_packages_sorted_by_ecosystem_then_package():
    for eco, pkg in (("wren", "libz"), ("plain", "zzz"), ("heron", "aaa"), ("plain", "abc")):
        release(eco, pkg, "1.0.0")
    assert scan("d1", 0, [("wren", "libz", "1.0.0"), ("plain", "zzz", "1.0.0"),
                          ("heron", "aaa", "1.0.0"), ("plain", "abc", "1.0.0")]).status_code == 200
    got = get(OPS, "/deployments/d1").json()["deployment"]["packages"]
    assert [(p["ecosystem"], p["package"]) for p in got] == \
        [("heron", "aaa"), ("plain", "abc"), ("plain", "zzz"), ("wren", "libz")]


def test_S2_5_exposures_ecosystem_filter():
    release("wren", "libz", "1.0.0")
    release("crane", "libz", "1.0")
    advisory("A1", "wren", "libz", [{"introduced": None, "fixed": None}], day=0)
    advisory("A2", "crane", "libz", [{"introduced": None, "fixed": None}], day=0)
    scan("d1", 0, [("wren", "libz", "1.0.0"), ("crane", "libz", "1.0")])
    w = get(OPS, "/exposures?ecosystem=wren").json()["exposures"]
    assert [e["advisory_id"] for e in w] == ["A1"]
    c = get(OPS, "/exposures?ecosystem=crane").json()["exposures"]
    assert [e["advisory_id"] for e in c] == ["A2"]
    assert get(OPS, "/exposures?ecosystem=pip").status_code == 422
    assert get(OPS, "/exposures?ecosystem=").status_code == 422


# ---------- S2-6, S2-9: invalid versions ----------

@pytest.mark.parametrize("eco, ver", [
    ("plain", "1.0"), ("plain", "01.0.0"), ("plain", "1.0.0.0"), ("plain", "1.0.1234567890"),
    ("plain", "v1.0.0"),
    ("wren", "1.0"), ("wren", "01.0.0"), ("wren", "1.0.0-01"), ("wren", "1.0.0-"),
    ("wren", "1.0.0-a..b"), ("wren", "1.0.0+"), ("wren", "1.0.0+a_b"), ("wren", "1.0.0-" + "a" * 60),
    ("heron", "1.0x"), ("heron", "1.0.0.0.0.0"), ("heron", "a1"), ("heron", "1.0rc"),
    ("heron", "1.0 "), ("heron", "1.0.dev"), ("heron", "!1.0"),
    ("crane", "1.0 "), ("crane", "a1.0"), ("crane", "1.0-"), ("crane", "1.0_1"),
    ("crane", "1.0-1-2"),
])
def test_S2_6_text_not_a_version_of_the_ecosystem_is_422(eco, ver):
    assert release(eco, "libz", ver).status_code == 422, (eco, ver)


def test_S2_6_text_longer_than_64_is_422_and_64_is_fine():
    assert release("wren", "libz", "1.0.0-" + "a" * 64).status_code == 422
    assert release("wren", "libz", "1.0.0-" + "a" * 57).status_code == 201


def test_S2_9_plain_is_as_stage_1():
    assert release("plain", "libz", "999999999.999999999.999999999").status_code == 201
    assert release("plain", "libq", "0.0.0").status_code == 201


# ---------- S2-7: same version = neither older ----------

@pytest.mark.parametrize("eco, first, second", [
    ("heron", "2.0", "2.0.0"),
    ("heron", "1!1.0", "1!1.0.0"),
    ("wren", "1.0.0", "1.0.0+build.5"),
    ("crane", "1.01", "1.1"),
    ("crane", "0:1.0", "1.0-0"),
    ("crane", "1.0", "1.0-0"),
    ("plain", "1.0.0", "1.0.0"),
])
def test_S2_7_same_version_written_two_ways_is_one_release(eco, first, second):
    assert release(eco, "libz", first).status_code == 201
    r = release(eco, "libz", second)
    assert r.status_code == 409 and r.json()["error"]["code"] == "already_released", r.text


def test_S2_7_yank_lookup_uses_the_order_not_the_text():
    release("heron", "libz", "2.0")
    r = post(FEED, "/yanks", {"ecosystem": "heron", "package": "libz", "version": "2.0.0",
                              "day": 0})
    assert r.status_code == 200
    assert r.json()["yank"]["version"] == "2.0"   # named as released


# ---------- S2-8: text kept as written ----------

def test_S2_8_release_and_advisory_keep_text_as_written():
    r = release("heron", "libz", "2.0")
    assert r.json()["release"]["version"] == "2.0"
    a = advisory("A1", "heron", "libz", [{"introduced": "1.0", "fixed": "2.0"}])
    assert a.json()["advisory"]["ranges"] == [{"introduced": "1.0", "fixed": "2.0"}]


def test_S2_8_deployment_and_exposure_keep_latest_scan_text():
    release("heron", "libz", "2.0")
    release("heron", "libz", "1.5")
    advisory("A1", "heron", "libz", [{"introduced": None, "fixed": "3"}])
    scan("d1", 0, [("heron", "libz", "2.0.0")])
    assert get(OPS, "/deployments/d1").json()["deployment"]["packages"][0]["version"] == "2.0.0"
    e = get(OPS, "/exposures").json()["exposures"][0]
    assert e["version"] == "2.0.0"
    scan("d1", 1, [("heron", "libz", "2.0")])
    assert get(OPS, "/deployments/d1").json()["deployment"]["packages"][0]["version"] == "2.0"
    assert get(OPS, "/exposures").json()["exposures"][0]["version"] == "2.0"


# ---------- S2-10 to S2-12: ordering, checked through exposure membership ----------

def _pair(eco, lo, hi):
    """With both released: a range fixed at `hi` exposes `lo` and not `hi`; a range fixed at
    `lo` exposes neither `lo` nor `hi`. So the deployment sees exactly A1 at `lo`, none at `hi`."""
    reset()
    assert release(eco, "libz", lo).status_code == 201, (eco, lo)
    assert release(eco, "libz", hi).status_code == 201, (eco, hi)
    assert advisory("A1", eco, "libz", [{"introduced": None, "fixed": hi}]).status_code == 201
    assert advisory("A2", eco, "libz", [{"introduced": None, "fixed": lo}]).status_code == 201
    assert scan("d1", 0, [(eco, "libz", lo)]).status_code == 200
    assert exposed_advisories() == {"A1"}, (eco, lo, hi)
    assert scan("d1", 0, [(eco, "libz", hi)]).status_code == 200
    assert exposed_advisories() == set(), (eco, lo, hi)


WREN_PAIRS = [
    ("1.0.0-alpha", "1.0.0-alpha.1"), ("1.0.0-alpha.beta", "1.0.0-alpha.1"),
    ("1.0.0-alpha.beta", "1.0.0-beta"), ("1.0.0-beta", "1.0.0-beta.2"),
    ("1.0.0-beta.2", "1.0.0-beta.11"), ("1.0.0-beta.11", "1.0.0-rc.1"),
    ("1.0.0-rc.1", "1.0.0"), ("1.0.0-a", "1.0.0-1"), ("1.0.0-9", "1.0.0-10"),
    ("1.0.0", "1.0.1"), ("1.9.0", "1.10.0"),
]
HERON_PAIRS = [
    ("1.0.dev0", "1.0a1"), ("1.0a1", "1.0b1"), ("1.0b1", "1.0rc1"), ("1.0rc1", "1.0"),
    ("1.0", "1.0.post1"), ("1.0rc1", "1.0rc2"), ("1.0rc2", "1.0rc10"), ("9.0", "1!0.1"),
    ("1.0.post1", "1.1"), ("1.0.dev1", "1.0.dev2"), ("1.9", "1.10"), ("2.0", "2.0.1"),
    ("1.0", "1.0.1"), ("1.0.dev0", "1.0"),
]
CRANE_PAIRS = [
    ("1.0~rc1", "1.0"), ("1.0~rc1", "1.0~rc2"), ("1.0", "1.0a"), ("1.0a", "1.0.1"),
    ("1.0.1", "1.0+x"), ("1.0", "1.0+x"), ("0:9.9", "1:0.1"), ("1.0", "1.0-1"),
    ("1.0-1", "1.0-2"), ("1.0-9", "1.0-10"), ("1.9", "1.10"), ("1.01", "1.2"),
]


@pytest.mark.parametrize("lo, hi", WREN_PAIRS)
def test_S2_10_wren_order(lo, hi):
    _pair("wren", lo, hi)


@pytest.mark.parametrize("lo, hi", HERON_PAIRS)
def test_S2_11_heron_order(lo, hi):
    _pair("heron", lo, hi)


@pytest.mark.parametrize("lo, hi", CRANE_PAIRS)
def test_S2_12_crane_order(lo, hi):
    _pair("crane", lo, hi)


def test_S2_10_build_metadata_is_ignored_in_range_checks():
    release("wren", "libz", "1.0.0-rc.1")
    advisory("A1", "wren", "libz", [{"introduced": "1.0.0", "fixed": None}])
    scan("d1", 0, [("wren", "libz", "1.0.0-rc.1+b7")])
    assert exposed_advisories() == set()   # 1.0.0-rc.1 is older than 1.0.0


# ---------- S2-13: slots by (ecosystem, package, version) ----------

def _slots_used(upgrades):
    used = set()
    plain = 0
    for u in upgrades:
        if u["ecosystem"] == "plain":
            plain += 1
        else:
            used.add((u["ecosystem"], u["package"], u["version"]))
    return len(used) + plain


def _wren_group_setup():
    release("wren", "libz", "1.0.0")
    release("wren", "libz", "2.0.0")
    advisory("A1", "wren", "libz", [{"introduced": None, "fixed": "2.0.0"}])
    for dep in ("d1", "d2", "d3"):
        assert scan(dep, 0, [("wren", "libz", "1.0.0")]).status_code == 200


def test_S2_13_same_version_upgrades_share_one_slot():
    _wren_group_setup()
    plan = post(OPS, "/plans", {"day": 0, "slots": 1}).json()["plan"]
    assert sorted(u["deployment_id"] for u in plan["upgrades"]) == ["d1", "d2", "d3"]
    assert _slots_used(plan["upgrades"]) == 1


def test_S2_13_each_plain_upgrade_takes_its_own_slot():
    release(None, "libp", "1.0.0")
    release(None, "libp", "2.0.0")
    advisory("A1", None, "libp", [{"introduced": None, "fixed": "2.0.0"}])
    scan("d1", 0, [(None, "libp", "1.0.0")])
    scan("d3", 0, [(None, "libp", "1.0.0")])
    plan = post(OPS, "/plans", {"day": 0, "slots": 1}).json()["plan"]
    assert len(plan["upgrades"]) == 1 and _slots_used(plan["upgrades"]) == 1
    plan2 = post(OPS, "/plans", {"day": 1, "slots": 5}).json()["plan"]
    assert _slots_used(plan2["upgrades"]) <= 5


def test_S2_13_rule_4_with_a_group_and_a_plain_upgrade():
    _wren_group_setup()
    release(None, "libp", "1.0.0")
    release(None, "libp", "2.0.0")
    advisory("A2", None, "libp", [{"introduced": None, "fixed": "2.0.0"}])
    scan("d2", 0, [(None, "libp", "1.0.0")])
    # slots 1: the wren group (one slot) can be made; rule 4 forbids using 0 slots
    plan = post(OPS, "/plans", {"day": 0, "slots": 1}).json()["plan"]
    assert _slots_used(plan["upgrades"]) == 1


def test_S2_13_rule_4_fewer_only_when_nothing_else_closes():
    _wren_group_setup()
    plan = post(OPS, "/plans", {"day": 0, "slots": 1000}).json()["plan"]
    assert _slots_used(plan["upgrades"]) == 1  # one group, nothing more to close


# ---------- S2-14: yanks ----------

def test_S2_14_yank_answers_names_and_refuses():
    release("wren", "libz", "1.0.0")
    release("wren", "libz", "1.1.0")
    r = post(FEED, "/yanks", {"ecosystem": "wren", "package": "libz", "version": "1.1.0",
                              "day": 2})
    assert r.status_code == 200
    assert r.json() == {"yank": {"ecosystem": "wren", "package": "libz", "version": "1.1.0",
                                 "day": 2}}
    assert post(FEED, "/yanks", {"ecosystem": "wren", "package": "libz", "version": "1.1.0",
                                 "day": 2}).json()["error"]["code"] == "already_yanked"
    assert post(FEED, "/yanks", {"ecosystem": "wren", "package": "libz", "version": "9.9.9",
                                 "day": 2}).json()["error"]["code"] == "unknown_release"
    assert post(FEED, "/yanks", {"ecosystem": "wren", "package": "libz", "version": "1.1.0",
                                 "day": 2}, key=None).status_code == 422


def test_S2_14_yanked_release_is_never_planned_but_scan_may_report_it():
    release("wren", "libz", "1.0.0")
    release("wren", "libz", "1.1.0")
    advisory("A1", "wren", "libz", [{"introduced": None, "fixed": "1.1.0"}])
    scan("d3", 0, [("wren", "libz", "1.0.0")])
    assert len(get(OPS, "/exposures").json()["exposures"]) == 1
    post(FEED, "/yanks", {"ecosystem": "wren", "package": "libz", "version": "1.1.0", "day": 0})
    assert [u["version"] for u in post(OPS, "/plans", {"day": 0, "slots": 3}).json()
            ["plan"]["upgrades"]] == []
    assert scan("d3", 1, [("wren", "libz", "1.1.0")]).status_code == 200


def test_S2_14_yank_does_not_change_exposures():
    release("wren", "libz", "1.0.0")
    release("wren", "libz", "1.1.0")
    advisory("A1", "wren", "libz", [{"introduced": None, "fixed": "1.1.0"}])
    scan("d3", 0, [("wren", "libz", "1.0.0")])
    before = get(OPS, "/exposures").json()
    assert len(before["exposures"]) == 1
    post(FEED, "/yanks", {"ecosystem": "wren", "package": "libz", "version": "1.1.0", "day": 0})
    assert get(OPS, "/exposures").json() == before


# ---------- S2-15: freezes ----------

def test_S2_15_freeze_answers_and_access():
    body = {"deployment_id": "d1", "from": 1, "until": 3, "day": 0}
    r = post(T1, "/freezes", body)
    assert r.status_code == 201
    assert r.json() == {"freeze": body}
    assert post(T2, "/freezes", body).json()["error"]["code"] == "not_found"
    assert post(OPS, "/freezes", {**body, "deployment_id": "d2"}).status_code == 201
    assert post(OPS, "/freezes", {**body, "deployment_id": "zz"}).status_code == 404


@pytest.mark.parametrize("body", [
    {"deployment_id": "d1", "from": 0, "until": 0, "day": 1},   # from before day
    {"deployment_id": "d1", "from": 5, "until": 4, "day": 0},   # until before from
    {"deployment_id": "d1", "from": 1, "until": 2, "day": 0, "extra": 1},
    {"deployment_id": "d1", "from": 1, "day": 0},
])
def test_S2_15_bad_freeze_bodies_are_422(body):
    assert post(OPS, "/freezes", body).status_code == 422


def test_S2_15_a_frozen_day_has_no_upgrade_of_that_deployment_E5_inclusive():
    _wren_group_setup()
    assert post(OPS, "/freezes", {"deployment_id": "d1", "from": 0, "until": 0,
                                  "day": 0}).status_code == 201
    plan = post(OPS, "/plans", {"day": 0, "slots": 5}).json()["plan"]
    assert sorted(u["deployment_id"] for u in plan["upgrades"]) == ["d2", "d3"]


def test_S2_15_freeze_range_inclusive_of_until():
    """d3 (every day in its windows) is frozen 5 to 6. Day 6 is the last frozen day: no upgrade
    of d3. Control: the same setup without the freeze upgrades d3 on day 6."""
    _wren_group_setup()
    post(OPS, "/freezes", {"deployment_id": "d3", "from": 5, "until": 6, "day": 0})
    plan = post(OPS, "/plans", {"day": 6, "slots": 5}).json()["plan"]
    assert "d3" not in [u["deployment_id"] for u in plan["upgrades"]]


def test_S2_15_control_without_freeze_upgrades_d3_on_day_6():
    _wren_group_setup()
    plan = post(OPS, "/plans", {"day": 6, "slots": 5}).json()["plan"]
    assert "d3" in [u["deployment_id"] for u in plan["upgrades"]]


# ---------- S2-16: stage-1 import ----------
# Covered by review/stage-2/import_stage1_check.py <stage1_url> <stage2_url>.


# ---------- S2-20: performance of new endpoints (small sanity; timing run uses world_2) ----------

def test_S2_20_new_endpoints_under_half_a_second():
    import time
    release("wren", "libz", "1.0.0")
    release("wren", "libz", "1.1.0")
    for path, method, body, who in (
        ("/yanks", "POST", {"ecosystem": "wren", "package": "libz", "version": "1.1.0",
                            "day": 0}, FEED),
        ("/freezes", "POST", {"deployment_id": "d1", "from": 1, "until": 2, "day": 0}, OPS),
        ("/exposures?ecosystem=wren", "GET", None, OPS),
    ):
        t = time.monotonic()
        if method == "POST":
            r = post(who, path, body)
        else:
            r = get(who, path)
        assert r.status_code in (200, 201), (path, r.text)
        assert time.monotonic() - t < 0.5, path
