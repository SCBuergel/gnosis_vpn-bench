"""SVG charts for reports, in two flavours.

* ``HTML_THEME`` uses the page's CSS custom properties, so inline charts
  follow the viewer's light/dark theme.
* ``FILE_THEME`` uses fixed colours on a light panel, for standalone SVG
  files. GitHub shows those as images and strips CSS, so they must carry
  their own background to stay readable on both of its themes.

Gaps (``None``) break a line; they are never drawn as zero.
"""

from __future__ import annotations

import math
import statistics
import subprocess
import textwrap
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from html import escape
from typing import Any

from .collection import Series

SERIES_COLORS = ("#2563eb", "#ea580c", "#059669", "#9333ea", "#ca8a04", "#db2777", "#0891b2")
FONT_SIZE = 26
LINE_STYLES = ("", "12 6", "3 5", "12 5 3 5")
MARKERS = ("circle", "square", "triangle", "diamond", "cross", "plus")


@dataclass(frozen=True)
class PngChart:
    """Scannable vector source, converted to a metadata-free PNG only when written."""

    source: str


def rasterize(chart: PngChart) -> bytes:
    """Render at 3× logical resolution without adding Python plotting dependencies."""
    try:
        result = subprocess.run(
            ["rsvg-convert", "--format=png", "--zoom=3"],
            input=chart.source.encode(),
            capture_output=True,
            timeout=60,
            check=False,
        )
    except FileNotFoundError as error:
        raise RuntimeError("PNG publication requires rsvg-convert (librsvg2-bin)") from error
    if result.returncode or not result.stdout.startswith(b"\x89PNG\r\n\x1a\n"):
        raise RuntimeError("PNG chart rendering failed")
    return result.stdout


@dataclass(frozen=True)
class Theme:
    panel: str | None  # background rect fill; None = transparent
    surface: str  # fill for hollow markers
    text: str
    grid: str
    strong: str
    warn: str
    # Overview colours: 0 Mbit/s, eight classes from slow to fast, no sample, rung not measured.
    heat: tuple[str, ...]
    ink: tuple[str, ...]  # per ``heat`` colour, the see-through ink for text over data
    key: tuple[str, ...]  # per ``heat`` colour, the strong ink for the key's labels


HTML_THEME = Theme(
    panel=None,
    surface="var(--card)",
    text="var(--muted)",
    grid="var(--grid)",
    strong="var(--fg)",
    warn="var(--warn)",
    heat=tuple(f"var(--h{level})" for level in range(11)),
    ink=tuple(f"var(--i{level})" for level in range(11)),
    key=tuple(f"var(--k{level})" for level in range(11)),
)
# Slow to fast runs yellow, green, blue, navy (dark theme: the reverse, so slow stays near the page colour).
# A stall at 0 Mbit/s is a muted terracotta; "no sample" and "not measured" are two neutrals far from the lowest class.
_RAMP = ("#edf8b1", "#c7e9b4", "#7fcdbb", "#41b6c4", "#1d91c0", "#225ea8", "#253494", "#081d58")
HEAT_LIGHT = ("#d08c7e", *_RAMP, "#8b93a1", "#ead9c3")
HEAT_DARK = ("#b3695c", *reversed(_RAMP), "#5b6473", "#3d3327")
NO_SAMPLE, NOT_MEASURED = 9, 10


def _luminance(rgb: tuple[int, ...]) -> float:
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in (v / 255 for v in rgb)]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast_ink(colour: str, dark: float = 0.42, light: float = 0.5) -> str:
    """``colour`` shaded or tinted about half way, whichever contrasts more: still that colour, but legible on it."""
    rgb = (int(colour[1:3], 16), int(colour[3:5], 16), int(colour[5:7], 16))
    best = ("", 0.0)
    for target, share in (((8, 12, 28), dark), ((255, 255, 255), light)):
        mixed = tuple(round(c * (1 - share) + t * share) for c, t in zip(rgb, target, strict=True))
        low, high = sorted((_luminance(rgb), _luminance(mixed)))
        ratio = (high + 0.05) / (low + 0.05)
        if ratio > best[1]:
            best = ("#{:02x}{:02x}{:02x}".format(*mixed), ratio)
    return best[0]


