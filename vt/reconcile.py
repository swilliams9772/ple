"""Cross-document reconciliation and source/revision tracking (stdlib).

tags(text)                -> equipment/document identifiers found in text
inventory({name: text})   -> which identifiers appear in which documents, and where they disagree
compare(facts)            -> group facts {key, value, unit, source, revision?} by key, convert
                             units, flag conflicts beyond tolerance, prefer the latest revision
revisions(text)           -> revision marks / dates found in a document (title blocks, logs)
Ledger(path)              -> append-only JSON-lines fact log with provenance
"""

import json
import os
import re

try:
    from . import units as _units
except ImportError:
    import units as _units

TAG = re.compile(r"\b(?:[A-Z]{1,5}-?\d{1,4}[A-Z]?(?:[-./]\d{1,4}[A-Z]?)*|[A-Z]{2,5}-[A-Z]{1,4}-?\d{1,4}[A-Z]?)\b")
STOP = {"ISO", "IEC", "NFPA", "ASCE", "ASTM", "ANSI", "IEEE", "UL", "NEC", "IBC", "ACI", "AISC", "API", "ASME", "EN", "BS", "DIN", "CSA", "AS", "NEMA", "SI", "US", "CO", "NO", "PAGE", "SHEET", "REV", "FIG", "TABLE", "SECTION", "ITEM", "STEP", "PHASE", "AWG", "SCH", "DN", "PN", "NPS"}


def tags(text, min_count=1):
    counts = {}
    for m in TAG.finditer(text or ""):
        t = m.group(0).strip(".-/")
        prefix = re.match(r"[A-Z]+", t)
        if not prefix or prefix.group(0) in STOP or not re.search(r"\d", t):
            continue
        if re.fullmatch(r"[A-Z]\d{1,2}", t) and t[0] in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" and len(t) <= 3:
            # Spreadsheet-like or grid references (A1, B12) are too ambiguous on their own.
            continue
        counts[t] = counts.get(t, 0) + 1
    return {k: v for k, v in sorted(counts.items()) if v >= min_count}


def normalize_tag(t):
    t = t.upper().replace(" ", "")
    t = re.sub(r"[._/]", "-", t)
    m = re.match(r"^([A-Z]+)-?0*(\d+)(.*)$", t)
    return "%s-%s%s" % (m.group(1), m.group(2), m.group(3)) if m else t


def inventory(docs):
    """docs: {name: text}. Returns per-tag presence and tags missing from some documents."""
    per = {name: {normalize_tag(t): c for t, c in tags(text).items()} for name, text in docs.items()}
    all_tags = sorted(set().union(*[set(v) for v in per.values()])) if per else []
    table = {t: [n for n in docs if t in per[n]] for t in all_tags}
    names = list(docs)
    partial = {t: {"in": present, "missing_from": [n for n in names if n not in present]} for t, present in table.items() if 0 < len(present) < len(names)}
    families = {}
    for t in all_tags:
        families.setdefault(re.match(r"[A-Z]+", t).group(0), []).append(t)
    return {"documents": names, "tags": len(all_tags), "families": {k: len(v) for k, v in sorted(families.items())},
            "in_all": [t for t, p in table.items() if len(p) == len(names)], "partial": partial}


REV_PAT = [
    re.compile(r"\bREV(?:ISION)?\.?\s*[:#]?\s*([A-Z0-9]{1,3})\b", re.I),
    re.compile(r"\bISSUED?\s+FOR\s+([A-Z ]{3,30}?)(?:\s{2,}|$|\n|,)", re.I),
]
DATE_PAT = re.compile(r"\b(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4}|\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{4}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4})\b", re.I)


def revisions(text):
    revs = []
    for p in REV_PAT[:1]:
        revs += [m.group(1).upper() for m in p.finditer(text or "")]
    issued = [m.group(1).strip().upper() for m in REV_PAT[1].finditer(text or "")]
    dates = [m.group(1) for m in DATE_PAT.finditer(text or "")]
    uniq = list(dict.fromkeys(revs))
    return {"revisions": uniq, "latest": rev_max(uniq), "issued_for": list(dict.fromkeys(issued))[:10], "dates": list(dict.fromkeys(dates))[:20]}


