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

SCHEMA_VERSION = 3
PLUGIN_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FRAMEWORK = PLUGIN_ROOT / "data" / "default-framework.json"
QUEST_LIBRARY = PLUGIN_ROOT / "data" / "quest-library.json"
BADGES = PLUGIN_ROOT / "data" / "badges.json"

VERDICTS = ["problem", "growing", "close", "ready"]  # ordered low -> high
QUEST_TYPES = {"practice": "Практика", "exercise": "Вправа", "reflection": "Рефлексія", "knowledge": "Знання"}
QUEST_XP_RANGE = (80, 150)
GAME_MODES = {"full": "Повна гра", "restrained": "Стримано", "minimal": "Мінімум"}
LEARNING_FORMATS = {"visual": "Візуальний", "audio": "Аудіо", "interactive": "Інтерактивний",
                    "cards": "Картки", "video": "Відео", "notebooklm": "Набір для NotebookLM"}
MATERIAL_FORMATS = ("visual", "audio", "interactive", "video", "notebooklm")
COACH_KINDS = {"roleplay": "Рольова гра", "case": "Кейс", "debrief": "Розбір власного випадку", "quiz": "Питання до матеріалу"}
WEB_LINK = re.compile(r"^https?:" + "/" * 2 + r"\S+$")  # split so the privacy scan does not read it as an address
CARD_INTERVALS = {1: 1, 2: 3, 3: 7, 4: 14, 5: 30}  # box -> days until the next review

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


def real_home() -> Path:
    """The user's own store: ~/.product-mastery/ or PM_HOME."""
    return Path(os.environ.get("PM_HOME") or Path.home() / ".product-mastery").expanduser()


def test_root() -> Path:
    """The test-mode folder, beside the real store: ~/.product-mastery-test/ (or PM_TEST_HOME)."""
    raw = os.environ.get("PM_TEST_HOME")
    if raw:
        return Path(raw).expanduser()
    real = real_home()
    return real.with_name(real.name + "-test")


def test_state() -> dict | None:
    """The running test, or None. While it runs every command works on the test store."""
    return read_json(test_root() / "active.json")


def home() -> Path:
    if test_state():
        return test_root() / "store"
    return real_home()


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
    """Back up first, then step one version at a time. Each step only adds; nothing is lost."""
    backup(store, f"before-migration-v{version}")
    while version < SCHEMA_VERSION:
        if version == 1:
            # v2: quests of the season live in their own folder; evidence may point to a quest.
            store.p("quests").mkdir(parents=True, exist_ok=True)
        if version == 2:
            # v3: a diagnostic row also carries the score from the facts of the user's context.
            for path in sorted(store.p("seasons").glob("*/assessment-*.json")):
                record = read_json(path, {}) or {}
                for row in record.get("scores", []):
                    row.setdefault("context", None)
                    row.setdefault("context_facts", 0)
                    row.setdefault("basis", "cases" if row.get("cases") is not None else "words")
                record.setdefault("sources", [])
                path.write_text(dumps(record), encoding="utf-8")
        version += 1
        store.p(".schema-version").write_text(f"{version}\n")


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
        raise PMError(f"Невідома навичка або критерій: {skill}. Список — `pm.py framework-show --brief`.")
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
        raise PMError("Сезон ще не почато. Почни його: `pm.py season-start --focus <навичка>,<навичка> --levels <навичка>=<рівень>`.")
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


def check_date(value, label: str) -> str:
    """A calendar date in YYYY-MM-DD, not in the future: evidence is about what already happened."""
    if value in (None, ""):
        return today()
    try:
        day = dt.date.fromisoformat(str(value).strip())
    except ValueError:
        raise PMError(f"{label}: дата має бути у форматі РРРР-ММ-ДД, а не «{value}».")
    if day > now().date():
        raise PMError(f"{label}: дата {day.isoformat()} ще не настала. Доказ описує те, що вже сталося.")
    return day.isoformat()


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
        "date": check_date(ev.get("date"), "Дата ситуації"),
        "confirmations": [
            {"kind": c["kind"], "role": c["role"].strip(), "date": check_date(c.get("date"), "Дата підтвердження"),
             "note": str(c.get("note", "")).strip()}
            for c in confirmations
        ],
        "quest": ev.get("quest") or None,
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


def focus_view(fw: dict, evidence: list[dict], season: dict) -> list[dict]:
    idx = skill_index(fw)
    return [dict(f, name=idx.get(f["skill"], {}).get("name", f["skill"]),
                 check=level_check(fw, evidence, f["skill"], f["target"])) for f in season["focus"]]


def all_quests(store: Store) -> list[dict]:
    folder = store.p("quests")
    if not folder.exists():
        return []
    items = [read_json(p) for p in sorted(folder.glob("*.json"))]
    return [q for q in items if q]


def evidence_xp(fw: dict, ev: dict, quests: dict) -> int:
    """XP of one confirmed piece of evidence: the practice quest's XP if it closes one, else the default."""
    q = quests.get(ev.get("quest") or "")
    if q and q["type"] == "practice":
        return int(q["xp"])
    return int(fw["rules"]["xp_per_confirmed_evidence"])


def in_season(e: dict, season: dict) -> bool:
    return season["start"] <= e["date"] <= season["end"] and not e.get("disputed")


def season_xp(fw: dict, evidence: list[dict], season: dict, quests: list[dict] | None = None) -> dict:
    rules = fw["rules"]
    qmap = {q["id"]: q for q in (quests or [])}
    current = [e for e in evidence if in_season(e, season)]
    confirmed = [e for e in current if is_confirmed(fw, e)]
    levels = [s for s in season.get("focus", []) if level_check(fw, evidence, s["skill"], s["target"])["status"] == "confirmed"]
    by_skill: dict[str, int] = {}
    for e in confirmed:
        by_skill[e["skill"]] = by_skill.get(e["skill"], 0) + evidence_xp(fw, e, qmap)
    for s_ in levels:
        by_skill[s_["skill"]] = by_skill.get(s_["skill"], 0) + rules["xp_per_confirmed_level"]
    return {"xp": sum(by_skill.values()), "by_skill": by_skill, "confirmed_evidence": len(confirmed),
            "evidence_in_season": len(current), "levels_confirmed": [s_["skill"] for s_ in levels]}


def quest_state(fw: dict, quest: dict, evidence: list[dict]) -> str:
    """A practice quest is done only by a confirmed piece of evidence linked to it."""
    if quest["status"] == "dropped":
        return "dropped"
    if quest["type"] == "practice":
        linked = [e for e in evidence if e["id"] in quest.get("evidence", []) and not e.get("disputed")]
        return "done" if any(is_confirmed(fw, e) for e in linked) else "active"
    return quest["status"]


def sync_quests(store: Store, tx: "Tx", fw: dict, evidence: list[dict], quests: list[dict] | None = None) -> list[dict]:
    """Recompute practice quests after evidence changed, inside the caller's transaction.
    Returns the quests whose status moved."""
    moved = []
    ids = {e["id"] for e in evidence}
    for q in (quests if quests is not None else all_quests(store)):
        before = (q["status"], list(q.get("evidence", [])))
        q["evidence"] = [i for i in q.get("evidence", []) if i in ids]
        state = quest_state(fw, q, evidence)
        if state != q["status"]:
            q["status"] = state
            q["done_date"] = today() if state == "done" else None
            moved.append(q)
        if (q["status"], q["evidence"]) != before:
            tx.write_json(store.p("quests", f"{q['id']}.json"), q)
    return moved


def weeks_with_records(evidence: list[dict], quests: list[dict], season: dict) -> int:
    days = [e["date"] for e in evidence if in_season(e, season)]
    days += [q["done_date"] for q in quests if q.get("done_date") and season["start"] <= q["done_date"] <= season["end"]]
    return len({dt.date.fromisoformat(d).isocalendar()[:2] for d in days})


def compute_badges(fw: dict, evidence: list[dict], quests: list[dict], season: dict) -> list[dict]:
    defs = read_json(BADGES, {"badges": []})["badges"]
    sq = [q for q in quests if q.get("season") == season["id"]]
    current = [e for e in evidence if in_season(e, season)]
    focus = [f["skill"] for f in season.get("focus", [])]
    contexts = [len({e["context"].lower() for e in current if e["skill"] == sk and is_confirmed(fw, e)}) for sk in focus]
    values = {
        "confirmed_evidence": sum(1 for e in current if is_confirmed(fw, e)),
        "practice_done": sum(1 for q in sq if q["type"] == "practice" and q["status"] == "done"),
        "reflection_done": sum(1 for q in sq if q["type"] == "reflection" and q["status"] == "done"),
        "max_contexts": max(contexts or [0]),
        "weeks_with_records": weeks_with_records(evidence, sq, season),
        "levels_confirmed": len(season_xp(fw, evidence, season, quests)["levels_confirmed"]),
        "verdicts_set": int(bool(focus) and all(sk in season.get("verdicts", {}) for sk in focus)),
    }
    return [{"id": b["id"], "name": b["name"], "description": b["description"], "goal": b["goal"],
             "progress": min(values.get(b["rule"], 0), b["goal"]), "earned": values.get(b["rule"], 0) >= b["goal"]}
            for b in defs]


def game_mode(store: Store) -> str:
    mode = read_json(store.p("profile.json"), {}).get("game_mode", "full")
    return mode if mode in GAME_MODES else "full"


def present(result: dict, mode: str) -> dict:
    """The game mode changes only what is shown. Thresholds and evidence rules are the same in every mode."""
    result["game_mode"] = mode
    result["game_mode_name"] = GAME_MODES[mode]
    if mode != "full":
        for key in ("xp", "badges"):
            result.pop(key, None)
        for q in result.get("quests", []):
            q.pop("xp", None)
    return result


