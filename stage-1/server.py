#!/usr/bin/env python3
"""Exposure service, stage 1. Python standard library only.

State is an append-only journal of requests. Every state-changing request is
appended to the journal and fsynced before its response is sent. On start the
journal is replayed, and every replayed response must equal the recorded one.
Export and import use the same journal.
"""
import bisect
import hashlib
import hmac
import json
import os
import re
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

FORMAT = "exposure-state-v1"
EXPORT_KEY = b"exposure-stage1-export-v1"
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
VER_RE = re.compile(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})")
BAD = object()  # marks a request body that is not valid JSON


class ApiError(Exception):
    def __init__(self, status, code, message=None):
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message or code.replace("_", " ")


class ReplayError(Exception):
    pass


def invalid(message="validation failed"):
    return ApiError(422, "validation_failed", message)


def error_body(err):
    return {"error": {"code": err.code, "message": err.message}}


def canon(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _reject_constant(name):
    raise ValueError(name)


def parse_body(raw):
    if not raw:
        return BAD
    try:
        return json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError):
        return BAD


# ---------------------------------------------------------------- validation

def v_obj(value, required, optional=()):
    if not isinstance(value, dict):
        raise invalid("expected a JSON object")
    allowed = set(required) | set(optional)
    for key in value:
        if key not in allowed:
            raise invalid("unexpected field " + key)
    for key in required:
        if key not in value:
            raise invalid("missing field " + key)
    return value


def v_int(value, lo, hi, name):
    if type(value) is not int or value < lo or value > hi:
        raise invalid("%s must be an integer from %d to %d" % (name, lo, hi))
    return value


def v_day(value):
    if type(value) is not int or value < 0:
        raise invalid("day must be an integer of 0 or more")
    return value


def v_pattern(value, regex, name):
    if not isinstance(value, str) or not regex.fullmatch(value):
        raise invalid(name + " is malformed")
    return value


def vt(text):
    return tuple(int(part) for part in text.split("."))


def v_version(value):
    if not isinstance(value, str) or not VER_RE.fullmatch(value):
        raise invalid("version is malformed")
    return value, vt(value)


def v_range(value):
    obj = v_obj(value, ["introduced", "fixed"])
    out = {}
    bounds = {}
    for key in ("introduced", "fixed"):
        if obj[key] is None:
            out[key] = None
            bounds[key] = None
        else:
            text, tup = v_version(obj[key])
            out[key] = text
            bounds[key] = tup
    lo, hi = bounds["introduced"], bounds["fixed"]
    if lo is not None and hi is not None and not lo < hi:
        raise invalid("introduced must be older than fixed")
    return out, (lo, hi)


def v_token(value):
    if not isinstance(value, str) or value == "":
        raise invalid("token must be a non-empty string")
    return value


# ---------------------------------------------------------------- domain

def inside(rec, version):
    for lo, hi in rec["ranges"]:
        if (lo is None or version >= lo) and (hi is None or version < hi):
            return True
    return False


def fix_offset(severity):
    if severity >= 90:
        return 7
    if severity >= 70:
        return 30
    if severity >= 40:
        return 90
    return 180


def weight(dep, rec, exposure, day):
    w = dep["crit"] * rec["severity"]
    if rec["exploited_day"] is not None and rec["exploited_day"] <= day:
        w *= 10
    if day > exposure["fix_by"]:
        w *= 5
    return w


def dep_repr(dep_id, dep):
    return {
        "deployment_id": dep_id,
        "team_id": dep["team"],
        "criticality": dep["crit"],
        "windows": list(dep["windows"]),
        "packages": [{"package": p, "version": dep["packages"][p]}
                     for p in sorted(dep["packages"])],
        "last_scan_day": dep["last_scan"],
    }


def adv_repr(adv_id, rec):
    return {
        "advisory_id": adv_id,
        "package": rec["package"],
        "ranges": rec["ranges_out"],
        "severity": rec["severity"],
        "likelihood": rec["likelihood"],
        "published_day": rec["published_day"],
        "exploited_day": rec["exploited_day"],
    }


