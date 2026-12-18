#!/usr/bin/env python3
"""Exposure service, stage 4. Python standard library only.

State is an append-only journal of accepted requests. Every accepted request is appended
to the journal and fsynced before its response is sent. On start the journal is replayed;
replayed responses must equal the recorded ones, except for entries imported from a
stage-1 or stage-2 export (marked "v": 1), whose recorded responses are kept as they were.

Reads take an optional as_of day and known day. Reads with as_of are answered from
event logs kept per deployment and advisory, keyed by day and acceptance sequence number
(see RUN.md). The live state is never rolled back.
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

FORMAT_V1 = "exposure-state-v1"   # stage-1 exports
FORMAT_V2 = "exposure-state-v2"   # stage-2 exports
FORMAT_V3 = "exposure-state-v3"   # stage-3 exports
FORMAT_V4 = "exposure-state-v4"   # stage-4 exports
EXPORT_KEY = b"exposure-stage1-export-v1"   # same key as stage 1 so its exports verify
ECOS = ("plain", "wren", "heron", "crane")
NUM = r"(?:0|[1-9][0-9]{0,8})"
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
PLAIN_RE = re.compile(r"(%s)\.(%s)\.(%s)" % (NUM, NUM, NUM))
WREN_RE = re.compile(r"(%s)\.(%s)\.(%s)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
                     r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?" % (NUM, NUM, NUM))
HERON_RE = re.compile(r"(?:(%s)!)?((?:%s)(?:\.(?:%s)){0,4})(?:(a|b|rc)(%s)|\.(post|dev)(%s))?"
                      % (NUM, NUM, NUM, NUM, NUM))
CRANE_RE = re.compile(r"(?:(%s):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?" % NUM)
DIGITS = "0123456789"
BAD = object()  # marks a request body that is not valid JSON
PAD_ITEMS = 140  # run lists are padded to this length so that tuple order is run order
PLAN_MAX_ADD = 4          # upgrades one set search may add to a deployment (RUN.md)
PLAN_SET_WORK = 10000     # rule-3 checks and search nodes the set search may make (RUN.md)


class ApiError(Exception):
    def __init__(self, status, code, message=None):
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message or code.replace("_", " ")


class ReplayError(Exception):
    pass


class Raw:
    def __init__(self, status, body, ctype):
        self.status = status
        self.body = body
        self.ctype = ctype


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


def v_token(value):
    if not isinstance(value, str) or value == "":
        raise invalid("token must be a non-empty string")
    return value


def v_eco(obj):
    if "ecosystem" not in obj:
        return "plain"
    value = obj["ecosystem"]
    if not isinstance(value, str) or value not in ECOS:
        raise invalid("ecosystem must be plain, wren, heron or crane")
    return value


# ---------------------------------------------------------------- versions

def _nd_key(text):
    """Key of a non-digit run: '~' before the end, the end before letters,
    letters before '.', '.' before '+'."""
    out = []
    for ch in text:
        if ch == "~":
            out.append(-1)
        elif ch.isascii() and ch.isalpha():
            out.append(ord(ch))
        elif ch == ".":
            out.append(1000)
        else:
            out.append(1001)  # '+'
    out.append(0)
    return tuple(out)


def _runs(text):
    out = []
    i = 0
    n = len(text)
    while True:
        j = i
        while j < n and text[j] not in DIGITS:
            j += 1
        out.append(_nd_key(text[i:j]))
        k = j
        while k < n and text[k] in DIGITS:
            k += 1
        out.append(int(text[j:k]) if k > j else 0)
        i = k
        if i >= n:
            break
    while len(out) < PAD_ITEMS:
        out.append((0,) if len(out) % 2 == 0 else 0)
    return tuple(out)


def _check_digit_runs(text):
    if re.search(r"[0-9]{10}", text):
        raise invalid("a number is longer than 9 digits")


def parse_version(eco, text):
    """Returns the ordering key of a version in its ecosystem. Two texts with
    equal keys are the same version."""
    if not isinstance(text, str) or text == "" or len(text) > 64:
        raise invalid("version is malformed")
    if eco == "plain":
        m = PLAIN_RE.fullmatch(text)
        if m is None:
            raise invalid("version is malformed")
        return tuple(int(x) for x in m.groups())
    if eco == "wren":
        m = WREN_RE.fullmatch(text)
        if m is None:
            raise invalid("version is malformed")
        major, minor, patch, pre, _build = m.groups()
        if pre is None:
            return (int(major), int(minor), int(patch), 1, ())
        idents = []
        for ident in pre.split("."):
            if re.fullmatch(r"[0-9]+", ident):
                if not re.fullmatch(NUM, ident):
                    raise invalid("numeric pre-release identifier is malformed")
                idents.append((1, int(ident), ""))
            else:
                idents.append((0, 0, ident))
        return (int(major), int(minor), int(patch), 0, tuple(idents))
    if eco == "heron":
        m = HERON_RE.fullmatch(text)
        if m is None:
            raise invalid("version is malformed")
        epoch, release, kind1, num1, kind2, num2 = m.groups()
        parts = [int(x) for x in release.split(".")]
        while parts and parts[-1] == 0:
            parts.pop()
        ranks = {"dev": 0, "a": 1, "b": 2, "rc": 3, None: 4, "post": 5}
        kind = kind1 or kind2
        digits = num1 or num2
        number = int(digits) if digits else 0
        return (int(epoch) if epoch else 0, tuple(parts), ranks[kind], number)
    if eco == "crane":
        m = CRANE_RE.fullmatch(text)
        if m is None:
            raise invalid("version is malformed")
        epoch, upstream, revision = m.groups()
        if revision is None:
            revision = "0"
        _check_digit_runs(upstream)
        _check_digit_runs(revision)
        return (int(epoch) if epoch else 0, _runs(upstream), _runs(revision))
    raise invalid("unknown ecosystem")


def v_version(eco, value):
    return value, parse_version(eco, value)


def v_range(eco, value):
    obj = v_obj(value, ["introduced", "fixed"])
    out = {}
    bounds = {}
    for key in ("introduced", "fixed"):
        if obj[key] is None:
            out[key] = None
            bounds[key] = None
        else:
            text, found = v_version(eco, obj[key])
            out[key] = text
            bounds[key] = found
    lo, hi = bounds["introduced"], bounds["fixed"]
    if lo is not None and hi is not None and not lo < hi:
        raise invalid("introduced must be older than fixed")
    return out, (lo, hi)


# ---------------------------------------------------------------- domain


LATE_DAYS = 14        # a scan may report a day this far below the highest accepted day
NEVER = 1 << 62       # a sequence number, or a day, past every recorded one


def pkg_of(pk):
    return pk.split("/", 1)


def fix_offset(severity):
    if severity >= 90:
        return 7
    if severity >= 70:
        return 30
    if severity >= 40:
        return 90
    return 180


def in_range(key, lo, hi):
    return (lo is None or key >= lo) and (hi is None or key < hi)


def in_ranges(key, ranges):
    return any(in_range(key, lo, hi) for lo, hi in ranges)


def inside(rec, key):
    return in_ranges(key, rec["ranges"])


def score(crit, rec, day):
    """(weight, overdue, accepted, fix_by, exploited) of an open exposure on `day`
    (sections 9 and 11, G6, S4-8, S4-12, G13). An accepted exposure weighs 0 and is not
    overdue."""
    fix_by = rec["opened_day"] + fix_offset(rec["severity"])
    exploited = rec["exploited_day"] is not None and rec["exploited_day"] <= day
    if rec["acc_max"] is not None and rec["acc_max"] >= day:
        return 0, False, True, fix_by, exploited
    late = day > fix_by
    weight = crit * rec["severity"]
    if exploited:
        weight *= 10
    if late:
        weight *= 5
    return weight, late, False, fix_by, exploited


def dep_repr(dep_id, team, crit, windows, packages, last):
    listed = []
    for pk in sorted(packages, key=pkg_of):
        eco, pkg = pkg_of(pk)
        listed.append({"ecosystem": eco, "package": pkg, "version": packages[pk][0]})
    return {"deployment_id": dep_id, "team_id": team, "criticality": crit,
            "windows": list(windows), "packages": listed, "last_scan_day": last}


def adv_repr(adv_id, rec):
    return {
        "advisory_id": adv_id,
        "ecosystem": rec["eco"],
        "package": rec["pkg"],
        "ranges": rec["ranges_out"],
        "severity": rec["severity"],
        "likelihood": rec["likelihood"],
        "published_day": rec["published_day"],
        "exploited_day": rec["exploited_day"],
        "amended_day": rec["amended_day"],
        "withdrawn_day": rec["withdrawn_day"],
    }


class State:
    def __init__(self):
        self.highest = 0
        self.floor = None         # after an older import: scans and `known` may not go below it
        self.as_of_floor = None   # after a stage-1 or stage-2 import: as_of may not go below it
        self.acc_days = []        # day of each accepted request, by sequence number
        self.acc_pm = []          # highest day among the first n accepted requests
        self.teams = set()
        self.deployments = {}     # id -> {team, crit, windows, packages, last_scan, freezes, crit0, windows0}
        self.tokens = {}          # token -> identity
        self.identity_token = {}  # identity -> current token
        self.held = set()         # every token ever given out
        self.rel_text = {}        # package key -> {version key: text as released}
        self.rel_keys = {}        # package key -> sorted list of version keys
        self.yanked = {}          # package key -> set of version keys
        self.rel_reqs = {}        # package key -> {version key: (requires as written, parsed)}
        self.advisories = {}      # id -> live record
        self.adv_by_pk = {}       # package key -> [advisory ids]
        self.adv_log = {}         # id -> [(day, seq, kind, data)] sorted; kinds pub, amend, withdraw, exploit
        self.dep_scans = {}       # deployment id -> [(day, seq, {pk: (text, key)})] sorted
        self.dep_changes = {}     # deployment id -> [(day, seq, criticality, windows)] sorted
        self.dep_acc = {}         # (deployment id, advisory id) -> [(day, seq, until)] sorted
        self.exposures = {}       # live: deployment id -> {advisory id: exposure record}
        self.plan_days = set()
        self.idem = {}            # (identity, key) -> {path, body, status, resp}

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
                                  "crit0": crit, "windows0": list(windows),
                                  "packages": {}, "last_scan": None, "freezes": []}
    return st


# -- logs: every accepted change is kept with its day and sequence number (G4) --

def record_scan(st, dep_id, day, seq, packages):
    entries = st.dep_scans.setdefault(dep_id, [])
    bisect.insort(entries, (day, seq, packages))
    dep = st.deployments[dep_id]
    dep["packages"] = entries[-1][2]
    dep["last_scan"] = entries[-1][0]


def record_change(st, dep_id, day, seq, crit, windows):
    entries = st.dep_changes.setdefault(dep_id, [])
    bisect.insort(entries, (day, seq, crit, windows))
    dep = st.deployments[dep_id]
    dep["crit"] = entries[-1][2]
    dep["windows"] = list(entries[-1][3])


def record_acceptance(st, dep_id, adv_id, day, seq, until):
    bisect.insort(st.dep_acc.setdefault((dep_id, adv_id), []), (day, seq, until))


def log_adv(st, adv_id, day, seq, kind, data):
    bisect.insort(st.adv_log.setdefault(adv_id, []), (day, seq, kind, data))


def dep_state(st, dep_id, A, S):
    """(packages, last scan day, criticality, windows) of a deployment as it stood at the end
    of day A, counting only requests of sequence number below S."""
    dep = st.deployments[dep_id]
    scans = [e for e in st.dep_scans.get(dep_id, ()) if e[1] < S and e[0] <= A]
    changes = [e for e in st.dep_changes.get(dep_id, ()) if e[1] < S and e[0] <= A]
    if changes:
        crit, windows = changes[-1][2], changes[-1][3]
    else:
        crit, windows = dep["crit0"], dep["windows0"]
    if scans:
        return scans[-1][2], scans[-1][0], crit, windows
    return {}, None, crit, windows


def _opened_day(scans, log, pk):
    """Day on which the run that holds at the end began: rule 2 at every moment since (S4-7, G8).
    scans are (day, seq, packages); log entries are (day, seq, kind, data)."""
    moments = [(e[0], e[1], "s", e[2]) for e in scans]
    moments += [(e[0], e[1], e[2], e[3]) for e in log if e[2] in ("pub", "amend", "withdraw")]
    moments.sort(key=lambda m: (m[0], m[1]))
    version = None
    ranges = []
    published = withdrawn = False
    start = None
    for day, _seq, kind, data in moments:
        if kind == "s":
            entry = data.get(pk)
            version = entry[1] if entry is not None else None
        elif kind == "pub":
            published = True
            ranges = data[1]
        elif kind == "amend":
            ranges = data[1]
        else:
            withdrawn = True
        holds = published and not withdrawn and version is not None and in_ranges(version, ranges)
        if holds:
            if start is None:
                start = day
        else:
            start = None
    return start


def open_exposures(st, dep_id, A, S):
    """Exposures of one deployment that hold at the end of day A, counting only requests of
    sequence number below S. Each record carries what scoring and reads need."""
    scans = [e for e in st.dep_scans.get(dep_id, ()) if e[1] < S and e[0] <= A]
    if not scans:
        return {}
    packages = scans[-1][2]
    out = {}
    for pk, (text, key) in packages.items():
        for adv_id in st.adv_by_pk.get(pk, ()):
            # An exploit's since is a day of its own: a flag dated later counts from since (S4-5).
            log = [e for e in st.adv_log.get(adv_id, ())
                   if e[1] < S and (e[0] <= A or e[2] == "exploit")]
            if not log or log[0][2] != "pub":
                continue
            ranges_out = ranges = severity = None
            withdrawn = False
            exploited_day = None
            for e in log:
                if e[2] in ("pub", "amend"):
                    ranges_out, ranges, severity = e[3]
                elif e[2] == "withdraw":
                    withdrawn = True
                elif e[2] == "exploit":
                    exploited_day = e[3]
            if withdrawn or not in_ranges(key, ranges):
                continue
            opened = _opened_day(scans, log, pk)
            accepted = [e[2] for e in st.dep_acc.get((dep_id, adv_id), ()) if e[1] < S and e[0] <= A]
            eco, name = pkg_of(pk)
            out[adv_id] = {
                "opened_day": opened, "eco": eco, "pkg": name, "pk": pk,
                "version": text, "severity": severity, "ranges": ranges,
                "ranges_out": ranges_out, "exploited_day": exploited_day,
                "acc_max": max(accepted) if accepted else None,
            }
    return out


def view_at(st, A, S):
    """Every deployment as it stood at the end of day A, counting requests below S."""
    view = {}
    for dep_id, dep in st.deployments.items():
        packages, last, crit, windows = dep_state(st, dep_id, A, S)
        view[dep_id] = {"team": dep["team"], "packages": packages, "last_scan": last,
                        "crit": crit, "windows": windows,
                        "exposures": open_exposures(st, dep_id, A, S)}
    return view


def live_view(st):
    return {dep_id: {"team": dep["team"], "packages": dep["packages"],
                     "last_scan": dep["last_scan"], "crit": dep["crit"],
                     "windows": dep["windows"], "exposures": st.exposures.get(dep_id, {})}
            for dep_id, dep in st.deployments.items()}


def refresh_dep(st, dep_id):
    """Recomputes the live exposures of one deployment (everything recorded so far)."""
    recs = open_exposures(st, dep_id, NEVER, NEVER)
    if recs:
        st.exposures[dep_id] = recs
    else:
        st.exposures.pop(dep_id, None)


def refresh_pk(st, pk):
    for dep_id, dep in st.deployments.items():
        if pk in dep["packages"]:
            refresh_dep(st, dep_id)


def is_frozen(dep, day):
    for start, end in dep["freezes"]:
        if start <= day <= end:
            return True
    return False



def slot_of(dep_id, pk, key):
    """Slot identity of one upgrade: a plain upgrade takes a slot of its own; wren,
    heron and crane upgrades to one version share a slot, on any deployments."""
    eco = pk.split("/", 1)[0]
    if eco == "plain":
        return ("unique", dep_id, pk)
    return (eco, pk, key)


def requirements_of(st, pk, key):
    """Parsed requirements (package key, low bound, high bound) of one release."""
    return st.rel_reqs.get(pk, {}).get(key, ([], ()))[1]


def prep_requires(eco, pkg, value):
    """Validates the optional `requires` list of a release. Returns the list as written
    and its parsed form."""
    if not isinstance(value, list) or len(value) > 10:
        raise invalid("requires must hold 0 to 10 requirements")
    shown = []
    parsed = []
    seen = set()
    for item in value:
        obj = v_obj(item, ["package", "range"])
        name = v_pattern(obj["package"], NAME_RE, "package")
        if name == pkg:
            raise invalid("a release may not require its own package")
        if name in seen:
            raise invalid("a package may be required once per release")
        seen.add(name)
        text, (lo, hi) = v_range(eco, obj["range"])
        shown.append({"package": name, "range": text})
        parsed.append((eco + "/" + name, lo, hi))
    return shown, tuple(parsed)


def via_map(st, dep):
    """For each package a deployment runs, the top-level packages (package names, in
    order) from which it can be reached by following requirements between running packages."""
    run = dep["packages"]
    edges = {}
    for pk in run:
        reqs = requirements_of(st, pk, run[pk][1])
        edges[pk] = sorted({q for q, _lo, _hi in reqs if q in run and q != pk})
    incoming = {q for pk in edges for q in edges[pk]}
    tops = sorted((pk for pk in run if pk not in incoming), key=lambda p: p.split("/", 1)[1])
    via = {pk: [] for pk in run}
    for top in tops:
        seen = {top}
        stack = [top]
        while stack:
            x = stack.pop()
            for y in edges[x]:
                if y not in seen:
                    seen.add(y)
                    stack.append(y)
        for x in seen:
            via[x].append(top.split("/", 1)[1])
    for pk in via:
        via[pk].sort()
    return via


class Planner:
    """Builds one plan under rules 3 and 4 of section 1, as amended by stage 3.

    Singles (exact, never budgeted): an upgrade that rule 3 allows together with the
    plan's upgrades of its deployment, and that closes an open exposure. The section 14
    walk takes, for the first open exposure in list order that has one, the oldest such
    version. Each deployment keeps its first such candidate; only the deployment that
    gained an upgrade is recomputed. Rule 4 needs no search while a single exists.

    Sets (budgeted, PLAN_SET_WORK): when no single exists and slots remain, the first
    exposure in list order that some set of 2 to PLAN_MAX_ADD upgrades of its deployment
    would close gets the set with the fewest upgrades. That search is breadth-first and
    examines each upgrade set once. If its budget runs out, the plan keeps what it has.

    Rule 3 for one deployment (room decision F4): after its upgrades are applied together,
    (a) every requirement of an upgraded package holds, and (b) every requirement that any
    package the deployment runs has on an upgraded package holds. A requirement holds when
    the deployment runs the required package at a version inside its range (F2).
    """

    def __init__(self, st, day, slots):
        self.st = st
        self.day = day
        self.slots = slots
        self.set_work = PLAN_SET_WORK
        self.upgrades = {}     # deployment id -> {package key: version key}
        self.order = []        # (deployment id, package key, version key), in order added
        self.slots_used = set()
        self.dep_exps = {}     # deployment id -> [(rank, advisory record)] in list order
        self._cands = {}

    def newer(self, pk, key):
        """Released, unyanked versions of pk newer than key, oldest first."""
        if pk not in self._cands:
            dead = self.st.yanked.get(pk, set())
            self._cands[pk] = [k for k in self.st.rel_keys.get(pk, []) if k not in dead]
        keys = self._cands[pk]
        return keys[bisect.bisect_right(keys, key):]

    def running(self, dep_id, pk):
        return self.st.deployments[dep_id]["packages"][pk][1]

    def violation(self, dep_id, upg):
        """The first requirement that breaks rule 3 for upgrades upg of one deployment,
        or None."""
        run = self.st.deployments[dep_id]["packages"]

        def now(pk):
            return upg[pk] if pk in upg else run[pk][1]

        for pk in sorted(upg):
            for q, lo, hi in requirements_of(self.st, pk, upg[pk]):
                if q not in run or not in_range(now(q), lo, hi):
                    return ("a", pk, q, lo, hi)
        for pk in sorted(run):
            for q, lo, hi in requirements_of(self.st, pk, now(pk)):
                if q in upg and not in_range(upg[q], lo, hi):
                    return ("b", pk, q, lo, hi)
        return None

    def fixes(self, dep_id, upg, viol):
        """Upgrades that could repair a violation. A repair must add an upgrade, since
        every upgrade is one version per package."""
        run = self.st.deployments[dep_id]["packages"]
        kind, pk, q, lo, hi = viol
        if kind == "a":
            if q not in run or q in upg:
                return []
            return [(q, v) for v in self.newer(q, run[q][1]) if in_range(v, lo, hi)]
        if pk in upg:
            return []
        return [(pk, v) for v in self.newer(pk, run[pk][1])]

    def fits(self, dep_id, adds):
        ids = set(self.slots_used)
        for pk, key in adds:
            ids.add(slot_of(dep_id, pk, key))
        return len(ids) <= self.slots

    def set_charge(self):
        if self.set_work <= 0:
            return False
        self.set_work -= 1
        return True

    def best_single(self, dep_id):
        """(rank, deployment, package key, version key) of the first single on this
        deployment in list order, or None. Exact: not budgeted."""
        upg = self.upgrades.get(dep_id, {})
        for rank, rec in self.dep_exps.get(dep_id, []):
            pk = rec["pk"]
            if pk in upg:
                continue
            for key in self.newer(pk, self.running(dep_id, pk)):
                if inside(rec, key) or not self.fits(dep_id, [(pk, key)]):
                    continue
                nxt = dict(upg)
                nxt[pk] = key
                if self.violation(dep_id, nxt) is None:
                    return (rank, dep_id, pk, key)
        return None

    def close_set(self, dep_id, rec):
        """The fewest-upgrade set (2 or more upgrades, since singles are already taken)
        of one deployment, allowed by rule 3 together with the plan, that closes the
        exposure rec, or None. Breadth-first; each upgrade set is examined once."""
        upg = self.upgrades.get(dep_id, {})
        pk = rec["pk"]
        here = self.running(dep_id, pk)
        seen = set()
        frontier = []
        for key in self.newer(pk, here):
            if inside(rec, key) or not self.fits(dep_id, [(pk, key)]):
                continue
            nxt = dict(upg)
            nxt[pk] = key
            sig = frozenset(nxt.items())
            if sig not in seen:
                seen.add(sig)
                frontier.append((nxt, [(pk, key)]))
        for level in range(1, PLAN_MAX_ADD + 1):
            children = []
            for cur, adds in frontier:
                if not self.set_charge():
                    return None
                viol = self.violation(dep_id, cur)
                if viol is None and level > 1:
                    return adds
                if viol is None or level == PLAN_MAX_ADD:
                    continue
                for q, v in self.fixes(dep_id, cur, viol):
                    more = adds + [(q, v)]
                    if not self.fits(dep_id, more):
                        continue
                    child = dict(cur)
                    child[q] = v
                    sig = frozenset(child.items())
                    if sig in seen:
                        continue
                    if not self.set_charge():
                        return None
                    seen.add(sig)
                    children.append((child, more))
            frontier = children
            if not frontier:
                break
        return None

    def add(self, dep_id, adds):
        upg = self.upgrades.setdefault(dep_id, {})
        for pk, key in adds:
            upg[pk] = key
            self.order.append((dep_id, pk, key))
            self.slots_used.add(slot_of(dep_id, pk, key))

    def run(self):
        ranked = []
        for dep_id in sorted(self.st.deployments):
            dep = self.st.deployments[dep_id]
            if (self.day % 7) not in dep["windows"] or is_frozen(dep, self.day):
                continue
            for adv_id, rec in self.st.exposures.get(dep_id, {}).items():
                w, _late, accepted, _fix_by, _exp = score(dep["crit"], rec, self.day)
                if accepted:
                    continue  # an accepted exposure is left off the plan (G13)
                ranked.append((-w, dep_id, adv_id, rec))
        ranked.sort(key=lambda r: (r[0], r[1], r[2]))
        todo = []
        for rank, (_w, dep_id, _adv_id, rec) in enumerate(ranked):
            todo.append((rank, dep_id, rec))
            self.dep_exps.setdefault(dep_id, []).append((rank, rec))
        bests = {dep_id: self.best_single(dep_id) for dep_id in self.dep_exps}
        while True:
            live = [b for b in bests.values() if b is not None]
            if live:
                _rank, dep_id, pk, key = min(live)
                if not self.fits(dep_id, [(pk, key)]):
                    # Slots only fill up, so this candidate never fits again.
                    bests[dep_id] = self.best_single(dep_id)
                    continue
                self.add(dep_id, [(pk, key)])
                bests[dep_id] = self.best_single(dep_id)
                continue
            found = None
            for _rank, dep_id, rec in todo:
                if rec["pk"] in self.upgrades.get(dep_id, {}):
                    continue
                adds = self.close_set(dep_id, rec)
                if adds:
                    found = (dep_id, adds)
                    break
                if self.set_work <= 0:
                    break
            if found is None:
                break
            self.add(found[0], found[1])
            bests[found[0]] = self.best_single(found[0])


def compute_plan(st, day, slots):
    planner = Planner(st, day, slots)
    planner.run()
    out = []
    for dep_id, pk, key in planner.order:
        eco, pkg = pkg_of(pk)
        out.append({"deployment_id": dep_id, "ecosystem": eco, "package": pkg,
                    "version": st.rel_text[pk][key]})
    return out


# ---------------------------------------------------------------- mutations

# ---------------------------------------------------------------- mutations

def prep_release(st, ident, params, body):
    obj = v_obj(body, ["package", "version", "day"], ["ecosystem", "requires"])
    eco = v_eco(obj)
    pkg = v_pattern(obj["package"], NAME_RE, "package")
    text, key = v_version(eco, obj["version"])
    shown, parsed = prep_requires(eco, pkg, obj.get("requires", []))
    return {"day": v_day(obj["day"]), "eco": eco, "pkg": pkg, "pk": eco + "/" + pkg,
            "text": text, "key": key, "requires": shown, "parsed": parsed}


def exec_release(st, ident, a):
    if a["key"] in st.rel_text.get(a["pk"], {}):
        raise ApiError(409, "already_released")
    st.rel_text.setdefault(a["pk"], {})[a["key"]] = a["text"]
    bisect.insort(st.rel_keys.setdefault(a["pk"], []), a["key"])
    st.rel_reqs.setdefault(a["pk"], {})[a["key"]] = (a["requires"], a["parsed"])
    return 201, {"release": {"ecosystem": a["eco"], "package": a["pkg"],
                             "version": a["text"], "day": a["day"],
                             "requires": a["requires"]}}


def prep_advisory(st, ident, params, body):
    obj = v_obj(body, ["advisory_id", "package", "ranges", "severity", "likelihood", "day"],
                ["ecosystem"])
    eco = v_eco(obj)
    adv_id = v_pattern(obj["advisory_id"], ID_RE, "advisory_id")
    pkg = v_pattern(obj["package"], NAME_RE, "package")
    ranges = obj["ranges"]
    if not isinstance(ranges, list) or not 1 <= len(ranges) <= 10:
        raise invalid("ranges must hold 1 to 10 ranges")
    parsed = [v_range(eco, item) for item in ranges]
    return {"day": v_day(obj["day"]), "id": adv_id, "eco": eco, "pkg": pkg,
            "pk": eco + "/" + pkg,
            "ranges_out": [out for out, _b in parsed],
            "ranges": [b for _o, b in parsed],
            "severity": v_int(obj["severity"], 0, 100, "severity"),
            "likelihood": v_int(obj["likelihood"], 0, 1000, "likelihood")}


def exec_advisory(st, ident, a):
    if a["id"] in st.advisories:
        raise ApiError(409, "already_exists")
    rec = {"eco": a["eco"], "pkg": a["pkg"], "pk": a["pk"], "ranges_out": a["ranges_out"],
           "ranges": a["ranges"], "severity": a["severity"], "likelihood": a["likelihood"],
           "published_day": a["day"], "exploited_day": None, "amended_day": None,
           "withdrawn_day": None}
    st.advisories[a["id"]] = rec
    st.adv_by_pk.setdefault(a["pk"], []).append(a["id"])
    log_adv(st, a["id"], a["day"], a["seq"], "pub",
            (rec["ranges_out"], rec["ranges"], rec["severity"]))
    refresh_pk(st, a["pk"])
    return 201, {"advisory": adv_repr(a["id"], rec)}


def prep_amend(st, ident, params, body):
    if params["id"] not in st.advisories:
        raise ApiError(404, "not_found", "no such advisory")
    obj = v_obj(body, ["day"], ["ranges", "severity"])
    if "ranges" not in obj and "severity" not in obj:
        raise invalid("an amendment needs ranges or severity")
    eco = st.advisories[params["id"]]["eco"]
    a = {"day": v_day(obj["day"]), "id": params["id"]}
    if "ranges" in obj:
        ranges = obj["ranges"]
        if not isinstance(ranges, list) or not 1 <= len(ranges) <= 10:
            raise invalid("ranges must hold 1 to 10 ranges")
        parsed = [v_range(eco, item) for item in ranges]
        a["ranges_out"] = [out for out, _b in parsed]
        a["ranges"] = [b for _o, b in parsed]
    if "severity" in obj:
        a["severity"] = v_int(obj["severity"], 0, 100, "severity")
    return a


def exec_amend(st, ident, a):
    rec = st.advisories[a["id"]]
    if rec["withdrawn_day"] is not None:
        raise ApiError(409, "withdrawn")
    if "ranges_out" in a:
        rec["ranges_out"], rec["ranges"] = a["ranges_out"], a["ranges"]
    if "severity" in a:
        rec["severity"] = a["severity"]
    rec["amended_day"] = a["day"]
    log_adv(st, a["id"], a["day"], a["seq"], "amend",
            (rec["ranges_out"], rec["ranges"], rec["severity"]))
    refresh_pk(st, rec["pk"])
    return 200, {"advisory": adv_repr(a["id"], rec)}


def prep_withdraw(st, ident, params, body):
    if params["id"] not in st.advisories:
        raise ApiError(404, "not_found", "no such advisory")
    obj = v_obj(body, ["day"])
    return {"day": v_day(obj["day"]), "id": params["id"]}


def exec_withdraw(st, ident, a):
    rec = st.advisories[a["id"]]
    if rec["withdrawn_day"] is not None:
        raise ApiError(409, "withdrawn")
    rec["withdrawn_day"] = a["day"]
    log_adv(st, a["id"], a["day"], a["seq"], "withdraw", None)
    refresh_pk(st, rec["pk"])
    return 200, {"advisory": adv_repr(a["id"], rec)}


def prep_exploit(st, ident, params, body):
    if params["id"] not in st.advisories:
        raise ApiError(404, "not_found", "no such advisory")
    obj = v_obj(body, ["day"], ["since"])
    day = v_day(obj["day"])
    since = day
    if "since" in obj:
        since = v_int(obj["since"], 0, day, "since")
    return {"day": day, "id": params["id"], "since": since}


def exec_exploit(st, ident, a):
    rec = st.advisories[a["id"]]
    if rec["withdrawn_day"] is not None:
        raise ApiError(409, "withdrawn")
    if rec["exploited_day"] is not None:
        raise ApiError(409, "already_exploited")
    if a["since"] < rec["published_day"]:
        raise ApiError(409, "before_publication")
    rec["exploited_day"] = a["since"]
    log_adv(st, a["id"], a["day"], a["seq"], "exploit", a["since"])
    refresh_pk(st, rec["pk"])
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
        entry = v_obj(item, ["package", "version"], ["ecosystem"])
        eco = v_eco(entry)
        pkg = v_pattern(entry["package"], NAME_RE, "package")
        text, key = v_version(eco, entry["version"])
        pk = eco + "/" + pkg
        if pk in seen:
            raise invalid("package listed twice")
        seen.add(pk)
        packages.append((pk, text, key))
    return {"day": v_day(obj["day"]), "dep": params["id"], "packages": packages}


def exec_scan(st, ident, a):
    for pk, text, key in a["packages"]:
        if key not in st.rel_text.get(pk, {}):
            raise ApiError(409, "unknown_release")
    record_scan(st, a["dep"], a["day"], a["seq"],
                {pk: (text, key) for pk, text, key in a["packages"]})
    refresh_dep(st, a["dep"])
    dep = st.deployments[a["dep"]]
    return 200, {"deployment": dep_repr(a["dep"], dep["team"], dep["crit"], dep["windows"],
                                        dep["packages"], dep["last_scan"])}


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
    crit = a.get("crit", dep["crit"])
    windows = a.get("windows", dep["windows"])
    record_change(st, a["dep"], a["day"], a["seq"], crit, windows)
    return 200, {"deployment": dep_repr(a["dep"], dep["team"], dep["crit"], dep["windows"],
                                        dep["packages"], dep["last_scan"])}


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


def prep_yank(st, ident, params, body):
    obj = v_obj(body, ["package", "version", "day"], ["ecosystem"])
    eco = v_eco(obj)
    pkg = v_pattern(obj["package"], NAME_RE, "package")
    text, key = v_version(eco, obj["version"])
    return {"day": v_day(obj["day"]), "eco": eco, "pkg": pkg, "pk": eco + "/" + pkg,
            "key": key}


def exec_yank(st, ident, a):
    released = st.rel_text.get(a["pk"], {})
    if a["key"] not in released:
        raise ApiError(409, "unknown_release")
    dead = st.yanked.setdefault(a["pk"], set())
    if a["key"] in dead:
        raise ApiError(409, "already_yanked")
    dead.add(a["key"])
    return 200, {"yank": {"ecosystem": a["eco"], "package": a["pkg"],
                          "version": released[a["key"]], "day": a["day"]}}


def prep_freeze(st, ident, params, body):
    obj = v_obj(body, ["deployment_id", "from", "until", "day"])
    dep_id = v_pattern(obj["deployment_id"], ID_RE, "deployment_id")
    day = v_day(obj["day"])
    start = v_day(obj["from"])
    end = v_day(obj["until"])
    if start < day or end < start:
        raise invalid("from must be at least day and until at least from")
    return {"day": day, "dep": dep_id, "from": start, "until": end}


def exec_freeze(st, ident, a):
    dep = st.deployments.get(a["dep"])
    if dep is None or (ident.startswith("team:") and dep["team"] != ident[5:]):
        raise ApiError(404, "not_found", "no such deployment")
    dep["freezes"].append((a["from"], a["until"]))
    return 201, {"freeze": {"deployment_id": a["dep"], "from": a["from"],
                            "until": a["until"], "day": a["day"]}}


def prep_acceptance(st, ident, params, body):
    obj = v_obj(body, ["deployment_id", "advisory_id", "until", "day"])
    dep_id = v_pattern(obj["deployment_id"], ID_RE, "deployment_id")
    adv_id = v_pattern(obj["advisory_id"], ID_RE, "advisory_id")
    day = v_day(obj["day"])
    until = v_day(obj["until"])
    if until < day:
        raise invalid("until must be at least day")
    return {"day": day, "dep": dep_id, "adv": adv_id, "until": until}


def exec_acceptance(st, ident, a):
    dep = st.deployments.get(a["dep"])
    if dep is None or (ident.startswith("team:") and dep["team"] != ident[5:]):
        raise ApiError(404, "not_found", "no such deployment")
    if a["adv"] not in st.exposures.get(a["dep"], {}):
        raise ApiError(409, "not_exposed")
    record_acceptance(st, a["dep"], a["adv"], a["day"], a["seq"], a["until"])
    refresh_dep(st, a["dep"])
    return 201, {"acceptance": {"deployment_id": a["dep"], "advisory_id": a["adv"],
                                "from": a["day"], "until": a["until"]}}


MUTATIONS = {
    "release": {"roles": {"feed"}, "prep": prep_release, "exec": exec_release},
    "advisory": {"roles": {"feed"}, "prep": prep_advisory, "exec": exec_advisory},
    "amend": {"roles": {"feed"}, "prep": prep_amend, "exec": exec_amend},
    "withdraw": {"roles": {"feed"}, "prep": prep_withdraw, "exec": exec_withdraw},
    "exploit": {"roles": {"feed"}, "prep": prep_exploit, "exec": exec_exploit},
    "scan": {"roles": {"scanner"}, "prep": prep_scan, "exec": exec_scan},
    "change": {"roles": {"ops"}, "prep": prep_change, "exec": exec_change},
    "token": {"roles": {"ops"}, "prep": prep_token, "exec": exec_token},
    "plan": {"roles": {"ops"}, "prep": prep_plan, "exec": exec_plan},
    "yank": {"roles": {"feed"}, "prep": prep_yank, "exec": exec_yank},
    "freeze": {"roles": {"team", "ops"}, "prep": prep_freeze, "exec": exec_freeze},
    "acceptance": {"roles": {"team", "ops"}, "prep": prep_acceptance, "exec": exec_acceptance},
}

PATTERNS = [
    (r"/health", {"GET": "health"}),
    (r"/dashboard", {"GET": "dashboard"}),
    (r"/_test/reset", {"POST": "reset"}),
    (r"/_test/export", {"GET": "export"}),
    (r"/_test/import", {"POST": "import"}),
    (r"/releases", {"POST": "release"}),
    (r"/advisories", {"POST": "advisory"}),
    (r"/advisories/([^/]+)", {"GET": "advisory_get"}),
    (r"/advisories/([^/]+)/exploited", {"POST": "exploit"}),
    (r"/advisories/([^/]+)/amendments", {"POST": "amend"}),
    (r"/advisories/([^/]+)/withdrawal", {"POST": "withdraw"}),
    (r"/deployments/([^/]+)", {"GET": "deployment_get"}),
    (r"/deployments/([^/]+)/scans", {"POST": "scan"}),
    (r"/deployments/([^/]+)/changes", {"POST": "change"}),
    (r"/exposures", {"GET": "exposures"}),
    (r"/plans", {"POST": "plan"}),
    (r"/summary", {"GET": "summary"}),
    (r"/tokens", {"POST": "token"}),
    (r"/yanks", {"POST": "yank"}),
    (r"/freezes", {"POST": "freeze"}),
    (r"/acceptances", {"POST": "acceptance"}),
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
            clean = data.endswith(b"\n")
            for line in data.split(b"\n")[:-1]:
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
        lenient = entry.get("v") == 1
        if entry["m"] == "POST" and entry["p"] == "/_test/reset":
            try:
                self.st = build_reset(entry["b"])
                status, resp = 204, None
            except ApiError as err:
                status, resp = err.status, error_body(err)
        elif lenient and entry["s"] // 100 != 2:
            # A refusal recorded by an older service changed nothing then and changes nothing now.
            if entry["k"] is not None:
                self.st.idem[(entry["c"], entry["k"])] = {
                    "path": entry["p"], "body": canon(entry["b"]),
                    "status": entry["s"], "resp": entry["r"]}
            return
        else:
            name, params = route(entry["m"], entry["p"])
            try:
                status, resp, _e = self.mutate(entry["c"], entry["m"], entry["p"], params,
                                               entry["k"], entry["b"], name)
            except ApiError as err:
                status, resp = err.status, error_body(err)
        if status != entry["s"] or (not lenient and resp != entry["r"]):
            raise ReplayError("journal replay diverged at %s" % entry["p"])
        if lenient and entry["k"] is not None:
            self.st.idem[(entry["c"], entry["k"])] = {
                "path": entry["p"], "body": canon(entry["b"]),
                "status": entry["s"], "resp": entry["r"]}

    # -- auth ----------------------------------------------------------
    def _auth(self, headers):
        value = headers.get("Authorization") or ""
        if not value.startswith("Bearer "):
            raise ApiError(401, "unauthenticated")
        token = value[7:]
        ident = self.st.tokens.get(token)
        if token == "" or ident is None:
            raise ApiError(401, "unauthenticated")
        return ident

    # -- mutations -----------------------------------------------------
    def _day_floor(self, name):
        """The lowest day a request may carry (S4-9, G11, G15)."""
        st = self.st
        if name == "scan":
            return max(st.highest - LATE_DAYS, st.floor or 0)
        return st.highest

    def mutate(self, ident, method, path, params, key, body, name):
        """Returns (status, response, journal_entry_or_None)."""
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
        st = self.st
        try:
            if a["day"] < self._day_floor(name):
                raise ApiError(409, "stale_time")
            a["seq"] = len(st.acc_days)
            status, resp = spec["exec"](st, ident, a)
            st.acc_days.append(a["day"])
            st.acc_pm.append(max(a["day"], st.acc_pm[-1] if st.acc_pm else 0))
            st.highest = max(st.highest, a["day"])
        except ApiError as err:
            status, resp = err.status, error_body(err)
        st.idem[(ident, key)] = {"path": path, "body": body_text,
                                 "status": status, "resp": resp}
        entry = {"c": ident, "m": method, "p": path, "k": key, "b": body,
                 "s": status, "r": resp}
        return status, resp, entry

    # -- reads ---------------------------------------------------------
    def _time(self, query):
        """(as_of, known) of a read, validated in the order of G10 (as_of, then known)."""
        st = self.st
        as_of = None
        values = query.get("as_of")
        if values:
            if len(values) > 1 or not re.fullmatch(r"[0-9]{1,9}", values[0]):
                raise invalid("as_of must be a day")
            as_of = int(values[0])
            if as_of > st.highest or (st.as_of_floor is not None and as_of < st.as_of_floor):
                raise invalid("as_of is outside the recorded days")
        known = None
        values = query.get("known")
        if values:
            if as_of is None:
                raise invalid("known needs as_of")
            if len(values) > 1 or not re.fullmatch(r"[0-9]{1,9}", values[0]):
                raise invalid("known must be a day")
            known = int(values[0])
            if known < as_of or known > st.highest or (st.floor is not None and known < st.floor):
                raise invalid("known is outside the recorded days")
        return as_of, known

    def _limit(self, known):
        """The sequence number S of a known read: requests below S are the ones accepted
        before the first request dated after known (G9)."""
        if known is None:
            return NEVER
        idx = bisect.bisect_right(self.st.acc_pm, known)
        return idx if idx < len(self.st.acc_pm) else NEVER

    def _view(self, as_of, known):
        """(deployments and their exposures, day read) for the request's as_of and known."""
        st = self.st
        if as_of is None:
            return live_view(st), st.highest
        return view_at(st, as_of, self._limit(known)), as_of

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
            as_of, known = self._time(query)
            dep = st.deployments.get(params["id"])
            if dep is None or (team is not None and dep["team"] != team):
                raise ApiError(404, "not_found", "no such deployment")
            if as_of is None:
                return 200, {"deployment": dep_repr(params["id"], dep["team"], dep["crit"],
                                                    dep["windows"], dep["packages"],
                                                    dep["last_scan"])}
            packages, last, crit, windows = dep_state(st, params["id"], as_of, self._limit(known))
            return 200, {"deployment": dep_repr(params["id"], dep["team"], crit, windows,
                                                packages, last)}
        if name == "summary":
            if kind != "ops":
                raise ApiError(403, "forbidden")
            as_of, known = self._time(query)
            view, day = self._view(as_of, known)
            return 200, self._summary(view, day)
        if name == "exposures":
            if kind not in ("team", "ops"):
                raise ApiError(403, "forbidden")
            return 200, self._exposures(team, query)
        raise ApiError(404, "not_found", "no such route")

    def _summary(self, view, day):
        open_count = overdue = exploited = risk = 0
        for dep in view.values():
            for rec in dep["exposures"].values():
                weight, late, _accepted, _fix_by, exploit = score(dep["crit"], rec, day)
                open_count += 1
                if late:
                    overdue += 1
                if exploit:
                    exploited += 1
                risk += weight
        return {"day": day, "open_exposures": open_count, "overdue": overdue,
                "exploited_open": exploited, "risk": risk}

    def _exposures(self, team, query):

        def single(name):
            values = query.get(name)
            if not values:
                return None
            if len(values) > 1:
                raise invalid(name + " given more than once")
            return values[0]

        dep_filter = single("deployment_id")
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
        as_of, known = self._time(query)
        eco_filter = single("ecosystem")
        if eco_filter is not None and eco_filter not in ECOS:
            raise invalid("ecosystem must be plain, wren, heron or crane")
        view, day = self._view(as_of, known)
        if dep_filter is not None:
            dep = view.get(dep_filter)
            if dep is None or (team is not None and dep["team"] != team):
                raise ApiError(404, "not_found", "no such deployment")
        keys = []
        for dep_id in sorted(view):
            if dep_filter is not None and dep_id != dep_filter:
                continue
            dep = view[dep_id]
            if team is not None and dep["team"] != team:
                continue
            for adv_id in sorted(dep["exposures"]):
                if eco_filter is not None and dep["exposures"][adv_id]["eco"] != eco_filter:
                    continue
                keys.append((dep_id, adv_id))
        if after is not None:
            keys = [k for k in keys if k > after]
        page = keys[:limit]
        vias = {}
        rows = []
        for dep_id, adv_id in page:
            dep = view[dep_id]
            rec = dep["exposures"][adv_id]
            if dep_id not in vias:
                vias[dep_id] = via_map(self.st, dep)
            _w, late, accepted, fix_by, exploited = score(dep["crit"], rec, day)
            rows.append({
                "deployment_id": dep_id,
                "advisory_id": adv_id,
                "ecosystem": rec["eco"],
                "package": rec["pkg"],
                "version": rec["version"],
                "opened_day": rec["opened_day"],
                "fix_by": fix_by,
                "exploited": exploited,
                "overdue": late,
                "accepted_until": rec["acc_max"] if accepted else None,
                "via": list(vias[dep_id][rec["pk"]]),
            })
        return {"exposures": rows, "has_more": len(keys) > limit}

    # -- test endpoints and transfer -----------------------------------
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
        return 200, {"format": FORMAT_V4, "entries": entries, "mac": mac}

    def _import(self, raw):
        doc = v_obj(parse_body(raw), ["format", "entries", "mac"])
        fmt, entries, mac = doc["format"], doc["entries"], doc["mac"]
        if fmt not in (FORMAT_V1, FORMAT_V2, FORMAT_V3, FORMAT_V4) or not isinstance(entries, list) \
                or not entries or not isinstance(mac, str):
            raise invalid("not a document produced by this service")
        expected = hmac.new(EXPORT_KEY, canon(entries).encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, mac):
            raise invalid("not a document produced by this service")
        base = {"c", "m", "p", "k", "b", "s", "r"}
        prepared = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise invalid("malformed journal entry")
            keys = set(entry)
            if fmt == FORMAT_V4:
                if keys == base:
                    prepared.append(dict(entry))
                elif keys == base | {"v"} and entry["v"] == 1:
                    prepared.append(dict(entry))
                else:
                    raise invalid("malformed journal entry")
            else:
                # Stage-1, -2 and -3 entries replay leniently: their recorded responses are
                # kept as they were, and a response completed before the export is repeated
                # exactly as it was (F9, G15).
                if fmt == FORMAT_V1 and keys != base:
                    raise invalid("malformed journal entry")
                if fmt in (FORMAT_V2, FORMAT_V3) and not (keys == base or keys == base | {"v"}):
                    raise invalid("malformed journal entry")
                prepared.append(dict(entry, v=1))
        if prepared[0]["p"] != "/_test/reset" or prepared[0]["m"] != "POST":
            raise invalid("document must begin with a reset")
        with self.lock:
            saved = (self.st, self.journal)
            self.st = State()
            self.journal = []
            try:
                for entry in prepared:
                    self._apply_entry(entry)
                    self.journal.append(entry)
                if fmt != FORMAT_V4:
                    # No scan and no known read may go below the import's highest day (G15).
                    self.st.floor = self.st.highest
                if fmt in (FORMAT_V1, FORMAT_V2):
                    # Stage-1 and stage-2 documents also leave earlier days unreadable (F9).
                    self.st.as_of_floor = self.st.highest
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
            if name == "dashboard":
                return 200, Raw(200, DASHBOARD.encode("utf-8"), "text/html; charset=utf-8")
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
                return self._read(ident, name, params,
                                  parse_qs(parts.query, keep_blank_values=True))
        except ApiError as err:
            return err.status, error_body(err)


