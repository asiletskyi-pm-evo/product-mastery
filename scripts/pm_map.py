"""Progress map: one self-contained HTML page built from the user's local data.

Pure rendering: no reads, no writes, no network. `pm.py map-build` collects the data and stores the file.
The page loads nothing from outside (system fonts only), so opening it sends nothing anywhere.
"""
from __future__ import annotations

import math
from html import escape

TYPE_NAMES = {"practice": "Практика", "exercise": "Вправа", "reflection": "Рефлексія", "knowledge": "Знання"}
SHORT = {"autonomy": "Самостійність", "complexity": "Складність", "expertise": "Експертиза",
         "productivity": "Продуктивність", "collaboration": "Взаємодія", "people": "Розвиток людей",
         "decisions": "Рішення і ризики"}
MODE_NAMES = {"full": "Повна гра", "restrained": "Стримано", "minimal": "Мінімум"}

CSS = """
:root{color-scheme:light;--paper:#f4f6f3;--raised:#fff;--sunken:#e8ece6;--line:#cfd6cd;--control:#7a8681;
--ink:#18211f;--muted:#4f5c58;--accent:#136a63;--on-accent:#fff;--soft:#d5ebe7;--was:#8a6d1f;
--shadow:0 1px 0 rgba(24,33,31,.06),0 2px 6px rgba(24,33,31,.08);--lift:0 2px 0 rgba(24,33,31,.06),0 8px 20px rgba(24,33,31,.12);
--sans:"Golos Text",system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;--mono:ui-monospace,"SFMono-Regular",Menlo,Consolas,monospace}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--paper:#141917;--raised:#1b2220;--sunken:#0f1312;--line:#2f3a36;
--control:#5a6763;--ink:#e6ece9;--muted:#a2b0ab;--accent:#5cc4b8;--on-accent:#08201d;--soft:#173733;--was:#d9b45a;
--shadow:0 1px 0 rgba(0,0,0,.45),0 2px 8px rgba(0,0,0,.5);--lift:0 2px 0 rgba(0,0,0,.5),0 10px 24px rgba(0,0,0,.6)}}
*{box-sizing:border-box;min-width:0}
body{margin:0;background:var(--paper);color:var(--ink);font:15px/23px var(--sans);overflow-x:clip}
main{max-width:1120px;margin:auto;padding:clamp(24px,4vw,48px) max(4vw,16px);display:flex;flex-direction:column;gap:28px}
.brand{display:flex;align-items:center;gap:10px;font:600 12px/16px var(--sans);letter-spacing:.04em;text-transform:uppercase;color:var(--muted)}
h1{font:600 clamp(24px,3.4vw,38px)/1.1 var(--sans);letter-spacing:-.01em;margin:6px 0 8px}
h2{font:600 18px/24px var(--sans);margin:0 0 12px}
p{margin:0}.muted{color:var(--muted)}
.stats{display:flex;flex-wrap:wrap;gap:10px}
.stat{background:var(--raised);border:1px solid var(--line);border-radius:12px;padding:10px 14px;box-shadow:var(--shadow);display:flex;flex-direction:column}
.stat b{font:500 20px/1.3 var(--mono)}.stat small{color:var(--muted);font-size:12px}
.sheet{background:var(--raised);border-radius:16px;padding:18px;box-shadow:var(--shadow)}
.track{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:10px;margin-top:12px}
.lv{position:relative;border:1px solid var(--line);border-radius:10px;padding:10px 10px 12px;background:var(--paper);display:flex;flex-direction:column;gap:4px;min-height:112px}
.lv .n{font:500 13px/18px var(--mono);color:var(--muted)}
.lv .m{font-size:13px;line-height:18px}
.lv .s{margin-top:auto;font:600 12px/16px var(--sans);color:var(--muted)}
.lv.passed{background:var(--accent);color:var(--on-accent);border-color:transparent}
.lv.passed .n,.lv.passed .s{color:var(--on-accent);opacity:.85}
.lv.now{background:var(--soft);border:2px solid var(--accent);box-shadow:var(--lift);transform:translateY(-3px)}
.lv.now .s{color:var(--accent)}
.lv.next{background:var(--sunken);border-style:dashed;border-color:var(--control)}
.miss{margin:10px 0 0;padding-left:18px;color:var(--muted);font-size:14px}
.grid{display:grid;grid-template-columns:minmax(0,1.3fr) minmax(0,1fr);gap:16px;align-items:start}
.q{border-top:1px solid var(--line);padding:10px 0;display:flex;flex-direction:column;gap:2px}
.q:first-of-type{border-top:0}
.chip{display:inline-block;font:600 11px/1 var(--sans);letter-spacing:.04em;text-transform:uppercase;border:1.5px solid currentColor;border-radius:999px;padding:3px 8px;color:var(--accent);margin-right:6px}
.chip.done{background:var(--accent);color:var(--on-accent);border-color:var(--accent)}
.shelf{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px}
.badge{border-radius:12px;padding:10px 12px;border:1px solid var(--line);background:var(--paper);display:flex;flex-direction:column;gap:2px}
.badge.on{background:var(--soft);border-color:var(--accent)}
.badge.off{border-style:dashed;color:var(--muted)}
.badge small{font-size:12px;line-height:16px;color:var(--muted)}
.legend{display:flex;gap:14px;font-size:13px;color:var(--muted);margin-top:8px}
.legend i{display:inline-block;width:14px;height:3px;vertical-align:middle;margin-right:6px}
footer{color:var(--muted);font-size:13px}
@media(max-width:860px){.grid{grid-template-columns:minmax(0,1fr)}.track{grid-template-columns:minmax(0,1fr)}.lv{min-height:0}.lv.now{transform:none}}
"""