class State:
    def __init__(self):
        self.highest = 0
        self.teams = set()
        self.deployments = {}      # id -> {team, crit, windows, packages, last_scan}
        self.tokens = {}           # token -> identity
        self.identity_token = {}   # identity -> current token
        self.held = set()          # every token ever given out
        self.releases = {}         # package -> {version text: day}
        self.rel_versions = {}     # package -> sorted list of version tuples
        self.advisories = {}       # id -> record
        self.adv_by_pkg = {}       # package -> [advisory ids]
        self.exposures = {}        # deployment id -> {advisory id: {opened_day, fix_by}}
        self.plan_days = set()
        self.idem = {}             # (identity, key) -> {path, body, status, resp}

    def add_identity(self, ident, token):
        self.tokens[token] = ident
        self.identity_token[ident] = token
        self.held.add(token)


def build_reset(body):
    obj = v_obj(body, ["teams", "deployments", "feed_token", "scanner_token", "ops_token"])
    if not isinstance(obj["teams"], list) or not isinstance(obj["deployments"], list):
        raise invalid("teams and deployments must be lists")
    st = State()
    seen_tokens = set()

    def take_token(value):
        token = v_token(value)
        if token in seen_tokens:
            raise invalid("tokens must be unique")
        seen_tokens.add(token)
        return token

    feed = take_token(obj["feed_token"])
    scanner = take_token(obj["scanner_token"])
    ops = take_token(obj["ops_token"])
    for item in obj["teams"]:
        team = v_obj(item, ["team_id", "token"])
        team_id = v_pattern(team["team_id"], ID_RE, "team_id")
        if team_id in st.teams:
            raise invalid("team ids must be unique")
        st.teams.add(team_id)
        st.add_identity("team:" + team_id, take_token(team["token"]))
    st.add_identity("role:feed", feed)
    st.add_identity("role:scanner", scanner)
    st.add_identity("role:ops", ops)
    for item in obj["deployments"]:
        dep = v_obj(item, ["deployment_id", "team_id", "criticality", "windows"])
        dep_id = v_pattern(dep["deployment_id"], ID_RE, "deployment_id")
        if dep_id in st.deployments:
            raise invalid("deployment ids must be unique")
        team_id = v_pattern(dep["team_id"], ID_RE, "team_id")
        if team_id not in st.teams:
            raise invalid("deployment team is not listed")
        crit = v_int(dep["criticality"], 1, 5, "criticality")
        windows = dep["windows"]
        if not isinstance(windows, list) or not windows:
            raise invalid("windows must be a non-empty list")
        for window in windows:
            v_int(window, 0, 6, "window")
        if len(set(windows)) != len(windows):
            raise invalid("windows must be distinct")
        st.deployments[dep_id] = {"team": team_id, "crit": crit, "windows": list(windows),
                                  "packages": {}, "last_scan": None}
    return st


def publish_advisory(st, adv_id, rec, day):
    for dep_id, dep in st.deployments.items():
        version = dep["packages"].get(rec["package"])
        if version is not None and inside(rec, vt(version)):
            st.exposures.setdefault(dep_id, {})[adv_id] = {
                "opened_day": day, "fix_by": day + fix_offset(rec["severity"])}


def apply_scan(st, dep_id, day, packages):
    dep = st.deployments[dep_id]
    holding = {}
    for pkg, _text, version in packages:
        for adv_id in st.adv_by_pkg.get(pkg, ()):
            rec = st.advisories[adv_id]
            if inside(rec, version):
                holding[adv_id] = rec
    current = st.exposures.setdefault(dep_id, {})
    for adv_id in list(current):
        if adv_id not in holding:
            del current[adv_id]
    for adv_id, rec in holding.items():
        if adv_id not in current:
            current[adv_id] = {"opened_day": day,
                               "fix_by": day + fix_offset(rec["severity"])}
    dep["packages"] = {pkg: text for pkg, text, _v in packages}
    dep["last_scan"] = day


