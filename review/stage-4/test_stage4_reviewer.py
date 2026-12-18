"""Reviewer acceptance checks for Exposure stage 4 (amendments, withdrawals, exploit `since`,
moments, late scans, `known` reads, acceptances, failed upgrades, import, starting policy).

Written from the stage-4 spec and room decisions G1 to G19, with the stage-1 to stage-3
texts where stage 4 does not change them. Plain ecosystem throughout. Run against a running
service:

    BASE_URL=http://127.0.0.1:PORT python -m pytest -q review/stage-4/test_stage4_reviewer.py

Regressions are run from their own suites: review/stage-1 (via review/stage-3's regression
copy), review/stage-2/test_stage2_reviewer.py, review/stage-3/test_stage3_reviewer.py and
review/stage-2/test_dashboard_reviewer.py.

The import checks read review/stage-4/fixtures/stage3_export.json, made by the verified
stage-3 image (f161706) with the fleet and history written in the fixture script.
"""
import json
import os
import uuid
from pathlib import Path

import httpx
import pytest

BASE = os.environ["BASE_URL"].rstrip("/")
FEED, SCANNER, OPS = "feed-token", "scanner-token", "ops-token"
T1, T2 = "team-token-t1", "team-token-t2"
FIXTURES = Path(__file__).resolve().parent / "fixtures"

FLEET = {
    "teams": [{"team_id": "t1", "token": T1}, {"team_id": "t2", "token": T2}],
    "deployments": [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 5, "windows": [0, 1, 2, 3, 4, 5, 6]},
        {"deployment_id": "d3", "team_id": "t1", "criticality": 1, "windows": [0, 1, 2, 3, 4, 5, 6]},
    ],
    "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS,
}


def req(method, path, token=None, json=None, key="auto", params=None, timeout=5):
    headers = {}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if key == "auto":
        key = str(uuid.uuid4())
    if key is not None:
        headers["Idempotency-Key"] = key
    return httpx.request(method, BASE + path, headers=headers, json=json, params=params,
                         timeout=timeout)


def post(token, path, body, key="auto"):
    return req("POST", path, token, json=body, key=key)


def get(token, path, params=None):
    return req("GET", path, token, key=None, params=params)


def reset(fleet=FLEET):
    r = req("POST", "/_test/reset", json=fleet, key=None, timeout=10)
    assert r.status_code == 204, (r.status_code, r.text)


@pytest.fixture(autouse=True)
def fresh():
    reset()
    yield


def ok(r, status=200):
    assert r.status_code == status, (r.status_code, r.text)
    return r.json()


def err(r, status, code):
    assert r.status_code == status, (r.status_code, r.text)
    assert r.json()["error"]["code"] == code, r.text


def release(package, version, day=0, token=FEED):
    return post(token, "/releases", {"package": package, "version": version, "day": day})


def advisory(aid, ranges, severity=50, day=0, package="libz"):
    return post(FEED, "/advisories", {"advisory_id": aid, "package": package, "ranges": ranges,
                                      "severity": severity, "likelihood": 10, "day": day})


def scan(dep, day, **running):
    return post(SCANNER, f"/deployments/{dep}/scans", {"day": day, "packages": [
        {"package": p, "version": v} for p, v in sorted(running.items())]})


def exposures(params=None, token=OPS):
    return ok(get(token, "/exposures", params=params))["exposures"]


def summary(params=None, token=OPS):
    return ok(get(token, "/summary", params=params))


def base():
    """libz 1.0.0, 1.1.0, 1.2.0 on day 0; A1 covers libz below 1.1.0 at severity 50 (fix_by
    90 from day 0); d3 runs libz 1.0.0 from day 0. Exposure: d3/A1, opened 0, fix_by 90."""
    for v in ("1.0.0", "1.1.0", "1.2.0"):
        ok(release("libz", v), 201)
    ok(advisory("A1", [{"introduced": None, "fixed": "1.1.0"}]), 201)
    ok(scan("d3", 0, libz="1.0.0"))


# ---------- S4-1 amendments ----------

