#!/usr/bin/env python3
"""Product Mastery: the deterministic part of the plugin.

One command-line tool over the user's own data store (~/.product-mastery/ by default,
or the folder in PM_HOME). Skills call it; it never talks to the network, never reads
anything outside the store except a source file the user connected on purpose, and
prints JSON so that a skill can read the result.

Standard library only (Python 3.9+).
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sys
import uuid
from pathlib import Path

SCHEMA_VERSION = 1
PLUGIN_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FRAMEWORK = PLUGIN_ROOT / "data" / "default-framework.json"

VERDICTS = ["problem", "growing", "close", "ready"]  # ordered low -> high
VERDICT_NAMES = {
    "ready": "Готовий до переходу",
    "close": "Близький до готовності",
    "growing": "Розвивається на поточному рівні",
    "problem": "Є проблема результативності",
}


class PMError(Exception):
    """An error the user should see as is."""


# ---------------------------------------------------------------- basics

def now() -> dt.datetime:
    fixed = os.environ.get("PM_NOW")  # tests pin the clock
    if fixed:
        return dt.datetime.fromisoformat(fixed)
    return dt.datetime.now().replace(microsecond=0)


def today() -> str:
    return now().date().isoformat()


def home() -> Path:
    return Path(os.environ.get("PM_HOME") or Path.home() / ".product-mastery").expanduser()


def out(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def read_json(path: Path, default=None):
    if not path.exists():
        return default
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2) + "\n"


def new_id(prefix: str) -> str:
    return f"{prefix}-{now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:6]}"


def read_input(arg: str | None):
    """JSON from a file path, or from stdin when the argument is '-' or absent."""
    if arg and arg != "-":
        text = Path(arg).read_text(encoding="utf-8")
    else:
        text = sys.stdin.read()
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise PMError(f"Вхід не є коректним JSON: {e}")


# ---------------------------------------------------------------- store + journal

class Store:
    """Every write goes through a transaction, so that `undo` can put it back."""

    def __init__(self, root: Path):
        self.root = root

    # paths
    def p(self, *parts: str) -> Path:
        return self.root.joinpath(*parts)

    @property
    def initialized(self) -> bool:
        return self.p(".schema-version").exists()

    def require(self) -> None:
        if not self.initialized:
            raise PMError("Сховище ще не створено. Спершу виконай `pm.py init`.")
        version = int(self.p(".schema-version").read_text().strip() or 0)
        if version > SCHEMA_VERSION:
            raise PMError(
                f"Дані мають новішу версію формату ({version}), ніж цей плагін ({SCHEMA_VERSION}). Онови плагін."
            )
        if version < SCHEMA_VERSION:
            migrate(self, version)

    def framework(self) -> dict:
        fw = read_json(self.p("framework.json"))
        if fw is None:
            fw = read_json(DEFAULT_FRAMEWORK)
        return fw

    def tx(self, op: str, note: str = "") -> "Tx":
        return Tx(self, op, note)

    def journal(self) -> list[dict]:
        path = self.p("journal.jsonl")
        if not path.exists():
            return []
        rows = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
        return rows


class Tx:
    def __init__(self, store: Store, op: str, note: str):
        self.store, self.op, self.note = store, op, note
        self.before: dict[str, str | None] = {}
        self.writes: dict[str, str | None] = {}

    def _rel(self, path: Path) -> str:
        return str(path.relative_to(self.store.root))

    def _remember(self, path: Path) -> None:
        rel = self._rel(path)
        if rel not in self.before:
            self.before[rel] = path.read_text(encoding="utf-8") if path.exists() else None

    def write(self, path: Path, text: str) -> None:
        self._remember(path)
        self.writes[self._rel(path)] = text

    def write_json(self, path: Path, obj) -> None:
        self.write(path, dumps(obj))

    def delete(self, path: Path) -> None:
        self._remember(path)
        self.writes[self._rel(path)] = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type:
            return False
        for rel, text in self.writes.items():
            path = self.store.root / rel
            if text is None:
                if path.exists():
                    path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(path.suffix + ".tmp")
                tmp.write_text(text, encoding="utf-8")
                tmp.replace(path)
        if self.writes:
            entry = {"id": uuid.uuid4().hex[:8], "at": now().isoformat(), "op": self.op,
                     "note": self.note, "before": self.before, "undone": False}
            with self.store.p("journal.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return False


def backup(store: Store, reason: str) -> Path:
    stamp = now().strftime("%Y%m%d-%H%M%S")
    dest = store.p("backups", f"{stamp}-{reason}")
    dest.mkdir(parents=True, exist_ok=True)
    for item in store.root.iterdir():
        if item.name == "backups":
            continue
        target = dest / item.name
        if item.is_dir():
            shutil.copytree(item, target)
        else:
            shutil.copy2(item, target)
    return dest


def migrate(store: Store, version: int) -> None:
    """Placeholder for future formats: back up first, then step one version at a time."""
    backup(store, f"before-migration-v{version}")
    # No older formats exist yet: version 1 is the first one.
    store.p(".schema-version").write_text(f"{SCHEMA_VERSION}\n")


# ---------------------------------------------------------------- framework helpers

def skill_index(fw: dict) -> dict:
    idx = {s["id"]: dict(s, type="skill") for s in fw["skills"]}
    for c in fw["criteria"]:
        idx[c["id"]] = dict(c, type="criterion")
    return idx


def kinds(fw: dict) -> dict:
    return {k["id"]: k for k in fw["evidence_kinds"]}


def check_skill(fw: dict, skill: str) -> dict:
    idx = skill_index(fw)
    if skill not in idx:
        raise PMError(f"Невідома навичка або критерій: {skill}. Список — `pm.py framework show`.")
    return idx[skill]


# ---------------------------------------------------------------- seasons

def season_id_for(day: dt.date) -> str:
    return f"{day.year}-H{1 if day.month <= 6 else 2}"


def season_end(start: dt.date, months: int) -> dt.date:
    """The day before the same date `months` later: a season lasts half a year from its start."""
    month = start.month - 1 + months
    year, month = start.year + month // 12, month % 12 + 1
    day = min(start.day, [31, 29 if year % 4 == 0 and (year % 100 or year % 400 == 0) else 28,
                          31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1])
    return dt.date(year, month, day) - dt.timedelta(days=1)


def current_season(store: Store) -> dict | None:
    profile = read_json(store.p("profile.json"), {})
    sid = profile.get("current_season")
    if not sid:
        return None
    return read_json(store.p("seasons", sid, "season.json"))


def require_season(store: Store) -> dict:
    season = current_season(store)
    if not season:
        raise PMError("Сезон ще не почато. Почни його: `pm.py season start --focus <навичка>,<навичка>`.")
    return season


# ---------------------------------------------------------------- evidence + rules

PRIVACY_PATTERNS = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "адреса електронної пошти"),
    (re.compile(r"(?<!\d)\+?\d[\d\s()-]{8,}\d"), "номер телефону"),
    (re.compile(r"(?<![\w.])@[A-Za-z][\w.-]{1,}"), "згадка людини через @"),
]


def privacy_problems(text: str) -> list[str]:
    found = []
    for rx, label in PRIVACY_PATTERNS:
        for m in rx.finditer(text or ""):
            if label == "номер телефону" and sum(ch.isdigit() for ch in m.group()) < 10:
                continue  # dates and short numbers are not phone numbers
            found.append(label)
            break
    return found


def all_evidence(store: Store) -> list[dict]:
    folder = store.p("evidence")
    if not folder.exists():
        return []
    items = [read_json(p) for p in sorted(folder.glob("*.json"))]
    return [e for e in items if e]


def validate_evidence(fw: dict, ev: dict) -> dict:
    required = ["skill", "level", "kind", "situation", "action", "result"]
    missing = [k for k in required if not str(ev.get(k, "")).strip()]
    if missing:
        raise PMError("Бракує полів доказу: " + ", ".join(missing))
    check_skill(fw, ev["skill"])
    level = int(ev["level"])
    if level not in range(1, 6):
        raise PMError("Рівень має бути від 1 до 5.")
    k = kinds(fw)
    if ev["kind"] not in k:
        raise PMError(f"Невідомий тип доказу: {ev['kind']}. Можливі: {', '.join(k)}.")
    confirmations = ev.get("confirmations") or []
    for c in confirmations:
        if c.get("kind") not in k:
            raise PMError(f"Невідомий тип підтвердження: {c.get('kind')}.")
        if not str(c.get("role", "")).strip():
            raise PMError("У підтвердженні потрібна роль людини (наприклад «керівник»), а не імʼя.")
    text = " ".join(str(ev.get(f, "")) for f in ("situation", "action", "result", "context"))
    text += " " + " ".join(str(c.get("role", "")) + " " + str(c.get("note", "")) for c in confirmations)
    problems = privacy_problems(text)
    if problems:
        raise PMError("У доказі є персональні дані (" + ", ".join(problems) + "). Прибери їх і залиш лише роль людини.")
    return {
        "skill": ev["skill"],
        "level": level,
        "kind": ev["kind"],
        "situation": ev["situation"].strip(),
        "action": ev["action"].strip(),
        "result": ev["result"].strip(),
        "context": str(ev.get("context") or ev["situation"]).strip(),
        "source_ref": str(ev.get("source_ref", "")).strip(),
        "date": ev.get("date") or today(),
        "confirmations": [
            {"kind": c["kind"], "role": c["role"].strip(), "date": c.get("date") or today(),
             "note": str(c.get("note", "")).strip()}
            for c in confirmations
        ],
        "gap_current_level": bool(ev.get("gap_current_level", False)),
        "origin": ev.get("origin", "manual"),
        "disputed": bool(ev.get("disputed", False)),
    }


def sources_of(fw: dict, ev: dict) -> list[tuple[str, bool]]:
    """Each distinct source of one piece of evidence and whether it is external."""
    k = kinds(fw)
    out_ = [(f"{ev['kind']}:{ev.get('source_ref') or ev['id']}", k[ev["kind"]]["external"])]
    for c in ev.get("confirmations", []):
        out_.append((f"{c['kind']}:{c['role'].lower()}", k[c["kind"]]["external"]))
    return out_


def is_real_case(fw: dict, ev: dict) -> bool:
    return kinds(fw)[ev["kind"]]["real_case"]


def is_confirmed(fw: dict, ev: dict) -> bool:
    """A real case with at least one external source: this is what earns XP."""
    return is_real_case(fw, ev) and any(ext for _, ext in sources_of(fw, ev))


def level_check(fw: dict, evidence: list[dict], skill: str, level: int) -> dict:
    rules = fw["rules"]
    pool = [e for e in evidence if e["skill"] == skill and e["level"] >= level and not e.get("disputed")]
    real = [e for e in pool if is_real_case(fw, e)]
    situations = sorted({e["context"].lower() for e in real})
    sources: dict[str, bool] = {}
    for e in real:
        for key, ext in sources_of(fw, e):
            sources[key] = sources.get(key, False) or ext
    external = [k for k, ext in sources.items() if ext]
    missing = []
    if len(situations) < rules["min_situations"]:
        missing.append(f"ще {rules['min_situations'] - len(situations)} реальна ситуація в іншому контексті")
    if len(sources) < rules["min_sources"]:
        missing.append(f"ще {rules['min_sources'] - len(sources)} джерело")
    if len(external) < rules["min_external"]:
        missing.append("зовнішнє джерело: керівник, колега, 360 або трекер задач")
    if not real:
        status = "no-data"
    elif missing:
        status = "insufficient"
    else:
        status = "confirmed"
    return {
        "skill": skill,
        "level": level,
        "status": status,
        "situations": len(situations),
        "sources": len(sources),
        "external_sources": len(external),
        "self_only": len(pool) - len(real),
        "missing": missing,
        "evidence_ids": [e["id"] for e in pool],
    }


def compute_verdict(fw: dict, evidence: list[dict], skill: str, current: int, target: int) -> dict:
    check_target = level_check(fw, evidence, skill, target)
    gaps = [e for e in evidence if e["skill"] == skill and e.get("gap_current_level") and not e.get("disputed")]
    gap_external = [e for e in gaps if any(ext for _, ext in sources_of(fw, e))]
    problem_signal = len(gaps) >= 2 and len(gap_external) >= 1
    if check_target["status"] == "confirmed" and not problem_signal:
        verdict = "ready"
    elif check_target["status"] == "insufficient":
        verdict = "close"
    else:
        verdict = "growing"
    reason = {
        "ready": "Поведінка цільового рівня повторилась у різних ситуаціях і має зовнішнє підтвердження.",
        "close": "Є реальні випадки цільового рівня, але бракує: " + "; ".join(check_target["missing"]) + ".",
        "growing": "Реальних випадків цільового рівня ще немає. Недостатньо даних для переходу.",
    }[verdict]
    return {
        "skill": skill,
        "current": current,
        "target": target,
        "verdict": verdict,
        "verdict_name": VERDICT_NAMES[verdict],
        "reason": reason,
        "check": check_target,
        "problem_signal": problem_signal,
        "problem_note": (
            "Є повторювані сигнали, що очікування поточного рівня не виконуються. Це окрема розмова, "
            "висновок «Є проблема результативності» ставить лише сам користувач." if problem_signal else ""
        ),
    }


def season_xp(fw: dict, evidence: list[dict], season: dict) -> dict:
    rules = fw["rules"]
    start, end = season["start"], season["end"]
    in_season = [e for e in evidence if start <= e["date"] <= end and not e.get("disputed")]
    confirmed = [e for e in in_season if is_confirmed(fw, e)]
    levels = [s for s in season.get("focus", []) if level_check(fw, evidence, s["skill"], s["target"])["status"] == "confirmed"]
    xp = len(confirmed) * rules["xp_per_confirmed_evidence"] + len(levels) * rules["xp_per_confirmed_level"]
    return {"xp": xp, "confirmed_evidence": len(confirmed), "evidence_in_season": len(in_season),
            "external_in_season": len(confirmed), "levels_confirmed": [s["skill"] for s in levels]}


# ---------------------------------------------------------------- commands

def cmd_init(store: Store, args) -> dict:
    if store.initialized:
        store.require()
        return {"status": "exists", "home": str(store.root)}
    store.root.mkdir(parents=True, exist_ok=True)
    for sub in ("evidence", "seasons", "observe", "observe/pending", "learning", "backups"):
        store.p(sub).mkdir(parents=True, exist_ok=True)
    store.p(".schema-version").write_text(f"{SCHEMA_VERSION}\n")
    with store.tx("init", "Створено сховище") as tx:
        tx.write_json(store.p("framework.json"), read_json(DEFAULT_FRAMEWORK))
        tx.write_json(store.p("profile.json"), {
            "stage": None, "target_stage": None, "game_mode": "full", "learning_formats": [],
            "current_season": None, "created": today(),
        })
        tx.write_json(store.p("observe", "sources.json"), {"sources": {}})
    return {"status": "created", "home": str(store.root)}


def cmd_status(store: Store, args) -> dict:
    if not store.initialized:
        return {"initialized": False, "home": str(store.root)}
    store.require()
    fw = store.framework()
    profile = read_json(store.p("profile.json"), {})
    season = current_season(store)
    evidence = all_evidence(store)
    pending = list(store.p("observe", "pending").glob("*.json"))
    result = {
        "initialized": True,
        "home": str(store.root),
        "profile": profile,
        "framework": fw.get("name"),
        "evidence_total": len(evidence),
        "observe_pending": len(pending),
        "season": None,
    }
    if season:
        result["season"] = {
            "id": season["id"], "start": season["start"], "end": season["end"],
            "focus": [dict(f, check=level_check(fw, evidence, f["skill"], f["target"])) for f in season["focus"]],
            "xp": season_xp(fw, evidence, season),
        }
    return result


def cmd_framework_show(store: Store, args) -> dict:
    fw = store.framework() if store.initialized else read_json(DEFAULT_FRAMEWORK)
    if args.brief:
        return {
            "name": fw["name"],
            "criteria": [{"id": c["id"], "name": c["name"]} for c in fw["criteria"]],
            "skills": [{"id": s["id"], "area": s["area"], "name": s["name"]} for s in fw["skills"]],
            "levels": fw["levels"],
            "stages": fw["stages"],
        }
    return fw


def cmd_framework_set(store: Store, args) -> dict:
    store.require()
    fw = read_input(args.file)
    for key in ("levels", "criteria", "skills", "evidence_kinds", "rules"):
        if key not in fw:
            raise PMError(f"У моделі бракує розділу «{key}».")
    ids = [s["id"] for s in fw["skills"]] + [c["id"] for c in fw["criteria"]]
    if len(ids) != len(set(ids)):
        raise PMError("Ідентифікатори навичок і критеріїв мають бути унікальні.")
    backup(store, "before-framework-change")
    with store.tx("framework.set", fw.get("name", "")) as tx:
        tx.write_json(store.p("framework.json"), fw)
    return {"status": "saved", "name": fw.get("name")}


def cmd_profile_set(store: Store, args) -> dict:
    store.require()
    fw = store.framework()
    profile = read_json(store.p("profile.json"), {})
    stages = {s["id"] for s in fw["stages"]}
    for field in ("stage", "target_stage"):
        value = getattr(args, field)
        if value is not None:
            if value not in stages:
                raise PMError(f"Невідомий щабель: {value}. Можливі: {', '.join(sorted(stages))}.")
            profile[field] = value
    if args.game_mode:
        profile["game_mode"] = args.game_mode
    if args.learning_formats is not None:
        profile["learning_formats"] = [x.strip() for x in args.learning_formats.split(",") if x.strip()]
    with store.tx("profile.set") as tx:
        tx.write_json(store.p("profile.json"), profile)
    return {"status": "saved", "profile": profile}


def cmd_assess_save(store: Store, args) -> dict:
    """Store a diagnostic: self scores and case-based scores per criterion or skill."""
    store.require()
    fw = store.framework()
    data = read_input(args.file)
    rows = data.get("scores") or []
    if not rows:
        raise PMError("Діагностика без оцінок: потрібен список scores.")
    clean = []
    for r in rows:
        item = check_skill(fw, r["id"])
        self_score = int(r["self"])
        cases = r.get("cases")
        cases = int(cases) if cases is not None else None
        for v in (self_score, cases):
            if v is not None and v not in range(1, 6):
                raise PMError("Оцінки мають бути від 1 до 5.")
        clean.append({
            "id": r["id"], "type": item["type"], "self": self_score, "cases": cases,
            "words_only": cases is None,
            "gap": (self_score - cases) if cases is not None else None,
            "note": str(r.get("note", "")).strip(),
        })
    sid = data.get("season") or season_id_for(now().date())
    record = {"date": today(), "season": sid, "duration_min": data.get("duration_min"),
              "cases_used": data.get("cases_used", []), "scores": clean,
              "proposed_focus": data.get("proposed_focus", [])}
    problems = privacy_problems(json.dumps(record, ensure_ascii=False))
    if problems:
        raise PMError("У діагностиці є персональні дані (" + ", ".join(problems) + ").")
    path = store.p("seasons", sid, f"assessment-{today()}.json")
    with store.tx("assess.save", sid) as tx:
        tx.write_json(path, record)
    gaps = sorted([c for c in clean if c["gap"] and c["gap"] > 0], key=lambda c: -c["gap"])
    return {"status": "saved", "path": str(path), "largest_gaps": gaps[:3],
            "words_only": [c["id"] for c in clean if c["words_only"]]}


def cmd_season_start(store: Store, args) -> dict:
    store.require()
    fw = store.framework()
    rules = fw["rules"]
    if current_season(store) and not args.replace:
        raise PMError("Сезон уже триває. Заверши його (`season close`) або передай --replace.")
    focus_ids = [x.strip() for x in args.focus.split(",") if x.strip()]
    if not (rules["focus_min"] <= len(focus_ids) <= rules["focus_max"]):
        raise PMError(f"Фокус сезону — від {rules['focus_min']} до {rules['focus_max']} навичок.")
    levels = {}
    for pair in (args.levels or "").split(","):
        if "=" in pair:
            k, v = pair.split("=", 1)
            levels[k.strip()] = int(v)
    focus = []
    for sid in focus_ids:
        check_skill(fw, sid)
        current = levels.get(sid)
        if current is None:
            raise PMError(f"Вкажи поточний рівень для {sid}: --levels {sid}=3")
        if current not in range(1, 5):
            raise PMError("Поточний рівень фокусної навички — від 1 до 4: має бути куди рости.")
        focus.append({"skill": sid, "current": current, "target": current + 1})
    start_day = dt.date.fromisoformat(args.start) if args.start else now().date()
    sid = args.id or season_id_for(start_day)
    if store.p("seasons", sid, "season.json").exists() and not args.replace:
        raise PMError(f"Сезон {sid} уже є. Передай інший --id або --replace.")
    end = season_end(start_day, rules["season_months"]).isoformat()
    season = {"id": sid, "start": start_day.isoformat(), "end": end, "focus": focus,
              "checkpoint": None, "verdicts": {}, "status": "active", "notices": []}
    profile = read_json(store.p("profile.json"), {})
    profile["current_season"] = sid
    with store.tx("season.start", sid) as tx:
        tx.write_json(store.p("seasons", sid, "season.json"), season)
        tx.write_json(store.p("profile.json"), profile)
    return {"status": "started", "season": season}


def cmd_season_show(store: Store, args) -> dict:
    store.require()
    fw = store.framework()
    season = require_season(store)
    evidence = all_evidence(store)
    weeks = sorted({dt.date.fromisoformat(e["date"]).isocalendar()[:2] for e in evidence
                    if season["start"] <= e["date"] <= season["end"]})
    start = dt.date.fromisoformat(season["start"])
    week_no = max(1, (now().date() - start).days // 7 + 1)
    return {
        "season": season,
        "week": week_no,
        "weeks_total": 26,
        "weeks_with_records": len(weeks),
        "focus": [dict(f, check=level_check(fw, evidence, f["skill"], f["target"])) for f in season["focus"]],
        "xp": season_xp(fw, evidence, season),
        "game_mode": read_json(store.p("profile.json"), {}).get("game_mode", "full"),
    }


def cmd_season_close(store: Store, args) -> dict:
    store.require()
    season = require_season(store)
    missing = [f["skill"] for f in season["focus"] if f["skill"] not in season.get("verdicts", {})]
    if missing and not args.force:
        raise PMError("Спершу постав висновок для кожної фокусної навички: " + ", ".join(missing))
    season["status"] = "closed"
    season["closed"] = today()
    profile = read_json(store.p("profile.json"), {})
    profile["current_season"] = None
    with store.tx("season.close", season["id"]) as tx:
        tx.write_json(store.p("seasons", season["id"], "season.json"), season)
        tx.write_json(store.p("profile.json"), profile)
    return {"status": "closed", "season": season["id"]}


def cmd_evidence_add(store: Store, args) -> dict:
    store.require()
    fw = store.framework()
    ev = validate_evidence(fw, read_input(args.file))
    ev["id"] = new_id("ev")
    ev["created"] = now().isoformat()
    season = current_season(store)
    ev["season"] = season["id"] if season else None
    with store.tx("evidence.add", ev["id"]) as tx:
        tx.write_json(store.p("evidence", f"{ev['id']}.json"), ev)
    evidence = all_evidence(store)
    result = {"status": "added", "evidence": ev, "confirmed": is_confirmed(fw, ev)}
    if not result["confirmed"]:
        result["note"] = ("Доказ власний: XP не нараховується і рівень не відкривається, "
                          "доки немає зовнішнього підтвердження.")
    if season:
        for f in season["focus"]:
            if f["skill"] == ev["skill"]:
                result["level_check"] = level_check(fw, evidence, f["skill"], f["target"])
    return result


def cmd_evidence_confirm(store: Store, args) -> dict:
    store.require()
    fw = store.framework()
    path = store.p("evidence", f"{args.id}.json")
    ev = read_json(path)
    if not ev:
        raise PMError(f"Доказ {args.id} не знайдено.")
    conf = {"kind": args.kind, "role": args.role, "date": args.date or today(), "note": args.note or ""}
    ev["confirmations"] = ev.get("confirmations", []) + [conf]
    ev = dict(validate_evidence(fw, ev), id=ev["id"], created=ev["created"], season=ev.get("season"))
    with store.tx("evidence.confirm", args.id) as tx:
        tx.write_json(path, ev)
    return {"status": "confirmed" if is_confirmed(fw, ev) else "updated", "evidence": ev}


def cmd_evidence_list(store: Store, args) -> dict:
    store.require()
    fw = store.framework()
    items = all_evidence(store)
    if args.skill:
        items = [e for e in items if e["skill"] == args.skill]
    if args.season:
        items = [e for e in items if e.get("season") == args.season]
    return {"count": len(items), "evidence": [dict(e, confirmed=is_confirmed(fw, e)) for e in items]}


def cmd_evidence_dispute(store: Store, args) -> dict:
    store.require()
    path = store.p("evidence", f"{args.id}.json")
    ev = read_json(path)
    if not ev:
        raise PMError(f"Доказ {args.id} не знайдено.")
    ev["disputed"] = True
    ev["dispute_facts"] = args.facts
    with store.tx("evidence.dispute", args.id) as tx:
        tx.write_json(path, ev)
    return {"status": "disputed", "id": args.id}


def cmd_evidence_delete(store: Store, args) -> dict:
    store.require()
    path = store.p("evidence", f"{args.id}.json")
    ev = read_json(path)
    if not ev:
        raise PMError(f"Доказ {args.id} не знайдено.")
    result = {"status": "deleted", "id": args.id}
    season = current_season(store)
    with store.tx("evidence.delete", args.id) as tx:
        tx.delete(path)
        if ev.get("origin") == "observe" and not ev.get("disputed") and season:
            if "incomplete_picture" not in season.get("notices", []):
                season.setdefault("notices", []).append("incomplete_picture")
                tx.write_json(store.p("seasons", season["id"], "season.json"), season)
                result["notice"] = ("Виписку видалено. Скажу один раз: без неї картина сезону неповна, "
                                    "і висновки на неї вже не спираються.")
    return result


def cmd_verdict_draft(store: Store, args) -> dict:
    store.require()
    fw = store.framework()
    season = require_season(store)
    evidence = all_evidence(store)
    drafts = [compute_verdict(fw, evidence, f["skill"], f["current"], f["target"]) for f in season["focus"]
              if not args.skill or f["skill"] == args.skill]
    return {"season": season["id"], "drafts": drafts}


def cmd_verdict_set(store: Store, args) -> dict:
    """The user's verdict. Never higher than the evidence supports; lower is always allowed."""
    store.require()
    fw = store.framework()
    season = require_season(store)
    focus = {f["skill"]: f for f in season["focus"]}
    if args.skill not in focus:
        raise PMError(f"{args.skill} не у фокусі сезону.")
    if args.verdict not in VERDICTS:
        raise PMError("Висновок: ready, close, growing або problem.")
    f = focus[args.skill]
    computed = compute_verdict(fw, all_evidence(store), f["skill"], f["current"], f["target"])
    if VERDICTS.index(args.verdict) > VERDICTS.index(computed["verdict"]):
        return {
            "status": "refused",
            "computed": computed,
            "message": (f"Докази підтримують лише «{computed['verdict_name']}». {computed['reason']} "
                        "Висновок не підвищую без нових доказів."),
        }
    season.setdefault("verdicts", {})[args.skill] = {
        "verdict": args.verdict, "name": VERDICT_NAMES[args.verdict], "computed": computed["verdict"],
        "note": args.note or "", "date": today(),
    }
    with store.tx("verdict.set", args.skill) as tx:
        tx.write_json(store.p("seasons", season["id"], "season.json"), season)
    return {"status": "saved", "verdict": season["verdicts"][args.skill]}