def rev_key(r):
    """Order revisions: P1<P2 (preliminary) < A < B < ... < 0 < 1 < 2 (common US/UK practice)."""
    r = str(r or "").strip().upper()
    if not r:
        return (-1, 0, "")
    if re.fullmatch(r"P\d+", r):
        return (0, int(r[1:]), r)
    if re.fullmatch(r"[A-Z]{1,2}", r):
        return (1, sum((ord(c) - 64) * 26 ** i for i, c in enumerate(reversed(r))), r)
    if re.fullmatch(r"\d+", r):
        return (2, int(r), r)
    m = re.fullmatch(r"([A-Z]?)(\d+)", r)
    if m:
        return (2, int(m.group(2)), r)
    return (1, 0, r)


def rev_max(revs):
    return max(revs, key=rev_key) if revs else None


def _to_base(value, unit):
    if unit in (None, "", "-"):
        return float(value), ""
    u = str(unit).strip()
    if u in _units.OFFSETS or _units.ALIASES.get(u) in _units.OFFSETS:
        return _units.convert(float(value), u, "K"), "temperature"
    f, d = _units.unit_factor(u)
    return float(value) * f, _units.fmt_dims(d)


def compare(facts, rel_tol=1e-3, abs_tol=0.0):
    """facts: [{key, value, unit?, source, revision?, date?, location?}]
    Numeric values are compared after unit conversion; strings case/space-insensitively.
    The preferred value comes from the latest revision (then the latest date, then the first listed)."""
    groups = {}
    for i, f in enumerate(facts):
        k = re.sub(r"\s+", " ", str(f["key"]).strip().lower())
        groups.setdefault(k, []).append(dict(f, _i=i))
    out = {"agree": [], "conflicts": [], "single_source": []}
    for k, fs in groups.items():
        vals = []
        for f in fs:
            v = f.get("value")
            try:
                base, dims = _to_base(v, f.get("unit"))
                vals.append(("num", base, dims, f))
            except Exception:
                vals.append(("str", re.sub(r"\s+", " ", str(v).strip().lower()), "", f))
        pref = max(fs, key=lambda f: (rev_key(f.get("revision")), str(f.get("date") or ""), -f["_i"]))
        entry = {"key": fs[0]["key"], "sources": [{x: f.get(x) for x in ("source", "value", "unit", "revision", "location") if f.get(x) is not None} for f in fs],
                 "preferred": {x: pref.get(x) for x in ("source", "value", "unit", "revision") if pref.get(x) is not None}}
        if len(fs) == 1:
            out["single_source"].append(entry)
            continue
        nums = [v for v in vals if v[0] == "num"]
        strs = [v for v in vals if v[0] == "str"]
        conflict = False
        if nums:
            dims = {v[2] for v in nums}
            if len(dims) > 1:
                conflict = True
                entry["reason"] = "incompatible units %s" % sorted(dims)
            else:
                lo, hi = min(v[1] for v in nums), max(v[1] for v in nums)
                tol = max(abs_tol, rel_tol * max(abs(lo), abs(hi)))
                if hi - lo > tol:
                    conflict = True
                    entry["reason"] = "spread %.6g (%.3g%%) exceeds tolerance" % (hi - lo, 100 * (hi - lo) / max(abs(hi), 1e-300))
        if strs and len({v[1] for v in strs}) > 1:
            conflict = True
            entry["reason"] = entry.get("reason", "") + " differing text values"
        if nums and strs:
            conflict = True
            entry["reason"] = entry.get("reason", "") + " mixed numeric/text values"
        (out["conflicts"] if conflict else out["agree"]).append(entry)
    out["summary"] = "%d keys: %d agree, %d conflict, %d single-source" % (len(groups), len(out["agree"]), len(out["conflicts"]), len(out["single_source"]))
    return out


class Ledger(object):
    """Append-only fact log. Each fact records where it came from so later
    revisions can supersede it and the final report can cite sources."""

    def __init__(self, path="/tmp/work/provenance.jsonl"):
        self.path = path
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)

    def add(self, key, value, source, unit=None, revision=None, location=None, note=None):
        rec = {k: v for k, v in dict(key=key, value=value, unit=unit, source=source, revision=revision, location=location, note=note).items() if v is not None}
        with open(self.path, "a") as f:
            f.write(json.dumps(rec) + "\n")
        return rec

    def facts(self):
        if not os.path.exists(self.path):
            return []
        with open(self.path) as f:
            return [json.loads(l) for l in f if l.strip()]

    def report(self, rel_tol=1e-3):
        return compare(self.facts(), rel_tol=rel_tol)