INK_LIGHT = tuple(contrast_ink(colour) for colour in HEAT_LIGHT)
INK_DARK = tuple(contrast_ink(colour) for colour in HEAT_DARK)
# The key's labels lie on flat colour and hide no data, so they get a strong ink.
KEY_LIGHT = tuple(contrast_ink(colour, 0.8, 0.86) for colour in HEAT_LIGHT)
KEY_DARK = tuple(contrast_ink(colour, 0.8, 0.86) for colour in HEAT_DARK)
FILE_THEME = Theme(
    panel="#ffffff",
    surface="#ffffff",
    text="#4b5563",
    grid="#e5e7eb",
    strong="#111827",
    warn="#9a3412",
    heat=HEAT_LIGHT,
    ink=INK_LIGHT,
    key=KEY_LIGHT,
)


def tick(value: float) -> str:
    """Axis label: whole numbers from 100 up, three significant digits below."""
    return f"{value:,.0f}" if abs(value) >= 100 else f"{value:.3g}"


def nice_scale(peak: float, ticks: int = 4) -> tuple[float, float]:
    """Return a readable major-tick step and the first major tick strictly above peak."""
    if peak <= 0:
        return 1.0, 0.25
    raw = peak / ticks
    magnitude = 10 ** math.floor(math.log10(raw))
    step = next(m * magnitude for m in (1, 2, 2.5, 5, 10) if m * magnitude >= raw)
    return step * (math.floor(peak / step) + 1), step


def color(index: int) -> str:
    return SERIES_COLORS[index % len(SERIES_COLORS)]


def _open(width: int, height: int, label: str, theme: Theme) -> list[str]:
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
        f'width="{width}" height="{height}" role="img" aria-label="{escape(label)}" '
        f'font-family="DejaVu Sans, sans-serif" font-size="{FONT_SIZE}">'
    ]
    if theme.panel:
        parts.append(f'<rect width="{width}" height="{height}" rx="8" fill="{theme.panel}"/>')
    return parts


def _style(index: int, count: int) -> tuple[str, str]:
    if count <= 5:
        return "", "circle"
    return LINE_STYLES[index % len(LINE_STYLES)], MARKERS[index % len(MARKERS)]


def _marker(x: float, y: float, shape: str, stroke: str, fill: str, radius: float = 6) -> str:
    attrs = f'fill="{fill}" stroke="{stroke}" stroke-width="2"'
    if shape == "circle":
        return f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{radius}" {attrs}/>'
    if shape == "square":
        return f'<rect x="{x - radius:.1f}" y="{y - radius:.1f}" width="{2 * radius}" height="{2 * radius}" {attrs}/>'
    if shape in ("triangle", "diamond"):
        points = [(x, y - radius), (x + radius, y + radius), (x - radius, y + radius)]
        if shape == "diamond":
            points = [(x, y - radius), (x + radius, y), (x, y + radius), (x - radius, y)]
        coords = " ".join(f"{a:.1f},{b:.1f}" for a, b in points)
        return f'<polygon points="{coords}" {attrs}/>'
    if shape == "cross":
        path = (
            f"M{x - radius:.1f},{y - radius:.1f} l{2 * radius},{2 * radius} "
            f"M{x - radius:.1f},{y + radius:.1f} l{2 * radius},{-2 * radius}"
        )
    else:
        path = f"M{x - radius:.1f},{y:.1f} h{2 * radius} M{x:.1f},{y - radius:.1f} v{2 * radius}"
    return f'<path d="{path}" {attrs}/>'


