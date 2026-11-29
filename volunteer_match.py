#!/usr/bin/env python3
"""
volunteer-match: a small, inspectable prototype of one part of an
intelligent brokering service for volunteering (TeamKinetic x NTU KTP task).

Pipeline (same logic for every input):
  1. READ    opportunity records exactly as supplied (opportunities.csv)
  2. PARSE   day / time slot / mode / distance from the record text
  3. DERIVE  tags the record does NOT state directly (activity concepts,
             one-to-one vs group vs team) -- always labelled as derived
  4. CHECK   hard constraints: each check is pass / fail / unknown
             -> status: eligible | unconfirmed | excluded
  5. SCORE   preferences only (activity overlap + format) -> fit tier
  6. RANK    up to three, with a reason for the volunteer and a list of
             what the coordinator still needs to check

Standard library only. Python 3.8+.
Run `python volunteer_match.py --help` for options.
"""
import argparse
import csv
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

HERE = Path(__file__).resolve().parent
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
WEEKDAYS = DAYS[:5]
SLOTS = ["morning", "daytime", "evening"]

# ---------------------------------------------------------------------------
# Derived knowledge (hand-built, small, inspectable).
# This is the bit that lets "digital support skills" find "online forms".
# Each concept is a group of words people and organisations use for the
# same kind of activity. A real system would grow this from data and
# coordinators (a knowledge graph), not hard-code it.
# ---------------------------------------------------------------------------
CONCEPTS: Dict[str, List[str]] = {
    "digital support": [
        "digital", "get online", "online forms?", "online services?", "internet",
        "computer", "laptop", "smartphone", "tablet", "apps?", "forms?", "email",
        "tech", "technology", "devices?", "everyday services", "it support",
    ],
    "reading and literacy": ["reading", "readers?", "literacy", "books?", "homework"],
    "language practice": ["english", "conversation", "language", "esol", "speaking"],
    "food and refreshments": ["food", "parcels?", "refreshments", "caf[eé]", "cooking", "kitchen"],
    "welcoming and social": ["welcome", "visitors", "host", "befriend\\w*", "social"],
    "young people": ["young", "youth", "children", "kids?", "teen\\w*", "school"],
    "leading sessions": ["lead", "facilitat\\w*", "teach\\w*", "sessions?", "workshops?", "training"],
}

FORMAT_CUES: List[Tuple[str, List[str]]] = [  # checked in this order
    ("one to one", ["one to one", "one-to-one", "1:1", "individually", "individual"]),
    ("group", ["group", "class", "workshop"]),
    ("team", ["team", "alongside"]),
]

WEIGHT_ACTIVITY = 0.6   # what they'd be doing
WEIGHT_FORMAT = 0.4     # how they'd be doing it
STRONG, VIABLE = 0.8, 0.4


def _has(text: str, pattern: str) -> bool:
    return re.search(r"\b" + pattern + r"\b", text, re.I) is not None


def find_concepts(text: str) -> Dict[str, List[str]]:
    """Concept -> the words in `text` that triggered it (kept for explanations)."""
    out: Dict[str, List[str]] = {}
    for concept, patterns in CONCEPTS.items():
        hits = []
        for p in patterns:
            m = re.search(r"\b" + p + r"s?\b", text, re.I)   # allow simple plurals
            if m:
                w = m.group(0).lower()
                if not any(w in h or h in w for h in hits):   # skip overlaps
                    hits.append(w)
        if hits:
            out[concept] = hits
    return out


def find_format(text: str) -> Optional[str]:
    for fmt, cues in FORMAT_CUES:
        if any(_has(text, re.escape(c)) for c in cues):
            return fmt
    return None


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------
@dataclass
class Opportunity:
    # As supplied
    title: str
    involves: str
    when_where: str
    requirement: str
    # Parsed from the record text (stated, just restructured)
    day: Optional[str] = None
    slot: Optional[str] = None
    mode: Optional[str] = None            # "online" | "in person"
    distance: Optional[float] = None      # miles; None = not recorded / n/a
    needs_safeguarding: bool = False
    # Derived (NOT stated by the record)
    concepts: Dict[str, List[str]] = field(default_factory=dict)
    fmt: Optional[str] = None