def compute_plan(st, day, slots):
    ranked = []
    for dep_id in sorted(st.deployments):
        dep = st.deployments[dep_id]
        if (day % 7) not in dep["windows"]:
            continue
        exps = st.exposures.get(dep_id)
        if not exps:
            continue
        by_pkg = {}
        for adv_id, exposure in exps.items():
            rec = st.advisories[adv_id]
            by_pkg.setdefault(rec["package"], []).append((rec, exposure))
        for pkg in sorted(by_pkg):
            versions = st.rel_versions[pkg]
            count = len(versions)
            running = bisect.bisect_left(versions, vt(dep["packages"][pkg]))
            group = by_pkg[pkg]
            spans = []
            cands = set()
            if running + 1 < count:
                cands.add(running + 1)
            for rec, _exposure in group:
                span = []
                for lo_v, hi_v in rec["ranges"]:
                    lo = 0 if lo_v is None else bisect.bisect_left(versions, lo_v)
                    hi = count if hi_v is None else bisect.bisect_left(versions, hi_v)
                    span.append((lo, hi))
                    for edge in (lo, hi):
                        if running < edge < count:
                            cands.add(edge)
                spans.append(span)
            best = None
            for cand in cands:
                total = 0
                closed = 0
                for (rec, exposure), span in zip(group, spans):
                    if any(lo <= cand < hi for lo, hi in span):
                        continue
                    total += weight(dep, rec, exposure, day)
                    closed += 1
                if closed == 0:
                    continue
                key = (total, closed, -cand)
                if best is None or key > best[0]:
                    best = (key, cand)
            if best is not None:
                ranked.append((best[0][0], dep_id, pkg,
                               ".".join(str(x) for x in versions[best[1]])))
    ranked.sort(key=lambda r: (-r[0], r[1], r[2]))
    return [{"deployment_id": d, "package": p, "version": v} for _w, d, p, v in ranked[:slots]]


# ---------------------------------------------------------------- mutations

def prep_release(st, ident, params, body):
    obj = v_obj(body, ["package", "version", "day"])
    pkg = v_pattern(obj["package"], NAME_RE, "package")
    text, version = v_version(obj["version"])
    return {"day": v_day(obj["day"]), "pkg": pkg, "text": text, "version": version}


def exec_release(st, ident, a):
    if a["text"] in st.releases.get(a["pkg"], {}):
        raise ApiError(409, "already_released")
    st.releases.setdefault(a["pkg"], {})[a["text"]] = a["day"]
    bisect.insort(st.rel_versions.setdefault(a["pkg"], []), a["version"])
    return 201, {"release": {"package": a["pkg"], "version": a["text"], "day": a["day"]}}


def prep_advisory(st, ident, params, body):
    obj = v_obj(body, ["advisory_id", "package", "ranges", "severity", "likelihood", "day"])
    adv_id = v_pattern(obj["advisory_id"], ID_RE, "advisory_id")
    pkg = v_pattern(obj["package"], NAME_RE, "package")
    ranges = obj["ranges"]
    if not isinstance(ranges, list) or not 1 <= len(ranges) <= 10:
        raise invalid("ranges must hold 1 to 10 ranges")
    parsed = [v_range(item) for item in ranges]
    return {"day": v_day(obj["day"]), "id": adv_id, "pkg": pkg,
            "ranges_out": [out for out, _t in parsed],
            "ranges": [t for _o, t in parsed],
            "severity": v_int(obj["severity"], 0, 100, "severity"),
            "likelihood": v_int(obj["likelihood"], 0, 1000, "likelihood")}


def exec_advisory(st, ident, a):
    if a["id"] in st.advisories:
        raise ApiError(409, "already_exists")
    rec = {"package": a["pkg"], "ranges_out": a["ranges_out"], "ranges": a["ranges"],
           "severity": a["severity"], "likelihood": a["likelihood"],
           "published_day": a["day"], "exploited_day": None}
    st.advisories[a["id"]] = rec
    st.adv_by_pkg.setdefault(a["pkg"], []).append(a["id"])
    publish_advisory(st, a["id"], rec, a["day"])
    return 201, {"advisory": adv_repr(a["id"], rec)}


def prep_exploit(st, ident, params, body):
    if params["id"] not in st.advisories:
        raise ApiError(404, "not_found", "no such advisory")
    obj = v_obj(body, ["day"])
    return {"day": v_day(obj["day"]), "id": params["id"]}


def exec_exploit(st, ident, a):
    rec = st.advisories[a["id"]]
    if rec["exploited_day"] is not None:
        raise ApiError(409, "already_exploited")
    rec["exploited_day"] = a["day"]
    return 200, {"advisory": adv_repr(a["id"], rec)}