def cmd_pack_build(store: Store, args) -> dict:
    """The evidence pack as a markdown file in the store. Nothing is sent anywhere."""
    store.require()
    fw = store.framework()
    season = require_season(store)
    idx = skill_index(fw)
    k = kinds(fw)
    evidence = all_evidence(store)
    lines = [f"# Пакет доказів · сезон {season['id']}", "",
             f"Період: {season['start']} — {season['end']}. Складено {today()}.", "",
             "Пакет лежить лише у твоєму сховищі. Передати його в review можна тільки твоїм рішенням.", ""]
    for f in season["focus"]:
        name = idx[f["skill"]]["name"]
        v = season.get("verdicts", {}).get(f["skill"])
        verdict = v["name"] if v else "висновок ще не поставлено"
        lines += [f"## {name}: рівень {f['current']} → {f['target']}", "", f"Висновок: {verdict}.", ""]
        items = [e for e in evidence if e["skill"] == f["skill"] and not e.get("disputed")]
        if not items:
            lines += ["Недостатньо даних.", ""]
            continue
        lines += ["| Дата | Тип | Ситуація → дія → результат | Підтвердження |", "|---|---|---|---|"]
        for e in sorted(items, key=lambda e: e["date"], reverse=True):
            conf = ", ".join(f"{k[c['kind']]['name']} ({c['role']})" for c in e.get("confirmations", [])) or "—"
            sar = f"{e['situation']} → {e['action']} → {e['result']}".replace("|", "/")
            lines.append(f"| {e['date']} | {k[e['kind']]['name']} | {sar} | {conf} |")
        lines.append("")
    path = store.p("seasons", season["id"], "evidence-pack.md")
    with store.tx("pack.build", season["id"]) as tx:
        tx.write(path, "\n".join(lines))
    return {"status": "built", "path": str(path)}


