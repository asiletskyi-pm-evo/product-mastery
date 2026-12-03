"""Product Mastery: the growth/v1 block for the user's own Grow PM profile.

Pure functions only. pm.py reads the store and the target file and passes them in;
this module builds the block's text and puts it into the file's text. It reads and
writes nothing itself.

The block is a managed region of Grow PM's `generated` namespace with id `growth`:
the text between the markers belongs to this script, and the next write replaces it.
The user's own notes go outside the markers.
"""
from __future__ import annotations

import difflib
import re

CONTRACT = "growth/v1"
BEGIN = "<!-- generated:begin id=growth v=1 -->"
END = "<!-- generated:end id=growth -->"
HEADING = "## Розвиток навичок (Product Mastery)"

_BEGIN_RX = re.compile(r"<!--\s*generated:begin\s+id=growth(?:\s[^>]*)?-->")
_END_RX = re.compile(r"<!--\s*generated:end\s+id=growth\s*-->")

STATUS_NAMES = {
    "confirmed": "підтверджено",
    "insufficient": "бракує доказів",
    "no-data": "реальних випадків ще немає",
}


def _quest_line(q: dict, quest_types: dict, skill_names: dict) -> str:
    parts = [quest_types.get(q["type"], q["type"]), skill_names.get(q["skill"], q["skill"])]
    if q.get("due"):
        parts.append(f"до {q['due']}")
    return f"- «{q['title']}» ({', '.join(parts)})"


def build_block(data: dict) -> str:
    """The block's full text, markers included.

    data: today, version, stage_name, target_stage_name, season (or None), week, weeks_total,
    focus (list with name, current, target, check, verdict_name, verdict_source),
    quests (active quests of the season), quest_types, skill_names, map_path (or None).
    """
    lines = [BEGIN, HEADING, ""]
    lines.append(f"- **Контракт:** {CONTRACT}")
    lines.append(f"- **Станом на:** {data['today']}")
    lines.append(f"- **Джерело:** Product Mastery {data['version']}, власна самооцінка з доказами")
    if data.get("stage_name"):
        stage = data["stage_name"]
        if data.get("target_stage_name") and data["target_stage_name"] != stage:
            stage += f" → {data['target_stage_name']}"
        lines.append(f"- **Щабель:** {stage}")
    season = data.get("season")
    if not season:
        lines.append("- **Сезон:** не почато")
        lines += ["", END]
        return "\n".join(lines) + "\n"
    lines.append(f"- **Сезон:** {season['id']}, {season['start']} — {season['end']}, "
                 f"тиждень {data['week']} з {data['weeks_total']}")
    lines.append("- **Карта прогресу:** " + (data["map_path"] if data.get("map_path") else "ще не зібрано (`pm.py map-build`)"))

    lines += ["", "#### Фокус-навички"]
    for f in data["focus"]:
        c = f["check"]
        lines.append(
            f"- {f['name']}: рівень {f['current']} → {f['target']} · {STATUS_NAMES.get(c['status'], c['status'])}: "
            f"ситуацій {c['situations']} з {data['min_situations']}, джерел {c['sources']} з {data['min_sources']}, "
            f"зовнішніх {c['external_sources']} з {data['min_external']} · висновок: {f['verdict_name']} ({f['verdict_source']})"
        )

    quests = data.get("quests") or []
    lines += ["", "#### Квести в роботі"]
    if quests:
        lines += [_quest_line(q, data["quest_types"], data["skill_names"]) for q in quests]
    else:
        lines.append("- немає")

    lines += ["", "#### Для 1-1"]
    lines += [f"- {item}" for item in one_on_one_points(data)]

    goals = [q for q in quests if q["type"] == "practice"]
    lines += ["", "#### Кандидати в цілі"]
    if goals:
        for q in goals:
            lines.append(f"- «{q['title']}»: результат за критеріями приймання — " + "; ".join(q.get("acceptance") or []))
    else:
        lines.append("- немає: ціль варто ставити з «Практики» на реальній задачі")
    lines += ["", END]
    return "\n".join(lines) + "\n"


def one_on_one_points(data: dict) -> list[str]:
    """Two or three points for the user's own 1-1 agenda: the quest at work, what to confirm, where it is stuck."""
    points = []
    quests = sorted(data.get("quests") or [], key=lambda x: (x.get("due") or "9999", x["title"]))
    overdue = [q for q in quests if q.get("due") and q["due"] < data["today"]]
    if quests:
        q = quests[0]
        late = f", строк минув {q['due']}" if q in overdue else ""
        points.append(f"Квест у роботі: «{q['title']}»{late}")
    for f in data["focus"]:
        if f["check"]["status"] == "insufficient" and f["check"].get("missing"):
            points.append(f"Що підтвердити: {f['name']} — " + "; ".join(f["check"]["missing"]))
            break
    other_late = [q for q in overdue if q is not quests[0]] if quests else []
    no_cases = [f["name"] for f in data["focus"] if f["check"]["status"] == "no-data"]
    if other_late:
        points.append("Де застряг: прострочено «" + "», «".join(q["title"] for q in other_late) + "»")
    elif no_cases:
        points.append("Де застряг: немає реального випадку для " + ", ".join(no_cases))
    return points[:3] or ["Нових пунктів немає"]


def find_region(text: str) -> tuple[int, int] | None:
    """Start and end offsets of the growth region (end includes its marker and newline). Raises on a broken one."""
    begins = list(_BEGIN_RX.finditer(text))
    ends = list(_END_RX.finditer(text))
    if not begins and not ends:
        return None
    if len(begins) != 1 or len(ends) != 1 or ends[0].start() < begins[0].end():
        raise ValueError("Блок growth у файлі пошкоджений: маркери початку й кінця не складаються в одну пару.")
    end = ends[0].end()
    if text[end:end + 1] == "\n":
        end += 1
    return begins[0].start(), end


def place_block(text: str, block: str) -> str:
    """The file's text with the block in place: replaced where it was, otherwise added at the end."""
    region = find_region(text)
    if region:
        start, end = region
        return text[:start] + block + text[end:]
    if text and not text.endswith("\n"):
        text += "\n"
    sep = "\n" if text.strip() else ""
    return text + sep + block


def remove_block(text: str) -> str:
    region = find_region(text)
    if not region:
        return text
    start, end = region
    head = text[:start]
    if head.endswith("\n\n"):
        head = head[:-1]
    return head + text[end:]


def diff(old: str, new: str, name: str) -> str:
    return "".join(difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
                                        fromfile=f"{name} (зараз)", tofile=f"{name} (після запису)", n=1))
