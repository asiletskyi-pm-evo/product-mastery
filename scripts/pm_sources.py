"""Product Mastery: facts from more observation sources (stage 0.6).

Pure functions over text the caller has already read. No file access, no network.
- meetings: a transcript or the user's own meeting notes -> only the user's own lines, others are counted;
- feedback-360: an exported 360 (Markdown or CSV) -> anonymous blocks with a role, author lines dropped;
- tracker-csv: an exported task list -> facts about the user's own tasks by month, never other people's tasks;
- connector sources (mail, calendar, meetings, tracker through the host's connectors): rules for the skill,
  since the skill itself fetches through the connector.
Names of other people never leave this module on purpose: known names are replaced, contacts are redacted.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import re
import statistics

from pm_signals import _is_me, frontmatter

# ---------------------------------------------------------------- redaction

EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE = re.compile(r"(?<!\d)\+?\d[\d\s()-]{8,}\d")
MENTION = re.compile(r"(?<![\w.])@[A-Za-zА-Яа-яІіЇїЄєҐґ][\w.-]+")
URL = re.compile(r"https?://\S+")


def redact(text: str, names: list[str] | None = None) -> str:
    """Contacts out, known names of other people replaced with a neutral word."""
    text = EMAIL.sub("[адресу прибрано]", text or "")
    text = PHONE.sub(lambda m: "[телефон прибрано]" if sum(c.isdigit() for c in m.group()) >= 10 else m.group(), text)
    text = MENTION.sub("[згадку прибрано]", text)
    text = URL.sub("[посилання прибрано]", text)
    for stem in _name_stems(names or []):
        text = re.sub(r"(?<![\w])" + re.escape(stem) + r"[\w'’]*", "[учасник]", text)
    return re.sub(r"\[учасник\](?:\s+\[учасник\])+", "[учасник]", text)


def _name_stems(names: list[str]) -> list[str]:
    """Capitalised name words, cut so that Ukrainian case endings still match (Олена -> Олен: Олено, Олені)."""
    stems = set()
    for name in names:
        for word in re.findall(r"[\w'’-]+", name or ""):
            if len(word) < 3 or not word[0].isupper():
                continue
            stems.add(word[:-1] if len(word) > 4 else word)
    return sorted(stems, key=len, reverse=True)


def _clip(lines: list[str], max_chars: int) -> tuple[list[str], bool]:
    out, used = [], 0
    for line in lines:
        if used + len(line) > max_chars:
            return out, True
        out.append(line)
        used += len(line)
    return out, False


def _date_in(text: str) -> str | None:
    m = re.search(r"(20\d\d)-(\d\d)-(\d\d)", text or "")
    if not m:
        return None
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return None


# ---------------------------------------------------------------- meetings

_TIME = r"\(?\[?\d{1,2}:\d{2}(?::\d{2})?\]?\)?"
_NAME = r"[A-ZА-ЯІЇЄҐ][\w'’.-]*(?:\s+[A-ZА-ЯІЇЄҐ][\w'’.-]*){0,3}"
SPEAKER_LINE = re.compile(rf"^\s*(?:{_TIME}\s*[-–]?\s*)?(?:\*\*)?({_NAME})(?:\*\*)?\s*(?:{_TIME})?\s*(?:\*\*)?:(?:\*\*)?\s+(.+)$")
SPEAKER_HEAD = re.compile(rf"^\s*(?:\*\*)?({_NAME})(?:\*\*)?\s+{_TIME}\s*$")
NOT_SPEAKERS = {
    "дата", "тема", "учасники", "присутні", "рішення", "рішення зустрічі", "підсумок", "підсумки", "наступні кроки",
    "домовленості", "порядок денний", "нотатки", "задачі", "питання", "мета", "контекст", "статус", "примітка",
    "date", "title", "topic", "attendees", "participants", "summary", "notes", "agenda", "action items",
    "decisions", "next steps", "todo", "goal", "status", "note",
}


def _speaker_turns(body: str) -> list[tuple[str, str]]:
    turns: list[list[str]] = []
    current = None
    for raw in body.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        if line.lstrip().startswith("#"):
            current = None
            continue
        m = SPEAKER_HEAD.match(line)
        if m and m.group(1).strip().lower() not in NOT_SPEAKERS:
            current = [m.group(1).strip(), ""]
            turns.append(current)
            continue
        m = SPEAKER_LINE.match(line)
        if m and m.group(1).strip().lower() not in NOT_SPEAKERS:
            current = [m.group(1).strip(), m.group(2).strip()]
            turns.append(current)
            continue
        if current is not None:
            current[1] = (current[1] + " " + line.strip()).strip()
    return [(s, t) for s, t in turns if t]


def meeting_facts(text: str, file_name: str, me: list[str], fallback_date: str | None, max_chars: int = 3000) -> dict:
    """One meeting: only the user's own lines (others' lines are counted, never returned) or the user's own notes."""
    fm, body = frontmatter(text)
    turns = _speaker_turns(body)
    speakers = {s for s, _ in turns}
    others = sorted(s for s in speakers if not _is_me(s, me))
    title_raw = str(fm.get("title") or "").strip()
    if not title_raw:
        m = re.search(r"^#\s+(.+)$", body, re.M)
        title_raw = m.group(1).strip() if m else re.sub(r"\.\w+$", "", file_name)
    found = str(fm.get("date"))[:10] if fm.get("date") else (_date_in(file_name) or _date_in(title_raw))
    date, date_from = (found, "meeting") if found else (fallback_date, "file-changed")
    title = redact(title_raw, others)
    if len(turns) < 3 or len(speakers) < 2:
        lines = [redact(l.strip()) for l in body.splitlines() if l.strip() and not l.startswith("# ")]
        kept, cut = _clip(lines, max_chars)
        return {"meeting": title, "date": date, "date_from": date_from, "format": "notes", "notes": kept, "truncated": cut,
                "note": "Власні нотатки користувача: імена інших людей заміни ролями."}
    mine = [t for s, t in turns if _is_me(s, me)]
    words = lambda xs: sum(len(x.split()) for x in xs)
    total_words = words([t for _, t in turns]) or 1
    my_lines, cut = _clip([redact(t, others) for t in mine], max_chars)
    return {
        "meeting": title,
        "date": date,
        "date_from": date_from,
        "format": "transcript",
        "me_found": bool(mine),
        "participants": len(others) + (1 if mine else 0),
        "my_turns": len(mine),
        "others_turns": len(turns) - len(mine),
        "my_talk_share": round(words(mine) / total_words, 2),
        "my_questions": sum(1 for t in mine if t.rstrip().endswith("?")),
        "my_lines": my_lines,
        "truncated": cut,
    }