# -------- observe: one source in this stage, the user's local context file

def sources_file(store: Store) -> Path:
    return store.p("observe", "sources.json")


def section_hashes(text: str) -> dict[str, str]:
    """Split a markdown file into sections by heading and hash each."""
    sections: dict[str, list[str]] = {}
    title = "(початок)"
    for line in text.splitlines():
        m = re.match(r"^#{1,6}\s+(.*)", line)
        if m:
            title = m.group(1).strip()
            continue
        sections.setdefault(title, []).append(line)
    return {t: hashlib.sha256("\n".join(body).strip().encode()).hexdigest()[:16]
            for t, body in sections.items() if "\n".join(body).strip()}


def cmd_observe_connect(store: Store, args) -> dict:
    store.require()
    path = Path(args.path).expanduser().resolve()
    if not path.is_file():
        raise PMError(f"Файл не знайдено: {path}")
    if store.root.resolve() in path.parents:
        raise PMError("Джерело не може лежати всередині сховища плагіна.")
    data = read_json(sources_file(store), {"sources": {}})
    data["sources"]["local-context"] = {
        "kind": "local-context", "path": str(path), "mode": args.mode, "consent": True,
        "consented_at": now().isoformat(), "last_sync": None, "last_sections": {},
    }
    with store.tx("observe.connect", "local-context") as tx:
        tx.write_json(sources_file(store), data)
    return {"status": "connected", "source": data["sources"]["local-context"]}