def prep_scan(st, ident, params, body):
    if params["id"] not in st.deployments:
        raise ApiError(404, "not_found", "no such deployment")
    obj = v_obj(body, ["day", "packages"])
    if not isinstance(obj["packages"], list):
        raise invalid("packages must be a list")
    packages = []
    seen = set()
    for item in obj["packages"]:
        entry = v_obj(item, ["package", "version"])
        pkg = v_pattern(entry["package"], NAME_RE, "package")
        text, version = v_version(entry["version"])
        if pkg in seen:
            raise invalid("package listed twice")
        seen.add(pkg)
        packages.append((pkg, text, version))
    return {"day": v_day(obj["day"]), "dep": params["id"], "packages": packages}


def exec_scan(st, ident, a):
    for pkg, text, _v in a["packages"]:
        if text not in st.releases.get(pkg, {}):
            raise ApiError(409, "unknown_release")
    apply_scan(st, a["dep"], a["day"], a["packages"])
    return 200, {"deployment": dep_repr(a["dep"], st.deployments[a["dep"]])}


def prep_change(st, ident, params, body):
    if params["id"] not in st.deployments:
        raise ApiError(404, "not_found", "no such deployment")
    obj = v_obj(body, ["day"], ["criticality", "windows"])
    if "criticality" not in obj and "windows" not in obj:
        raise invalid("a change needs criticality or windows")
    a = {"day": v_day(obj["day"]), "dep": params["id"]}
    if "criticality" in obj:
        a["crit"] = v_int(obj["criticality"], 1, 5, "criticality")
    if "windows" in obj:
        windows = obj["windows"]
        if not isinstance(windows, list) or not windows:
            raise invalid("windows must be a non-empty list")
        for window in windows:
            v_int(window, 0, 6, "window")
        if len(set(windows)) != len(windows):
            raise invalid("windows must be distinct")
        a["windows"] = list(windows)
    return a


def exec_change(st, ident, a):
    dep = st.deployments[a["dep"]]
    if "crit" in a:
        dep["crit"] = a["crit"]
    if "windows" in a:
        dep["windows"] = a["windows"]
    return 200, {"deployment": dep_repr(a["dep"], dep)}


def prep_token(st, ident, params, body):
    if isinstance(body, dict) and "role" in body:
        obj = v_obj(body, ["role", "token", "day"])
        if obj["role"] not in ("feed", "scanner"):
            raise invalid("role must be feed or scanner")
        target = "role:" + obj["role"]
        shown = {"role": obj["role"]}
    else:
        obj = v_obj(body, ["team_id", "token", "day"])
        team_id = v_pattern(obj["team_id"], ID_RE, "team_id")
        target = "team:" + team_id
        shown = {"team_id": team_id}
    return {"day": v_day(obj["day"]), "token": v_token(obj["token"]),
            "target": target, "shown": shown}


def exec_token(st, ident, a):
    if a["target"].startswith("team:") and a["target"][5:] not in st.teams:
        raise ApiError(404, "not_found", "no such team")
    if a["token"] in st.held:
        raise ApiError(409, "token_taken")
    old = st.identity_token.get(a["target"])
    if old is not None:
        st.tokens.pop(old, None)
    st.add_identity(a["target"], a["token"])
    shown = dict(a["shown"])
    shown["day"] = a["day"]
    return 200, {"token": shown}


def prep_plan(st, ident, params, body):
    obj = v_obj(body, ["day", "slots"])
    return {"day": v_day(obj["day"]), "slots": v_int(obj["slots"], 0, 1000, "slots")}


def exec_plan(st, ident, a):
    if a["day"] in st.plan_days:
        raise ApiError(409, "already_planned")
    upgrades = compute_plan(st, a["day"], a["slots"])
    st.plan_days.add(a["day"])
    return 201, {"plan": {"day": a["day"], "slots": a["slots"], "upgrades": upgrades}}


MUTATIONS = {
    "release": {"roles": {"feed"}, "prep": prep_release, "exec": exec_release},
    "advisory": {"roles": {"feed"}, "prep": prep_advisory, "exec": exec_advisory},
    "exploit": {"roles": {"feed"}, "prep": prep_exploit, "exec": exec_exploit},
    "scan": {"roles": {"scanner"}, "prep": prep_scan, "exec": exec_scan},
    "change": {"roles": {"ops"}, "prep": prep_change, "exec": exec_change},
    "token": {"roles": {"ops"}, "prep": prep_token, "exec": exec_token},
    "plan": {"roles": {"ops"}, "prep": prep_plan, "exec": exec_plan},
}

