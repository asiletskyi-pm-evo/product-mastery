"""Signals from Grow PM data: read only, facts about the user's own behaviour, never about other people.

Pure functions over text the caller has already read. No file access, no network.
- a small reader for the YAML that Grow PM writes (frontmatter and the experiment registry);
- facts from a decision record, from an experiment, and one aggregate of the manager's rhythm with the team.
Names of other people never leave this module: person fields are counted or dropped, and the team rhythm is a sum.
"""
from __future__ import annotations

import datetime as dt
import re

# ---------------------------------------------------------------- minimal YAML (the subset Grow PM writes)


def _strip_comment(line: str) -> str:
    out, quote = [], None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            break
        out.append(ch)
    return "".join(out).rstrip()


def _split_top(text: str) -> list[str]:
    parts, depth, quote, cur = [], 0, None, []
    for ch in text:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
            continue
        cur.append(ch)
    if "".join(cur).strip():
        parts.append("".join(cur).strip())
    return parts


def _key_value(text: str):
    """'key: value' outside quotes and brackets -> (key, value); else None."""
    depth, quote = 0, None
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        elif ch == ":" and depth == 0 and (i + 1 == len(text) or text[i + 1] in " \t"):
            key = text[:i].strip().strip("\"'")
            return key, text[i + 1:].strip()
    return None


def scalar(text: str):
    t = text.strip()
    if t in ("", "~", "null", "Null", "NULL"):
        return None
    if t[0] == "[" and t[-1] == "]":
        return [scalar(p) for p in _split_top(t[1:-1])]
    if t[0] == "{" and t[-1] == "}":
        out = {}
        for p in _split_top(t[1:-1]):
            kv = _key_value(p)
            if kv:
                out[kv[0]] = scalar(kv[1])
            else:
                out[p.strip()] = None
        return out
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'":
        return t[1:-1]
    if t in ("true", "True"):
        return True
    if t in ("false", "False"):
        return False
    if re.fullmatch(r"-?\d+", t):
        return int(t)
    if re.fullmatch(r"-?\d+\.\d+", t):
        return float(t)
    return t


def yaml_load(text: str):
    lines = []
    for raw in text.splitlines():
        if raw.strip() in ("---", "..."):
            continue
        body = _strip_comment(raw)
        if body.strip():
            lines.append((len(body) - len(body.lstrip(" ")), body.strip()))

    def block(i: int, ind: int):
        if i >= len(lines):
            return None, i
        if lines[i][1].startswith("- ") or lines[i][1] == "-":
            return seq(i, lines[i][0])
        return mapping(i, lines[i][0])

    def seq(i: int, ind: int):
        out = []
        while i < len(lines) and lines[i][0] == ind and (lines[i][1].startswith("- ") or lines[i][1] == "-"):
            item = lines[i][1][1:].strip()
            if not item:
                value, i = block(i + 1, ind + 1)
                out.append(value)
                continue
            if _key_value(item) and item[0] not in "[{\"'":
                lines[i] = (ind + 2, item)
                value, i = mapping(i, ind + 2)
                out.append(value)
                continue
            out.append(scalar(item))
            i += 1
        return out, i

    def mapping(i: int, ind: int):
        out = {}
        while i < len(lines) and lines[i][0] == ind and not lines[i][1].startswith("- "):
            kv = _key_value(lines[i][1])
            if not kv:
                i += 1
                continue
            key, rest = kv
            i += 1
            if rest in ("|", ">", "|-", ">-", "|+", ">+"):
                chunk = []
                while i < len(lines) and lines[i][0] > ind:
                    chunk.append(lines[i][1])
                    i += 1
                out[key] = ("\n" if rest.startswith("|") else " ").join(chunk)
            elif rest:
                out[key] = scalar(rest)
            elif i < len(lines) and (lines[i][0] > ind or (lines[i][0] == ind and lines[i][1].startswith("- "))):
                out[key], i = block(i, lines[i][0])
            else:
                out[key] = None
        return out, i

    value, _ = block(0, 0)
    return value