# ---------------------------------------------------------------- 360

AUTHOR_FIELD = re.compile(r"^\s*[-*]?\s*(?:\*\*)?(автор|від|респондент|імʼя|ім'я|ім’я|пошта|reviewer|author|from|name|email)(?:\*\*)?\s*:\s*(.*)$", re.I)
ROLE_FIELD = re.compile(r"^\s*[-*]?\s*(?:\*\*)?(роль|посада|role)(?:\*\*)?\s*:\s*(.+)$", re.I)
CSV_DROP = re.compile(r"(автор|від кого|імʼя|ім'я|ім’я|прізвище|пошт|e-?mail|name|author|reviewer|timestamp|позначка часу|час)", re.I)
CSV_ROLE = re.compile(r"(роль|посада|role)", re.I)


def feedback_360_md(text: str, fallback_date: str | None) -> dict:
    """Blocks of a Markdown 360: one per section that names a role; author lines dropped, their names redacted."""
    fm, body = frontmatter(text)
    names = [m.group(2) for m in (AUTHOR_FIELD.match(l) for l in body.splitlines()) if m]
    sections: list[list[str]] = [[]]
    for line in body.splitlines():
        if re.match(r"^#{2,6}\s", line):
            sections.append([])
            continue
        if line.startswith("# "):
            continue
        sections[-1].append(line)
    with_role = [s for s in sections if any(ROLE_FIELD.match(l) for l in s)]
    blocks = []
    for lines in with_role:
        role = next((ROLE_FIELD.match(l).group(2).strip() for l in lines if ROLE_FIELD.match(l)), "роль не вказано")
        kept = [redact(l.strip(), names) for l in lines if l.strip() and not AUTHOR_FIELD.match(l) and not ROLE_FIELD.match(l)]
        if kept:
            blocks.append({"role": redact(role, names), "text": kept})
    if not with_role:
        kept = [redact(l.strip(), names) for l in body.splitlines()
                if l.strip() and not l.startswith("# ") and not AUTHOR_FIELD.match(l)]
        blocks = [{"role": "роль не вказано", "text": kept}] if kept else []
    date = str(fm.get("date"))[:10] if fm.get("date") else fallback_date
    return {"date": date, "respondents": len(blocks), "blocks": blocks}