def test_S4_1_amend_ranges_changes_what_the_advisory_covers():
    base()
    ok(scan("d1", 2, libz="1.1.0"))              # d1 runs 1.1.0: outside A1 now
    assert [e["deployment_id"] for e in exposures()] == ["d3"]
    got = ok(post(FEED, "/advisories/A1/amendments",
                  {"day": 3, "ranges": [{"introduced": None, "fixed": "1.2.0"}]}))["advisory"]
    assert got["ranges"] == [{"introduced": None, "fixed": "1.2.0"}]
    assert [e["deployment_id"] for e in exposures()] == ["d1", "d3"]


def test_S4_1_amend_severity_only_and_both():
    base()
    got = ok(post(FEED, "/advisories/A1/amendments", {"day": 1, "severity": 85}))["advisory"]
    assert got["severity"] == 85 and got["ranges"] == [{"introduced": None, "fixed": "1.1.0"}]
    got = ok(post(FEED, "/advisories/A1/amendments",
                  {"day": 2, "severity": 10,
                   "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}]}))["advisory"]
    assert got["severity"] == 10 and got["ranges"] == [{"introduced": "1.0.0", "fixed": "1.2.0"}]


@pytest.mark.parametrize("body", [
    {"day": 1},                                                   # neither field
    {"day": 1, "ranges": []},                                     # empty ranges
    {"day": 1, "ranges": [{"introduced": None, "fixed": None}] * 11},
    {"day": 1, "severity": 101},
    {"day": 1, "severity": -1},
    {"day": 1, "severity": 5, "package": "libz"},                  # field not for it
    {"day": 1, "severity": "5"},
    {"severity": 5},                                              # no day
])
def test_S4_1_bad_amendment_body_is_422(body):
    base()
    err(post(FEED, "/advisories/A1/amendments", body), 422, "validation_failed")


def test_S4_1_amendment_of_unknown_advisory_is_404_and_wrong_caller_is_403():
    base()
    err(post(FEED, "/advisories/NOPE/amendments", {"day": 1, "severity": 5}), 404, "not_found")
    err(post(T1, "/advisories/A1/amendments", {"day": 1, "severity": 5}), 403, "forbidden")
    err(post(SCANNER, "/advisories/A1/amendments", {"day": 1, "severity": 5}), 403, "forbidden")


def test_S4_1_amendment_below_highest_day_is_stale_and_changes_nothing():
    base()
    ok(release("libq", "1.0.0", day=9), 201)
    err(post(FEED, "/advisories/A1/amendments", {"day": 8, "severity": 99}), 409, "stale_time")
    assert ok(get(OPS, "/advisories/A1"))["advisory"]["severity"] == 50


def test_S4_1_amendment_needs_idempotency_key_and_repeats_exactly():
    base()
    err(post(FEED, "/advisories/A1/amendments", {"day": 1, "severity": 60}, key=None),
        422, "validation_failed")
    key = str(uuid.uuid4())
    first = post(FEED, "/advisories/A1/amendments", {"day": 1, "severity": 60}, key=key)
    again = post(FEED, "/advisories/A1/amendments", {"day": 1, "severity": 60}, key=key)
    assert first.status_code == again.status_code == 200 and first.json() == again.json()
    err(post(FEED, "/advisories/A1/amendments", {"day": 1, "severity": 61}, key=key),
        409, "idempotency_key_reuse")


def test_S4_1_same_ranges_and_severity_is_still_a_change_G3():
    base()
    got = ok(post(FEED, "/advisories/A1/amendments",
                  {"day": 4, "severity": 50,
                   "ranges": [{"introduced": None, "fixed": "1.1.0"}]}))["advisory"]
    assert got["amended_day"] == 4


# ---------- S4-2 withdrawal ----------

def test_S4_2_withdrawal_closes_every_exposure_of_the_advisory():
    base()
    got = ok(post(FEED, "/advisories/A1/withdrawal", {"day": 2}))["advisory"]
    assert got["withdrawn_day"] == 2
    assert exposures() == []
    assert [e["deployment_id"] for e in exposures({"as_of": 1})] == ["d3"]


@pytest.mark.parametrize("body", [{}, {"day": 1, "ranges": []}, {"day": "1"}])
def test_S4_2_bad_withdrawal_body_is_422(body):
    base()
    err(post(FEED, "/advisories/A1/withdrawal", body), 422, "validation_failed")


def test_S4_2_withdrawal_below_highest_day_is_stale_and_unknown_is_404():
    base()
    ok(release("libq", "1.0.0", day=5), 201)
    err(post(FEED, "/advisories/A1/withdrawal", {"day": 4}), 409, "stale_time")
    err(post(FEED, "/advisories/NOPE/withdrawal", {"day": 6}), 404, "not_found")


def test_S4_2_withdrawal_repeats_exactly_by_key():
    base()
    key = str(uuid.uuid4())
    a = post(FEED, "/advisories/A1/withdrawal", {"day": 2}, key=key)
    b = post(FEED, "/advisories/A1/withdrawal", {"day": 2}, key=key)
    assert a.json() == b.json() and a.status_code == b.status_code == 200


# ---------- S4-3 withdrawn advisories ----------

def test_S4_3_withdrawn_advisory_refuses_amend_withdraw_and_flag_with_409_withdrawn():
    base()
    ok(post(FEED, "/advisories/A1/withdrawal", {"day": 2}))
    err(post(FEED, "/advisories/A1/amendments", {"day": 3, "severity": 60}), 409, "withdrawn")
    err(post(FEED, "/advisories/A1/withdrawal", {"day": 3}), 409, "withdrawn")
    err(post(FEED, "/advisories/A1/exploited", {"day": 3}), 409, "withdrawn")


def test_G1_flag_on_withdrawn_checks_body_first_then_withdrawn_then_already_exploited():
    base()
    ok(post(FEED, "/advisories/A1/exploited", {"day": 1}))
    ok(post(FEED, "/advisories/A1/withdrawal", {"day": 2}))
    # body validation (422) comes before withdrawn
    err(post(FEED, "/advisories/A1/exploited", {"day": 3, "since": 4}), 422, "validation_failed")
    # withdrawn comes before already_exploited
    err(post(FEED, "/advisories/A1/exploited", {"day": 3}), 409, "withdrawn")


# ---------- S4-4 record shows current values and the two days ----------

def test_S4_4_record_shows_current_values_and_day_fields():
    base()
    got = ok(get(OPS, "/advisories/A1"))["advisory"]
    assert got["amended_day"] is None and got["withdrawn_day"] is None
    ok(post(FEED, "/advisories/A1/amendments", {"day": 2, "severity": 77}))
    got = ok(get(OPS, "/advisories/A1"))["advisory"]
    assert (got["severity"], got["amended_day"], got["withdrawn_day"]) == (77, 2, None)
    ok(post(FEED, "/advisories/A1/withdrawal", {"day": 3}))
    got = ok(get(OPS, "/advisories/A1"))["advisory"]
    assert got["withdrawn_day"] == 3 and got["amended_day"] == 2


def test_S4_4_publish_response_carries_both_day_fields_as_null():
    ok(release("libz", "1.0.0"), 201)
    got = ok(advisory("A9", [{"introduced": None, "fixed": None}]), 201)["advisory"]
    assert got["amended_day"] is None and got["withdrawn_day"] is None


# ---------- S4-5 exploit with since ----------

def test_S4_5_since_sets_exploited_day_and_absent_since_uses_flag_day():
    base()
    got = ok(post(FEED, "/advisories/A1/exploited", {"day": 5, "since": 2}))["advisory"]
    assert got["exploited_day"] == 2
    base_b = ok(get(OPS, "/advisories/A1"))["advisory"]
    assert base_b["exploited_day"] == 2


def test_S4_5_flag_without_since_uses_its_day():
    base()
    got = ok(post(FEED, "/advisories/A1/exploited", {"day": 4}))["advisory"]
    assert got["exploited_day"] == 4


@pytest.mark.parametrize("since", [-1, 6, "2", None])
def test_S4_5_since_outside_0_to_day_is_422(since):
    base()
    body = {"day": 5, "since": since}
    err(post(FEED, "/advisories/A1/exploited", body), 422, "validation_failed")


def test_S4_5_since_before_publication_is_409_and_equal_is_allowed():
    base()
    ok(release("libz", "1.3.0", day=1), 201)
    ok(advisory("A2", [{"introduced": None, "fixed": None}], day=3, package="libz"), 201)
    err(post(FEED, "/advisories/A2/exploited", {"day": 5, "since": 2}), 409, "before_publication")
    got = ok(post(FEED, "/advisories/A2/exploited", {"day": 5, "since": 3}))["advisory"]
    assert got["exploited_day"] == 3


def test_G1_already_exploited_comes_before_before_publication():
    base()
    ok(release("libz", "1.3.0", day=1), 201)
    ok(advisory("A2", [{"introduced": None, "fixed": None}], day=3), 201)
    ok(post(FEED, "/advisories/A2/exploited", {"day": 4}))
    err(post(FEED, "/advisories/A2/exploited", {"day": 5, "since": 1}),
        409, "already_exploited")


def test_S4_5_exploited_since_moves_fix_by_risk_not_stored_fix_by():
    """An exploit reported with since = 1 weighs ten times on days 1 onward."""
    base()
    ok(post(FEED, "/advisories/A1/exploited", {"day": 5, "since": 1}))
    s_before = summary({"as_of": 0})
    s_after = summary({"as_of": 1})
    assert s_before["risk"] == 1 * 50          # d3 criticality 1, severity 50, not exploited
    assert s_after["risk"] == 1 * 50 * 10      # exploited from day 1 (since)


# ---------- S4-6/S4-7 moments and opening ----------

def test_S4_6_a_scan_opens_at_its_day_and_a_later_scan_closes_it_at_its_day():
    base()
    ok(scan("d1", 2, libz="1.0.0"))
    ok(scan("d1", 4, libz="1.1.0"))
    assert [e["opened_day"] for e in exposures({"deployment_id": "d1"})] == []
    assert [e["deployment_id"] for e in exposures({"as_of": 3})] == ["d1", "d3"]
    assert [e["deployment_id"] for e in exposures({"as_of": 4})] == ["d3"]


def test_S4_7_opened_day_is_the_day_of_the_first_moment_rule_2_holds():
    base()
    ok(advisory("A2", [{"introduced": None, "fixed": "1.2.0"}], day=6), 201)
    ok(scan("d1", 7, libz="1.0.0"))
    d1 = [e for e in exposures({"deployment_id": "d1"}) if e["advisory_id"] == "A2"]
    assert d1[0]["opened_day"] == 7


def test_S4_6_amendment_that_brings_a_version_in_opens_the_exposure_on_its_day():
    base()
    ok(scan("d1", 2, libz="1.1.0"))
    ok(post(FEED, "/advisories/A1/amendments",
            {"day": 3, "ranges": [{"introduced": None, "fixed": "1.2.0"}]}))
    d1 = exposures({"deployment_id": "d1"})
    assert [e["opened_day"] for e in d1] == [3]


def test_S4_6_same_day_requests_apply_in_acceptance_order():
    """Scan on day 5 before amendment on day 5 that brings 1.0.0 in: opens on day 5."""
    base()
    ok(scan("d1", 5, libz="1.0.0"))
    ok(post(FEED, "/advisories/A1/amendments", {"day": 5, "severity": 60}))
    assert [e["opened_day"] for e in exposures({"deployment_id": "d1"})] == [5]


def test_S4_6_a_closed_then_reopened_exposure_is_a_new_one():
    base()
    ok(scan("d1", 2, libz="1.0.0"))
    ok(scan("d1", 3, libz="1.1.0"))
    ok(scan("d1", 4, libz="1.0.0"))
    d1 = exposures({"deployment_id": "d1"})
    assert [e["opened_day"] for e in d1] == [4]


def test_S4_6_no_exposure_before_publication():
    """d2 runs libq 1.0.0 from day 4; A3 is published on day 5, so the exposure opens on 5,
    not on the day of the scan."""
    base()
    ok(release("libq", "1.0.0", day=2), 201)
    ok(scan("d2", 4, libq="1.0.0"))
    ok(advisory("A3", [{"introduced": None, "fixed": None}], day=5, package="libq"), 201)
    a3 = [e for e in exposures({"deployment_id": "d2"}) if e["advisory_id"] == "A3"]
    assert [e["opened_day"] for e in a3] == [5]


# ---------- S4-8 fix_by restated ----------

def test_S4_8_fix_by_follows_the_severity_read_and_overdue_follows_highest_day():
    base()                                         # opened 0, severity 50 -> fix_by 90
    assert exposures()[0]["fix_by"] == 90
    ok(post(FEED, "/advisories/A1/amendments", {"day": 10, "severity": 95}))
    e = exposures()[0]
    assert e["fix_by"] == 7 and e["overdue"] is True
    e_old = exposures({"as_of": 5})[0]
    assert e_old["fix_by"] == 90 and e_old["overdue"] is False


def test_S4_8_fix_by_stays_opened_day_plus_days_for_known_severity_bands():
    base()
    ok(post(FEED, "/advisories/A1/amendments", {"day": 1, "severity": 80}))
    assert exposures()[0]["fix_by"] == 30             # 70 to 89: + 30 from opened 0
    ok(post(FEED, "/advisories/A1/amendments", {"day": 2, "severity": 10}))
    assert exposures()[0]["fix_by"] == 180           # below 40: + 180


# ---------- S4-9 late scans ----------

def test_S4_9_a_late_scan_up_to_14_back_is_accepted_and_opens_at_its_day():
    base()
    ok(release("libq", "1.0.0", day=20), 201)
    ok(scan("d1", 6, libz="1.0.0"))                  # 20 - 14 = 6
    d1 = exposures({"deployment_id": "d1"})
    assert [e["opened_day"] for e in d1] == [6] and d1[0]["fix_by"] == 96


def test_S4_9_lower_than_highest_minus_14_is_stale_time():
    base()
    ok(release("libq", "1.0.0", day=20), 201)
    err(scan("d1", 5, libz="1.0.0"), 409, "stale_time")


def test_S4_9_late_scan_does_not_move_the_highest_accepted_day():
    base()
    ok(release("libq", "1.0.0", day=20), 201)
    ok(scan("d1", 6, libz="1.0.0"))
    err(post(FEED, "/releases", {"package": "libr", "version": "1.0.0", "day": 19}),
        409, "stale_time")
    ok(release("libr", "1.0.0", day=20), 201)


def test_S4_9_a_late_scan_changes_only_until_the_later_scan():
    base()
    ok(scan("d1", 8, libz="1.1.0"))
    ok(scan("d1", 6, libz="1.0.0"))                  # late: exposed from 6 until 8
    assert [e["deployment_id"] for e in exposures({"as_of": 7})] == ["d1", "d3"]
    assert [e["deployment_id"] for e in exposures({"as_of": 8})] == ["d3"]
    # as_of above the highest accepted day (8) is 422 (stage 3)
    err(get(OPS, "/exposures", params={"as_of": 9}), 422, "validation_failed")
    d1 = ok(get(OPS, "/deployments/d1"))["deployment"]
    assert d1["last_scan_day"] == 8
    assert d1["packages"] == [{"ecosystem": "plain", "package": "libz", "version": "1.1.0"}]


def test_S4_9_late_scan_does_not_lower_the_day_a_later_request_must_meet():
    base()
    ok(scan("d1", 8, libz="1.1.0"))
    ok(scan("d1", 6, libz="1.0.0"))
    err(post(FEED, "/releases", {"package": "libr", "version": "1.0.0", "day": 7}),
        409, "stale_time")


def test_S4_9_last_scan_day_is_highest_day_among_scans_not_latest_accepted():
    base()
    ok(scan("d1", 8, libz="1.1.0"))
    ok(scan("d1", 6, libz="1.0.0"))
    assert ok(get(OPS, "/deployments/d1"))["deployment"]["last_scan_day"] == 8


# ---------- S4-10 known with as_of ----------

@pytest.mark.parametrize("path", ["/exposures", "/summary"])
def test_S4_10_known_without_as_of_is_422(path):
    base()
    err(get(OPS, path, params={"known": 0}), 422, "validation_failed")


@pytest.mark.parametrize("params", [
    {"as_of": 0, "known": 1},          # known beyond highest accepted day? (highest is 0)
    {"as_of": 3, "known": 2},          # as_of greater than known
    {"as_of": 0, "known": -1},
    {"as_of": -1, "known": 0},
])
def test_S4_10_known_out_of_range_is_422(params):
    base()
    err(get(OPS, "/exposures", params=params), 422, "validation_failed")
    err(get(OPS, "/summary", params=params), 422, "validation_failed")


def test_S4_10_known_view_excludes_late_scans_accepted_after_a_later_day():
    """day 10 release is the first request with a day greater than 9; the late scan of d1
    on day 5 is accepted after it, so the view at known 9 does not show it."""
    base()
    ok(scan("d2", 2, libz="1.0.0"))
    ok(release("libq", "1.0.0", day=10), 201)
    ok(scan("d1", 5, libz="1.0.0"))                  # late, accepted after day 10
    with_all = [e["deployment_id"] for e in exposures({"as_of": 5})]
    assert "d1" in with_all
    known9 = [e["deployment_id"] for e in exposures({"as_of": 5, "known": 9})]
    assert "d1" not in known9
    known10 = [e["deployment_id"] for e in exposures({"as_of": 5, "known": 10})]
    assert "d1" in known10


def test_S4_10_known_with_as_of_day_is_visible_at_known_end_of_day():
    base()
    ok(scan("d1", 1, libz="1.0.0"))
    ok(release("libq", "1.0.0", day=4), 201)
    got = summary({"as_of": 1, "known": 4})
    assert got["day"] == 1


def test_S4_10_known_must_not_exceed_highest_accepted_day():
    base()
    err(get(OPS, "/exposures", params={"as_of": 0, "known": 1}), 422, "validation_failed")


# ---------- S4-11 acceptances ----------

def test_S4_11_team_accepts_its_own_exposure_and_from_is_the_request_day():
    base()
    got = ok(post(T1, "/acceptances", {"deployment_id": "d3", "advisory_id": "A1",
                                       "until": 20, "day": 5}), 201)
    assert got == {"acceptance": {"deployment_id": "d3", "advisory_id": "A1",
                                  "from": 5, "until": 20}}


def test_S4_11_until_before_day_is_422_and_missing_fields_are_422():
    base()
    err(post(T1, "/acceptances", {"deployment_id": "d3", "advisory_id": "A1",
                                  "until": 4, "day": 5}), 422, "validation_failed")
    err(post(T1, "/acceptances", {"deployment_id": "d3", "advisory_id": "A1",
                                  "day": 5}), 422, "validation_failed")


def test_S4_11_other_teams_deployment_and_unknown_deployment_are_404_to_a_team():
    base()
    err(post(T2, "/acceptances", {"deployment_id": "d3", "advisory_id": "A1",
                                  "until": 20, "day": 5}), 404, "not_found")
    err(post(T1, "/acceptances", {"deployment_id": "dX", "advisory_id": "A1",
                                  "until": 20, "day": 5}), 404, "not_found")


def test_S4_11_no_open_exposure_including_unknown_advisory_is_409_not_exposed():
    base()
    err(post(T1, "/acceptances", {"deployment_id": "d1", "advisory_id": "A1",
                                  "until": 20, "day": 5}), 409, "not_exposed")
    err(post(T1, "/acceptances", {"deployment_id": "d3", "advisory_id": "NOPE",
                                  "until": 20, "day": 5}), 409, "not_exposed")


def test_S4_11_feed_and_scanner_cannot_accept_and_ops_can():
    base()
    err(post(FEED, "/acceptances", {"deployment_id": "d3", "advisory_id": "A1",
                                    "until": 20, "day": 5}), 403, "forbidden")
    err(post(SCANNER, "/acceptances", {"deployment_id": "d3", "advisory_id": "A1",
                                       "until": 20, "day": 5}), 403, "forbidden")
    ok(post(OPS, "/acceptances", {"deployment_id": "d3", "advisory_id": "A1",
                                  "until": 20, "day": 5}), 201)


def test_S4_11_acceptance_repeats_exactly_by_key_and_is_idempotent():
    base()
    key = str(uuid.uuid4())
    a = post(T1, "/acceptances", {"deployment_id": "d3", "advisory_id": "A1",
                                  "until": 20, "day": 5}, key=key)
    b = post(T1, "/acceptances", {"deployment_id": "d3", "advisory_id": "A1",
                                  "until": 20, "day": 5}, key=key)
    assert a.status_code == b.status_code == 201 and a.json() == b.json()


def test_S4_11_acceptance_on_a_withdrawn_advisory_is_not_exposed():
    base()
    ok(post(FEED, "/advisories/A1/withdrawal", {"day": 2}))
    err(post(T1, "/acceptances", {"deployment_id": "d3", "advisory_id": "A1",
                                  "until": 20, "day": 3}), 409, "not_exposed")


# ---------- S4-12 accepted exposures ----------

def test_S4_12_accepted_until_and_weight_zero_and_not_overdue_on_accepted_day():
    base()
    ok(post(FEED, "/advisories/A1/amendments", {"day": 1, "severity": 95}))   # fix_by 7
    ok(post(T1, "/acceptances", {"deployment_id": "d3", "advisory_id": "A1",
                                 "until": 20, "day": 5}), 201)
    ok(release("libq", "1.0.0", day=10), 201)                                 # day 10 read
    e = exposures()[0]
    assert e["accepted_until"] == 20 and e["overdue"] is False
    s = summary()
    assert s["risk"] == 0 and s["overdue"] == 0 and s["open_exposures"] == 1


def test_S4_12_accepted_until_is_null_outside_the_acceptance_and_risk_counts_again():
    base()
    ok(post(T1, "/acceptances", {"deployment_id": "d3", "advisory_id": "A1",
                                 "until": 8, "day": 5}), 201)
    assert exposures({"as_of": 4})[0]["accepted_until"] is None
    assert summary({"as_of": 4})["risk"] == 1 * 50
    ok(release("libq", "1.0.0", day=9), 201)
    assert exposures()[0]["accepted_until"] is None
    assert summary()["risk"] == 1 * 50 and summary()["overdue"] == 0


def test_S4_12_accepted_until_is_the_highest_until_covering_the_day_read():
    base()
    ok(post(T1, "/acceptances", {"deployment_id": "d3", "advisory_id": "A1",
                                 "until": 12, "day": 5}), 201)
    ok(post(T1, "/acceptances", {"deployment_id": "d3", "advisory_id": "A1",
                                 "until": 20, "day": 6}), 201)
    ok(release("libq", "1.0.0", day=7), 201)
    assert exposures()[0]["accepted_until"] == 20


def test_S4_12_rule_4_does_not_count_an_exposure_accepted_on_the_plan_day():
    """d3's exposure is accepted on day 5 and 1.1.0 would close it, but the plan on day 5 must
    not upgrade d3 for it (the starting policy leaves it off, and it does not count for rule 4)."""
    base()
    ok(post(T1, "/acceptances", {"deployment_id": "d3", "advisory_id": "A1",
                                 "until": 20, "day": 5}), 201)
    got = ok(post(OPS, "/plans", {"day": 5, "slots": 3}), 201)["plan"]
    assert [u for u in got["upgrades"] if u["deployment_id"] == "d3"] == []


# ---------- S4-13 failed upgrades ----------

def test_S4_13_an_upgrade_not_carried_out_leaves_the_deployment_as_it_was():
    base()
    ok(scan("d1", 1, libz="1.0.0"))
    got = ok(post(OPS, "/plans", {"day": 2, "slots": 2}), 201)["plan"]
    assert any(u["deployment_id"] == "d1" and u["version"] == "1.1.0"
               for u in got["upgrades"])
    # nobody carries it out: the scanner reports the old version again
    ok(scan("d1", 3, libz="1.0.0"))
    d1 = ok(get(OPS, "/deployments/d1"))["deployment"]
    assert d1["packages"] == [{"ecosystem": "plain", "package": "libz", "version": "1.0.0"}]
    assert set(d1) == {"deployment_id", "team_id", "criticality", "windows", "packages",
                       "last_scan_day"}
    assert any(e["deployment_id"] == "d1" for e in exposures())


# ---------- S4-14 import ----------

def stage3_doc():
    return json.loads((FIXTURES / "stage3_export.json").read_text())


def test_S4_14_import_of_a_stage_3_export_restores_the_quarter():
    base()
    doc = stage3_doc()
    r = req("POST", "/_test/import", json=doc, key=None, timeout=10)
    assert r.status_code == 204, (r.status_code, r.text)
    got = ok(get(OPS, "/exposures", params={"as_of": 7}))["exposures"]
    assert [e["deployment_id"] for e in got] == ["d1", "d3"]


def test_S4_14_after_a_stage_3_import_a_scan_before_the_highest_day_is_stale():
    base()
    assert req("POST", "/_test/import", json=stage3_doc(), key=None, timeout=10).status_code == 204
    # the stage-3 fixture's highest recorded day is 7
    err(scan("d1", 6, libz="1.0.0"), 409, "stale_time")
    ok(scan("d1", 7, libz="1.1.0"))


def test_S4_14_known_below_the_highest_recorded_day_is_422_after_import():
    base()
    assert req("POST", "/_test/import", json=stage3_doc(), key=None, timeout=10).status_code == 204
    err(get(OPS, "/exposures", params={"as_of": 3, "known": 4}), 422, "validation_failed")


def test_S4_14_import_of_a_document_the_service_did_not_produce_is_422_and_changes_nothing():
    base()
    bad = {"format": "nope", "mac": "x"}
    err(req("POST", "/_test/import", json=bad, key=None, timeout=10), 422, "validation_failed")
    assert len(exposures()) == 1


def test_S4_14_own_export_round_trip_repeats_completed_responses():
    """A response completed before the service's own export repeats exactly after import."""
    base()
    key = str(uuid.uuid4())
    first = post(FEED, "/releases", {"package": "libq", "version": "1.0.0", "day": 6}, key=key)
    assert first.status_code == 201
    doc = ok(req("GET", "/_test/export", key=None, timeout=10))
    assert req("POST", "/_test/import", json=doc, key=None, timeout=10).status_code == 204
    again = post(FEED, "/releases", {"package": "libq", "version": "1.0.0", "day": 6}, key=key)
    assert again.status_code == 201 and again.json() == first.json()


# ---------- S4-15 starting policy ----------

def test_S4_15_starting_policy_leaves_an_accepted_exposure_off_the_plan():
    base()
    ok(post(T1, "/acceptances", {"deployment_id": "d3", "advisory_id": "A1",
                                 "until": 20, "day": 5}), 201)
    got = ok(post(OPS, "/plans", {"day": 5, "slots": 3}), 201)["plan"]
    assert got["upgrades"] == [] or all(u["deployment_id"] != "d3" for u in got["upgrades"])


# ---------- S4 reads: as_of together with known, query order ----------

def test_G10_query_order_limit_after_as_of_known_ecosystem_then_404():
    base()
    err(get(OPS, "/exposures", params={"limit": 0, "as_of": 99, "known": 99}),
        422, "validation_failed")
    err(get(OPS, "/exposures", params={"as_of": 99, "known": 99}),
        422, "validation_failed")
    err(get(OPS, "/exposures", params={"deployment_id": "nope", "as_of": 0, "known": 0}),
        404, "not_found")