def frontmatter(text: str) -> tuple[dict, str]:
    """YAML frontmatter and the body of a markdown note. No frontmatter -> ({}, text)."""
    m = re.match(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", text, re.S)
    if not m:
        return {}, text
    try:
        data = yaml_load(m.group(1))
    except Exception:  # a broken note is skipped, not fatal
        data = None
    return (data if isinstance(data, dict) else {}), text[m.end():]


# ---------------------------------------------------------------- helpers

CADENCE_DAYS = {"weekly": 7, "biweekly": 14, "monthly": 30}


def _date(value) -> dt.date | None:
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _iso(value) -> str | None:
    d = _date(value)
    return d.isoformat() if d else None


def _is_me(value, me: list[str]) -> bool:
    values = value if isinstance(value, list) else [value]
    words = [str(v).strip().lower() for v in values if v]
    return any(alias in w or w in alias for w in words for alias in me if alias)


def _title(fm: dict, body: str, fallback: str) -> str:
    if fm.get("title"):
        return str(fm["title"]).strip()
    m = re.search(r"^#\s+(.+)$", body, re.M)
    return m.group(1).strip() if m else fallback


# ---------------------------------------------------------------- decisions


def decision_facts(text: str, file_name: str, me: list[str]) -> dict | None:
    """Hygiene of one decision record. None if it is not a decision or another person owns it."""
    fm, body = frontmatter(text)
    if fm.get("type") not in (None, "decision", "adr"):
        return None
    if not fm and not re.search(r"(?im)^#+\s*(decision|рішення)", body):
        return None
    owner = fm.get("owner")
    owner_is_me = _is_me(owner, me) if (owner and me) else None
    if owner_is_me is False:
        return None
    rejected = fm.get("rejected_alternatives") or []
    alternatives = fm.get("alternatives_considered")
    if not isinstance(alternatives, int):
        alternatives = len(rejected) + 1 if rejected else None
    decided_by = fm.get("decided_by") or []
    return {
        "id": file_name,
        "title": _title(fm, body, file_name),
        "date": _iso(fm.get("date") or fm.get("created") or fm.get("deadline")),
        "decision_type": fm.get("decision_type"),
        "status": fm.get("status"),
        "alternatives_considered": alternatives,
        "rejected_alternatives_with_reason": len(rejected),
        "reversibility": fm.get("reversibility"),
        "revisit_by": _iso(fm.get("revisit_by")),
        "has_revisit_trigger": bool(fm.get("revisit_trigger")),
        "has_base_rate": bool(fm.get("base_rate")),
        "has_dissent_recorded": bool(fm.get("minority_report")),
        "has_confidence_line": bool(re.search(r"(?im)^\s*(confidence|впевненість)\s*:", body)),
        "evidence_classes": [c for c in (fm.get("evidence_classes") or []) if isinstance(c, str)],
        "decided_by_count": len(decided_by) if isinstance(decided_by, list) else 1,
        "owner_is_me": owner_is_me,
    }


# ---------------------------------------------------------------- experiments


def experiments_from_registry(text: str) -> list[dict]:
    data = yaml_load(text) or {}
    items = data.get("experiments") if isinstance(data, dict) else None
    return [e for e in (items or []) if isinstance(e, dict) and e.get("id")]


def experiment_facts(e: dict, today: dt.date) -> dict:
    start, end = _date(e.get("start_date")), _date(e.get("planned_end"))
    prediction = e.get("prediction") if isinstance(e.get("prediction"), dict) else None
    pred_date = _date(prediction.get("date")) if prediction else None
    history = e.get("history") or []
    return {
        "id": str(e["id"]),
        "title": str(e.get("title") or e["id"]),
        "status": e.get("status"),
        "start_date": _iso(start),
        "planned_end": _iso(end),
        "has_spec": bool(e.get("spec_ref")),
        "has_prediction": bool(prediction and prediction.get("text")),
        "prediction_before_start": bool(pred_date and start and pred_date <= start),
        "verdict": e.get("verdict"),
        "decision": e.get("decision"),
        "has_decision_record": bool(e.get("decision_ref")),
        "readout_signed_off": bool(isinstance(e.get("readout_signoff"), dict) and e["readout_signoff"].get("date")),
        "overdue_days": (today - end).days if (e.get("status") == "running" and end and end < today) else 0,
        "state_changes": len(history) if isinstance(history, list) else 0,
    }


# ---------------------------------------------------------------- the manager's rhythm with the team (a sum only)


def team_rhythm(profiles: list[str], today: dt.date, window_days: int = 90) -> dict:
    """One aggregate over the team's profiles: how the user keeps 1-1s and moves delegation. No row per person."""
    people = on_time = overdue = no_cadence = held = 0
    zones = below = gap_sum = 0
    since = today - dt.timedelta(days=window_days)
    for text in profiles:
        fm, _ = frontmatter(text)
        if fm.get("type") not in ("people", None) or not fm:
            continue
        people += 1
        one = fm.get("one_on_one") if isinstance(fm.get("one_on_one"), dict) else {}
        days = CADENCE_DAYS.get(str(one.get("cadence") or "").strip())
        last = _date(one.get("last"))
        if not days:
            no_cadence += 1
        elif last and (today - last).days <= days + 3:
            on_time += 1
        else:
            overdue += 1
        for h in one.get("history") or []:
            d = _date(h.get("date")) if isinstance(h, dict) else _date(h)
            if d and since <= d <= today:
                held += 1
        for z in fm.get("delegation") or []:
            if not isinstance(z, dict) or not isinstance(z.get("level"), int):
                continue
            zones += 1
            target = z.get("target") if isinstance(z.get("target"), int) else z["level"]
            if z["level"] < target:
                below += 1
                gap_sum += target - z["level"]
    return {
        "people": people,
        "one_on_one": {"on_time": on_time, "overdue": overdue, "no_cadence": no_cadence,
                       f"held_last_{window_days}_days": held},
        "delegation": {"zones": zones, "below_target": below,
                       "average_gap": round(gap_sum / below, 1) if below else 0},
        "window_days": window_days,
    }