def feedback_360_csv(text: str, fallback_date: str | None) -> dict:
    """One block per row of a form export: name, contact and time columns dropped, the role kept."""
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return {"date": fallback_date, "respondents": 0, "blocks": []}
    head, rows = rows[0], rows[1:]
    drop = {i for i, h in enumerate(head) if CSV_DROP.search(h) and not CSV_ROLE.search(h)}
    role_col = next((i for i, h in enumerate(head) if CSV_ROLE.search(h)), None)
    names = [r[i] for r in rows for i in drop if i < len(r)]
    blocks = []
    for r in rows:
        role = r[role_col].strip() if role_col is not None and role_col < len(r) and r[role_col].strip() else "роль не вказано"
        kept = [f"{head[i].strip()}: {redact(v.strip(), names)}" for i, v in enumerate(r)
                if i not in drop and i != role_col and i < len(head) and v.strip()]
        if kept:
            blocks.append({"role": redact(role, names), "text": kept})
    return {"date": fallback_date, "respondents": len(blocks), "blocks": blocks}


# ---------------------------------------------------------------- tracker export

COLUMNS = {
    "key": ("issue key", "key", "id", "ключ", "номер"),
    "title": ("summary", "title", "name", "назва", "тема", "задача"),
    "assignee": ("assignee", "assigned to", "owner", "виконавець", "відповідальний"),
    "status": ("status", "state", "статус", "стан"),
    "created": ("created", "created at", "створено", "дата створення"),
    "resolved": ("resolved", "resolution date", "completed", "completed at", "done", "closed", "вирішено", "виконано", "закрито", "дата виконання"),
    "due": ("due date", "due", "deadline", "строк", "термін", "дедлайн"),
    "type": ("issue type", "type", "тип", "тип задачі"),
    "sprint": ("sprint", "iteration", "спринт"),
}
DONE = {"done", "closed", "resolved", "complete", "completed", "готово", "виконано", "закрито", "зроблено", "вирішено"}
DATE_FORMATS = ("%Y-%m-%d", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%d.%m.%Y", "%d.%m.%Y %H:%M",
                "%d/%b/%y %I:%M %p", "%d/%b/%y", "%d/%m/%Y", "%m/%d/%Y")


def parse_date(value: str) -> dt.date | None:
    value = (value or "").strip()
    if not value:
        return None
    for cut in (value, value[:19], value[:16], value[:10]):
        for f in DATE_FORMATS:
            try:
                return dt.datetime.strptime(cut, f).date()
            except ValueError:
                continue
    return None


def _columns(head: list[str]) -> dict[str, list[int]]:
    low = [h.strip().lower() for h in head]
    found: dict[str, list[int]] = {}
    for field, aliases in COLUMNS.items():
        idx = [i for i, h in enumerate(low) if h in aliases]
        if idx:
            found[field] = idx if field == "sprint" else idx[:1]
    return found