@dataclass
class Volunteer:
    # Hard constraints (structured, confirmed inputs)
    availability: Set[Tuple[str, str]]
    online_ok: bool
    in_person_ok: bool
    max_miles: float
    clearance: str                        # "valid" | "unknown" | "none"
    # Preferences (from their own words)
    text: str = ""
    concepts: Dict[str, List[str]] = field(default_factory=dict)
    fmt_pref: Optional[str] = None


@dataclass
class Check:
    name: str
    result: str          # pass | fail | unknown
    detail: str


@dataclass
class Assessment:
    opp: Opportunity
    checks: List[Check]
    status: str          # eligible | unconfirmed | excluded
    score: float
    tier: str            # strong | viable | weak | -
    matched: Dict[str, List[str]]
    reason: str = ""
    to_check: List[str] = field(default_factory=list)


def load_opportunities(path: Path) -> List[Opportunity]:
    opps = []
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            o = Opportunity(**{k: row[k].strip() for k in ("title", "involves", "when_where", "requirement")})
            ww = o.when_where.lower()
            m = re.match(r"(mon|tue|wed|thu|fri|sat|sun)\w*\s+(morning|daytime|evening)", ww)
            if m:
                o.day, o.slot = m.group(1).capitalize(), m.group(2)
            if "online" in ww:
                o.mode = "online"
            else:
                o.mode = "in person"   # brief: every entry with a distance is in person
                d = re.search(r"([\d.]+)\s*miles?", ww)
                o.distance = float(d.group(1)) if d else None
            o.needs_safeguarding = "safeguarding" in o.requirement.lower()
            text = f"{o.title}. {o.involves}"
            o.concepts = find_concepts(text)
            o.fmt = find_format(o.involves)
            opps.append(o)
    return opps


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------
def hard_checks(o: Opportunity, v: Volunteer) -> List[Check]:
    checks = []

    # When
    if o.day is None:
        checks.append(Check("time", "unknown", "time not recorded"))
    elif (o.day, o.slot) in v.availability:
        checks.append(Check("time", "pass", f"{o.day} {o.slot} is within your availability"))
    else:
        checks.append(Check("time", "fail", f"{o.day} {o.slot} is outside your availability"))

    # Where / how
    if o.mode == "online":
        if v.online_ok:
            checks.append(Check("mode", "pass", "online, which you said is fine"))
        else:
            checks.append(Check("mode", "fail", "online only, and you need in person"))
    else:
        if not v.in_person_ok:
            checks.append(Check("mode", "fail", "in person only, and you need online"))
        elif o.distance is None:
            checks.append(Check("distance", "unknown",
                                f"in person but distance not recorded, so can't confirm it's within {v.max_miles:g} miles"))
        elif o.distance <= v.max_miles:
            checks.append(Check("distance", "pass", f"{o.distance:g} mile{'s' if o.distance != 1 else ''}, within your {v.max_miles:g}"))
        else:
            checks.append(Check("distance", "fail", f"{o.distance:g} mile{'s' if o.distance != 1 else ''}, beyond your {v.max_miles:g}"))

    # Eligibility requirement
    if o.needs_safeguarding:
        if v.clearance == "valid":
            checks.append(Check("requirement", "pass", "needs verified safeguarding clearance, and yours is valid"))
        elif v.clearance == "unknown":
            checks.append(Check("requirement", "unknown",
                                "needs verified safeguarding clearance; yours may not transfer to a new role"))
        else:
            checks.append(Check("requirement", "fail", "needs verified safeguarding clearance, which you don't have yet"))
    else:
        # "None listed" is not the same as "none required" -- noted, not failed.
        checks.append(Check("requirement", "pass", "none listed on the record"))
    return checks


def fit(o: Opportunity, v: Volunteer) -> Tuple[float, Dict[str, List[str]]]:
    if v.concepts:
        matched = {c: o.concepts[c] for c in v.concepts if c in o.concepts}
        activity = len(matched) / len(v.concepts)
    else:
        matched, activity = {}, 0.5          # nothing stated: neutral
    if v.fmt_pref is None or o.fmt is None:
        fmt_score = 0.5                      # unknown on either side: neutral
    else:
        fmt_score = 1.0 if o.fmt == v.fmt_pref else 0.0
    return round(WEIGHT_ACTIVITY * activity + WEIGHT_FORMAT * fmt_score, 2), matched


def tier_of(score: float) -> str:
    return "strong" if score >= STRONG else "viable" if score >= VIABLE else "weak"