DASHBOARD = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Exposure dashboard</title>
<style>
  :root { --ink:#1b2330; --muted:#596274; --line:#d3d9e2; --bg:#f4f6f9; --card:#ffffff;
          --open:#7a4d00; --open-bg:#fff1cc; --over:#9c0a2b; --over-bg:#ffdfe6;
          --exp:#4a1a8c; --exp-bg:#ebe1ff; --accent:#1d4f91; }
  * { box-sizing: border-box; }
  [hidden] { display: none !important; }
  body { margin: 0; font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
         color: var(--ink); background: var(--bg); line-height: 1.4; }
  header, main { max-width: 980px; margin: 0 auto; padding: 12px 14px; }
  header h1 { font-size: 1.25rem; margin: 6px 0 2px; }
  header p { margin: 0 0 6px; color: var(--muted); font-size: .9rem; }
  .controls { display: flex; flex-wrap: wrap; gap: 10px; align-items: flex-end; }
  label { display: flex; flex-direction: column; gap: 4px; font-size: .85rem; color: var(--muted); }
  input, select, button { font: inherit; min-height: 42px; padding: 8px 10px; border-radius: 6px;
                          border: 1px solid #8b95a5; background: #fff; color: var(--ink); }
  input { min-width: 0; width: 100%; }
  button { background: var(--accent); color: #fff; border-color: var(--accent); cursor: pointer; }
  button:disabled { opacity: .6; cursor: progress; }
  .msg { padding: 10px 12px; border-radius: 6px; margin: 12px 0; }
  .error { background: var(--over-bg); color: var(--over); border: 1px solid #f0a3b3; }
  .status { color: var(--muted); margin: 10px 0; font-size: .95rem; }
  .summary { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
             gap: 8px; margin: 12px 0; }
  .stat { background: var(--card); border: 1px solid var(--line); border-radius: 8px; padding: 10px; }
  .stat .label { font-size: .8rem; color: var(--muted); }
  .stat .value { font-size: 1.35rem; font-weight: 650; font-variant-numeric: tabular-nums;
                 overflow-wrap: anywhere; }
  .filter { margin: 14px 0 8px; }
  .rows { display: grid; gap: 8px; }
  .row { background: var(--card); border: 1px solid var(--line); border-left: 6px solid #8b95a5;
         border-radius: 8px; padding: 10px 12px; }
  .row.state-open { border-left-color: #c58a00; }
  .row.state-overdue { border-left-color: var(--over); }
  .row.state-exploited { border-left-color: var(--exp); }
  .row h2 { font-size: .95rem; margin: 0 0 6px; overflow-wrap: anywhere; }
  .row dl { display: grid; grid-template-columns: max-content 1fr; gap: 4px 12px; margin: 0; }
  .row dt { color: var(--muted); font-size: .85rem; }
  .row dd { margin: 0; overflow-wrap: anywhere; }
  .badge { display: inline-block; padding: 2px 10px; border-radius: 999px; font-weight: 650;
           font-size: .85rem; }
  .badge-open { background: var(--open-bg); color: var(--open); }
  .badge-overdue { background: var(--over-bg); color: var(--over); }
  .badge-exploited { background: var(--exp-bg); color: var(--exp); }
  .empty { color: var(--muted); padding: 12px 0; }
  @media (min-width: 720px) {
    .row dl { grid-template-columns: repeat(4, max-content 1fr); }
  }
</style>
</head>
<body>
<header>
  <h1>Exposure: operations dashboard</h1>
  <p>Enter the operations token to read the fleet. Nothing is shown until it is accepted.</p>
  <form class="controls" onsubmit="return false">
    <label>Operations token
      <input type="password" autocomplete="off" data-testid="dashboard-token" id="token-input">
    </label>
    <button type="button" data-testid="dashboard-open" id="open-btn">Open dashboard</button>
    <button type="button" data-testid="dashboard-refresh" id="refresh-btn" hidden>Refresh</button>
  </form>
  <div class="msg error" role="alert" data-testid="dashboard-error" hidden></div>
  <p class="status" role="status" data-testid="dashboard-status" hidden></p>
</header>
<main>
  <section id="panel" hidden>
    <div class="summary">
      <div class="stat"><div class="label">As of day</div>
        <div class="value" data-testid="summary-day">0</div></div>
      <div class="stat"><div class="label">Open exposures</div>
        <div class="value" data-testid="summary-open-exposures">0</div></div>
      <div class="stat"><div class="label">Overdue</div>
        <div class="value" data-testid="summary-overdue">0</div></div>
      <div class="stat"><div class="label">Exploited and open</div>
        <div class="value" data-testid="summary-exploited-open">0</div></div>
      <div class="stat"><div class="label">Risk</div>
        <div class="value" data-testid="summary-risk">0</div></div>
    </div>
    <div class="filter">
      <label>Ecosystem
        <select data-testid="exposures-ecosystem" id="eco-select">
          <option value="">All ecosystems</option>
          <option value="plain">plain</option>
          <option value="wren">wren</option>
          <option value="heron">heron</option>
          <option value="crane">crane</option>
        </select>
      </label>
    </div>
    <p class="empty" data-testid="exposures-empty" hidden>No open exposures in this view.</p>
    <div class="rows" data-testid="exposures"></div>
  </section>
</main>
<script>
(function () {
  "use strict";
  var token = "";
  var opened = false;
  var seq = 0;

  function el(id) { return document.querySelector('[data-testid="' + id + '"]'); }

  function make(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) { node.className = cls; }
    if (text !== undefined && text !== null) { node.textContent = String(text); }
    return node;
  }

  function setStatus(text) {
    var s = el("dashboard-status");
    s.textContent = text || "";
    s.hidden = !text;
  }

  // The error message sits before the fleet panel while it is shown, and
  // after the panel while the fleet is shown, so that the first visible
  // status element in document order is the one a user sees.
  function placeError(beforePanel) {
    var e = el("dashboard-error");
    var panel = document.getElementById("panel");
    if (beforePanel) {
      panel.parentNode.insertBefore(e, panel);
    } else {
      panel.parentNode.insertBefore(e, panel.nextSibling);
    }
  }

  function showError(text) {
    var e = el("dashboard-error");
    e.textContent = text;
    placeError(true);
    e.hidden = false;
  }

  function hideError() {
    var e = el("dashboard-error");
    e.textContent = "";
    e.hidden = true;
  }

  function clearFleet() {
    opened = false;
    document.getElementById("panel").hidden = true;
    el("dashboard-refresh").hidden = true;
    el("exposures").replaceChildren();
    el("exposures-empty").hidden = true;
  }

  function setBusy(busy) {
    el("dashboard-open").disabled = busy;
    el("dashboard-refresh").disabled = busy;
  }

  function getJSON(path) {
    return fetch(path, {
      headers: { "Authorization": "Bearer " + token },
      cache: "no-store"
    }).then(function (r) {
      return r.json().catch(function () { return null; }).then(function (body) {
        return { ok: r.ok, status: r.status, body: body };
      });
    });
  }

  function failureText(status, what) {
    if (status === 401 || status === 403) {
      return "This token is not the operations token, so the fleet is not shown. Use the operations token.";
    }
    if (status === 0) {
      return "The service could not be reached while loading " + what + ".";
    }
    return "The " + what + " could not be loaded (HTTP " + status + ").";
  }

  function fillSummary(s) {
    el("summary-day").textContent = String(s.day);
    el("summary-open-exposures").textContent = String(s.open_exposures);
    el("summary-overdue").textContent = String(s.overdue);
    el("summary-exploited-open").textContent = String(s.exploited_open);
    el("summary-risk").textContent = String(s.risk);
  }

  function field(label, value, testid) {
    var wrap = document.createDocumentFragment();
    wrap.appendChild(make("dt", null, label));
    var dd = make("dd", null, value);
    if (testid) { dd.setAttribute("data-testid", testid); }
    wrap.appendChild(dd);
    return wrap;
  }

  function row(x) {
    var pk = x.deployment_id + "/" + x.advisory_id;
    var state = x.exploited ? "exploited" : (x.overdue ? "overdue" : "open");
    var art = make("article", "row state-" + state);
    art.setAttribute("data-testid", "exposure-" + pk);
    art.appendChild(make("h2", null, "Deployment " + x.deployment_id + " / Advisory " + x.advisory_id));
    var dl = make("dl", null, null);
    dl.appendChild(field("Package", x.ecosystem + " " + x.package, "exposure-" + pk + "-package"));
    dl.appendChild(field("Version", x.version, "exposure-" + pk + "-version"));
    dl.appendChild(field("Fix by (day)", String(x.fix_by), "exposure-" + pk + "-due"));
    var stateDd = make("dd", null, null);
    var badge = make("span", "badge badge-" + state, state);
    badge.setAttribute("data-testid", "exposure-" + pk + "-state");
    stateDd.appendChild(badge);
    dl.appendChild(make("dt", null, "State"));
    dl.appendChild(stateDd);
    art.appendChild(dl);
    return art;
  }

  function renderRows(list) {
    var box = el("exposures");
    box.replaceChildren();
    el("exposures-empty").hidden = list.length !== 0;
    list.forEach(function (x) { box.appendChild(row(x)); });
  }

  function exposuresPath() {
    var eco = el("exposures-ecosystem").value;
    return "/exposures?limit=50" + (eco ? "&ecosystem=" + encodeURIComponent(eco) : "");
  }

  function load(useInput) {
    var mine = ++seq;
    hideError();
    if (useInput) {
      token = el("dashboard-token").value.trim();
      if (!token) {
        clearFleet();
        showError("Enter the operations token first.");
        return;
      }
    }
    setBusy(true);
    setStatus("Loading the fleet…");
    getJSON("/summary").then(function (s) {
      if (mine !== seq) { return null; }
      if (!s.ok) {
        clearFleet();
        showError(failureText(s.status, "summary"));
        setStatus("");
        setBusy(false);
        return null;
      }
      fillSummary(s.body);
      return getJSON(exposuresPath()).then(function (e) {
        if (mine !== seq) { return; }
        if (!e.ok) {
          clearFleet();
          showError(failureText(e.status, "exposures"));
        } else {
          renderRows(e.body.exposures);
          opened = true;
          placeError(false);
          document.getElementById("panel").hidden = false;
          el("dashboard-refresh").hidden = false;
        }
        setStatus("");
        setBusy(false);
      });
    }).catch(function () {
      if (mine !== seq) { return; }
      clearFleet();
      showError(failureText(0, "the fleet"));
      setStatus("");
      setBusy(false);
    });
  }

  function loadExposures() {
    if (!opened) { return; }
    var mine = ++seq;
    hideError();
    setStatus("Loading exposures…");
    getJSON(exposuresPath()).then(function (e) {
      if (mine !== seq) { return; }
      if (!e.ok) {
        clearFleet();
        showError(failureText(e.status, "exposures"));
      } else {
        renderRows(e.body.exposures);
      }
      setStatus("");
    }).catch(function () {
      if (mine !== seq) { return; }
      clearFleet();
      showError(failureText(0, "exposures"));
      setStatus("");
    });
  }

  ["dashboard-open", "dashboard-refresh", "dashboard-token", "exposures-ecosystem",
   "dashboard-error", "dashboard-status", "panel", "exposures", "exposures-empty"].forEach(function (id) {
    if (id !== "panel" && !el(id)) { throw new Error("missing element " + id); }
  });
  el("dashboard-open").addEventListener("click", function () { load(true); });
  el("dashboard-refresh").addEventListener("click", function () { load(false); });
  el("dashboard-token").addEventListener("keydown", function (ev) {
    if (ev.key === "Enter") { load(true); }
  });
  el("exposures-ecosystem").addEventListener("change", loadExposures);
})();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------- HTTP

SERVICE = None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "exposure/4"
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
    if isinstance(payload, Raw):
        body, ctype = payload.body, payload.ctype
    elif payload is None:
        body, ctype = b"", None
    else:
        body, ctype = json.dumps(payload).encode("utf-8"), "application/json"
    h.send_response(status)
    if status != 204:
        h.send_header("Content-Type", ctype or "application/json")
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
    print("exposure stage 4 listening on port %d" % port, flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