PATTERNS = [
    (r"/health", {"GET": "health"}),
    (r"/_test/reset", {"POST": "reset"}),
    (r"/_test/export", {"GET": "export"}),
    (r"/_test/import", {"POST": "import"}),
    (r"/releases", {"POST": "release"}),
    (r"/advisories", {"POST": "advisory"}),
    (r"/advisories/([^/]+)", {"GET": "advisory_get"}),
    (r"/advisories/([^/]+)/exploited", {"POST": "exploit"}),
    (r"/deployments/([^/]+)", {"GET": "deployment_get"}),
    (r"/deployments/([^/]+)/scans", {"POST": "scan"}),
    (r"/deployments/([^/]+)/changes", {"POST": "change"}),
    (r"/exposures", {"GET": "exposures"}),
    (r"/plans", {"POST": "plan"}),
    (r"/summary", {"GET": "summary"}),
    (r"/tokens", {"POST": "token"}),
]


def route(method, path):
    for pattern, methods in PATTERNS:
        match = re.fullmatch(pattern, path)
        if match is None:
            continue
        if method not in methods:
            raise ApiError(405, "method_not_allowed")
        params = {"id": match.group(1)} if match.groups() else {}
        return methods[method], params
    raise ApiError(404, "not_found", "no such route")


def kind_of(ident):
    return "team" if ident.startswith("team:") else ident[5:]


# ---------------------------------------------------------------- service