def _legend(
    parts: list[str],
    names: Sequence[str],
    x: float,
    y: float,
    right: float,
    theme: Theme,
    styles: Sequence[tuple[str, str, str]] | None = None,
) -> float:
    """Lay out bounded rows and reserve their height above the plotting area."""
    offset = x
    row_height = 42
    row_lines = 1
    sample_width = 64
    char_width = FONT_SIZE * 0.7
    available = right - x
    max_chars = max(1, int((available - sample_width - 16) / char_width))
    for index, name in enumerate(names):
        labels = textwrap.wrap(name, width=max_chars, break_on_hyphens=False) or [""]
        item_width = sample_width + max(map(len, labels)) * char_width + 16
        if offset > x and offset + item_width > right:
            offset = x
            y += row_height * row_lines
            row_lines = 1
        if styles is None:
            dash, shape = _style(index, len(names))
            stroke = color(index)
        else:
            stroke, dash, shape = styles[index]
        parts.append(f'<g class="legend-entry" data-series="{index}">')
        parts.append(
            f'<path d="M{offset:.1f},{y - 9:.1f} h48" fill="none" stroke="{stroke}" '
            f'stroke-width="3" stroke-dasharray="{dash}"/>'
        )
        parts.append(_marker(offset + 24, y - 9, shape, stroke, stroke))
        for line, label in enumerate(labels):
            parts.append(
                f'<text x="{offset + sample_width:.1f}" y="{y + line * row_height:.1f}" '
                f'fill="{theme.strong}">{escape(label)}</text>'
            )
        parts.append("</g>")
        row_lines = max(row_lines, len(labels))
        offset += item_width
    return y + row_height * row_lines


OVERVIEW_WIDTH = 340  # viewBox units: about one CSS pixel each on a phone
OVERVIEW_PLOT_HEIGHT = {1: 330, 2: 230, 3: 150, 4: 118}  # by number of panel columns
TITLE_SIZE, SMALL_SIZE, VALUE_SIZE = 11, 9.5, 10


def _columns(count: int) -> int:
    """Panel columns: up to twelve series fit one phone screen in a 3 by 4 grid."""
    if count <= 1:
        return 1
    if count <= 4:
        return 2
    return 3 if count <= 12 else 4


HEAT_STEPS = 8  # colour classes above zero; index 0 of a theme's ``heat`` is "0 Mbit/s"
Column = tuple[float, list[float | None]]  # one client: mean Mbit/s and its rate per time interval


