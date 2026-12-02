"""Visual summary of a learning material: one self-contained HTML page.

Pure rendering: no reads, no writes, no network. `pm.py learn-save` stores the file.
It reuses the progress map's look (system fonts, paper sheets, light and dark), so it loads nothing from outside.
"""
from __future__ import annotations

from pm_map import CSS as BASE_CSS, MARK, e

CSS = BASE_CSS + """
.idea{font:500 clamp(18px,2.2vw,22px)/1.4 var(--sans);border-left:4px solid var(--accent);padding:4px 0 4px 14px}
.blocks{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:14px}
.blocks .sheet h3{font:600 15px/20px var(--sans);margin:0 0 8px}
.blocks ul,.pit ul{margin:0;padding-left:18px;display:flex;flex-direction:column;gap:4px}
.flow{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:10px;counter-reset:step}
.step{background:var(--raised);border:1px solid var(--line);border-radius:12px;padding:10px 12px;box-shadow:var(--shadow);display:flex;flex-direction:column;gap:2px}
.step .n{font:500 12px/16px var(--mono);color:var(--accent)}
.pit{border:1.5px dashed var(--control);border-radius:16px;padding:16px 18px}
.src li{margin-bottom:4px}.src a{color:var(--accent)}
.next{background:var(--soft);border:1.5px solid var(--accent);border-radius:16px;padding:16px 18px}
@media(max-width:860px){.flow{grid-template-columns:minmax(0,1fr)}}
"""


def _list(items) -> str:
    return "<ul>" + "".join(f"<li>{e(x)}</li>" for x in items or []) + "</ul>"


def render_visual(m: dict) -> str:
    v = m.get("visual") or {}
    parts = []
    if v.get("idea"):
        parts.append(f'<p class="idea">{e(v["idea"])}</p>')
    if v.get("steps"):
        flow = []
        for i, s in enumerate(v["steps"], 1):
            s = s if isinstance(s, dict) else {"title": s}
            flow.append(f'<div class="step"><span class="n">{i:02d}{" →" if i < len(v["steps"]) else ""}</span><b>{e(s.get("title"))}</b>'
                        f'<span class="muted">{e(s.get("note"))}</span></div>')
        parts.append(f'<section><h2>{e(v.get("steps_title") or "Кроки")}</h2><div class="flow">{"".join(flow)}</div></section>')
    if v.get("blocks"):
        cards = "".join(f'<div class="sheet"><h3>{e(b.get("title"))}</h3>{_list(b.get("points"))}</div>' for b in v["blocks"])
        parts.append(f'<section><h2>{e(v.get("blocks_title") or "Головне")}</h2><div class="blocks">{cards}</div></section>')
    if v.get("pitfalls"):
        parts.append(f'<section class="pit"><h2>Типові помилки</h2>{_list(v["pitfalls"])}</section>')
    if m.get("next_practice"):
        parts.append(f'<section class="next"><h2>Далі на практиці</h2><p>{e(m["next_practice"])}</p></section>')
    if m.get("sources"):
        items = []
        for s in m["sources"]:
            title = e(s["title"])
            if s.get("url"):
                title = f'<a href="{e(s["url"])}" rel="noreferrer noopener">{title}</a>'
            who = f'{e(s["author"])}. ' if s.get("author") else ""
            mark = "" if s.get("verified") else ' <span class="muted">(перевір перед використанням)</span>'
            items.append(f"<li>{who}{title}{mark}</li>")
        parts.append(f'<section class="src"><h2>Джерела</h2><ul>{"".join(items)}</ul></section>')
    return f"""<!doctype html>
<html lang="uk"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(m.get("title"))}</title><style>{CSS}</style></head>
<body><main>
<header><div class="brand">{MARK}<span>Product Mastery · навчання</span></div>
<h1>{e(m.get("title"))}</h1><p class="muted">{e(m.get("skill_name"))} · візуальний конспект · {e(m.get("created"))}</p></header>
{"".join(parts)}
<footer>Конспект лише у твоєму сховищі. Він готує до «Практики»: рівень відкриває тільки реальний випадок з роботи.</footer>
</main></body></html>
"""