def tracker_facts(text: str, me: list[str], today: dt.date, window_days: int = 180) -> dict:
    """Facts about the user's own tasks: by month of completion, plus what is open now. Other people's tasks are skipped."""
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        return {"columns_missing": list(COLUMNS), "mine": 0, "items": {}}
    cols = _columns(rows[0])
    missing = [f for f in ("title", "assignee", "status") if f not in cols]
    if missing:
        return {"columns_missing": missing, "mine": 0, "items": {}}

    def cell(row, field):
        return [row[i].strip() for i in cols.get(field, []) if i < len(row) and row[i].strip()]

    since = today - dt.timedelta(days=window_days)
    months: dict[str, dict] = {}
    open_now = {"open": 0, "overdue": 0, "without_due": 0, "oldest_open_days": 0, "overdue_titles": []}
    mine = 0
    for row in rows[1:]:
        assignee = cell(row, "assignee")
        if not assignee or not _is_me(assignee[0], me):
            continue
        mine += 1
        status = (cell(row, "status") or [""])[0].lower()
        created = parse_date((cell(row, "created") or [""])[0])
        resolved = parse_date((cell(row, "resolved") or [""])[0])
        due = parse_date((cell(row, "due") or [""])[0])
        sprints = {s for v in cell(row, "sprint") for s in re.split(r"[,;]\s*", v) if s}
        title = redact((cell(row, "title") or [""])[0])[:140]
        done = status in DONE or (resolved is not None and status == "")
        if done:
            end = resolved or created
            if not end or end < since:
                continue
            m = months.setdefault(end.strftime("%Y-%m"), {"month": end.strftime("%Y-%m"), "done": 0, "with_due": 0,
                                                          "on_time": 0, "late": 0, "carried_over_sprints": 0,
                                                          "_cycle": [], "types": {}, "done_titles": []})
            m["done"] += 1
            if due:
                m["with_due"] += 1
                m["on_time" if end <= due else "late"] += 1
            if len(sprints) > 1:
                m["carried_over_sprints"] += 1
            if created and resolved and resolved >= created:
                m["_cycle"].append((resolved - created).days)
            kind = (cell(row, "type") or ["—"])[0]
            m["types"][kind] = m["types"].get(kind, 0) + 1
            if len(m["done_titles"]) < 8:
                m["done_titles"].append(title)
        else:
            open_now["open"] += 1
            if not due:
                open_now["without_due"] += 1
            elif due < today:
                open_now["overdue"] += 1
                if len(open_now["overdue_titles"]) < 5:
                    open_now["overdue_titles"].append(title)
            if created:
                open_now["oldest_open_days"] = max(open_now["oldest_open_days"], (today - created).days)
    items = {}
    for key, m in sorted(months.items()):
        cycle = m.pop("_cycle")
        m["median_cycle_days"] = round(statistics.median(cycle), 1) if cycle else None
        items[key] = m
    if open_now["open"]:
        items["open"] = dict(open_now, as_of=today.isoformat())
    return {"columns_missing": [], "mine": mine, "items": items}


# ---------------------------------------------------------------- connector sources

CONNECTOR_RULES = {
    "mail-connector": [
        "Читай лише листи, які надіслав сам користувач (папка надісланих), за період від `since`.",
        "Чужі листи у ланцюжку не переказуй: лише тема і те, що написав користувач.",
        "Адреси, імена й підписи інших людей у виписки не потрапляють, лише ролі.",
    ],
    "calendar-connector": [
        "Читай лише події календаря користувача від `since`: назва, тривалість, чи він організатор, скільки учасників.",
        "Список учасників і їхні імена не переказуй: лише кількість.",
        "Описи подій і вкладення не відкривай.",
    ],
    "meetings-connector": [
        "Читай лише зустрічі від `since`, де користувач був учасником.",
        "Бери лише репліки самого користувача і підсумок; репліки інших лише рахуй.",
        "Імена інших учасників заміни ролями.",
    ],
    "tracker-connector": [
        "Читай лише задачі, де користувач виконавець або автор, оновлені від `since`.",
        "Чужі задачі й коментарі інших людей не переказуй.",
        "Рахуй не кількість задач, а складність, залежності, повернення й особистий внесок.",
    ],
}
