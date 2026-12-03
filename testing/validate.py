#!/usr/bin/env python3
"""Перевірки репозиторію Product Mastery. Запуск: python3 testing/validate.py

1. Версія однакова в маніфестах, README і CHANGELOG.
2. Скіли: frontmatter, назва = тека, опис до 400 символів, розділ «## Routing», посилання на протоколи існують.
3. Модель навичок: унікальні ідентифікатори, напрями, ознаки для рівнів 1–5, правила.
   Квести і значки: шаблони посилаються на наявні навички, «Практика» є для кожної навички, XP лише в «Практики».
4. Приватність: жодних адрес пошти, телефонів, внутрішніх адрес і заборонених слів у текстах репозиторію.
   Заборонені слова (назви компаній тощо) задає сам власник: змінна PM_PRIVACY_TERMS (через кому)
   або локальний файл .privacy-terms, який не комітиться. Сам список у репозиторії не лежить.
5. Самоперевірка сканера: підкинутий «витік» має бути знайдений, інакше сканер зламаний.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
errors: list[str] = []


def err(msg: str) -> None:
    errors.append(msg)


# ---------------------------------------------------------------- 1. versions

def check_versions() -> str:
    found = {}
    for rel in (".claude-plugin/plugin.json", ".codex-plugin/plugin.json"):
        found[rel] = json.loads((ROOT / rel).read_text(encoding="utf-8"))["version"]
    mk = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
    entry = [p for p in mk["plugins"] if p["name"] == "product-mastery"]
    if not entry:
        err("marketplace.json: немає запису product-mastery")
    else:
        found[".claude-plugin/marketplace.json"] = entry[0]["version"]
    m = re.search(r"\*\*Версія (\d+\.\d+\.\d+)\*\*", (ROOT / "README.md").read_text(encoding="utf-8"))
    found["README.md"] = m.group(1) if m else None
    m = re.search(r"^## \[(\d+\.\d+\.\d+)\]", (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), re.M)
    found["CHANGELOG.md"] = m.group(1) if m else None
    versions = set(found.values())
    if len(versions) != 1 or None in versions:
        err("Версії розходяться: " + ", ".join(f"{k}={v}" for k, v in found.items()))
    for rel in (".claude-plugin/plugin.json", ".codex-plugin/plugin.json"):
        if json.loads((ROOT / rel).read_text(encoding="utf-8"))["name"] != "product-mastery":
            err(f"{rel}: назва плагіна має бути product-mastery")
    return next(iter(versions)) if len(versions) == 1 else "?"


# ---------------------------------------------------------------- 2. skills

def frontmatter(text: str) -> dict:
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not m:
        return {}
    out = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def check_skills() -> int:
    skills = sorted((ROOT / "skills").glob("*/SKILL.md"))
    if not skills:
        err("Немає жодного скіла")
    for path in skills:
        text = path.read_text(encoding="utf-8")
        fm = frontmatter(text)
        folder = path.parent.name
        if fm.get("name") != folder:
            err(f"{path.relative_to(ROOT)}: name «{fm.get('name')}» не збігається з текою «{folder}»")
        desc = fm.get("description", "")
        if not desc:
            err(f"{path.relative_to(ROOT)}: порожній description")
        elif len(desc) > 400:
            err(f"{path.relative_to(ROOT)}: description довший за 400 символів ({len(desc)})")
        if "\n## Routing" not in text:
            err(f"{path.relative_to(ROOT)}: немає розділу «## Routing»")
        for ref in set(re.findall(r"`references/([\w.-]+\.md)`", text)):
            if not (ROOT / "references" / ref).exists() and not (path.parent / "references" / ref).exists():
                err(f"{path.relative_to(ROOT)}: посилання на неіснуючий протокол references/{ref}")
        for cmd in set(re.findall(r"pm\.py ([a-z-]+)", text)):
            if cmd not in PM_COMMANDS:
                err(f"{path.relative_to(ROOT)}: невідома команда pm.py {cmd}")
    return len(skills)


def pm_commands() -> set[str]:
    sys.path.insert(0, str(ROOT / "scripts"))
    import pm  # noqa: E402
    parser = pm.build_parser()
    sub = [a for a in parser._actions if a.__class__.__name__ == "_SubParsersAction"][0]
    return set(sub.choices)


# ---------------------------------------------------------------- 3. framework

def check_framework() -> None:
    fw = json.loads((ROOT / "data/default-framework.json").read_text(encoding="utf-8"))
    ids = [c["id"] for c in fw["criteria"]] + [s["id"] for s in fw["skills"]]
    if len(ids) != len(set(ids)):
        err("framework: повторювані ідентифікатори")
    if len(fw["criteria"]) != 7:
        err(f"framework: має бути 7 критеріїв, є {len(fw['criteria'])}")
    areas = {a["id"] for a in fw["areas"]}
    for item in fw["criteria"] + fw["skills"]:
        if item.get("area") and item["area"] not in areas:
            err(f"framework: {item['id']} має невідомий напрям {item['area']}")
        if sorted(item.get("markers", {})) != ["1", "2", "3", "4", "5"]:
            err(f"framework: {item['id']} — потрібні ознаки для рівнів 1–5")
    if [lv["level"] for lv in fw["levels"]] != [1, 2, 3, 4, 5]:
        err("framework: рівні мають бути 1–5")
    for key in ("min_situations", "min_sources", "min_external", "focus_min", "focus_max",
                "xp_per_confirmed_evidence", "xp_per_confirmed_level", "season_months", "quests_active_max"):
        if key not in fw["rules"]:
            err(f"framework: у rules бракує {key}")
    kinds = {k["id"]: k for k in fw["evidence_kinds"]}
    if any(kinds[k]["external"] for k in ("self", "exercise", "artifact")):
        err("framework: самооцінка, вправа і власний артефакт не можуть бути зовнішніми")


def check_quests_and_badges() -> None:
    fw = json.loads((ROOT / "data/default-framework.json").read_text(encoding="utf-8"))
    skills = {x["id"] for x in fw["skills"]} | {c["id"] for c in fw["criteria"]} | {"*"}
    lib = json.loads((ROOT / "data/quest-library.json").read_text(encoding="utf-8"))
    types = {t["id"] for t in lib["types"]}
    if types != {"practice", "exercise", "reflection", "knowledge"}:
        err("quest-library: типи квестів мають бути practice, exercise, reflection, knowledge")
    ids = [t["id"] for t in lib["templates"]]
    if len(ids) != len(set(ids)):
        err("quest-library: повторювані ідентифікатори шаблонів")
    for t in lib["templates"]:
        where = f"quest-library: {t['id']}"
        if t["skill"] not in skills:
            err(f"{where}: невідома навичка {t['skill']}")
        if t["type"] not in types:
            err(f"{where}: невідомий тип {t['type']}")
        if not t.get("acceptance"):
            err(f"{where}: немає критеріїв приймання")
        lo, hi = t["levels"]
        if not 1 <= lo <= hi <= 5:
            err(f"{where}: рівні мають бути в межах 1–5")
        if t["type"] == "practice" and not 80 <= t.get("xp", 0) <= 150:
            err(f"{where}: XP «Практики» — від 80 до 150")
        if t["type"] != "practice" and t.get("xp"):
            err(f"{where}: XP дає лише «Практика»")
    covered = {t["skill"] for t in lib["templates"] if t["type"] == "practice"}
    for sk in sorted({x["id"] for x in fw["skills"]} - covered):
        err(f"quest-library: немає «Практики» для навички {sk}")
    rules = {"confirmed_evidence", "practice_done", "reflection_done", "max_contexts", "weeks_with_records",
             "levels_confirmed", "verdicts_set"}
    badges = json.loads((ROOT / "data/badges.json").read_text(encoding="utf-8"))["badges"]
    for b in badges:
        if b["rule"] not in rules:
            err(f"badges: {b['id']} має невідоме правило {b['rule']}")
        if int(b["goal"]) < 1:
            err(f"badges: {b['id']} — ціль має бути від 1")


# ---------------------------------------------------------------- 4. privacy

TEXT_SUFFIXES = {".md", ".json", ".py", ".yml", ".yaml", ".txt", ".html", ".css", ".js", ".sh"}
SKIP_DIRS = {".git", "__pycache__"}
GENERATED = ("evals/results",)  # local eval reports, ignored by git
ALLOWED_HOSTS = {"github.com", "keepachangelog.com", "semver.org", "claude.ai", "claude.com", "www.w3.org"}
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE = re.compile(r"(?<![\w.])\+?\d[\d\s()-]{8,}\d(?![\w.])")
URL = re.compile(r"https?://([^/\s)\"'>]+)")
INTERNAL = re.compile(r"\b[\w-]+\.(atlassian\.net|slack\.com|internal|corp|local)\b", re.I)


def privacy_terms() -> list[str]:
    terms = [t.strip() for t in os.environ.get("PM_PRIVACY_TERMS", "").split(",") if t.strip()]
    local = ROOT / ".privacy-terms"
    if local.exists():
        terms += [t.strip() for t in local.read_text(encoding="utf-8").splitlines() if t.strip() and not t.startswith("#")]
    return terms


def scan_text(text: str, terms: list[str]) -> list[str]:
    found = []
    for m in EMAIL.finditer(text):
        found.append(f"адреса пошти «{m.group()}»")
    for m in PHONE.finditer(text):
        if sum(ch.isdigit() for ch in m.group()) >= 10:
            found.append(f"схоже на телефон «{m.group().strip()}»")
    for m in URL.finditer(text):
        host = m.group(1).lower().split(":")[0]
        if host not in ALLOWED_HOSTS and not host.endswith(".github.com"):
            found.append(f"зовнішня адреса «{host}»")
    for m in INTERNAL.finditer(text):
        found.append(f"внутрішня адреса «{m.group()}»")
    low = text.lower()
    for t in terms:
        if re.search(r"(?<!\w)" + re.escape(t.lower()) + r"(?!\w)", low):
            found.append(f"заборонене слово «{t}»")
    return found


def check_privacy() -> int:
    terms = privacy_terms()
    count = 0
    for path in ROOT.rglob("*"):
        if not path.is_file() or any(p in SKIP_DIRS for p in path.parts) or path.name == ".privacy-terms":
            continue
        if path.relative_to(ROOT).as_posix().startswith(GENERATED):
            continue
        if path.suffix not in TEXT_SUFFIXES:
            continue
        if path.name == "validate.py":
            continue  # this file names the patterns it looks for
        count += 1
        text = path.read_text(encoding="utf-8", errors="replace")
        if path.suffix == ".svg":
            continue
        for problem in scan_text(text, terms):
            err(f"приватність: {path.relative_to(ROOT)}: {problem}")
    return count


def self_test() -> None:
    seeded = "Пишіть на someone@example.org або +380 44 000 00 00, сторінка https://intra.example.atlassian.net/x"
    hits = scan_text(seeded, ["Секретна Компанія"])
    if len(hits) < 3:
        err("самоперевірка: сканер приватності не знайшов підкинутий витік — сканер зламаний")
    if not scan_text("ми з Секретна Компанія", ["Секретна Компанія"]):
        err("самоперевірка: сканер не знаходить заборонене слово")
    if scan_text("Запуск 2026-11-27, конверсія +12%", []):
        err("самоперевірка: сканер помилково реагує на дату")


# ---------------------------------------------------------------- main

PM_COMMANDS = pm_commands()

if __name__ == "__main__":
    version = check_versions()
    n_skills = check_skills()
    check_framework()
    check_quests_and_badges()
    n_files = check_privacy()
    self_test()
    terms_note = "зі списком заборонених слів" if privacy_terms() else "без списку заборонених слів (PM_PRIVACY_TERMS або .privacy-terms)"
    if errors:
        print(f"ЧЕРВОНО: {len(errors)} проблем")
        for e in errors:
            print(" -", e)
        sys.exit(1)
    print(f"ЗЕЛЕНО: версія {version}, скілів {n_skills}, перевірено файлів на приватність {n_files} {terms_note}")