def _run_columns(rung: dict[str, Any], rows: int, bin_s: float) -> list[Column]:
    """One column per client of a measured rung, fastest first.

    A client without samples gets its rung rate in every interval, or no
    interval at all when it moved no data. Older recordings without usable
    client rates show the even share of the total.
    """
    clients = int(rung["rung"])
    per_client = rung.get("per_client") or []
    rates = [float(c.get("mbps") or 0.0) for c in per_client]
    if len(rates) != clients or not math.isclose(math.fsum(rates), rung["total_mbps"], rel_tol=0.02):
        share = rung["total_mbps"] / clients
        return [(share, [share] * rows)] * clients
    columns: list[Column] = []
    for client, rate in zip(per_client, rates, strict=True):
        series = client.get("timeseries") or {}
        sums = [0.0] * rows
        counts = [0] * rows
        for t, value in zip(series.get("t_s") or [], series.get("mbps") or [], strict=False):
            row = int(t // bin_s)
            if value is not None and 0 <= row < rows:
                sums[row] += value
                counts[row] += 1
        if any(counts):
            columns.append((rate, [sums[i] / counts[i] if counts[i] else None for i in range(rows)]))
        else:
            columns.append((rate, [rate if rate else None] * rows))
    return sorted(columns, key=lambda column: column[0], reverse=True)


def _client_columns(series: Series, clients: int, rows: int, bin_s: float) -> list[Column]:
    """The columns of one rung; with repetitions, the mean by rank and interval."""
    runs = [
        _run_columns(rung, rows, bin_s)
        for recording in series.recordings
        for rung in recording.rungs()
        if int(rung["rung"]) == clients and rung["total_mbps"] is not None
    ]
    merged: list[Column] = []
    for rank in zip(*runs, strict=True):
        cells: list[float | None] = []
        for row in range(rows):
            values = [cells_of_run[row] for _, cells_of_run in rank if cells_of_run[row] is not None]
            cells.append(statistics.fmean(values) if values else None)
        merged.append((statistics.fmean(rate for rate, _ in rank), cells))
    return merged


def _heat_top(value: float) -> float:
    """Upper end of the colour scale: a round number that divides into eight classes."""
    if value <= 0:
        return 8.0
    magnitude = 10 ** math.floor(math.log10(value))
    return next(m * magnitude for m in (1.6, 2.4, 3.2, 4, 4.8, 6.4, 8, 12, 16) if m * magnitude >= value)


def _key(parts: list[str], items: list[tuple[str, str]], y: float, theme: Theme) -> float:
    """One line of chart key, wrapped at the image edge; returns the last baseline."""
    x = 0.0
    for sample, text in items:
        item_width = 14 + len(text) * SMALL_SIZE * 0.56 + 10
        if x and x + item_width > OVERVIEW_WIDTH:
            x = 0.0
            y += 13
        parts.append(f'<g class="key" transform="translate({x:.1f},{y:.1f})">{sample}')
        parts.append(f'<text x="14" font-size="{SMALL_SIZE}" fill="{theme.text}">{escape(text)}</text></g>')
        x += item_width
    return y


def overview_chart(series: list[Series], theme: Theme) -> str:
    """Download speed of every client over time: a grid of heat maps, one per series.

    The panels share axes and colour scale and fill the image, so up to
    twelve series fit one phone screen (the user asked for that on
    2026-11-25). In a panel, a rung with n clients is a block of n columns,
    fastest client first, with one empty column between rungs. Time runs
    down a column; each cell's colour is that client's mean Mbit/s in that
    interval. A cell without a sample and a rung nobody measured each have
    their own colour; neither is the colour of 0 Mbit/s.

    Every label lies on the data and hides none of it: inside the letters
    the same cells are drawn again, each colour shaded or tinted about half
    way. So the cells keep their colour through the letters, and the letters
    stand out by lightness alone, which is why they are large and bold.
    """
    width = OVERVIEW_WIDTH
    cols = _columns(len(series))
    plot_height = OVERVIEW_PLOT_HEIGHT[cols]
    gap = 2.0  # between panels; inside a panel the only gaps are the empty columns between rungs
    panel_width = (width - gap * (cols - 1)) / cols
    points = [s.points() for s in series]
    all_points = [p for pts in points for p in pts]
    rungs = {p.clients for p in all_points} | {r for s in series for r, _ in s.missing_rungs()} or {1}
    xs = list(range(min(rungs), max(rungs) + 1))
    pitch = panel_width / (sum(xs) + len(xs) - 1)  # one client's column; one empty column between rungs
    starts = {clients: (sum(xs[:i]) + i) * pitch for i, clients in enumerate(xs)}
    deadlines = [float(r.result["concurrent"]["spec"]["deadline_s"]) for s in series for r in s.recordings if r.rungs()]
    deadline = max(deadlines, default=90.0)
    bin_s = 1.0 if cols == 1 else 3.0
    rows = max(1, math.ceil(deadline / bin_s))
    row_px = plot_height / rows
    columns = [
        {p.clients: _client_columns(s, p.clients, rows, bin_s) for p in pts}
        for s, pts in zip(series, points, strict=True)
    ]
    cells = sorted(
        value
        for by_rung in columns
        for group in by_rung.values()
        for _, column in group
        for value in column
        if value is not None
    )
    # The scale ends near the 98th percentile, so a few bursts do not flatten everything else.
    top_value = _heat_top(cells[min(len(cells) - 1, int(len(cells) * 0.98))] if cells else 0.0)

    def heat(value: float) -> int:
        return 0 if value <= 0 else 1 + min(HEAT_STEPS - 1, int(value / top_value * HEAT_STEPS))

    # Names share one size: as large as lets the longest single word of any name fit a panel.
    note_chars = max(6, int((panel_width - 6) / ((SMALL_SIZE + 0.5) * 0.66)))
    shown = [s.label if cols == 1 else s.label.partition(" · ")[0] for s in series]
    longest = max((len(word) for name in shown for word in name.split()), default=1)
    name_size = round(min(20.0, max(12.0, (panel_width - 6) / (longest * 0.72))), 1)
    name_chars = max(6, longest if name_size > 12 else 0, int((panel_width - 6) / (name_size * 0.72)))

    def clip(text: str, chars: int) -> str:
        return text if len(text) <= chars else text[: chars - 1] + "…"

    body: list[str] = []
    # Element ids must stay unique when a page holds several of these charts.
    uid = f"o{zlib.crc32('|'.join(s.label for s in series).encode()):08x}"

    # The key is two full rows of colour: 0 Mbit/s and the eight classes by their
    # lower bound, then the "no data" colours. Each label wears its block's ink.
    bounds = [">0", *[tick(top_value * step / HEAT_STEPS) for step in range(1, HEAT_STEPS - 1)]]
    bounds.append(f"≥{tick(top_value * (HEAT_STEPS - 1) / HEAT_STEPS)}")
    speeds: list[tuple[float, int, str]] = [(2, 0, "Mbit/s: 0")]
    speeds += [(1, step + 1, bounds[step]) for step in range(HEAT_STEPS)]
    others: list[tuple[float, int, str]] = [(1, NO_SAMPLE, "no sample"), (1, NOT_MEASURED, "rung not measured")]
    if any(p.missing for p in all_points):
        others.append((1, NOT_MEASURED, "not in every run"))
    key_row = 15.0
    for line, blocks in enumerate((speeds, others)):
        scale = width / sum(weight for weight, _, _ in blocks)
        x = 0.0
        y = line * (key_row + gap)
        for weight, level, text in blocks:
            body.append(
                f'<rect class="scale" x="{x:.2f}" y="{y}" width="{weight * scale:.2f}" height="{key_row}" '
                f'fill="{theme.heat[level]}"/>'
            )
            if text == "not in every run":
                body.append(
                    f'<path d="M{x + 2:.1f},{y + key_row - 1.5} h{weight * scale - 4:.1f}" stroke="{theme.warn}" '
                    f'stroke-width="2" stroke-dasharray="2 1.5"/>'
                )
            body.append(
                f'<text class="key" x="{x + weight * scale / 2:.1f}" y="{y + 11}" text-anchor="middle" '
                f'font-size="{SMALL_SIZE}" font-weight="600" fill="{theme.key[level]}">{escape(text)}</text>'
            )
            x += weight * scale
    top = 2 * (key_row + gap)
    row_height = plot_height + gap
    row_count = max(1, math.ceil(len(series) / cols))
    height = math.ceil(top + row_count * row_height - gap)
    time_ticks = [t for t in range(30, int(deadline), 30) if t < deadline - 5]

    for index, s in enumerate(series):
        row, col = divmod(index, cols)
        x0 = col * (panel_width + gap)
        plot_top = top + row * row_height
        base = plot_top + plot_height

        def centre(clients: int, x0: float = x0) -> float:
            return x0 + starts[clients] + clients * pitch / 2

        # Every label lies on the data and hides none of it: inside the letters the
        # same cells are drawn again in each colour's contrasting ink (``inked``).
        inked: list[str] = [
            f'<rect x="{x0:.2f}" y="{plot_top:.1f}" width="{panel_width:.2f}" height="{plot_height}" '
            f'fill="{theme.strong}" fill-opacity="0.3"/>'
        ]
        texts: list[str] = []

        def write(
            x: float, y: float, text: str, size: float, css: str, anchor: str = "start", texts: list[str] = texts
        ) -> None:
            texts.append(
                f'<text class="{css}" x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}" font-size="{size}" '
                f'font-weight="700">{escape(text)}</text>'
            )

        def block(
            css: str,
            clients: int,
            level: int,
            tip: str = "",
            x0: float = x0,
            plot_top: float = plot_top,
            inked: list[str] = inked,
        ) -> None:
            shape = (
                f'x="{x0 + starts[clients]:.2f}" y="{plot_top:.1f}" width="{clients * pitch:.2f}" '
                f'height="{plot_height}"'
            )
            title = f"<title>{escape(tip)}</title>" if tip else ""
            body.append(
                f'<rect class="{css}" data-clients="{clients}" {shape} fill="{theme.heat[level]}">{title}</rect>'
            )
            inked.append(f'<rect {shape} fill="{theme.ink[level]}"/>')

        pts = points[index]
        if not pts:
            middle = x0 + panel_width / 2
            body.append(
                f'<rect class="empty" x="{x0:.2f}" y="{plot_top:.1f}" width="{panel_width:.2f}" '
                f'height="{plot_height}" fill="{theme.heat[NOT_MEASURED]}"/>'
            )
            inked.append(
                f'<rect x="{x0:.2f}" y="{plot_top:.1f}" width="{panel_width:.2f}" height="{plot_height}" '
                f'fill="{theme.ink[NOT_MEASURED]}"/>'
            )
            write(middle, plot_top + plot_height / 2 - 4, "missing data,", SMALL_SIZE, "empty", anchor="middle")
            write(middle, plot_top + plot_height / 2 + 8, "not 0 Mbit/s", SMALL_SIZE, "empty", anchor="middle")
        peak = max(pts, key=lambda p: p.mean, default=None)
        labels: list[tuple[float, str, bool]] = []
        fills: list[list[str]] = [[] for _ in range(HEAT_STEPS + 1)]
        partial: list[str] = []
        for p in pts:
            group = columns[index][p.clients]
            left = x0 + starts[p.clients]
            tip = f"{s.label}, {p.clients} client{'s' if p.clients != 1 else ''}: {p.mean:.2f} Mbit/s in total"
            if len(p.values) > 1:
                tip += f" (mean of {len(p.values)}, {p.low:.2f}–{p.high:.2f})"
            if p.missing:
                tip += f"; {len(p.missing)} of {p.attempts} not measured: {', '.join(sorted(set(p.missing)))}"
            tip += "; per client " + ", ".join(f"{rate:.1f}" for rate, _ in group)
            block("rung", p.clients, NO_SAMPLE, tip)
            if p.missing:
                partial.append(
                    f'<path class="partial" d="M{left:.1f},{base - 1:.1f} h{p.clients * pitch:.1f}" '
                    f'stroke="{theme.warn}" stroke-width="2" stroke-dasharray="2 1.5"/>'
                )
            for place, (_, column) in enumerate(group):
                x = left + place * pitch
                start = 0
                while start < rows:
                    value = column[start]
                    if value is None:
                        start += 1
                        continue
                    level = heat(value)
                    end = start + 1
                    while end < rows and column[end] is not None and heat(column[end]) == level:
                        end += 1
                    # Runs of one colour down a column are a single rectangle.
                    fills[level].append(
                        f"M{x:.2f},{plot_top + start * row_px:.2f}h{pitch:.2f}"
                        f"v{(end - start) * row_px:.2f}h-{pitch:.2f}z"
                    )
                    start = end
            labels.append((centre(p.clients), f"Σ {p.mean:.1f}", p is peak))
        for level, paths in enumerate(fills):
            if paths:
                # Defined once, drawn twice: in its colour, and in its ink inside the letters.
                cells = f"{uid}-{index}-{level}"
                body.append(
                    f'<defs><path id="{cells}" class="heat" data-level="{level}" shape-rendering="crispEdges" '
                    f'd="{"".join(paths)}"/></defs><use href="#{cells}" fill="{theme.heat[level]}"/>'
                )
                inked.append(f'<use href="#{cells}" fill="{theme.ink[level]}"/>')
        for clients in s.unmeasured():
            block("unmeasured", clients, NOT_MEASURED)
        body.extend(partial)

        # The ink is see-through, so the name can be large: up to two lines, then the best total.
        note = s.label.partition(" · ")[2] if cols > 1 else ""
        lines = textwrap.wrap(shown[index], width=name_chars, break_on_hyphens=False, break_long_words=False) or [""]
        if len(lines) > 2:
            lines = [lines[0], clip(" ".join(lines[1:]), name_chars)]
        line_y = plot_top + name_size
        for text in lines:
            write(x0 + 3, line_y, clip(text, name_chars), name_size, "panel-title")
            line_y += name_size + 1
        if cols > 1:
            line_y += 1
            if peak is not None:
                write(x0 + 3, line_y, f"Σ {peak.mean:.1f} at {peak.clients}", 13, "value")
                line_y += 12
            if note:
                write(x0 + 3, line_y, clip(note, note_chars), SMALL_SIZE + 0.5, "panel-note")
        else:
            # A single panel has room for every rung's total that fits, above the client counts.
            placed: list[tuple[float, float]] = []
            for x, text, is_peak in sorted(labels, key=lambda item: not item[2]):
                half = len(text) * 12 * 0.33
                x = min(max(x, x0 + half + 1), x0 + panel_width - half - 1)
                if not is_peak and any(abs(x - other) < half + reach + 3 for other, reach in placed):
                    continue
                placed.append((x, half))
                write(x, base - 18, text, 12, "value", anchor="middle")
        # Client counts along the bottom edge of their blocks; the narrow first blocks keep only those that fit.
        last_label = -math.inf
        for clients in xs:
            half = len(str(clients)) * 11 * 0.33 + 1
            middle = min(max(centre(clients), x0 + half), x0 + panel_width - half)
            if middle - last_label < 2 * half + 1.5:
                continue
            last_label = middle
            write(middle, base - 4, str(clients), 11, "clients", anchor="middle")
        # Seconds since the start, on the right edge of the last panel of each row.
        if col == cols - 1 or index == len(series) - 1:
            for t in time_ticks:
                y = plot_top + t / deadline * plot_height + 3.5
                write(x0 + panel_width - 2, y, f"{t} s", 11, "time", anchor="end")
        body.append(
            f'<clipPath id="{uid}-{index}-text">{"".join(texts)}</clipPath>'
            f'<g class="ink" clip-path="url(#{uid}-{index}-text)">{"".join(inked)}</g>'
        )
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" class="overview" viewBox="0 0 {width} {height}" '
        f'width="{2 * width}" height="{2 * height}" role="img" '
        f'aria-label="Mbit/s of each client over time, by number of concurrent clients" '
        f'font-family="DejaVu Sans, sans-serif">'
    ]
    if theme.panel:
        parts.append(f'<rect width="{width}" height="{height}" rx="4" fill="{theme.panel}"/>')
    return "".join([*parts, *body, "</svg>"])