def explain(a: Assessment, v: Volunteer) -> None:
    o, bits = a.opp, []
    if a.matched:
        for concept, words in a.matched.items():
            bits.append(f"matches your interest in {concept} (record says: '{', '.join(words)}')")
    elif v.concepts:
        bits.append(f"doesn't involve {', '.join(v.concepts)}")
    if v.fmt_pref:
        if o.fmt == v.fmt_pref:
            bits.append(f"{o.fmt}, as you asked")
        elif o.fmt:
            bits.append(f"{o.fmt} rather than {v.fmt_pref}")
        else:
            bits.append("format (one to one or group) not stated")
    for c in a.checks:
        if c.result == "pass" and c.name in ("time", "mode", "distance"):
            bits.append(c.detail)
    a.reason = "; ".join(bits)
    a.to_check = [c.detail for c in a.checks if c.result == "unknown"]


def assess(opps: List[Opportunity], v: Volunteer) -> List[Assessment]:
    out = []
    for o in opps:
        checks = hard_checks(o, v)
        results = {c.result for c in checks}
        status = "excluded" if "fail" in results else "unconfirmed" if "unknown" in results else "eligible"
        score, matched = fit(o, v)
        a = Assessment(o, checks, status, score, tier_of(score) if status != "excluded" else "-", matched)
        explain(a, v)
        out.append(a)
    return out


def rank(assessments: List[Assessment], policy: str = "fit-first", k: int = 3) -> List[Assessment]:
    """Only eligible/unconfirmed roles with at least a viable fit are recommended.

    fit-first (default): fit tier, then confirmed before unconfirmed, then score.
        A strong-but-unconfirmed role beats a merely viable confirmed one,
        and its unknowns are flagged.
    confirmed-first: every confirmed role before any unconfirmed one.
    """
    pool = [a for a in assessments if a.status != "excluded" and a.tier in ("strong", "viable")]
    tier_rank = {"strong": 0, "viable": 1}
    conf = lambda a: 0 if a.status == "eligible" else 1
    if policy == "confirmed-first":
        key = lambda a: (conf(a), tier_rank[a.tier], -a.score, a.opp.title)
    else:
        key = lambda a: (tier_rank[a.tier], conf(a), -a.score, a.opp.title)
    return sorted(pool, key=key)[:k]


# ---------------------------------------------------------------------------
# Simple alternatives, for comparison
# ---------------------------------------------------------------------------
STOP = set("""i i'd id d like to help people the a an and or but can only on in at of for
my me is are be if it its it's don't dont know not no new role more than
already have using use with ideally fine travel also same still""".split())


def tokens(text: str) -> Set[str]:
    return {t for t in re.findall(r"[a-zé]+", text.lower()) if t not in STOP and len(t) > 2}


def baseline_keyword(opps: List[Opportunity], v: Volunteer, k: int = 3):
    """Rank by shared words with the volunteer's text. No constraints at all."""
    vt = tokens(v.text)
    scored = [(len(vt & tokens(o.title + " " + o.involves)), o) for o in opps]
    scored = [s for s in scored if s[0] > 0]
    scored.sort(key=lambda s: (-s[0], s[1].title))
    return [(o.title, f"{n} shared word(s): {', '.join(sorted(vt & tokens(o.title + ' ' + o.involves)))}")
            for n, o in scored[:k]]


def baseline_filter(opps: List[Opportunity], v: Volunteer, k: int = 3):
    """Filter by availability + mode + recorded distance, sort nearest first.
    Rows with a missing distance are dropped (what a database filter does).
    Requirements are ignored."""
    keep = []
    for o in opps:
        if (o.day, o.slot) not in v.availability:
            continue
        if o.mode == "online":
            if v.online_ok:
                keep.append((0.0, o))
        elif v.in_person_ok and o.distance is not None and o.distance <= v.max_miles:
            keep.append((o.distance, o))
    keep.sort(key=lambda s: (s[0], s[1].title))
    return [(o.title, "online" if o.mode == "online" else f"{d:g} mile{'s' if d != 1 else ''}") for d, o in keep[:k]]


# ---------------------------------------------------------------------------
# Cases from the brief
# ---------------------------------------------------------------------------
CASE_A_TEXT = ("I'd like to help people one to one, ideally using the digital support skills "
               "I already have. I can only volunteer on weekday evenings. Online is fine, but "
               "I can't travel more than three miles. I don't know if my safeguarding clearance "
               "is valid for a new role.")

