"""Render diagnostic reports to JSON and a standalone HTML page."""
from __future__ import annotations

import html
import json
from pathlib import Path

from . import util

ICON = {"ok": "&#10003;", "warn": "!", "error": "&#10007;", "info": "i"}


def to_text(r: dict) -> str:
    lines = [f"== {r.get('platform', '?').upper()} device {r.get('id')} ({r.get('collected_at')}) =="]
    for c in r.get("checks", []):
        lines.append(f"[{c['level'].upper():5}] {c['message']}")
    for section in ("device", "battery", "storage", "memory", "backup"):
        if r.get(section):
            lines.append(f"\n{section.title()}:")
            for k, v in r[section].items():
                if v not in (None, ""):
                    lines.append(f"  {k}: {v}")
    return "\n".join(lines)


def _table(d: dict) -> str:
    rows = "".join(f"<tr><th>{html.escape(str(k))}</th><td>{html.escape(str(v))}</td></tr>"
                   for k, v in d.items() if v not in (None, ""))
    return f"<table>{rows}</table>"


def to_html(r: dict) -> str:
    checks = "".join(f'<li class="{c["level"]}"><span>{ICON.get(c["level"], "")}</span>{html.escape(c["message"])}</li>'
                     for c in r.get("checks", []))
    sections = "".join(f"<section><h2>{s.title()}</h2>{_table(r[s])}</section>"
                       for s in ("device", "battery", "storage", "memory", "backup") if r.get(s))
    title = (r.get("device") or {}).get("DeviceName") or (r.get("device") or {}).get("model") or r.get("id")
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>Diagnostic report - {html.escape(str(title))}</title>
<style>
body{{font:15px/1.5 -apple-system,Segoe UI,sans-serif;max-width:860px;margin:2rem auto;padding:0 1rem;color:#1d1d1f}}
h1{{margin-bottom:0}} .sub{{color:#666;margin-top:.2rem}}
ul{{list-style:none;padding:0}} li{{padding:.45rem .7rem;margin:.3rem 0;border-radius:8px;background:#f4f4f6}}
li span{{display:inline-block;width:1.4rem;font-weight:700}}
li.ok{{background:#e8f6ec}} li.warn{{background:#fff4dc}} li.error{{background:#fde7e7}}
table{{border-collapse:collapse;width:100%}} th,td{{text-align:left;padding:.3rem .5rem;border-bottom:1px solid #eee}}
th{{width:40%;color:#555;font-weight:500}} section{{margin-top:1.5rem}}
@media (prefers-color-scheme:dark){{body{{background:#111;color:#eee}} li{{background:#222}}
li.ok{{background:#16301f}} li.warn{{background:#3a2e10}} li.error{{background:#3a1616}} th{{color:#aaa}} th,td{{border-color:#333}}}}
</style></head><body>
<h1>{html.escape(str(title))}</h1>
<p class="sub">{html.escape(r.get('platform', '').upper())} &middot; {html.escape(str(r.get('id')))} &middot; {html.escape(str(r.get('collected_at')))}</p>
<h2>Health checks</h2><ul>{checks or '<li>No checks</li>'}</ul>{sections}
</body></html>"""


def save(r: dict, dest_dir: str) -> tuple[Path, Path]:
    out = util.ensure_dir(dest_dir)
    stem = f"diagnostic-{r.get('platform')}-{util.safe_name(str(r.get('id')))}-{r.get('collected_at', '').replace(':', '')}"
    jp, hp = out / f"{stem}.json", out / f"{stem}.html"
    jp.write_text(json.dumps(r, indent=2, default=str), encoding="utf-8")
    hp.write_text(to_html(r), encoding="utf-8")
    return jp, hp