def total_series(
    lines: list[tuple[str, list[float], list[float | None]]],
) -> tuple[list[float], list[float | None]]:
    """Sum aligned samples only where every participating client has a value."""
    samples = []
    for _, times, values in lines:
        by_time = dict(zip(times, values, strict=True))
        if len(by_time) != len(times):
            raise ValueError("duplicate timestamps in a client series")
        samples.append(by_time)
    times = sorted({t for sample in samples for t in sample})
    totals: list[float | None] = []
    for t in times:
        values = [sample.get(t) for sample in samples]
        totals.append(math.fsum(v for v in values if v is not None) if all(v is not None for v in values) else None)
    return times, totals


def time_chart(
    title: str,
    unit: str,
    lines: list[tuple[str, list[float], list[float | None]]],
    theme: Theme,
    width: int = 900,
    height: int = 550,
    *,
    total: bool = False,
) -> str:
    """Per-second client series, optionally with their sum on an independent right axis."""
    left, right, bottom = 110, 110 if total else 32, 96 if total else 68
    styles = [(color(i), *_style(i, len(lines))) for i in range(len(lines))]
    names = [name for name, _, _ in lines]
    total_times, total_values = total_series(lines) if total else ([], [])
    if total:
        names.append("Total (right)")
        styles.append((theme.strong, "10 6", "diamond"))
    legend: list[str] = []
    top = _legend(legend, names, left, 80, width - right, theme, styles) + (42 if total else 12)
    height = max(height, int(top + bottom + 160))
    xs = [x for _, times, _ in lines for x in times]
    ys = [v for _, _, values in lines for v in values if v is not None]
    if not xs or not ys:
        return ""
    xmax = max(xs) or 1.0
    ymax, ystep = nice_scale(max(ys))
    total_max, total_step = nice_scale(max((v for v in total_values if v is not None), default=0.0))

    def px(x: float) -> float:
        return left + x / xmax * (width - left - right)

    def py(v: float, scale: float = ymax) -> float:
        return height - bottom - v / scale * (height - top - bottom)

    parts = _open(width, height, title, theme)
    for i in range(round(ymax / ystep) + 1):
        value = ystep * i
        parts.append(f'<path d="M{left},{py(value):.1f} H{width - right}" stroke="{theme.grid}"/>')
        parts.append(
            f'<text x="{left - 12}" y="{py(value) + 8:.1f}" text-anchor="end" fill="{theme.text}">{tick(value)}</text>'
        )
    parts.append(f'<text x="{left}" y="34" fill="{theme.text}">{escape(title)} ({escape(unit)})</text>')
    if total:
        _, xstep = nice_scale(xmax)
        for i in range(math.floor(xmax / xstep) + 1):
            value = xstep * i
            parts.append(
                f'<text class="time-tick" x="{px(value):.1f}" y="{height - bottom + 36}" '
                f'text-anchor="middle" fill="{theme.text}">{tick(value)}</text>'
            )
        parts.append(f'<text x="{left}" y="{top - 14}" fill="{theme.text}">Client {escape(unit)}</text>')
        parts.append(
            f'<text x="{width - right}" y="{top - 14}" text-anchor="end" '
            f'fill="{theme.strong}">Total {escape(unit)}</text>'
        )
        parts.append(f'<path d="M{width - right},{top} V{height - bottom}" stroke="{theme.strong}"/>')
        for i in range(round(total_max / total_step) + 1):
            value = total_step * i
            y = py(value, total_max)
            parts.append(f'<path d="M{width - right},{y:.1f} h6" stroke="{theme.strong}"/>')
            parts.append(
                f'<text class="right-tick" x="{width - right + 12}" y="{y + 8:.1f}" '
                f'fill="{theme.strong}">{tick(value)}</text>'
            )
        if not any(v is not None for v in total_values):
            parts.append(f'<text x="{left + 12}" y="{top + 32}" fill="{theme.warn}">Total: no complete samples</text>')
    parts.append(
        f'<text x="{width - right}" y="{height - 22}" text-anchor="end" fill="{theme.text}">'
        "seconds since scheduled start</text>"
    )
    plotted = [*lines, ("Total", total_times, total_values)] if total else lines
    for index, (_, times, values) in enumerate(plotted):
        is_total = total and index == len(lines)
        stroke, dash, shape = styles[index]
        scale = total_max if is_total else ymax
        path: list[str] = []
        dots: list[str] = []
        pen_down = False
        for t, v in zip(times, values, strict=True):
            if v is None:
                pen_down = False
                continue
            path.append(f"{'L' if pen_down else 'M'}{px(t):.1f},{py(v, scale):.1f}")
            dots.append(_marker(px(t), py(v, scale), shape, stroke, stroke, radius=4))
            pen_down = True
        parts.append(
            f'<path class="{"total-line" if is_total else "series-line"}" '
            f'data-axis="{"right" if is_total else "left"}" d="{" ".join(path)}" fill="none" stroke="{stroke}" '
            f'stroke-width="{3.5 if is_total else 2}" stroke-dasharray="{dash}"/>'
        )
        parts.extend(dots)
    parts.extend(legend)
    parts.append("</svg>")
    return "".join(parts)