CASE_B_TEXT = ("I'd like to help people one to one, ideally using the digital support skills "
               "I already have. I can only volunteer on weekday evenings. I can no longer "
               "volunteer online, and I can't travel more than three miles. I don't know if "
               "my safeguarding clearance is valid for a new role.")

CASES = {
    "A": dict(days=WEEKDAYS, slots=["evening"], online=True, in_person=True, max_miles=3,
              clearance="unknown", text=CASE_A_TEXT),
    "B": dict(days=WEEKDAYS, slots=["evening"], online=False, in_person=True, max_miles=3,
              clearance="unknown", text=CASE_B_TEXT),
}


def make_volunteer(days, slots, online, in_person, max_miles, clearance, text) -> Volunteer:
    v = Volunteer(availability={(d, s) for d in days for s in slots}, online_ok=online,
                  in_person_ok=in_person, max_miles=float(max_miles), clearance=clearance, text=text)
    v.concepts = find_concepts(text)
    v.fmt_pref = find_format(text)
    return v


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------
def describe_volunteer(v: Volunteer) -> str:
    days = sorted({d for d, _ in v.availability}, key=DAYS.index)
    slots = sorted({s for _, s in v.availability}, key=SLOTS.index)
    modes = [m for m, ok in (("online", v.online_ok), ("in person", v.in_person_ok)) if ok]
    lines = [
        "  Hard constraints (structured input):",
        f"    when: {', '.join(days)} / {', '.join(slots)}",
        f"    how:  {' or '.join(modes) or 'none'}" + (f" (in person: max {v.max_miles:g} miles)" if v.in_person_ok else ""),
        f"    safeguarding clearance: {v.clearance}",
        "  Preferences (read from their words, derived):",
        f"    activities: {', '.join(f'{c} (from: {w[0]!r})' for c, w in v.concepts.items()) or 'none stated'}",
        f"    format: {v.fmt_pref or 'none stated'}",
    ]
    return "\n".join(lines)


SYMBOL = {"pass": "ok", "fail": "NO", "unknown": "??"}