MARK = ('<svg viewBox="0 0 64 64" width="30" height="30" aria-hidden="true">'
        '<path d="M10 42V12H19a7 7 0 0 1 0 14H10" fill="none" stroke="currentColor" stroke-width="5.5" stroke-linejoin="round" stroke-linecap="round"/>'
        '<path d="M33 42V12L43.5 30L54 12V42" fill="none" stroke="currentColor" stroke-width="5.5" stroke-linejoin="round" stroke-linecap="round"/>'
        + "".join(f'<rect x="{x}" y="49" width="8" height="5" rx="1.5" style="fill:var(--accent)"/>' for x in (9, 19, 29, 39))
        + '<rect x="49.6" y="49.6" width="6.8" height="3.8" rx="1.2" fill="none" style="stroke:var(--accent)" stroke-width="1.2" stroke-dasharray="2 1.4"/></svg>')


def e(value) -> str:
    return escape(str(value if value is not None else ""))


def _names(fw: dict) -> dict:
    idx = {c["id"]: c for c in fw.get("criteria", [])}
    idx.update({s["id"]: s for s in fw.get("skills", [])})
    return idx


def _stage_name(fw: dict, sid) -> str:
    for s in fw.get("stages", []):
        if s["id"] == sid:
            return s["name"]
    return ""


def _track(item: dict, f: dict) -> str:
    check = f["check"]
    cells = []
    for lv in range(1, 6):
        marker = item.get("markers", {}).get(str(lv), "")
        if lv <= f["current"]:
            cls, state = "passed", "Пройдено"
        elif lv == f["target"]:
            cls = "now"
            if check["status"] == "confirmed":
                state = "Готово до іспиту"
            elif check["status"] == "insufficient":
                state = f"Зараз · {check['situations']} з 2 ситуацій"
            else:
                state = "Зараз · недостатньо даних"
        else:
            cls, state = "next", "Далі"
        cells.append(f'<div class="lv {cls}"><span class="n">{lv}</span><span class="m">{e(marker)}</span><span class="s">{e(state)}</span></div>')
    missing = "".join(f"<li>{e(m)}</li>" for m in check.get("missing", []))
    miss = f'<ul class="miss" aria-label="Чого бракує">{missing}</ul>' if missing and check["status"] != "confirmed" else ""
    return (f'<section class="sheet"><h2>{e(item.get("name", f["skill"]))}</h2>'
            f'<p class="muted">Рівень {f["current"]} → {f["target"]}. Аркуш лягає на доріжку, коли є дві ситуації, два джерела і одне з них зовнішнє.</p>'
            f'<div class="track">{"".join(cells)}</div>{miss}</section>')


def _quests(quests: list[dict], names: dict, full: bool) -> str:
    if not quests:
        return '<section class="sheet"><h2>Квести сезону</h2><p class="muted">Квестів ще немає. Попроси видати «Практику» на реальній задачі.</p></section>'
    rows = []
    order = {"active": 0, "done": 1}
    for q in sorted(quests, key=lambda q: (order.get(q["status"], 2), q.get("due") or "9999")):
        done = q["status"] == "done"
        xp = f" · +{q['xp']} XP за доказ" if full and q["type"] == "practice" else ""
        due = f" · до {e(q['due'])}" if q.get("due") and not done else ""
        rows.append(
            f'<div class="q"><span><span class="chip{" done" if done else ""}">{e(TYPE_NAMES.get(q["type"], q["type"]))}</span>'
            f'<b>{e(q["title"])}</b></span>'
            f'<span class="muted">{e(names.get(q["skill"], {}).get("name", q["skill"]))}{xp}{due} · {"закрито" if done else "у роботі"}</span></div>')
    return f'<section class="sheet"><h2>Квести сезону</h2>{"".join(rows)}</section>'


def _badges(badges: list[dict]) -> str:
    items = []
    for b in badges:
        state = "on" if b["earned"] else "off"
        progress = "" if b["earned"] or b["goal"] == 1 else f" · {b['progress']} з {b['goal']}"
        items.append(f'<div class="badge {state}"><b>{e(b["name"])}</b><small>{e(b["description"])}{progress}</small></div>')
    earned = sum(1 for b in badges if b["earned"])
    return f'<section class="sheet"><h2>Полиця значків · {earned} з {len(badges)}</h2><div class="shelf">{"".join(items)}</div></section>'


def _score(row: dict):
    for key in ("context", "cases", "self"):
        if row.get(key) is not None:
            return row[key]
    return None