def cmd_observe_revoke(store: Store, args) -> dict:
    store.require()
    data = read_json(sources_file(store), {"sources": {}})
    src = data["sources"].get(args.source)
    if not src:
        raise PMError(f"Джерело {args.source} не підключене.")
    src["consent"] = False
    src["revoked_at"] = now().isoformat()
    with store.tx("observe.revoke", args.source) as tx:
        tx.write_json(sources_file(store), data)
    return {"status": "revoked", "source": args.source}


def cmd_observe_due(store: Store, args) -> dict:
    """Daily sync runs with the first skill of the day, never on a timer."""
    if not store.initialized:
        return {"due": False, "reason": "no-store"}
    data = read_json(sources_file(store), {"sources": {}})
    due = []
    for sid, s in data["sources"].items():
        if s.get("consent") and s.get("mode") == "daily":
            last = (s.get("last_sync") or "")[:10]
            if last != today():
                due.append(sid)
    return {"due": bool(due), "sources": due}


def cmd_observe_scan(store: Store, args) -> dict:
    """Read the connected file (read only) and return the sections that changed since the last sync."""
    store.require()
    data = read_json(sources_file(store), {"sources": {}})
    src = data["sources"].get("local-context")
    if not src or not src.get("consent"):
        raise PMError("Локальний контекст не підключено або згоду відкликано.")
    path = Path(src["path"])
    if not path.is_file():
        return {"status": "unavailable", "message": f"Джерело недоступне: {path}. Пропускаю, робота триває."}
    text = path.read_text(encoding="utf-8", errors="replace")
    hashes = section_hashes(text)
    previous = src.get("last_sections") or {}
    guard = bool(previous) and len(hashes) < len(previous) * 0.5
    changed = [t for t, h in hashes.items() if previous.get(t) != h]
    sections: dict[str, list[str]] = {}
    title = "(початок)"
    for line in text.splitlines():
        m = re.match(r"^#{1,6}\s+(.*)", line)
        if m:
            title = m.group(1).strip()
            continue
        sections.setdefault(title, []).append(line)
    payload = {t: "\n".join(sections[t]).strip()[: args.max_chars] for t in changed if t in sections}
    result = {"status": "ok", "source": "local-context", "as_of": dt.datetime.fromtimestamp(path.stat().st_mtime).date().isoformat(),
              "sections_total": len(hashes), "changed": changed, "content": payload,
              "mass_removal_guard": guard}
    if guard:
        result["message"] = (f"У джерелі стало помітно менше розділів ({len(hashes)} замість {len(previous)}). "
                             "Нічого не видаляю: спитай користувача, що сталося.")
    if not args.dry_run and not guard:
        src["last_sync"] = now().isoformat()
        src["last_sections"] = hashes
        with store.tx("observe.scan", "local-context") as tx:
            tx.write_json(sources_file(store), data)
    return result