def report(name: str, v: Volunteer, opps: List[Opportunity], policy: str, compare: bool) -> str:
    A = assess(opps, v)
    recs = rank(A, policy)
    L = [f"=== {name} ===", describe_volunteer(v), "",
         "All roles (checks: ok = met, ?? = can't confirm, NO = fails):"]
    for a in sorted(A, key=lambda a: ({"eligible": 0, "unconfirmed": 1, "excluded": 2}[a.status], -a.score)):
        checks = "  ".join(f"{c.name}:{SYMBOL[c.result]}" for c in a.checks)
        fit_txt = f"fit {a.score:.2f} ({a.tier})" if a.status != "excluded" else "not scored"
        L.append(f"  {a.opp.title:<28} {a.status:<12} {fit_txt:<20} {checks}")
        if a.status == "excluded":
            L.append(f"  {'':<28} why: " + "; ".join(c.detail for c in a.checks if c.result == "fail"))
    L += ["", f"Recommendations (policy: {policy}):"]
    if not recs:
        L.append("  None. No role passes the hard constraints with at least a viable fit.")
    for i, a in enumerate(recs, 1):
        label = {"eligible": "confirmed", "unconfirmed": "UNCONFIRMED"}[a.status]
        L.append(f"  {i}. {a.opp.title}  [{a.tier} fit, {label}]")
        L.append(f"     Why: {a.reason}.")
        for t in a.to_check:
            L.append(f"     Coordinator to check: {t}.")
    left = [a for a in A if a.status != "excluded" and a not in recs]
    if left:
        L.append("  Feasible but not recommended: " +
                 "; ".join(f"{a.opp.title} ({a.tier} fit{', unconfirmed' if a.status == 'unconfirmed' else ''})" for a in left))
    if compare:
        L += ["", "Comparison with simpler approaches:",
              "  Keyword search (shared words, no constraints):"]
        L += [f"    {i}. {t}  - {why}" for i, (t, why) in enumerate(baseline_keyword(opps, v), 1)] or ["    (nothing)"]
        L.append("  Filter by time + mode + distance only (missing distance dropped, requirements ignored):")
        L += [f"    {i}. {t}  - {why}" for i, (t, why) in enumerate(baseline_filter(opps, v), 1)] or ["    (nothing)"]
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------------------
# Self-tests: expectations written down before running
# ---------------------------------------------------------------------------
def self_test(opps: List[Opportunity]) -> None:
    def top(case, policy="fit-first", **over):
        p = dict(CASES[case]); p.update(over)
        A = assess(opps, make_volunteer(**p))
        return A, [a.opp.title for a in rank(A, policy=policy)]

    def status(A, title):
        return next(a.status for a in A if a.opp.title == title)

    A, t = top("A")
    assert t == ["Digital access buddy", "Form-filling volunteer", "Digital skills facilitator"], t
    assert status(A, "Community café host") == "excluded"          # daytime
    assert status(A, "Conversation partner") == "excluded"         # 5 miles
    assert status(A, "Youth reading mentor") == "unconfirmed"      # clearance unknown
    assert status(A, "Form-filling volunteer") == "unconfirmed"    # distance missing

    A, t = top("B")
    assert status(A, "Digital access buddy") == "excluded"         # online only
    assert t == ["Form-filling volunteer", "Digital skills facilitator", "Youth reading mentor"], t

    _, t = top("B", policy="confirmed-first")
    assert t == ["Digital skills facilitator", "Form-filling volunteer", "Youth reading mentor"], t

    A, _ = top("A", clearance="valid")
    assert status(A, "Youth reading mentor") == "eligible"
    A, _ = top("A", clearance="none")
    assert status(A, "Youth reading mentor") == "excluded"
    A, _ = top("A", max_miles=6)
    assert status(A, "Conversation partner") == "eligible"
    A, _ = top("A", slots=["evening", "daytime"])
    assert status(A, "Community café host") == "eligible"
    _, t = top("A", text="")
    assert len(t) <= 3                                             # no preferences: still works

    # different words, same activity
    assert "digital support" in find_concepts("Help people individually with online forms")
    assert "digital support" in find_concepts("I'm good with smartphones and apps")
    assert find_concepts("I like gardening") == {}                 # unknown words: no false match
    assert find_concepts("I like gardening. Online is fine.") == {}  # delivery mode != digital support
    print("All self-tests passed.")


# ---------------------------------------------------------------------------
# Browser UI: a tiny local server. The page calls /api/match, which runs the
# exact same assess() / rank() / baselines as the command line.
# ---------------------------------------------------------------------------
def match_payload(params: dict, policy: str, opps: List[Opportunity]) -> dict:
    v = make_volunteer(**params)
    A = assess(opps, v)
    recs = rank(A, policy)
    return {
        "volunteer": {"concepts": v.concepts, "format": v.fmt_pref},
        "roles": [{
            "title": a.opp.title, "involves": a.opp.involves,
            "when_where": a.opp.when_where, "requirement": a.opp.requirement,
            "derived": {"concepts": sorted(a.opp.concepts), "format": a.opp.fmt},
            "status": a.status, "score": a.score, "tier": a.tier,
            "checks": [c.__dict__ for c in a.checks],
            "reason": a.reason, "to_check": a.to_check,
        } for a in A],
        "recommendations": [a.opp.title for a in recs],
        "baselines": {
            "keyword": [{"title": t, "why": w} for t, w in baseline_keyword(opps, v)],
            "filter": [{"title": t, "why": w} for t, w in baseline_filter(opps, v)],
        },
    }


def _clean_request(req: dict) -> Tuple[dict, str]:
    days = [d for d in DAYS if d in (req.get("days") or [])]
    slots = [s for s in SLOTS if s in (req.get("slots") or [])]
    clearance = req.get("clearance") if req.get("clearance") in ("valid", "unknown", "none") else "unknown"
    policy = req.get("policy") if req.get("policy") in ("fit-first", "confirmed-first") else "fit-first"
    miles = min(max(float(req.get("max_miles", 3)), 0.0), 100.0)
    params = dict(days=days, slots=slots, online=bool(req.get("online")),
                  in_person=bool(req.get("in_person")), max_miles=miles,
                  clearance=clearance, text=str(req.get("text", ""))[:2000])
    return params, policy