def _radar(fw: dict, assessments: list[dict]) -> str:
    criteria = fw.get("criteria", [])
    if not assessments or len(criteria) < 3:
        return ""
    series = []
    for a in assessments:
        scores = {r["id"]: _score(r) for r in a.get("scores", [])}
        series.append((a.get("date", ""), [scores.get(c["id"]) for c in criteria]))
    if all(v is None for _, vals in series for v in vals):
        return ""
    size, cx, cy, rmax = 360, 180, 180, 120
    n = len(criteria)

    def pt(i, r):
        ang = -math.pi / 2 + 2 * math.pi * i / n
        return cx + r * math.cos(ang), cy + r * math.sin(ang)

    rings = "".join(
        f'<polygon points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in (pt(i, rmax * k / 5) for i in range(n)))}" fill="none" style="stroke:var(--line)"/>'
        for k in range(1, 6))
    axes, labels = [], []
    for i, c in enumerate(criteria):
        x, y = pt(i, rmax)
        axes.append(f'<line x1="{cx}" y1="{cy}" x2="{x:.1f}" y2="{y:.1f}" style="stroke:var(--line)"/>')
        lx, ly = pt(i, rmax + 22)
        anchor = "middle" if abs(lx - cx) < 20 else ("start" if lx > cx else "end")
        short = SHORT.get(c["id"]) or c["name"].split(" і ")[0].split(",")[0][:18]
        labels.append(f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="{anchor}" dominant-baseline="middle" font-size="11" style="fill:var(--muted)">{e(short)}</text>')
    polys = []
    styles = [("var(--was)", "6 4"), ("var(--accent)", "")] if len(series) > 1 else [("var(--accent)", "")]
    for (date, vals), (color, dash) in zip(series, styles):
        pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in (pt(i, rmax * (v or 0) / 5) for i, v in enumerate(vals)))
        polys.append(f'<polygon points="{pts}" fill="none" stroke-width="2.5" style="stroke:{color}" stroke-dasharray="{dash}"/>')
    legend = ""
    if len(series) > 1:
        legend = (f'<div class="legend"><span><i style="background:var(--was)"></i>було · {e(series[0][0])}</span>'
                  f'<span><i style="background:var(--accent)"></i>стало · {e(series[-1][0])}</span></div>')
    else:
        legend = f'<div class="legend"><span><i style="background:var(--accent)"></i>діагностика · {e(series[0][0])}</span></div>'
    return (f'<section class="sheet"><h2>Критерії: було і стало</h2>'
            f'<svg viewBox="-70 0 {size + 140} {size}" width="100%" role="img" aria-label="Радар семи критеріїв за діагностикою">'
            f'{rings}{"".join(axes)}{"".join(polys)}{"".join(labels)}</svg>{legend}'
            f'<p class="muted" style="margin-top:8px">Оцінка з кейсів, а де кейсів не було — самооцінка.</p></section>')


def render(data: dict) -> str:
    fw, season, profile = data["framework"], data["season"], data["profile"]
    names = _names(fw)
    full = data["mode"] == "full"
    stage = _stage_name(fw, profile.get("stage"))
    target = _stage_name(fw, profile.get("target_stage"))
    path = f"Шлях від {e(stage)} до {e(target)}. " if stage and target else ""
    stats = []
    if full and data.get("xp") is not None:
        stats.append(f'<div class="stat"><small>XP сезону</small><b>{data["xp"]["xp"]}</b><small>лише за підтверджені докази</small></div>')
    if full and data.get("badges") is not None:
        stats.append(f'<div class="stat"><small>Значки</small><b>{sum(1 for b in data["badges"] if b["earned"])}</b><small>з {len(data["badges"])}</small></div>')
    done = sum(1 for q in data["quests"] if q["status"] == "done")
    stats.append(f'<div class="stat"><small>Квести</small><b>{done}/{len(data["quests"])}</b><small>закрито</small></div>')
    stats.append(f'<div class="stat"><small>Сезонів пройдено</small><b>{data.get("seasons_closed", 0)}</b><small>до цього</small></div>')
    tracks = "".join(_track(names.get(f["skill"], {}), f) for f in data["focus"])
    side = _radar(fw, data.get("assessments") or [])
    if full and data.get("badges"):
        side += _badges(data["badges"])
    return f"""<!doctype html>
<html lang="uk"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Карта прогресу</title><style>{CSS}</style></head>
<body><main>
<header><div class="brand">{MARK}<span>Product Mastery</span></div>
<h1>Карта прогресу · сезон {e(season["id"])}</h1>
<p class="muted">{path}{e(season["start"])} — {e(season["end"])}. Режим: {e(MODE_NAMES.get(data["mode"], data["mode"]))}. Щаблі — орієнтир: що розвивати, обираєш ти.</p></header>
<div class="stats">{"".join(stats)}</div>
{tracks}
<div class="grid">{_quests(data["quests"], names, full)}<div style="display:flex;flex-direction:column;gap:16px">{side}</div></div>
<footer>Складено {e(data["today"])} з даних у твоєму сховищі. Сторінка нічого не завантажує ззовні і нікуди не надсилається.</footer>
</main></body></html>
"""
