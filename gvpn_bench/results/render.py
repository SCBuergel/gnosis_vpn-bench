"""Render a report as one self-contained HTML page.

The content comes from ``report_model`` (shared with the Markdown
renderer). The page has inline CSS and SVG, no JavaScript and no external
resources, and follows the viewer's light or dark theme.
"""

from __future__ import annotations

from html import escape
from typing import Any

from .charts import HEAT_DARK, HEAT_LIGHT, HTML_THEME, INK_DARK, INK_LIGHT, KEY_DARK, KEY_LIGHT
from .charts import tick as tick
from .collection import Collection, Recording
from .report_model import Block, Chart, Heading, Paragraph, Table, build, fmt, subtitle
from .schema import validate


def _heat_vars(colors: tuple[str, ...], inks: tuple[str, ...], keys: tuple[str, ...]) -> str:
    return "".join(
        f"--{prefix}{level}:{value};"
        for prefix, values in (("h", colors), ("i", inks), ("k", keys))
        for level, value in enumerate(values)
    )


_DARK = (
    "--bg:#0f141c;--card:#161d28;--fg:#e6e9ef;--muted:#98a2b3;"
    "--line:#273142;--accent:#60a5fa;--warn:#f0b46b;--grid:#222b38;"
)
CSS = f"""
:root{{--bg:#f7f8fa;--card:#fff;--fg:#172033;--muted:#667085;--line:#e5e8ee;--accent:#2563eb;--warn:#8a4b0f;--grid:#edf0f3;
{_heat_vars(HEAT_LIGHT, INK_LIGHT, KEY_LIGHT)}}}
@media (prefers-color-scheme: dark){{:root:not([data-theme="light"]){{
{_DARK}{_heat_vars(HEAT_DARK, INK_DARK, KEY_DARK)}color-scheme:dark}}}}
:root[data-theme="dark"]{{{_DARK}{_heat_vars(HEAT_DARK, INK_DARK, KEY_DARK)}color-scheme:dark}}
"""
CSS += """
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 system-ui,sans-serif}
main{max-width:1140px;margin:auto;padding-block:32px;
padding-left:max(16px,env(safe-area-inset-left,0px));padding-right:max(16px,env(safe-area-inset-right,0px))}
h1{font-size:26px;margin:0 0 4px;text-wrap:balance}
h2{font-size:19px;margin:0 0 12px}h3{font-size:15px;margin:22px 0 8px}
section{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:20px;margin:20px 0}
.muted,footer{color:var(--muted)}.warn{color:var(--warn)}
.scroll{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:13px;font-variant-numeric:tabular-nums}
th,td{padding:8px 10px;border-bottom:1px solid var(--grid);text-align:left;vertical-align:top}
th{font-weight:500;color:var(--muted);min-width:5.5em}
td{white-space:nowrap}td.wide{white-space:normal;min-width:18em;overflow-wrap:break-word}
svg{width:100%;height:auto;display:block;margin:8px 0}
svg.overview{max-width:680px;margin-inline:auto}
@media (max-width:600px){section{padding:14px 12px}}
footer{font-size:12px}a{color:var(--accent)}
"""


# Cells up to this many characters never wrap, so a narrow screen scrolls the
# table sideways instead of squeezing columns to a few characters wide.
WRAP_AFTER_CHARS = 40


def _cell(text: str) -> str:
    css = ' class="wide"' if len(text) > WRAP_AFTER_CHARS else ""
    return f"<td{css}>{escape(text)}</td>"


def table(headers: list[str], rows: list[list[Any]]) -> str:
    head = "".join(f"<th>{escape(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(_cell(fmt(v)) for v in row) + "</tr>" for row in rows)
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _block(block: Block) -> str:
    if isinstance(block, Heading):
        anchor = f' id="{escape(block.anchor, quote=True)}"' if block.anchor else ""
        return f"<h{block.level}{anchor}>{escape(block.text)}</h{block.level}>"
    if isinstance(block, Paragraph):
        css = "warn" if block.warn else "muted" if block.muted else ""
        return f'<p class="{css}">{escape(block.text)}</p>'
    if isinstance(block, Table):
        return table(block.headers, block.rows)
    if isinstance(block, Chart):
        return block.draw(HTML_THEME)
    raise TypeError(block)


def body_html(collection: Collection) -> str:
    """Header plus one <section> per top-level section."""
    sections: list[list[str]] = []
    for block in build(collection):
        if isinstance(block, Heading) and block.level == 2:
            sections.append([])
        sections[-1].append(_block(block))
    badge = ""
    if any(not r.result["run"]["reproducible"] for r in collection.recordings):
        badge = ' <span class="warn">· includes historical, non-reproducible data</span>'
    header = f'<h1>{escape(collection.title)}</h1><p class="muted">{escape(subtitle(collection))}{badge}</p>'
    return header + "".join(f"<section>{''.join(parts)}</section>" for parts in sections)


def render_collection(collection: Collection) -> str:
    for recording in collection.recordings:
        validate(recording.result)
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
        f"<title>{escape(collection.title)}</title><style>{CSS}</style></head>"
        f"<body><main>{body_html(collection)}"
        "<footer>Generated by gnosis_vpn-bench from result.json (schema 1.0). "
        "No JavaScript or external resources.</footer></main></body></html>\n"
    )


def default_title(result: dict[str, Any]) -> str:
    return f"{result['provenance']['target']['label']} · {result['provenance']['profile']['name']}"


def render(result: dict[str, Any], name: str | None = None) -> str:
    """A report for a single recording."""
    validate(result)
    recording = Recording(name=name or result["run"]["id"], result=result)
    return render_collection(Collection(title=f"Gnosis VPN: {default_title(result)}", recordings=[recording]))