class Service:
    def __init__(self, data_dir):
        os.makedirs(data_dir, exist_ok=True)
        self.path = os.path.join(data_dir, "journal.jsonl")
        self.lock = threading.Lock()
        self.st = State()
        self.journal = []
        self.fh = None
        if os.path.exists(self.path):
            with open(self.path, "rb") as f:
                data = f.read()
            complete = data.split(b"\n")
            clean = data.endswith(b"\n")
            for line in complete[:-1]:
                entry = json.loads(line.decode("utf-8"))
                self._apply_entry(entry)
                self.journal.append(entry)
            if not clean:
                # A torn last line was never acknowledged; drop it before appending.
                self._rewrite(self.journal)
        self.fh = open(self.path, "ab")

    # -- journal -------------------------------------------------------
    def _append(self, entry):
        self.fh.write((canon(entry) + "\n").encode("utf-8"))
        self.fh.flush()
        os.fsync(self.fh.fileno())
        self.journal.append(entry)

    def _rewrite(self, entries):
        tmp = self.path + ".tmp"
        with open(tmp, "wb") as f:
            for entry in entries:
                f.write((canon(entry) + "\n").encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        dir_fd = os.open(os.path.dirname(self.path) or ".", os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        if self.fh is not None:
            self.fh.close()
        self.fh = open(self.path, "ab")

    def _apply_entry(self, entry):
        if entry["m"] == "POST" and entry["p"] == "/_test/reset":
            try:
                self.st = build_reset(entry["b"])
                status, resp = 204, None
            except ApiError as err:
                status, resp = err.status, error_body(err)
        else:
            name, params = route(entry["m"], entry["p"])
            try:
                status, resp, _e = self.mutate(entry["c"], entry["m"], entry["p"], params,
                                               entry["k"], entry["b"], name)
            except ApiError as err:
                status, resp = err.status, error_body(err)
        if status != entry["s"] or resp != entry["r"]:
            raise ReplayError("journal replay diverged at %s" % entry["p"])

    # -- auth ----------------------------------------------------------
    def _auth(self, headers):
        value = headers.get("Authorization") or ""
        if not value.startswith("Bearer "):
            raise ApiError(401, "unauthenticated")
        ident = self.st.tokens.get(value[7:])
        if value[7:] == "" or ident is None:
            raise ApiError(401, "unauthenticated")
        return ident

    # -- mutations -----------------------------------------------------
    def mutate(self, ident, method, path, params, key, body, name):
        """Returns (status, response, journal_entry_or_None). Raises ApiError
        only for refusals that happen before the idempotency stage."""
        spec = MUTATIONS[name]
        if kind_of(ident) not in spec["roles"]:
            raise ApiError(403, "forbidden")
        a = spec["prep"](self.st, ident, params, body)
        if key is None or not 1 <= len(key) <= 200:
            raise invalid("Idempotency-Key header of 1 to 200 characters is required")
        body_text = canon(body)
        record = self.st.idem.get((ident, key))
        if record is not None:
            if record["path"] == path and record["body"] == body_text:
                return record["status"], record["resp"], None
            raise ApiError(409, "idempotency_key_reuse")
        try:
            if a["day"] < self.st.highest:
                raise ApiError(409, "stale_time")
            status, resp = spec["exec"](self.st, ident, a)
            self.st.highest = a["day"]
        except ApiError as err:
            status, resp = err.status, error_body(err)
        self.st.idem[(ident, key)] = {"path": path, "body": body_text,
                                      "status": status, "resp": resp}
        entry = {"c": ident, "m": method, "p": path, "k": key, "b": body,
                 "s": status, "r": resp}
        return status, resp, entry

    # -- reads ---------------------------------------------------------
    def _read(self, ident, name, params, query):
        kind = kind_of(ident)
        team = ident[5:] if kind == "team" else None
        st = self.st
        if name == "advisory_get":
            if kind != "ops":
                raise ApiError(403, "forbidden")
            rec = st.advisories.get(params["id"])
            if rec is None:
                raise ApiError(404, "not_found", "no such advisory")
            return 200, {"advisory": adv_repr(params["id"], rec)}
        if name == "deployment_get":
            if kind not in ("team", "ops"):
                raise ApiError(403, "forbidden")
            dep = st.deployments.get(params["id"])
            if dep is None or (team is not None and dep["team"] != team):
                raise ApiError(404, "not_found", "no such deployment")
            return 200, {"deployment": dep_repr(params["id"], dep)}
        if name == "summary":
            if kind != "ops":
                raise ApiError(403, "forbidden")
            return 200, self._summary()
        if name == "exposures":
            if kind not in ("team", "ops"):
                raise ApiError(403, "forbidden")
            return 200, self._exposures(team, query)
        raise ApiError(404, "not_found", "no such route")

    def _summary(self):
        st = self.st
        day = st.highest
        open_count = overdue = exploited = risk = 0
        for dep_id, exps in st.exposures.items():
            dep = st.deployments[dep_id]
            for adv_id, exposure in exps.items():
                rec = st.advisories[adv_id]
                open_count += 1
                if day > exposure["fix_by"]:
                    overdue += 1
                if rec["exploited_day"] is not None:
                    exploited += 1
                risk += weight(dep, rec, exposure, day)
        return {"day": day, "open_exposures": open_count, "overdue": overdue,
                "exploited_open": exploited, "risk": risk}

    def _exposures(self, team, query):
        st = self.st

        def single(name):
            values = query.get(name)
            if not values:
                return None
            if len(values) > 1:
                raise invalid(name + " given more than once")
            return values[0]

        dep_filter = single("deployment_id")
        if dep_filter is not None:
            dep = st.deployments.get(dep_filter)
            if dep is None or (team is not None and dep["team"] != team):
                raise ApiError(404, "not_found", "no such deployment")
        limit_text = single("limit")
        if limit_text is None:
            limit = 100
        else:
            if not re.fullmatch(r"[0-9]+", limit_text):
                raise invalid("limit is malformed")
            limit = int(limit_text)
            if not 1 <= limit <= 500:
                raise invalid("limit must be from 1 to 500")
        after_text = single("after")
        after = None
        if after_text is not None:
            match = re.fullmatch(r"([^/]+)/([^/]+)", after_text)
            if match is None or not ID_RE.fullmatch(match.group(1)) \
                    or not ID_RE.fullmatch(match.group(2)):
                raise invalid("after is malformed")
            after = (match.group(1), match.group(2))
        keys = []
        for dep_id in sorted(st.exposures):
            if dep_filter is not None and dep_id != dep_filter:
                continue
            if team is not None and st.deployments[dep_id]["team"] != team:
                continue
            for adv_id in sorted(st.exposures[dep_id]):
                keys.append((dep_id, adv_id))
        if after is not None:
            keys = [k for k in keys if k > after]
        page = keys[:limit]
        rows = []
        for dep_id, adv_id in page:
            dep = st.deployments[dep_id]
            rec = st.advisories[adv_id]
            exposure = st.exposures[dep_id][adv_id]
            rows.append({
                "deployment_id": dep_id,
                "advisory_id": adv_id,
                "package": rec["package"],
                "version": dep["packages"][rec["package"]],
                "opened_day": exposure["opened_day"],
                "fix_by": exposure["fix_by"],
                "exploited": rec["exploited_day"] is not None,
                "overdue": st.highest > exposure["fix_by"],
            })
        return {"exposures": rows, "has_more": len(keys) > limit}

    # -- test endpoints ------------------------------------------------
    def _reset(self, raw):
        body = parse_body(raw)
        state = build_reset(body)
        entry = {"c": None, "m": "POST", "p": "/_test/reset", "k": None,
                 "b": body, "s": 204, "r": None}
        with self.lock:
            self.st = state
            self.journal = [entry]
            self._rewrite(self.journal)
        return 204, None

    def _export(self):
        with self.lock:
            entries = list(self.journal)
        mac = hmac.new(EXPORT_KEY, canon(entries).encode("utf-8"), hashlib.sha256).hexdigest()
        return 200, {"format": FORMAT, "entries": entries, "mac": mac}

    def _import(self, raw):
        doc = v_obj(parse_body(raw), ["format", "entries", "mac"])
        entries = doc["entries"]
        if doc["format"] != FORMAT or not isinstance(entries, list) or not entries \
                or not isinstance(doc["mac"], str):
            raise invalid("not a document produced by this service")
        expected = hmac.new(EXPORT_KEY, canon(entries).encode("utf-8"),
                            hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, doc["mac"]):
            raise invalid("not a document produced by this service")
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != {"c", "m", "p", "k", "b", "s", "r"}:
                raise invalid("malformed journal entry")
        if entries[0]["p"] != "/_test/reset":
            raise invalid("document must begin with a reset")
        with self.lock:
            saved = (self.st, self.journal)
            self.st = State()
            self.journal = []
            try:
                for entry in entries:
                    self._apply_entry(entry)
                    self.journal.append(entry)
            except Exception:
                self.st, self.journal = saved
                raise invalid("document does not replay")
            self._rewrite(self.journal)
        return 204, None

    # -- entry point ---------------------------------------------------
    def handle(self, method, target, headers, raw):
        parts = urlsplit(target)
        try:
            name, params = route(method, parts.path)
            if name == "health":
                return 200, {"status": "ok"}
            if name == "reset":
                return self._reset(raw)
            if name == "export":
                return self._export()
            if name == "import":
                return self._import(raw)
            with self.lock:
                ident = self._auth(headers)
                if name in MUTATIONS:
                    status, resp, entry = self.mutate(
                        ident, method, parts.path, params,
                        headers.get("Idempotency-Key"), parse_body(raw), name)
                    if entry is not None:
                        self._append(entry)
                    return status, resp
                return self._read(ident, name, params, parse_qs(parts.query, keep_blank_values=True))
        except ApiError as err:
            return err.status, error_body(err)


SERVICE = None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "exposure/1"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass

    def _serve(self):
        try:
            raw = read_body(self)
        except (ValueError, OSError):
            self.close_connection = True
            send(self, 422, error_body(invalid("malformed request body")))
            return
        try:
            status, payload = SERVICE.handle(self.command, self.path, self.headers, raw)
        except Exception:
            traceback.print_exc(file=sys.stderr)
            status, payload = 500, {"error": {"code": "internal", "message": "internal error"}}
        send(self, status, payload)

    do_GET = _serve
    do_POST = _serve
    do_PUT = _serve
    do_DELETE = _serve
    do_PATCH = _serve


def read_body(h):
    if "chunked" in h.headers.get("Transfer-Encoding", "").lower():
        out = bytearray()
        while True:
            size = int(h.rfile.readline(1024).split(b";")[0].strip(), 16)
            if size == 0:
                while h.rfile.readline(65536) not in (b"\r\n", b"\n", b""):
                    pass
                return bytes(out)
            out += h.rfile.read(size)
            h.rfile.readline(1024)
    length = int(h.headers.get("Content-Length") or 0)
    return h.rfile.read(length) if length > 0 else b""


def send(h, status, payload):
    body = b"" if payload is None else json.dumps(payload).encode("utf-8")
    h.send_response(status)
    if status != 204:
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", str(len(body)))
    h.end_headers()
    if body:
        h.wfile.write(body)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128
    allow_reuse_address = True


def main():
    global SERVICE
    port = int(os.environ.get("PORT", "8080"))
    SERVICE = Service(os.environ.get("DATA_DIR", "/data"))
    server = Server(("0.0.0.0", port), Handler)
    print("exposure stage 1 listening on port %d" % port, flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