def cmd_observe_add(store: Store, args) -> dict:
    """Save extracts the skill made from a scan. They wait for the user's review."""
    store.require()
    fw = store.framework()
    payload = read_input(args.file)
    items = payload if isinstance(payload, list) else payload.get("extracts", [])
    saved = []
    with store.tx("observe.add", f"{len(items)} виписок") as tx:
        for raw in items:
            raw = dict(raw, kind=raw.get("kind", "artifact"), origin="observe")
            ev = validate_evidence(fw, raw)
            ev["id"] = new_id("ex")
            ev["source"] = raw.get("source", "local-context")
            ev["as_of"] = raw.get("as_of") or today()
            tx.write_json(store.p("observe", "pending", f"{ev['id']}.json"), ev)
            saved.append(ev["id"])
    return {"status": "pending", "ids": saved}


def cmd_observe_review(store: Store, args) -> dict:
    store.require()
    items = [read_json(p) for p in sorted(store.p("observe", "pending").glob("*.json"))]
    return {"count": len(items), "extracts": items}


def cmd_observe_accept(store: Store, args) -> dict:
    store.require()
    fw = store.framework()
    src = store.p("observe", "pending", f"{args.id}.json")
    ev = read_json(src)
    if not ev:
        raise PMError(f"Виписку {args.id} не знайдено.")
    if args.edit:
        ev.update(read_input(args.edit))
        ev = dict(validate_evidence(fw, ev), id=ev["id"], source=ev.get("source"), as_of=ev.get("as_of"))
    ev["id"] = ev["id"].replace("ex-", "ev-", 1)
    ev["created"] = now().isoformat()
    season = current_season(store)
    ev["season"] = season["id"] if season else None
    with store.tx("observe.accept", args.id) as tx:
        tx.delete(src)
        tx.write_json(store.p("evidence", f"{ev['id']}.json"), ev)
    return {"status": "accepted", "evidence": ev}