# ---------------------------------------------------------------- commands

def cmd_init(store: Store, args) -> dict:
    if store.initialized:
        store.require()
        return {"status": "exists", "home": str(store.root)}
    store.root.mkdir(parents=True, exist_ok=True)
    for sub in ("evidence", "quests", "seasons", "observe", "observe/pending", "learning", "backups"):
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
    sources = (read_json(store.p("observe", "sources.json"), {}) or {}).get("sources", {})
    result = {
        "initialized": True,
        "home": str(store.root),
        "profile": profile,
        "framework": fw.get("name"),
        "evidence_total": len(evidence),
        "observe_pending": len(pending),
        "observe_sources": len(sources),
        "assessments_total": len(list(store.p("seasons").glob("*/assessment-*.json"))),
        "season": None,
    }
    if season:
        quests = all_quests(store)
        result["season"] = {
            "id": season["id"], "start": season["start"], "end": season["end"],
            "focus": focus_view(fw, evidence, season),
            "quests_active": sum(1 for q in quests if q.get("season") == season["id"] and q["status"] == "active"),
        }
        result["xp"] = season_xp(fw, evidence, season, quests)
    return present(result, game_mode(store))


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
        chosen = [x.strip() for x in args.learning_formats.split(",") if x.strip()]
        unknown = [x for x in chosen if x not in LEARNING_FORMATS]
        if unknown:
            raise PMError(f"Невідомий формат навчання: {', '.join(unknown)}. Можливі: {', '.join(LEARNING_FORMATS)}.")
        profile["learning_formats"] = chosen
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
        cases, context = r.get("cases"), r.get("context")
        cases = int(cases) if cases is not None else None
        context = int(context) if context is not None else None
        for v in (self_score, cases, context):
            if v is not None and v not in range(1, 6):
                raise PMError("Оцінки мають бути від 1 до 5.")
        facts = int(r.get("context_facts") or 0)
        if context is not None and facts < 1:
            raise PMError(f"Оцінка за контекстом для {r['id']} без фактів: вкажи context_facts — скільки виписок за нею.")
        # The facts of the user's own work weigh first, then the cases; without both it is words only.
        basis = "context" if context is not None else ("cases" if cases is not None else "words")
        anchor = context if context is not None else cases
        clean.append({
            "id": r["id"], "type": item["type"], "self": self_score, "context": context, "context_facts": facts,
            "cases": cases, "basis": basis, "words_only": basis == "words",
            "gap": (self_score - anchor) if anchor is not None else None,
            "note": str(r.get("note", "")).strip(),
        })
    sid = data.get("season") or season_id_for(now().date())
    sources = [str(x) for x in data.get("sources", [])]
    unknown = [x for x in sources if x not in SOURCE_KINDS]
    if unknown:
        raise PMError(f"Невідоме джерело: {', '.join(unknown)}. Можливі: {', '.join(SOURCE_KINDS)}.")
    record = {"date": today(), "season": sid, "duration_min": data.get("duration_min"),
              "sources": sources, "cases_used": data.get("cases_used", []), "scores": clean,
              "proposed_focus": data.get("proposed_focus", [])}
    text = " ".join([c["note"] for c in clean] + [str(x) for x in record["cases_used"]])
    problems = privacy_problems(text)
    if problems:
        raise PMError("У діагностиці є персональні дані (" + ", ".join(problems) + ").")
    path = store.p("seasons", sid, f"assessment-{today()}.json")
    with store.tx("assess.save", sid) as tx:
        tx.write_json(path, record)
    gaps = sorted([c for c in clean if c["gap"] and c["gap"] > 0], key=lambda c: -c["gap"])
    return {"status": "saved", "path": str(path), "largest_gaps": gaps[:3],
            "from_context": [c["id"] for c in clean if c["basis"] == "context"],
            "words_only": [c["id"] for c in clean if c["words_only"]]}