def serve_ui(opps: List[Opportunity], port: int = 8765, open_browser: bool = True) -> None:
    import json
    import webbrowser
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                self._send(200, (HERE / "ui.html").read_bytes(), "text/html; charset=utf-8")
            elif self.path == "/api/cases":
                self._send(200, json.dumps(CASES).encode(), "application/json")
            else:
                self._send(404, b"Not found", "text/plain")

        def do_POST(self):
            if self.path != "/api/match":
                return self._send(404, b"Not found", "text/plain")
            try:
                n = int(self.headers.get("Content-Length") or 0)
                params, policy = _clean_request(json.loads(self.rfile.read(n) or b"{}"))
                body = json.dumps(match_payload(params, policy, opps)).encode()
                self._send(200, body, "application/json")
            except Exception as e:  # bad input: say what went wrong
                self._send(400, json.dumps({"error": str(e)}).encode(), "application/json")

    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)  # port busy: pick a free one
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"volunteer-match UI running at {url}\nPress Ctrl+C to stop.")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


# ---------------------------------------------------------------------------
def main(argv=None):
    p = argparse.ArgumentParser(description="Volunteer matching prototype (KTP task).",
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="Examples:\n"
                                       "  python volunteer_match.py                 # both cases + comparison\n"
                                       "  python volunteer_match.py --ui            # browser UI, same logic\n"
                                       "  python volunteer_match.py --case B\n"
                                       "  python volunteer_match.py --case A --clearance valid\n"
                                       "  python volunteer_match.py --case A --max-miles 6 --policy confirmed-first\n"
                                       "  python volunteer_match.py --case B --text \"I love reading with kids\"\n"
                                       "  python volunteer_match.py --days Sat,Sun --slots daytime --text \"cafe, cooking\"\n"
                                       "  python volunteer_match.py --test")
    p.add_argument("--case", choices=["A", "B"], help="start from a case in the brief (default: run both)")
    p.add_argument("--text", help="volunteer's own words (preferences are read from this)")
    p.add_argument("--days", help="comma list, e.g. Mon,Tue,Wed  (or 'weekdays')")
    p.add_argument("--slots", help="comma list of morning,daytime,evening")
    p.add_argument("--online", dest="online", action="store_true", default=None, help="online is OK")
    p.add_argument("--no-online", dest="online", action="store_false", help="online is not OK")
    p.add_argument("--in-person", dest="in_person", action="store_true", default=None)
    p.add_argument("--no-in-person", dest="in_person", action="store_false")
    p.add_argument("--max-miles", type=float)
    p.add_argument("--clearance", choices=["valid", "unknown", "none"])
    p.add_argument("--policy", choices=["fit-first", "confirmed-first"], default="fit-first")
    p.add_argument("--no-compare", action="store_true", help="hide the keyword/filter comparison")
    p.add_argument("--data", default=str(HERE / "opportunities.csv"))
    p.add_argument("--test", action="store_true", help="run self-tests")
    p.add_argument("--ui", action="store_true", help="open the browser UI (same logic)")
    p.add_argument("--port", type=int, default=8765, help="port for --ui")
    p.add_argument("--no-browser", action="store_true", help="with --ui, don't open a browser tab")
    args = p.parse_args(argv)

    opps = load_opportunities(Path(args.data))
    if args.test:
        self_test(opps)
        return
    if args.ui:
        serve_ui(opps, args.port, not args.no_browser)
        return

    custom = any(getattr(args, k) is not None for k in
                 ("text", "days", "slots", "online", "in_person", "max_miles", "clearance"))
    names = [args.case] if args.case else (["A"] if custom else ["A", "B"])
    for name in names:
        params = dict(CASES[name])
        if args.text is not None: params["text"] = args.text
        if args.days:
            params["days"] = WEEKDAYS if args.days.lower() == "weekdays" else [d.strip().capitalize()[:3] for d in args.days.split(",")]
        if args.slots: params["slots"] = [s.strip().lower() for s in args.slots.split(",")]
        if args.online is not None: params["online"] = args.online
        if args.in_person is not None: params["in_person"] = args.in_person
        if args.max_miles is not None: params["max_miles"] = args.max_miles
        if args.clearance: params["clearance"] = args.clearance
        title = f"Case {name}" + (" (with your changes)" if custom else "")
        print(report(title, make_volunteer(**params), opps, args.policy, not args.no_compare))


if __name__ == "__main__":
    sys.exit(main())