def cmd_observe_delete(store: Store, args) -> dict:
    store.require()
    src = store.p("observe", "pending", f"{args.id}.json")
    if not src.exists():
        raise PMError(f"Виписку {args.id} не знайдено.")
    with store.tx("observe.delete", args.id) as tx:
        tx.delete(src)
    return {"status": "deleted", "id": args.id}


# -------- journal

def cmd_journal(store: Store, args) -> dict:
    store.require()
    rows = store.journal()[-args.limit:]
    return {"entries": [{k: r[k] for k in ("id", "at", "op", "note", "undone")} | {"files": list(r["before"])}
                        for r in rows]}


def cmd_undo(store: Store, args) -> dict:
    store.require()
    rows = store.journal()
    target = None
    for r in reversed(rows):
        if r["undone"] or r["op"] in ("undo", "init"):
            continue
        if args.id and r["id"] != args.id:
            continue
        target = r
        break
    if not target:
        raise PMError("Немає дії, яку можна скасувати.")
    with store.tx("undo", f"скасовано {target['op']} {target['id']}") as tx:
        for rel, text in target["before"].items():
            path = store.root / rel
            if text is None:
                tx.delete(path)
            else:
                tx.write(path, text)
    rows = store.journal()
    for r in rows:
        if r["id"] == target["id"]:
            r["undone"] = True
    store.p("journal.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return {"status": "undone", "op": target["op"], "id": target["id"], "files": list(target["before"])}


def cmd_backup(store: Store, args) -> dict:
    store.require()
    return {"status": "saved", "path": str(backup(store, args.reason))}


# ---------------------------------------------------------------- cli

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="pm.py", description="Product Mastery: сховище і правила доказів")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, **kw):
        p = sub.add_parser(name, **kw)
        p.set_defaults(fn=fn)
        return p

    add("init", cmd_init)
    add("status", cmd_status)
    p = add("framework-show", cmd_framework_show)
    p.add_argument("--brief", action="store_true")
    p = add("framework-set", cmd_framework_set)
    p.add_argument("--file")
    p = add("profile-set", cmd_profile_set)
    p.add_argument("--stage")
    p.add_argument("--target-stage", dest="target_stage")
    p.add_argument("--game-mode", choices=["full", "restrained", "minimal"])
    p.add_argument("--learning-formats")
    p = add("assess-save", cmd_assess_save)
    p.add_argument("--file")
    p = add("season-start", cmd_season_start)
    p.add_argument("--focus", required=True)
    p.add_argument("--levels", help="skill=level,skill=level")
    p.add_argument("--start")
    p.add_argument("--id")
    p.add_argument("--replace", action="store_true")
    add("season-show", cmd_season_show)
    p = add("season-close", cmd_season_close)
    p.add_argument("--force", action="store_true")
    p = add("evidence-add", cmd_evidence_add)
    p.add_argument("--file")
    p = add("evidence-confirm", cmd_evidence_confirm)
    p.add_argument("id")
    p.add_argument("--kind", required=True)
    p.add_argument("--role", required=True)
    p.add_argument("--date")
    p.add_argument("--note")
    p = add("evidence-list", cmd_evidence_list)
    p.add_argument("--skill")
    p.add_argument("--season")
    p = add("evidence-dispute", cmd_evidence_dispute)
    p.add_argument("id")
    p.add_argument("--facts", required=True)
    p = add("evidence-delete", cmd_evidence_delete)
    p.add_argument("id")
    p = add("verdict-draft", cmd_verdict_draft)
    p.add_argument("--skill")
    p = add("verdict-set", cmd_verdict_set)
    p.add_argument("--skill", required=True)
    p.add_argument("--verdict", required=True)
    p.add_argument("--note")
    add("pack-build", cmd_pack_build)
    p = add("observe-connect", cmd_observe_connect)
    p.add_argument("--path", required=True)
    p.add_argument("--mode", choices=["on-demand", "daily"], default="on-demand")
    p = add("observe-revoke", cmd_observe_revoke)
    p.add_argument("--source", default="local-context")
    add("observe-due", cmd_observe_due)
    p = add("observe-scan", cmd_observe_scan)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--max-chars", type=int, default=4000)
    p = add("observe-add", cmd_observe_add)
    p.add_argument("--file")
    add("observe-review", cmd_observe_review)
    p = add("observe-accept", cmd_observe_accept)
    p.add_argument("id")
    p.add_argument("--edit", help="JSON з виправленнями")
    p = add("observe-delete", cmd_observe_delete)
    p.add_argument("id")
    p = add("journal", cmd_journal)
    p.add_argument("--limit", type=int, default=20)
    p = add("undo", cmd_undo)
    p.add_argument("--id")
    p = add("backup", cmd_backup)
    p.add_argument("--reason", default="manual")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    store = Store(home())
    try:
        out(args.fn(store, args))
        return 0
    except PMError as e:
        out({"status": "error", "message": str(e)})
        return 2


if __name__ == "__main__":
    sys.exit(main())