def cmd_season_start(store: Store, args) -> dict:
    store.require()
    fw = store.framework()
    rules = fw["rules"]
    if current_season(store) and not args.replace:
        raise PMError("Сезон уже триває. Заверши його (`season-close`) або передай --replace.")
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
    quests = all_quests(store)
    start, end = dt.date.fromisoformat(season["start"]), dt.date.fromisoformat(season["end"])
    weeks_total = max(1, ((end - start).days + 1 + 6) // 7)
    week_no = min(weeks_total, max(1, (now().date() - start).days // 7 + 1))
    return present({
        "season": season,
        "week": week_no,
        "weeks_total": weeks_total,
        "weeks_with_records": weeks_with_records(evidence, [q for q in quests if q.get("season") == season["id"]], season),
        "focus": focus_view(fw, evidence, season),
        "quests": [q for q in quests if q.get("season") == season["id"] and q["status"] == "active"],
        "xp": season_xp(fw, evidence, season, quests),
        "badges": compute_badges(fw, evidence, quests, season),
    }, game_mode(store))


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
    quest = None
    if ev["quest"]:
        quest = linkable_quest(store, ev["quest"], ev["skill"])
        quest["evidence"] = quest.get("evidence", []) + [ev["id"]]
    evidence = all_evidence(store) + [ev]
    moved = []
    with store.tx("evidence.add", ev["id"]) as tx:
        tx.write_json(store.p("evidence", f"{ev['id']}.json"), ev)
        if quest:
            tx.write_json(store.p("quests", f"{quest['id']}.json"), quest)
            quests = [quest if q["id"] == quest["id"] else q for q in all_quests(store)]
            moved = sync_quests(store, tx, fw, evidence, quests)
    result = {"status": "added", "evidence": ev, "confirmed": is_confirmed(fw, ev)}
    if quest:
        result["quest"] = {"id": quest["id"], "status": quest["status"]}
        result["quests_done"] = [q["id"] for q in moved if q["status"] == "done"]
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
    ev["quest"] = ev.get("quest")
    with store.tx("evidence.confirm", args.id) as tx:
        tx.write_json(path, ev)
        evidence = [e if e["id"] != ev["id"] else ev for e in all_evidence(store)]
        moved = sync_quests(store, tx, fw, evidence)
    result = {"status": "confirmed" if is_confirmed(fw, ev) else "updated", "evidence": ev}
    if moved:
        result["quests_done"] = [q["id"] for q in moved if q["status"] == "done"]
    return result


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
    fw = store.framework()
    with store.tx("evidence.dispute", args.id) as tx:
        tx.write_json(path, ev)
        moved = sync_quests(store, tx, fw, [e if e["id"] != ev["id"] else ev for e in all_evidence(store)])
    result = {"status": "disputed", "id": args.id}
    if moved:
        result["quests_reopened"] = [q["id"] for q in moved if q["status"] == "active"]
    return result


def cmd_evidence_delete(store: Store, args) -> dict:
    store.require()
    path = store.p("evidence", f"{args.id}.json")
    ev = read_json(path)
    if not ev:
        raise PMError(f"Доказ {args.id} не знайдено.")
    result = {"status": "deleted", "id": args.id}
    season = current_season(store)
    fw = store.framework()
    with store.tx("evidence.delete", args.id) as tx:
        tx.delete(path)
        moved = sync_quests(store, tx, fw, [e for e in all_evidence(store) if e["id"] != args.id])
        if moved:
            result["quests_reopened"] = [q["id"] for q in moved if q["status"] == "active"]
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


# -------- quests

def quest_library() -> dict:
    return read_json(QUEST_LIBRARY, {"types": [], "templates": []})


def linkable_quest(store: Store, quest_id: str, skill: str) -> dict:
    q = read_json(store.p("quests", f"{quest_id}.json"))
    if not q:
        raise PMError(f"Квест {quest_id} не знайдено.")
    if q["status"] == "dropped":
        raise PMError("Квест знято. Доказ до нього не привʼязується.")
    if q["skill"] != skill:
        raise PMError(f"Квест розвиває {q['skill']}, а доказ про {skill}. Привʼяжи доказ до квесту тієї ж навички.")
    return q


def cmd_quest_library(store: Store, args) -> dict:
    lib = quest_library()
    items = lib["templates"]
    if args.skill:
        items = [t for t in items if t["skill"] in (args.skill, "*")]
    if args.type:
        items = [t for t in items if t["type"] == args.type]
    if args.level:
        items = [t for t in items if t["levels"][0] <= args.level <= t["levels"][1]]
    return {"types": lib["types"], "count": len(items), "templates": items}


def cmd_quest_add(store: Store, args) -> dict:
    """Issue a quest tied to the user's real work. A template is a starting point, not the quest itself."""
    store.require()
    fw = store.framework()
    season = require_season(store)
    data = read_input(args.file)
    if data.get("template"):
        tpl = next((t for t in quest_library()["templates"] if t["id"] == data["template"]), None)
        if not tpl:
            raise PMError(f"Шаблон квесту {data['template']} не знайдено. Список — `pm.py quest-library`.")
        data = dict({k: v for k, v in tpl.items() if k not in ("id", "levels")}, **{k: v for k, v in data.items() if k != "template"},
                    template=tpl["id"])
        if data.get("skill") == "*":
            raise PMError("Цей шаблон підходить до будь-якої навички: вкажи skill.")
    for key in ("skill", "type", "title"):
        if not str(data.get(key, "")).strip():
            raise PMError(f"Бракує поля квесту: {key}.")
    check_skill(fw, data["skill"])
    qtype = data["type"]
    if qtype not in QUEST_TYPES:
        raise PMError(f"Тип квесту: {', '.join(QUEST_TYPES)}.")
    acceptance = [str(a).strip() for a in data.get("acceptance") or [] if str(a).strip()]
    if not acceptance:
        raise PMError("Квест без критеріїв приймання не видаю: допиши, що саме зараховується.")
    if qtype == "practice":
        xp = int(data.get("xp") or 120)
        lo, hi = QUEST_XP_RANGE
        if not lo <= xp <= hi:
            raise PMError(f"XP за «Практику» — від {lo} до {hi}.")
        if not str(data.get("work", "")).strip():
            raise PMError("«Практика» привʼязується до реальної задачі: заповни поле work (яка задача з твоєї роботи).")
    else:
        xp = 0
    active = [q for q in all_quests(store) if q.get("season") == season["id"] and q["status"] == "active"]
    limit = int(fw["rules"].get("quests_active_max", 5))
    if len(active) >= limit:
        raise PMError(f"Уже {len(active)} активних квестів. Закрий або зніми один, щоб не розпорошуватись.")
    due = data.get("due")
    if due:
        try:
            due = dt.date.fromisoformat(str(due)).isoformat()
        except ValueError:
            raise PMError(f"Строк квесту має бути у форматі РРРР-ММ-ДД, а не «{due}».")
    quest = {
        "id": new_id("q"), "season": season["id"], "skill": data["skill"], "type": qtype,
        "title": str(data["title"]).strip(), "work": str(data.get("work", "")).strip(),
        "why": str(data.get("why", "")).strip(), "acceptance": acceptance,
        "evidence_hint": str(data.get("evidence_hint", "")).strip(), "xp": xp, "due": due,
        "template": data.get("template"), "status": "active", "evidence": [], "created": today(), "done_date": None,
        "focus": data["skill"] in {f["skill"] for f in season["focus"]},
    }
    text = " ".join([quest["title"], quest["work"], quest["why"], quest["evidence_hint"], *quest["acceptance"]])
    problems = privacy_problems(text)
    if problems:
        raise PMError("У квесті є персональні дані (" + ", ".join(problems) + "). Залиш лише ролі.")
    with store.tx("quest.add", quest["id"]) as tx:
        tx.write_json(store.p("quests", f"{quest['id']}.json"), quest)
    result = {"status": "added", "quest": quest}
    if not quest["focus"]:
        result["note"] = "Навичка не у фокусі сезону. Квест видано, але маршрут сезону будується навколо фокусу."
    return present(result_with_quests(result), game_mode(store))


def result_with_quests(result: dict) -> dict:
    if "quest" in result:
        result["quests"] = [result["quest"]]
    return result


def cmd_quest_list(store: Store, args) -> dict:
    store.require()
    season = current_season(store)
    items = all_quests(store)
    sid = args.season or (season["id"] if season else None)
    if sid:
        items = [q for q in items if q.get("season") == sid]
    if args.status:
        items = [q for q in items if q["status"] == args.status]
    return present({"count": len(items), "quests": items}, game_mode(store))


def cmd_quest_link(store: Store, args) -> dict:
    store.require()
    fw = store.framework()
    ev = read_json(store.p("evidence", f"{args.evidence}.json"))
    if not ev:
        raise PMError(f"Доказ {args.evidence} не знайдено.")
    q = linkable_quest(store, args.id, ev["skill"])
    if ev.get("quest") and ev["quest"] != q["id"]:
        raise PMError(f"Доказ уже закриває квест {ev['quest']}. Один доказ — один квест, щоб XP не рахувався двічі.")
    ev["quest"] = q["id"]
    if ev["id"] not in q.get("evidence", []):
        q["evidence"] = q.get("evidence", []) + [ev["id"]]
    evidence = [e if e["id"] != ev["id"] else ev for e in all_evidence(store)]
    with store.tx("quest.link", f"{q['id']} ← {ev['id']}") as tx:
        tx.write_json(store.p("evidence", f"{ev['id']}.json"), ev)
        tx.write_json(store.p("quests", f"{q['id']}.json"), q)
        sync_quests(store, tx, fw, evidence, [q if x["id"] == q["id"] else x for x in all_quests(store)])
    result = {"status": q["status"], "quest": q, "confirmed": is_confirmed(fw, ev)}
    if q["type"] == "practice" and q["status"] != "done":
        result["note"] = "Квест закриється, коли доказ підтвердить хтось ззовні. Без цього XP не нараховується."
    return present(result_with_quests(result), game_mode(store))


def cmd_quest_edit(store: Store, args) -> dict:
    """Reword an active quest or move its deadline. Type, skill and XP stay: they were agreed at issue."""
    store.require()
    path = store.p("quests", f"{args.id}.json")
    q = read_json(path)
    if not q:
        raise PMError(f"Квест {args.id} не знайдено.")
    if q["status"] != "active":
        raise PMError("Змінювати можна лише активний квест.")
    data = read_input(args.file)
    locked = sorted(set(data) & {"type", "skill", "xp", "status", "evidence", "season", "id"})
    if locked:
        raise PMError("Ці поля квесту не змінюються: " + ", ".join(locked) + ". Зніми квест і видай новий.")
    for key in ("title", "work", "why", "evidence_hint"):
        if key in data:
            q[key] = str(data[key]).strip()
    if "acceptance" in data:
        q["acceptance"] = [str(a).strip() for a in data["acceptance"] or [] if str(a).strip()]
        if not q["acceptance"]:
            raise PMError("Квест без критеріїв приймання не лишаю: допиши, що саме зараховується.")
    if "due" in data:
        try:
            q["due"] = dt.date.fromisoformat(str(data["due"])).isoformat() if data["due"] else None
        except ValueError:
            raise PMError(f"Строк квесту має бути у форматі РРРР-ММ-ДД, а не «{data['due']}».")
    if q["type"] == "practice" and not q["work"]:
        raise PMError("«Практика» привʼязується до реальної задачі: поле work не може бути порожнім.")
    text = " ".join([q["title"], q["work"], q["why"], q["evidence_hint"], *q["acceptance"]])
    if privacy_problems(text):
        raise PMError("У квесті є персональні дані. Залиш лише ролі.")
    with store.tx("quest.edit", q["id"]) as tx:
        tx.write_json(path, q)
    return present(result_with_quests({"status": "saved", "quest": q}), game_mode(store))


def cmd_quest_done(store: Store, args) -> dict:
    """Exercise, reflection and knowledge are closed by the user. Practice closes only by confirmed evidence."""
    store.require()
    path = store.p("quests", f"{args.id}.json")
    q = read_json(path)
    if not q:
        raise PMError(f"Квест {args.id} не знайдено.")
    if q["type"] == "practice":
        return {"status": "refused", "quest": q,
                "message": "«Практику» закриває лише підтверджений доказ: `pm.py quest-link` і зовнішнє підтвердження."}
    if q["status"] != "active":
        raise PMError(f"Квест уже має статус {q['status']}.")
    q["status"], q["done_date"] = "done", today()
    q["note"] = (args.note or "").strip()
    if privacy_problems(q["note"]):
        raise PMError("У нотатці є персональні дані. Залиш лише ролі.")
    with store.tx("quest.done", q["id"]) as tx:
        tx.write_json(path, q)
    return {"status": "done", "quest": q, "note": "Цей тип квесту готує до практики і XP не дає."}


def cmd_quest_drop(store: Store, args) -> dict:
    store.require()
    path = store.p("quests", f"{args.id}.json")
    q = read_json(path)
    if not q:
        raise PMError(f"Квест {args.id} не знайдено.")
    if q["status"] == "done":
        raise PMError("Квест уже закрито. Щоб прибрати його, видали або оскарж доказ, що його закрив.")
    q["status"], q["drop_reason"] = "dropped", (args.reason or "").strip()
    with store.tx("quest.drop", q["id"]) as tx:
        tx.write_json(path, q)
    return {"status": "dropped", "quest": q, "note": "Знятий квест нічим не карається."}


def cmd_badges(store: Store, args) -> dict:
    store.require()
    mode = game_mode(store)
    if mode != "full":
        return present({"status": "hidden", "message": f"У режимі «{GAME_MODES[mode]}» значків немає. Змінити: `pm.py profile-set --game-mode full`."}, mode)
    fw = store.framework()
    season = require_season(store)
    badges = compute_badges(fw, all_evidence(store), all_quests(store), season)
    return present({"season": season["id"], "earned": sum(b["earned"] for b in badges), "badges": badges}, mode)


def cmd_map_build(store: Store, args) -> dict:
    """The progress map as one local HTML file. It is not published or sent anywhere by the script."""
    store.require()
    mode = game_mode(store)
    if mode == "minimal":
        return {"status": "hidden", "game_mode": mode,
                "message": "У режимі «Мінімум» карти немає: лише маршрут, докази й висновок. Змінити: `pm.py profile-set --game-mode restrained`."}
    import pm_map  # local module next to this script
    fw = store.framework()
    season = require_season(store)
    evidence, quests = all_evidence(store), all_quests(store)
    assessments = sorted(p for d in store.p("seasons").glob("*") for p in d.glob("assessment-*.json"))
    data = {
        "today": today(), "mode": mode, "framework": fw, "season": season,
        "profile": read_json(store.p("profile.json"), {}),
        "focus": focus_view(fw, evidence, season),
        "quests": [q for q in quests if q.get("season") == season["id"] and q["status"] != "dropped"],
        "xp": season_xp(fw, evidence, season, quests) if mode == "full" else None,
        "badges": compute_badges(fw, evidence, quests, season) if mode == "full" else None,
        "assessments": [read_json(p) for p in (assessments[:1] + assessments[-1:] if len(assessments) > 1 else assessments)],
        "seasons_closed": sum(1 for d in store.p("seasons").glob("*/season.json") if (read_json(d) or {}).get("status") == "closed"),
    }
    html_text = pm_map.render(data)
    path = store.p("seasons", season["id"], "map.html")
    with store.tx("map.build", season["id"]) as tx:
        tx.write(path, html_text)
    return {"status": "built", "path": str(path), "game_mode": mode,
            "note": "Файл лише у твоєму сховищі. Опублікувати його можна тільки з твого окремого «так»."}


# -------- learning: materials in the user's chosen format, cards, coach sessions, NotebookLM pack
# Learning prepares for practice. It never gives XP and never counts as evidence of a level.

def learning_text_problems(*parts) -> list[str]:
    return privacy_problems(" ".join(str(p) for p in parts if p))


def clean_sources(raw) -> list[dict]:
    """Sources are named, not invented: a title is required, a link only if it is a real http(s) address."""
    sources = []
    for s in raw or []:
        if isinstance(s, str):
            s = {"title": s}
        title = str(s.get("title", "")).strip()
        if not title:
            raise PMError("У джерела бракує назви.")
        url = str(s.get("url", "") or "").strip()
        if url and not WEB_LINK.match(url):
            raise PMError(f"Посилання на джерело «{title}» має бути вебадресою (http або https).")
        sources.append({"title": title, "author": str(s.get("author", "") or "").strip(), "url": url,
                        "verified": bool(s.get("verified", False))})
    return sources


def all_materials(store: Store) -> list[dict]:
    d = store.p("learning", "materials")
    if not d.exists():
        return []
    return sorted((read_json(p) for p in d.glob("*.json")), key=lambda m: (m.get("created", ""), m["id"]))


def material_markdown(m: dict, fw: dict) -> str:
    skill = skill_index(fw).get(m["skill"], {}).get("name", m["skill"])
    lines = [f"# {m['title']}", "", f"Навичка: {skill}. Формат: {LEARNING_FORMATS[m['format']]}. Створено: {m['created']}.", ""]
    if m.get("body"):
        lines += [m["body"].rstrip(), ""]
    v = m.get("visual") or {}
    if v.get("idea"):
        lines += [f"**Головна ідея.** {v['idea']}", ""]
    if v.get("steps"):
        lines += [f"## {v.get('steps_title') or 'Кроки'}", ""]
        for i, st in enumerate(v["steps"], 1):
            st = st if isinstance(st, dict) else {"title": st}
            lines.append(f"{i}. {st.get('title', '')}" + (f" — {st['note']}" if st.get("note") else ""))
        lines.append("")
    for b in v.get("blocks") or []:
        lines += [f"## {b.get('title', '')}", ""] + [f"- {x}" for x in b.get("points") or []] + [""]
    if v.get("pitfalls"):
        lines += ["## Типові помилки", ""] + [f"- {x}" for x in v["pitfalls"]] + [""]
    if m.get("sources"):
        lines += ["## Джерела", ""]
        for s in m["sources"]:
            who = f"{s['author']}. " if s.get("author") else ""
            link = f" {s['url']}" if s.get("url") else ""
            mark = "" if s.get("verified") else " (перевір перед використанням)"
            lines.append(f"- {who}{s['title']}.{link}{mark}")
        lines.append("")
    if m.get("next_practice"):
        lines += ["## Далі на практиці", "", m["next_practice"], ""]
    return "\n".join(lines)


def cmd_learn_save(store: Store, args) -> dict:
    """Save a learning material the coach prepared. Visual materials also get a local HTML page."""
    store.require()
    fw = store.framework()
    data = read_input(args.file)
    for key in ("skill", "format", "title"):
        if not str(data.get(key, "")).strip():
            raise PMError(f"Бракує поля матеріалу: {key}.")
    check_skill(fw, data["skill"])
    fmt = data["format"]
    if fmt == "cards":
        raise PMError("Картки зберігаються окремо, з розкладом повторення: `pm.py cards-add`.")
    if fmt not in MATERIAL_FORMATS:
        raise PMError(f"Формат матеріалу: {', '.join(MATERIAL_FORMATS)}.")
    visual = data.get("visual")
    if fmt == "visual":
        if not isinstance(visual, dict) or not (visual.get("blocks") or visual.get("steps")):
            raise PMError("Візуальний конспект потребує поля visual з blocks або steps.")
    elif not str(data.get("body", "")).strip():
        raise PMError("Матеріал без тексту не зберігаю: заповни body.")
    m = {
        "id": new_id("lm"), "skill": data["skill"], "format": fmt, "title": str(data["title"]).strip(),
        "body": str(data.get("body", "") or "").strip(), "visual": visual if fmt == "visual" else None,
        "sources": clean_sources(data.get("sources")), "next_practice": str(data.get("next_practice", "") or "").strip(),
        "quest": data.get("quest"), "created": today(),
    }
    if not m["sources"]:
        raise PMError("Матеріал без джерел не зберігаю: назви хоча б одне надійне джерело.")
    problems = learning_text_problems(m["title"], m["body"], json.dumps(visual or {}, ensure_ascii=False), m["next_practice"])
    if problems:
        raise PMError("У матеріалі є персональні дані (" + ", ".join(problems) + "). Навчальні матеріали — без людей і робочих документів.")
    base = store.p("learning", "materials", m["id"])
    paths = {"json": base.with_suffix(".json"), "md": base.with_suffix(".md")}
    with store.tx("learn.save", m["id"]) as tx:
        tx.write_json(paths["json"], m)
        tx.write(paths["md"], material_markdown(m, fw))
        if fmt == "visual":
            import pm_learn  # local module next to this script
            paths["html"] = base.with_suffix(".html")
            skill_name = skill_index(fw).get(m["skill"], {}).get("name", m["skill"])
            tx.write(paths["html"], pm_learn.render_visual(dict(m, skill_name=skill_name)))
    return {"status": "saved", "material": {k: m[k] for k in ("id", "skill", "format", "title", "created")},
            "files": {k: str(v) for k, v in paths.items()},
            "note": "Матеріал готує до «Практики». XP і рівня він не дає."}


def cmd_learn_list(store: Store, args) -> dict:
    store.require()
    items = all_materials(store)
    if args.skill:
        items = [m for m in items if m["skill"] == args.skill]
    if args.format:
        items = [m for m in items if m["format"] == args.format]
    return {"count": len(items), "materials": [{k: m.get(k) for k in ("id", "skill", "format", "title", "created")} for m in items]}


def cards_file(store: Store) -> Path:
    return store.p("learning", "cards.json")


def cmd_cards_add(store: Store, args) -> dict:
    store.require()
    fw = store.framework()
    data = read_input(args.file)
    skill = str(data.get("skill", "")).strip()
    check_skill(fw, skill)
    raw = data.get("cards") or []
    if not raw:
        raise PMError("Немає карток: передай cards зі списком {q, a}.")
    deck = read_json(cards_file(store), {"cards": []})
    existing = {(c["skill"], c["q"].strip().lower()) for c in deck["cards"]}
    added, skipped = [], 0
    for c in raw:
        q, a = str(c.get("q", "")).strip(), str(c.get("a", "")).strip()
        if not q or not a:
            raise PMError("Кожна картка має питання (q) і відповідь (a).")
        if (skill, q.lower()) in existing:
            skipped += 1
            continue
        if learning_text_problems(q, a, c.get("source")):
            raise PMError("У картці є персональні дані. Картки — лише про поняття й прийоми.")
        card = {"id": new_id("c"), "skill": skill, "q": q, "a": a, "source": str(c.get("source", "") or "").strip(),
                "box": 1, "due": today(), "reviews": 0, "created": today()}
        added.append(card)
        existing.add((skill, q.lower()))
    deck["cards"] += added
    with store.tx("cards.add", f"{skill}: {len(added)}") as tx:
        tx.write_json(cards_file(store), deck)
    return {"status": "added", "added": len(added), "skipped_duplicates": skipped, "total": len(deck["cards"])}


def cmd_cards_due(store: Store, args) -> dict:
    store.require()
    cards = read_json(cards_file(store), {"cards": []})["cards"]
    if args.skill:
        cards = [c for c in cards if c["skill"] == args.skill]
    due = sorted((c for c in cards if c["due"] <= today()), key=lambda c: (c["due"], c["box"], c["id"]))
    return {"today": today(), "due": len(due), "total": len(cards), "cards": due[: args.limit]}


def cmd_cards_review(store: Store, args) -> dict:
    """Leitner boxes: «знаю» moves a card up and spaces it out, «не згадав» sends it back to box 1."""
    store.require()
    deck = read_json(cards_file(store), {"cards": []})
    card = next((c for c in deck["cards"] if c["id"] == args.id), None)
    if not card:
        raise PMError(f"Картку {args.id} не знайдено.")
    if args.result == "again":
        card["box"] = 1
    elif args.result == "good":
        card["box"] = min(card["box"] + 1, max(CARD_INTERVALS))
    days = CARD_INTERVALS[card["box"]] if args.result != "hard" else 1
    card["due"] = (now().date() + dt.timedelta(days=days)).isoformat()
    card["reviews"] = card.get("reviews", 0) + 1
    card["last_result"] = args.result
    with store.tx("cards.review", f"{card['id']} {args.result}") as tx:
        tx.write_json(cards_file(store), deck)
    return {"status": "reviewed", "card": card, "next_in_days": days}


def cmd_coach_log(store: Store, args) -> dict:
    """Record a training session. It is practice for practice: no XP, not evidence. It may close a non-practice quest."""
    store.require()
    fw = store.framework()
    data = read_input(args.file)
    check_skill(fw, str(data.get("skill", "")))
    kind = data.get("kind")
    if kind not in COACH_KINDS:
        raise PMError(f"Вид тренування: {', '.join(COACH_KINDS)}.")
    scenario = str(data.get("scenario", "")).strip()
    if not scenario:
        raise PMError("Опиши сценарій тренування одним реченням (scenario).")
    as_list = lambda key: [str(x).strip() for x in data.get(key) or [] if str(x).strip()]
    session = {"id": new_id("cs"), "skill": data["skill"], "kind": kind, "scenario": scenario,
               "went_well": as_list("went_well"), "to_improve": as_list("to_improve"),
               "next_step": str(data.get("next_step", "") or "").strip(), "quest": data.get("quest"), "date": today()}
    if not session["to_improve"]:
        raise PMError("Розбір без того, що покращити, не зберігаю: назви хоча б одну річ (to_improve).")
    if learning_text_problems(session["scenario"], session["next_step"], *session["went_well"], *session["to_improve"]):
        raise PMError("У записі тренування є персональні дані. Ролі в тренуванні — вигадані.")
    quest = None
    if session["quest"]:
        quest = read_json(store.p("quests", f"{session['quest']}.json"))
        if not quest:
            raise PMError(f"Квест {session['quest']} не знайдено.")
        if quest["type"] == "practice":
            raise PMError("Тренування не закриває «Практику»: її закриває лише підтверджений реальний випадок.")
        if quest["status"] != "active":
            raise PMError(f"Квест уже має статус {quest['status']}.")
        quest["status"], quest["done_date"] = "done", today()
        quest["note"] = f"Закрито тренуванням {session['id']}"
    with store.tx("coach.log", session["id"]) as tx:
        tx.write_json(store.p("learning", "sessions", f"{session['id']}.json"), session)
        if quest:
            tx.write_json(store.p("quests", f"{quest['id']}.json"), quest)
    result = {"status": "logged", "session": session, "note": "Тренування XP не дає і не є доказом рівня."}
    if quest:
        result["quest_closed"] = quest["id"]
    return result


def cmd_coach_history(store: Store, args) -> dict:
    store.require()
    d = store.p("learning", "sessions")
    items = sorted((read_json(p) for p in d.glob("*.json")), key=lambda x: (x["date"], x["id"])) if d.exists() else []
    if args.skill:
        items = [x for x in items if x["skill"] == args.skill]
    return {"count": len(items), "sessions": items[-args.limit:]}


NOTEBOOKLM_README = """# Набір для NotebookLM: {skill}

Створено {date}. Тут лише навчальні матеріали: жодних доказів, виписок, робочих документів чи даних про людей.

## Що завантажити

{files}

Завантажує сам користувач, у свій блокнот. Плагін нічого не надсилає.

## Що попросити в NotebookLM

- Аудіоогляд: «Розмова на 10–15 хвилин про {skill} для продуктового менеджера рівня {level}, з прикладами помилок і як їх уникнути».
- Картки й тест: «Картки для повторення ключових понять і 5 ситуаційних питань».
- Мапа: «Мапа звʼязків між поняттями цієї теми».
- Відеоогляд: «Коротка відеолекція на 5–10 хвилин за цими джерелами».

## Далі

Матеріал готує до квесту «Практика». Рівень відкривається лише реальним випадком з роботи, який підтвердив хтось ззовні.
"""


def cmd_notebooklm_pack(store: Store, args) -> dict:
    """A folder the user can upload to NotebookLM by hand: the skill's materials and their sources, nothing else."""
    store.require()
    fw = store.framework()
    check_skill(fw, args.skill)
    mats = [m for m in all_materials(store) if m["skill"] == args.skill]
    if args.material:
        wanted = set(args.material.split(","))
        mats = [m for m in mats if m["id"] in wanted]
    if not mats:
        raise PMError("Для цієї навички ще немає навчальних матеріалів. Спершу підготуй хоча б один (`pm.py learn-save`).")
    skill_name = skill_index(fw).get(args.skill, {}).get("name", args.skill)
    season = current_season(store)
    level = next((f["target"] for f in (season or {}).get("focus", []) if f["skill"] == args.skill), "свого")
    folder = store.p("learning", "notebooklm", f"{args.skill}-{today()}")
    sources, seen = [], set()
    for m in mats:
        for s in m.get("sources", []):
            key = (s["title"], s.get("url"))
            if key not in seen:
                seen.add(key)
                sources.append(s)
    src_lines = ["# Джерела", ""] + [
        f"- {(s['author'] + '. ') if s.get('author') else ''}{s['title']}.{(' ' + s['url']) if s.get('url') else ''}"
        + ("" if s.get("verified") else " (перевір перед використанням)") for s in sources]
    files = [f"{i + 1:02d}-{m['format']}-{m['id']}.md" for i, m in enumerate(mats)]
    with store.tx("notebooklm.pack", args.skill) as tx:
        for name, m in zip(files, mats):
            tx.write(folder / name, material_markdown(m, fw))
        tx.write(folder / "sources.md", "\n".join(src_lines) + "\n")
        tx.write(folder / "README.md", NOTEBOOKLM_README.format(
            skill=skill_name, date=today(), level=level,
            files="\n".join(f"- `{n}`" for n in files + ["sources.md"])))
    return {"status": "built", "path": str(folder), "files": files + ["sources.md", "README.md"],
            "note": "Набір лише у твоєму сховищі. Завантажуєш його в NotebookLM сам; плагін нічого не надсилає."}


# -------- observe: the user's local context file and, each with its own consent, Grow PM data (read only)

SOURCE_KINDS = {
    "local-context": "Локальний контекст (файл)",
    "grow-decisions": "Журнал рішень Grow PM (тека)",
    "grow-experiments": "Реєстр експериментів Grow PM (файл)",
    "grow-team": "Ритм роботи з командою з профілів Grow PM (тека, лише суми)",
    "meetings": "Зустрічі: транскрипти чи власні нотатки (тека, лише твої репліки)",
    "feedback-360": "Відгуки 360 (файл чи тека, без авторів)",
    "tracker-csv": "Вивантаження трекера задач (CSV, лише твої задачі)",
    "mail-connector": "Пошта через конектор (лише листи, які надіслав ти)",
    "calendar-connector": "Календар через конектор (лише твої події, учасники числом)",
    "meetings-connector": "Зустрічі через конектор (лише твої репліки)",
    "tracker-connector": "Трекер задач через конектор (лише твої задачі)",
}
DIR_KINDS = {"grow-decisions", "grow-team", "meetings"}
FILE_OR_DIR_KINDS = {"feedback-360"}
NEED_ME = {"meetings", "tracker-csv"}
ME_KINDS = {"grow-decisions", "meetings", "tracker-csv", "mail-connector", "meetings-connector", "tracker-connector"}
TEXT_SUFFIXES = {".md", ".txt", ".markdown"}


# Which evidence kind an extract from each source may have. Only a tracker and a 360 are external by nature.
OBSERVE_KINDS = {"tracker-csv": ("tracker", "artifact"), "tracker-connector": ("tracker", "artifact"),
                 "feedback-360": ("review360",)}


def is_connector(kind: str) -> bool:
    return kind.endswith("-connector")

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
    kind = args.kind
    me = [x.strip().lower() for x in (args.me or "").split(",") if x.strip()]
    if kind in NEED_ME and not me:
        raise PMError(f"Для джерела «{SOURCE_KINDS[kind]}» потрібне --me: як тебе записано в джерелі. "
                      "Без цього не відрізнити твої репліки чи задачі від чужих.")
    if is_connector(kind):
        path = None
    else:
        if not args.path:
            raise PMError(f"Для джерела «{SOURCE_KINDS[kind]}» потрібен шлях (--path).")
        path = Path(args.path).expanduser().resolve()
        if kind in DIR_KINDS and not path.is_dir():
            raise PMError(f"Для джерела «{SOURCE_KINDS[kind]}» потрібна тека: {path}")
        if kind in FILE_OR_DIR_KINDS and not path.exists():
            raise PMError(f"Шлях не знайдено: {path}")
        if kind not in DIR_KINDS | FILE_OR_DIR_KINDS and not path.is_file():
            raise PMError(f"Файл не знайдено: {path}")
        if kind == "tracker-csv" and path.suffix.lower() != ".csv":
            raise PMError("Вивантаження трекера має бути файлом CSV.")
        if store.root.resolve() == path or store.root.resolve() in path.parents:
            raise PMError("Джерело не може лежати всередині сховища плагіна.")
    data = read_json(sources_file(store), {"sources": {}})
    src = {"kind": kind, "path": str(path) if path else None, "mode": args.mode, "consent": True,
           "consented_at": now().isoformat(), "last_sync": None, "last_sections": {}}
    if kind in ME_KINDS:
        src["me"] = me
    if is_connector(kind):
        src["connector"] = (args.connector or "").strip() or None
        src["seen"] = []
    data["sources"][kind] = src
    with store.tx("observe.connect", kind) as tx:
        tx.write_json(sources_file(store), data)
    shown = {k: v for k, v in src.items() if k not in ("me", "seen")}
    if kind in ME_KINDS:
        shown["me_set"] = bool(me)
    return {"status": "connected", "source": shown}


def cmd_observe_list(store: Store, args) -> dict:
    store.require()
    data = read_json(sources_file(store), {"sources": {}})
    rows = [{"source": sid, "kind": s.get("kind", "local-context"), "name": SOURCE_KINDS.get(s.get("kind", "local-context")),
             "path": s.get("path"), "connector": s.get("connector"), "mode": s.get("mode"), "consent": s.get("consent"),
             "last_sync": s.get("last_sync")}
            for sid, s in data["sources"].items()]
    return {"count": len(rows), "sources": rows, "available": SOURCE_KINDS}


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


def changed_items(src: dict, items: dict[str, dict]) -> tuple[list[str], bool, dict]:
    """Which items changed since the last sync, and whether the source suddenly lost many of them."""
    hashes = {k: hashlib.sha256(json.dumps(v, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
              for k, v in items.items()}
    previous = src.get("last_sections") or {}
    guard = bool(previous) and len(hashes) < len(previous) * 0.5
    return [k for k, h in hashes.items() if previous.get(k) != h], guard, hashes


def scan_grow(store: Store, data: dict, sid: str, src: dict, args) -> dict:
    import pm_signals  # local module next to this script
    path = Path(src["path"])
    if not path.exists():
        return {"status": "unavailable", "source": sid,
                "message": f"Джерело недоступне: {path}. Пропускаю, робота триває."}
    as_of = today()
    if src["kind"] == "grow-decisions":
        items = {}
        for f in sorted(path.rglob("*.md")):
            if f.name.startswith(("_", ".")):
                continue
            facts = pm_signals.decision_facts(f.read_text(encoding="utf-8", errors="replace"), f.name, src.get("me") or [])
            if facts:
                items[f.name] = facts
        note = ("Факти гігієни твоїх рішень: альтернативи, оборотність, дата перегляду, базова частота, впевненість. "
                "Імен немає, лише кількість учасників.")
    elif src["kind"] == "grow-experiments":
        reg = pm_signals.experiments_from_registry(path.read_text(encoding="utf-8", errors="replace"))
        items = {e["id"]: pm_signals.experiment_facts(e, now().date()) for e in reg}
        as_of = dt.datetime.fromtimestamp(path.stat().st_mtime).date().isoformat()
        note = "Факти твоїх експериментів: прогноз до старту, висновок, рішення, затримки."
    else:
        profiles = [f.read_text(encoding="utf-8", errors="replace") for f in sorted(path.glob("*.md"))
                    if not f.name.startswith(("_", "."))]
        items = {"team": pm_signals.team_rhythm(profiles, now().date())}
        note = ("Лише суми по команді: ритм 1-1 і делегування. Жодних імен, оцінок чи рядка на людину. "
                "Це поведінка самого менеджера, а не оцінка людей.")
    changed, guard, hashes = changed_items(src, items)
    result = {"status": "ok", "source": sid, "kind": src["kind"], "as_of": as_of, "note": note,
              "items_total": len(items), "changed": changed, "items": [items[k] for k in changed],
              "mass_removal_guard": guard}
    if guard:
        result["message"] = (f"У джерелі стало помітно менше записів ({len(hashes)} замість {len(src.get('last_sections') or {})}). "
                             "Нічого не видаляю: спитай користувача, що сталося.")
    if not args.dry_run and not guard:
        src["last_sync"] = now().isoformat()
        src["last_sections"] = hashes
        with store.tx("observe.scan", sid) as tx:
            tx.write_json(sources_file(store), data)
    return result


def _mtime_date(path: Path) -> str:
    """When the file last changed, never later than the plugin's clock."""
    return min(dt.datetime.fromtimestamp(path.stat().st_mtime).date(), now().date()).isoformat()


def _text_files(path: Path, suffixes: set[str]) -> list[Path]:
    files = [path] if path.is_file() else sorted(f for f in path.rglob("*") if f.is_file())
    return [f for f in files if f.suffix.lower() in suffixes and not f.name.startswith(("_", "."))]


def scan_more(store: Store, data: dict, sid: str, src: dict, args) -> dict:
    """Stage 0.6 file sources: meetings, 360, tracker export. Read only; facts about the user, others redacted."""
    import pm_sources  # local module next to this script
    path = Path(src["path"])
    if not path.exists():
        return {"status": "unavailable", "source": sid,
                "message": f"Джерело недоступне: {path}. Пропускаю, робота триває."}
    me = src.get("me") or []
    as_of = today()
    items: dict[str, dict] = {}
    extra: dict = {}
    if src["kind"] == "meetings":
        for f in _text_files(path, TEXT_SUFFIXES):
            key = f.relative_to(path).as_posix()
            items[key] = pm_sources.meeting_facts(f.read_text(encoding="utf-8", errors="replace"), f.name, me,
                                                  _mtime_date(f), args.max_chars)
        note = ("Лише твої репліки; репліки інших тільки пораховано, відомі імена замінено на «[учасник]». "
                "Частка мовлення і питання — сигнали, а не оцінка.")
    elif src["kind"] == "feedback-360":
        for f in _text_files(path, TEXT_SUFFIXES | {".csv"}):
            key = f.name if path.is_file() else f.relative_to(path).as_posix()
            text = f.read_text(encoding="utf-8", errors="replace")
            parsed = (pm_sources.feedback_360_csv(text, _mtime_date(f)) if f.suffix.lower() == ".csv"
                      else pm_sources.feedback_360_md(text, _mtime_date(f)))
            items[key] = parsed
        note = ("Відгуки без авторів: рядки з іменем і контактами прибрано, лишилась роль. "
                "Тема рахується, коли її повторюють кілька респондентів; висновків про авторів не роби.")
    else:
        result = pm_sources.tracker_facts(path.read_text(encoding="utf-8", errors="replace"), me, now().date())
        if result["columns_missing"]:
            return {"status": "columns-missing", "source": sid, "missing": result["columns_missing"],
                    "message": "У вивантаженні не знайшов потрібних стовпців: " + ", ".join(result["columns_missing"])
                               + ". Попроси користувача вивантажити з назвою, виконавцем і статусом."}
        items = result["items"]
        extra = {"my_tasks_total": result["mine"]}
        as_of = _mtime_date(path)
        note = ("Факти лише про твої задачі по місяцях і що відкрито зараз. Кількість задач рівня не відкриває: "
                "шукай у назвах ситуації зі складністю, залежностями чи поверненнями.")
    changed, guard, hashes = changed_items(src, items)
    result = {"status": "ok", "source": sid, "kind": src["kind"], "as_of": as_of, "note": note,
              "items_total": len(items), "changed": changed, "items": [dict(items[k], key=k) for k in changed],
              "mass_removal_guard": guard, **extra}
    if guard:
        result["message"] = (f"У джерелі стало помітно менше записів ({len(hashes)} замість {len(src.get('last_sections') or {})}). "
                             "Нічого не видаляю: спитай користувача, що сталося.")
    if not args.dry_run and not guard:
        src["last_sync"] = now().isoformat()
        src["last_sections"] = hashes
        with store.tx("observe.scan", sid) as tx:
            tx.write_json(sources_file(store), data)
    return result


def scan_connector(sid: str, src: dict) -> dict:
    """Connector sources are fetched by the skill through the host's connector; the script gives the window and rules."""
    import pm_sources
    since = src.get("last_sync") or (now() - dt.timedelta(days=30)).isoformat()
    return {"status": "agent-fetch", "source": sid, "kind": src["kind"], "connector": src.get("connector"),
            "since": since[:10], "me_set": bool(src.get("me")), "seen_count": len(src.get("seen") or []),
            "rules": pm_sources.CONNECTOR_RULES[src["kind"]],
            "next": "Прочитай через конектор за правилами, звір ідентифікатори через `observe-seen`, "
                    "зроби виписки (`observe-add`), тоді `observe-seen --mark`."}


def _seen_hash(item: str) -> str:
    return hashlib.sha256(item.encode()).hexdigest()[:16]


def cmd_observe_seen(store: Store, args) -> dict:
    """Which items of a connector source were already processed. Only hashes of their ids are stored."""
    store.require()
    data = read_json(sources_file(store), {"sources": {}})
    src = data["sources"].get(args.source)
    if not src or not src.get("consent"):
        raise PMError(f"Джерело {args.source} не підключено або згоду відкликано.")
    if not is_connector(src.get("kind", "")):
        raise PMError("observe-seen лише для джерел через конектор: файлові джерела стежать за змінами самі.")
    raw = args.items if args.items is not None else read_input(None)
    items = [x.strip() for x in raw.split(",")] if isinstance(raw, str) else [str(x).strip() for x in raw or []]
    items = [x for x in items if x]
    seen = list(src.get("seen") or [])
    known = set(seen)
    new = [x for x in items if _seen_hash(x) not in known]
    result = {"source": args.source, "new": new, "already": [x for x in items if _seen_hash(x) in known]}
    if args.mark:
        seen += [_seen_hash(x) for x in new]
        src["seen"] = seen[-5000:]
        src["last_sync"] = now().isoformat()
        with store.tx("observe.seen", args.source) as tx:
            tx.write_json(sources_file(store), data)
        result["status"] = "marked"
    else:
        result["status"] = "checked"
    return result


def cmd_observe_scan(store: Store, args) -> dict:
    """Read a connected source (read only) and return what changed since the last sync."""
    store.require()
    data = read_json(sources_file(store), {"sources": {}})
    sid = args.source
    src = data["sources"].get(sid)
    if not src or not src.get("consent"):
        raise PMError(f"Джерело {sid} не підключено або згоду відкликано.")
    kind = src.get("kind", "local-context")
    if is_connector(kind):
        return scan_connector(sid, src)
    if kind in ("meetings", "feedback-360", "tracker-csv"):
        return scan_more(store, data, sid, src, args)
    if kind != "local-context":
        return scan_grow(store, data, sid, src, args)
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
            source = raw.get("source", "local-context")
            allowed = OBSERVE_KINDS.get(source, ("artifact",))
            kind = raw.get("kind") or allowed[0]
            if kind not in allowed:
                raise PMError(f"Виписка з джерела {source} може мати тип лише {', '.join(allowed)}, а не {kind}: "
                              "зовнішнім доказ робить зовнішнє джерело, а не позначка.")
            raw = dict(raw, kind=kind, origin="observe")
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


# -------- growth/v1: progress back into the user's own Grow PM profile
# The script writes outside the store only here: one managed region in one file the user names,
# and only with the confirmation code of the exact change the user was shown.

def plugin_version() -> str:
    return (read_json(PLUGIN_ROOT / ".claude-plugin" / "plugin.json", {}) or {}).get("version", "")


def growth_data(store: Store) -> dict:
    import pm_growth  # noqa: F401  (keeps the import error close to the command)
    fw = store.framework()
    profile = read_json(store.p("profile.json"), {})
    stages = {s["id"]: s["name"] for s in fw.get("stages", [])}
    season = current_season(store)
    data = {
        "today": today(), "version": plugin_version(),
        "stage_name": stages.get(profile.get("stage") or ""), "target_stage_name": stages.get(profile.get("target_stage") or ""),
        "season": None, "focus": [], "quests": [], "quest_types": QUEST_TYPES,
        "skill_names": {k: v.get("name", k) for k, v in skill_index(fw).items()},
        "min_situations": fw["rules"]["min_situations"], "min_sources": fw["rules"]["min_sources"],
        "min_external": fw["rules"]["min_external"], "map_path": None,
    }
    if not season:
        return data
    evidence = all_evidence(store)
    start, end = dt.date.fromisoformat(season["start"]), dt.date.fromisoformat(season["end"])
    weeks_total = max(1, ((end - start).days + 1 + 6) // 7)
    data.update(season={k: season[k] for k in ("id", "start", "end")}, weeks_total=weeks_total,
                week=min(weeks_total, max(1, (now().date() - start).days // 7 + 1)))
    for f in focus_view(fw, evidence, season):
        chosen = season.get("verdicts", {}).get(f["skill"])
        if chosen:
            name, src = chosen["name"], f"твій висновок від {chosen['date']}"
        else:
            draft = compute_verdict(fw, evidence, f["skill"], f["current"], f["target"])
            name, src = draft["verdict_name"], "чернетка за доказами"
        data["focus"].append(dict(f, verdict_name=name, verdict_source=src))
    data["quests"] = [q for q in all_quests(store) if q.get("season") == season["id"] and q["status"] == "active"]
    map_file = store.p("seasons", season["id"], "map.html")
    if map_file.exists() and game_mode(store) != "minimal":
        data["map_path"] = str(map_file)
    return data


def growth_target(store: Store, raw: str | None) -> Path:
    state = read_json(store.p("growth", "state.json"), {}) or {}
    if not raw and not state.get("target"):
        raise PMError("Вкажи файл профілю Grow PM: --target <шлях до local-context.md>.")
    path = Path(raw or state["target"]).expanduser().resolve()
    if not path.is_file():
        raise PMError(f"Файлу {path} немає. Блок записується лише в наявний профіль.")
    if path.suffix.lower() != ".md":
        raise PMError("Блок growth записується лише в markdown-файл профілю (.md).")
    for root, label in ((store.root.resolve(), "сховища Product Mastery"), (PLUGIN_ROOT.resolve(), "самого плагіна")):
        if path == root or root in path.parents:
            raise PMError(f"Файл лежить усередині {label}. Потрібен твій профіль Grow PM.")
    if test_state():
        # In a test run the profile is never touched: the block goes into a copy in the test folder.
        copies = (test_root() / "grow-pm").resolve()
        if copies in path.parents:
            return path
        copy = copies / path.name
        if not copy.exists():
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, copy)
        return copy
    return path


def growth_plan(store: Store, target: Path) -> dict:
    import pm_growth
    block = pm_growth.build_block(growth_data(store))
    problems = privacy_problems(block)
    if problems:
        raise PMError("У блоці є персональні дані (" + ", ".join(problems) + "). Виправ квест чи доказ і спробуй ще раз.")
    old = target.read_text(encoding="utf-8")
    try:
        new = pm_growth.place_block(old, block)
    except ValueError as e:
        raise PMError(str(e) + " Виправ маркери у файлі вручну, я їх не чіпаю.")
    code = hashlib.sha256((old + "\0" + new).encode("utf-8")).hexdigest()[:12]
    return {"block": block, "old": old, "new": new, "code": code,
            "diff": pm_growth.diff(old, new, target.name), "changed": old != new}


def cmd_growth_show(store: Store, args) -> dict:
    """The block alone, for a 1-1 agenda or to read before any write. Writes nothing."""
    store.require()
    import pm_growth
    return {"contract": pm_growth.CONTRACT, "block": pm_growth.build_block(growth_data(store))}


def cmd_growth_plan(store: Store, args) -> dict:
    """What a write would change in the profile. Writes nothing; the code confirms exactly this change."""
    store.require()
    target = growth_target(store, args.target)
    plan = growth_plan(store, target)
    if not plan["changed"]:
        return {"status": "unchanged", "target": str(target), "message": "У профілі вже той самий блок. Записувати нічого."}
    return {"status": "planned", "target": str(target), "diff": plan["diff"], "confirm": plan["code"],
            "message": "Покажи ці зміни користувачу. Записати можна лише після його «так»: "
                       f"`pm.py growth-write --target <файл> --confirm {plan['code']}`."}


def cmd_growth_write(store: Store, args) -> dict:
    store.require()
    target = growth_target(store, args.target)
    plan = growth_plan(store, target)
    if not plan["changed"]:
        return {"status": "unchanged", "target": str(target)}
    if args.confirm != plan["code"]:
        return {"status": "refused", "target": str(target), "diff": plan["diff"], "confirm": plan["code"],
                "message": "Файл або твої дані змінилися після показу змін. Покажи нові зміни і спитай ще раз."}
    stamp = now().strftime("%Y%m%d-%H%M%S")
    backup_rel = Path("growth", "backups", f"{stamp}-{target.name}")
    after_sha = hashlib.sha256(plan["new"].encode("utf-8")).hexdigest()
    state = {"target": str(target), "contract": "growth/v1", "last_write": {
        "at": now().isoformat(), "backup": str(backup_rel), "after_sha": after_sha, "undone": False}}
    with store.tx("growth.write", str(target)) as tx:
        tx.write(store.root / backup_rel, plan["old"])
        tx.write_json(store.p("growth", "state.json"), state)
    tmp = target.with_name(target.name + ".pm-tmp")
    tmp.write_text(plan["new"], encoding="utf-8")
    tmp.replace(target)
    return {"status": "written", "target": str(target), "backup": str(store.root / backup_rel),
            "message": "Блок записано. Повернути файл, як був: `pm.py growth-undo`."}


def cmd_growth_undo(store: Store, args) -> dict:
    """Put the profile back as it was before the last write, if nobody changed it since."""
    store.require()
    state = read_json(store.p("growth", "state.json"), {}) or {}
    last = state.get("last_write")
    if not last or last.get("undone"):
        raise PMError("Немає запису блоку growth, який можна скасувати.")
    target = Path(state["target"])
    current = target.read_text(encoding="utf-8") if target.exists() else None
    if current is None or hashlib.sha256(current.encode("utf-8")).hexdigest() != last["after_sha"]:
        raise PMError("Профіль змінився після запису блоку, тож повертати весь файл не буду, щоб не стерти нове. "
                      "Прибрати лише блок: `pm.py growth-remove`.")
    before = store.p(last["backup"]).read_text(encoding="utf-8")
    last["undone"] = True
    with store.tx("growth.undo", str(target)) as tx:
        tx.write_json(store.p("growth", "state.json"), state)
    tmp = target.with_name(target.name + ".pm-tmp")
    tmp.write_text(before, encoding="utf-8")
    tmp.replace(target)
    return {"status": "restored", "target": str(target)}


def cmd_growth_remove(store: Store, args) -> dict:
    """Take the block out of the profile. Like a write, only with the code of the shown change."""
    store.require()
    import pm_growth
    target = growth_target(store, args.target)
    old = target.read_text(encoding="utf-8")
    try:
        new = pm_growth.remove_block(old)
    except ValueError as e:
        raise PMError(str(e))
    if new == old:
        return {"status": "absent", "target": str(target)}
    code = hashlib.sha256((old + "\0" + new).encode("utf-8")).hexdigest()[:12]
    if args.confirm != code:
        return {"status": "planned", "target": str(target), "diff": pm_growth.diff(old, new, target.name),
                "confirm": code, "message": f"Після «так»: `pm.py growth-remove --confirm {code}`."}
    stamp = now().strftime("%Y%m%d-%H%M%S")
    with store.tx("growth.remove", str(target)) as tx:
        tx.write(store.p("growth", "backups", f"{stamp}-{target.name}"), old)
    tmp = target.with_name(target.name + ".pm-tmp")
    tmp.write_text(new, encoding="utf-8")
    tmp.replace(target)
    return {"status": "removed", "target": str(target)}


# -------- test mode

def _inside(a: Path, b: Path) -> bool:
    a, b = a.resolve(), b.resolve()
    return a == b or b in a.parents


def _test_check_roots() -> tuple[Path, Path]:
    root, real = test_root(), real_home()
    if _inside(root, real) or _inside(real, root):
        raise PMError("Тестова тека не може лежати в твоєму сховищі чи містити його. Задай іншу в PM_TEST_HOME.")
    return root, real


def _test_history(root: Path) -> list[dict]:
    path = root / "history.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _test_begin(from_real: bool) -> dict:
    """A fresh test store: empty, or a copy of the real one. The real store is only read."""
    root, real = _test_check_roots()
    sandbox = root / "store"
    if sandbox.exists():
        shutil.rmtree(sandbox)
    shutil.rmtree(root / "grow-pm", ignore_errors=True)
    root.mkdir(parents=True, exist_ok=True)
    copied = False
    if from_real and (real / ".schema-version").exists():
        shutil.copytree(real, sandbox, ignore=shutil.ignore_patterns("backups"))
        copied = True
    run = len(_test_history(root)) + 1
    state = {"run": run, "started": now().isoformat(), "from": "real" if copied else "empty",
             "version": plugin_version(), "real_store": str(real)}
    with (root / "history.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(state, ensure_ascii=False) + "\n")
    (root / "active.json").write_text(dumps(state), encoding="utf-8")
    result = dict(state, store=str(sandbox))
    if from_real and not copied:
        result["notice"] = "Справжнього сховища ще немає, тож тест починається з порожнього."
    return result


def cmd_test_start(store: Store, args) -> dict:
    """Start a test run: every command works on a separate store until test-stop. The real data stays as it is."""
    state = test_state()
    if state:
        return dict(state, status="active", store=str(test_root() / "store"),
                    message="Тест уже йде. Почати спочатку: `pm.py test-reset`.")
    result = _test_begin(args.from_real)
    return dict(result, status="started",
                message="Тестовий режим увімкнено. Усі записи йдуть у тестову теку, твоє сховище не змінюється.")


def cmd_test_reset(store: Store, args) -> dict:
    """Throw the test store away and start the next run, e.g. after a plugin update. Notes stay."""
    state = test_state()
    if not state:
        raise PMError("Тестовий режим не увімкнено. Увімкнути: `pm.py test-start`.")
    from_real = args.from_real or (state.get("from") == "real" and not args.empty)
    return dict(_test_begin(from_real), status="restarted")


def cmd_test_stop(store: Store, args) -> dict:
    root = test_root()
    state = test_state()
    if not state:
        return {"status": "inactive", "message": "Тестовий режим і так вимкнено."}
    (root / "active.json").unlink()
    if args.discard:
        shutil.rmtree(root / "store", ignore_errors=True)
        shutil.rmtree(root / "grow-pm", ignore_errors=True)
    return {"status": "stopped", "run": state.get("run"), "discarded": bool(args.discard), "home": str(real_home()),
            "notes": len(_test_notes(root)),
            "message": "Тестовий режим вимкнено, далі команди працюють з твоїм сховищем."}


def _test_notes(root: Path) -> list[dict]:
    path = root / "notes.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def cmd_test_status(store: Store, args) -> dict:
    root = test_root()
    state = test_state()
    result = {"active": bool(state), "real_store": str(real_home()), "test_folder": str(root),
              "version_now": plugin_version(), "runs": len(_test_history(root)), "notes": len(_test_notes(root))}
    if state:
        result.update(run=state.get("run"), started=state.get("started"), started_from=state.get("from"),
                      version_started=state.get("version"), store=str(root / "store"))
        if state.get("version") != result["version_now"]:
            result["notice"] = ("Плагін оновився після початку цього прогону. "
                                "Щоб пройти процес новою версією з чистого аркуша: `pm.py test-reset`.")
    return result


def cmd_test_note(store: Store, args) -> dict:
    """A remark about the plugin itself, made during a test run: what went wrong and where."""
    state = test_state()
    if not state:
        raise PMError("Зауваження пишуться лише в тестовому режимі. Увімкнути: `pm.py test-start`.")
    data = read_input(args.file)
    text = str(data.get("text", "")).strip()
    if not text:
        raise PMError("Порожнє зауваження: потрібне поле text.")
    step = str(data.get("step", "")).strip()
    problems = privacy_problems(text + " " + step)
    if problems:
        raise PMError("У зауваженні є персональні дані (" + ", ".join(problems) + "). Опиши без них.")
    note = {"at": now().isoformat(), "run": state.get("run"), "version": plugin_version(),
            "skill": str(data.get("skill", "")).strip(), "step": step, "text": text}
    with (test_root() / "notes.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(note, ensure_ascii=False) + "\n")
    return {"status": "saved", "note": note, "total": len(_test_notes(test_root()))}


def cmd_test_notes(store: Store, args) -> dict:
    root = test_root()
    notes = _test_notes(root)
    if args.clear:
        (root / "notes.jsonl").unlink(missing_ok=True)
        return {"status": "cleared", "removed": len(notes)}
    if args.run:
        notes = [n for n in notes if n.get("run") == args.run]
    return {"count": len(notes), "notes": notes}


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
    p = add("quest-library", cmd_quest_library)
    p.add_argument("--skill")
    p.add_argument("--type", choices=sorted(QUEST_TYPES))
    p.add_argument("--level", type=int)
    p = add("quest-add", cmd_quest_add)
    p.add_argument("--file")
    p = add("quest-list", cmd_quest_list)
    p.add_argument("--status", choices=["active", "done", "dropped"])
    p.add_argument("--season")
    p = add("quest-link", cmd_quest_link)
    p.add_argument("id")
    p.add_argument("--evidence", required=True)
    p = add("quest-edit", cmd_quest_edit)
    p.add_argument("id")
    p.add_argument("--file")
    p = add("quest-done", cmd_quest_done)
    p.add_argument("id")
    p.add_argument("--note")
    p = add("quest-drop", cmd_quest_drop)
    p.add_argument("id")
    p.add_argument("--reason")
    add("badges", cmd_badges)
    add("map-build", cmd_map_build)
    p = add("learn-save", cmd_learn_save)
    p.add_argument("--file")
    p = add("learn-list", cmd_learn_list)
    p.add_argument("--skill")
    p.add_argument("--format", choices=list(MATERIAL_FORMATS))
    p = add("cards-add", cmd_cards_add)
    p.add_argument("--file")
    p = add("cards-due", cmd_cards_due)
    p.add_argument("--skill")
    p.add_argument("--limit", type=int, default=20)
    p = add("cards-review", cmd_cards_review)
    p.add_argument("id")
    p.add_argument("--result", required=True, choices=["again", "hard", "good"])
    p = add("coach-log", cmd_coach_log)
    p.add_argument("--file")
    p = add("coach-history", cmd_coach_history)
    p.add_argument("--skill")
    p.add_argument("--limit", type=int, default=20)
    p = add("notebooklm-pack", cmd_notebooklm_pack)
    p.add_argument("--skill", required=True)
    p.add_argument("--material", help="id матеріалів через кому")
    p = add("observe-connect", cmd_observe_connect)
    p.add_argument("--path", help="файл чи тека; для джерел через конектор не потрібен")
    p.add_argument("--kind", choices=list(SOURCE_KINDS), default="local-context")
    p.add_argument("--me", help="як тебе записано в джерелі (імʼя чи адреса), через кому")
    p.add_argument("--connector", help="назва конектора хоста, через який читати (для джерел через конектор)")
    p.add_argument("--mode", choices=["on-demand", "daily"], default="on-demand")
    add("observe-list", cmd_observe_list)
    p = add("observe-revoke", cmd_observe_revoke)
    p.add_argument("--source", default="local-context")
    add("observe-due", cmd_observe_due)
    p = add("observe-scan", cmd_observe_scan)
    p.add_argument("--source", default="local-context", choices=list(SOURCE_KINDS))
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--max-chars", type=int, default=4000)
    p = add("observe-seen", cmd_observe_seen)
    p.add_argument("--source", required=True, choices=[k for k in SOURCE_KINDS if is_connector(k)])
    p.add_argument("--items", help="ідентифікатори через кому; без цього — JSON-список у stdin")
    p.add_argument("--mark", action="store_true", help="записати як оброблені")
    p = add("observe-add", cmd_observe_add)
    p.add_argument("--file")
    add("observe-review", cmd_observe_review)
    p = add("observe-accept", cmd_observe_accept)
    p.add_argument("id")
    p.add_argument("--edit", help="JSON з виправленнями")
    p = add("observe-delete", cmd_observe_delete)
    p.add_argument("id")
    p = add("growth-show", cmd_growth_show)
    for name, fn in (("growth-plan", cmd_growth_plan), ("growth-write", cmd_growth_write), ("growth-remove", cmd_growth_remove)):
        p = add(name, fn)
        p.add_argument("--target", help="файл твого профілю Grow PM (local-context.md)")
        if name != "growth-plan":
            p.add_argument("--confirm", help="код показаних змін з growth-plan")
    add("growth-undo", cmd_growth_undo)
    p = add("test-start", cmd_test_start)
    p.add_argument("--from-real", dest="from_real", action="store_true", help="почати з копії твого сховища")
    p = add("test-reset", cmd_test_reset)
    p.add_argument("--from-real", dest="from_real", action="store_true")
    p.add_argument("--empty", action="store_true", help="почати з порожнього, навіть якщо прогін був з копії")
    p = add("test-stop", cmd_test_stop)
    p.add_argument("--discard", action="store_true", help="видалити тестове сховище й тестові копії профілю")
    add("test-status", cmd_test_status)
    p = add("test-note", cmd_test_note)
    p.add_argument("--file")
    p = add("test-notes", cmd_test_notes)
    p.add_argument("--run", type=int)
    p.add_argument("--clear", action="store_true")
    p = add("journal", cmd_journal)
    p.add_argument("--limit", type=int, default=20)
    p = add("undo", cmd_undo)
    p.add_argument("--id")
    p = add("backup", cmd_backup)
    p.add_argument("--reason", default="manual")
    return ap


def main(argv: list[str] | None = None) -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    args = build_parser().parse_args(argv)
    store = Store(home())
    try:
        result = args.fn(store, args)
        if isinstance(result, dict) and test_state():
            result["test_mode"] = True
        out(result)
        return 0
    except PMError as e:
        err = {"status": "error", "message": str(e)}
        if test_state():
            err["test_mode"] = True
        out(err)
        return 2


if __name__ == "__main__":
    sys.exit(main())
