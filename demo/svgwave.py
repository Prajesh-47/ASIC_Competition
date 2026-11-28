# SPDX-FileCopyrightText: © 2026 Prajesh-47
# SPDX-License-Identifier: Apache-2.0
"""Small, deterministic SVG timing diagrams. Standard library only, so it also runs in Pyodide.

A figure is a caption and one or more panels. A panel is a time window (in clock cycles, 20 ns each) and a
list of tracks, drawn top to bottom over one time axis:

    Track("TX", changes)                       a logic line: changes is [(cycle, level), ...], sorted
    Track("bus", changes, lo=-1, hi=1)         several levels, drawn between lo and hi
    Labels("byte", [(t0, t1, "0x55"), ...])    decoded fields, drawn as boxes
    Highlight(t0, t1, "flipped", rows=(0, 1))  a band behind some rows, with a note

Edges closer together than a pixel or two are drawn as a filled block, so a 38 kHz carrier or a dense burst
doesn't turn into thousands of path points. Numbers are rounded the same way every time, so the same input
always gives the same bytes.
"""
from xml.sax.saxutils import escape

CYCLE_US = 0.02  # 50 MHz

WIDTH = 960
LEFT = 118      # signal names
RIGHT = 18
WAVE_H = 16
ROW_H = 30
LABEL_H = 22
COLORS = {
    "bg": "#ffffff", "text": "#1f2328", "muted": "#59636e", "grid": "#d8dee4", "axis": "#8c959f",
    "a": "#0969da", "b": "#8250df", "aux": "#1a7f37", "plain": "#24292f",
    "hl": "#ffd33d", "hl_text": "#7d4e00", "label_fill": "#f6f8fa", "label_line": "#afb8c1",
}


class Track:
    def __init__(self, name, changes, color="a", lo=0, hi=1, note=""):
        self.name, self.changes, self.color, self.lo, self.hi, self.note = name, changes, color, lo, hi, note


class Labels:
    def __init__(self, name, items, color="plain"):
        self.name, self.items, self.color = name, items, color


class Highlight:
    def __init__(self, t0, t1, text="", rows=None):
        self.t0, self.t1, self.text, self.rows = t0, t1, text, rows


class Panel:
    def __init__(self, t0, t1, rows, highlights=(), title=""):
        self.t0, self.t1, self.rows, self.highlights, self.title = t0, t1, list(rows), list(highlights), title


def _n(x):
    """A coordinate with one decimal, and no trailing .0."""
    s = f"{x:.1f}"
    return s[:-2] if s.endswith(".0") else s


def _nice_step(span_us, target=8):
    raw = span_us / target
    mag = 1.0
    while mag * 10 <= raw:
        mag *= 10
    while mag > raw:
        mag /= 10
    for m in (1, 2, 5, 10):
        if m * mag >= raw:
            return m * mag
    return 10 * mag


def _fmt_time(us, unit):
    v = us / 1000 if unit == "ms" else us
    s = f"{v:.3f}".rstrip("0").rstrip(".")
    return s if s != "-0" else "0"


def _level_at(changes, t):
    """The level in force at cycle t: the last change at or before it, else the first one's."""
    lo, hi = 0, len(changes)
    while lo < hi:
        mid = (lo + hi) // 2
        if changes[mid][0] <= t:
            lo = mid + 1
        else:
            hi = mid
    return changes[lo - 1][1] if lo else (changes[0][1] if changes else 1)


def _row_height(row):
    return LABEL_H if isinstance(row, Labels) else ROW_H + (8 if row.hi - row.lo > 1 else 0)


def _wave(row, x_of, t0, t1, y0, plot_w):
    """Path and dense blocks for one Track. Returns a list of SVG elements."""
    h = WAVE_H + (8 if row.hi - row.lo > 1 else 0)
    span = (row.hi - row.lo) or 1

    def y_of(v):
        return y0 + h - (v - row.lo) / span * h

    color = COLORS.get(row.color, row.color)
    pts = [(t0, _level_at(row.changes, t0))]
    pts += [(t, v) for t, v in row.changes if t0 < t < t1]
    xs = [x_of(t) for t, _ in pts]
    out, path, blocks = [], [], []
    i, n = 0, len(pts)
    path.append(f"M{_n(xs[0])} {_n(y_of(pts[0][1]))}")
    while i < n:
        # Find a run of edges each within 1.5 px of the one before: draw it as one block
        j = i
        while j + 1 < n and xs[j + 1] - xs[j] < 1.5:
            j += 1
        if j - i >= 2:
            blocks.append((xs[i], xs[j]))
            path.append(f"H{_n(xs[i])}M{_n(xs[j])} {_n(y_of(pts[j][1]))}")
            i = j + 1
            continue
        if i:
            path.append(f"H{_n(xs[i])}V{_n(y_of(pts[i][1]))}")
        i += 1
    path.append(f"H{_n(x_of(t1))}")
    out.append(f'<path d="{"".join(path)}" fill="none" stroke="{color}" stroke-width="1.5"/>')
    for xa, xb in blocks:
        out.append(f'<rect x="{_n(xa)}" y="{_n(y0)}" width="{_n(max(xb - xa, 1))}" height="{h}" '
                   f'fill="{color}" fill-opacity="0.35"/>')
    return out


def _labels(row, x_of, t0, t1, y0):
    out = []
    for a, b, text in row.items:
        if b <= t0 or a >= t1:
            continue
        xa, xb = x_of(max(a, t0)), x_of(min(b, t1))
        w = xb - xa
        if w < 2:
            continue
        out.append(f'<rect x="{_n(xa)}" y="{_n(y0 + 2)}" width="{_n(w)}" height="{LABEL_H - 6}" rx="3" '
                   f'fill="{COLORS["label_fill"]}" stroke="{COLORS["label_line"]}"/>')
        if w >= 6.5 * len(text) + 4:
            out.append(f'<text x="{_n((xa + xb) / 2)}" y="{_n(y0 + LABEL_H - 8)}" text-anchor="middle" '
                       f'font-size="11">{escape(text)}</text>')
    return out


def render(caption, panels, width=WIDTH):
    """Returns the SVG as a string."""
    plot_w = width - LEFT - RIGHT
    body, y = [], 30
    for panel in panels:
        t0, t1 = panel.t0, max(panel.t1, panel.t0 + 1)

        def x_of(t, t0=t0, t1=t1):
            return LEFT + (t - t0) / (t1 - t0) * plot_w

        if panel.title:
            body.append(f'<text x="{LEFT}" y="{y + 12}" font-size="12" fill="{COLORS["muted"]}">'
                        f'{escape(panel.title)}</text>')
            y += 18
        tops = []
        yy = y
        for row in panel.rows:
            tops.append(yy)
            yy += _row_height(row)
        bottom = yy
        span_us = (t1 - t0) * CYCLE_US
        unit = "ms" if span_us >= 20000 else "us"
        step = _nice_step(span_us)
        first = -(-t0 * CYCLE_US // step) * step
        ticks, k = [], 0
        while first + k * step <= t1 * CYCLE_US + 1e-9:
            ticks.append(first + k * step)
            k += 1
        for us in ticks:
            x = x_of(us / CYCLE_US)
            body.append(f'<line x1="{_n(x)}" y1="{y - 4}" x2="{_n(x)}" y2="{bottom}" stroke="{COLORS["grid"]}"/>')
        for hl in panel.highlights:
            if hl.t1 <= t0 or hl.t0 >= t1:
                continue
            rows = hl.rows if hl.rows is not None else range(len(panel.rows))
            xa, xb = x_of(max(hl.t0, t0)), x_of(min(hl.t1, t1))
            xb = max(xb, xa + 3)
            for r in rows:
                body.append(f'<rect x="{_n(xa)}" y="{tops[r] - 3}" width="{_n(xb - xa)}" '
                            f'height="{_row_height(panel.rows[r])}" fill="{COLORS["hl"]}" fill-opacity="0.45"/>')
        for row, top in zip(panel.rows, tops):
            body.append(f'<text x="{LEFT - 8}" y="{top + 13}" text-anchor="end" font-size="12" '
                        f'font-weight="600">{escape(row.name)}</text>')
            if isinstance(row, Labels):
                body.extend(_labels(row, x_of, t0, t1, top))
            else:
                if row.note:
                    body.append(f'<text x="{LEFT - 8}" y="{top + 25}" text-anchor="end" font-size="10" '
                                f'fill="{COLORS["muted"]}">{escape(row.note)}</text>')
                body.extend(_wave(row, x_of, t0, t1, top, plot_w))
        for hl in panel.highlights:
            if hl.text and not (hl.t1 <= t0 or hl.t0 >= t1):
                x = x_of(max(hl.t0, t0))
                anchor = "end" if x > LEFT + plot_w * 0.75 else "start"
                x = x_of(min(hl.t1, t1)) if anchor == "end" else x
                body.append(f'<text x="{_n(x)}" y="{bottom + 12}" text-anchor="{anchor}" font-size="11" '
                            f'font-weight="600" fill="{COLORS["hl_text"]}">{escape(hl.text)}</text>')
        y = bottom + (16 if any(hl.text for hl in panel.highlights) else 4)
        body.append(f'<line x1="{LEFT}" y1="{y}" x2="{LEFT + plot_w}" y2="{y}" stroke="{COLORS["axis"]}"/>')
        for us in ticks:
            x = x_of(us / CYCLE_US)
            body.append(f'<line x1="{_n(x)}" y1="{y}" x2="{_n(x)}" y2="{y + 4}" stroke="{COLORS["axis"]}"/>')
            body.append(f'<text x="{_n(x)}" y="{y + 15}" text-anchor="middle" font-size="10" '
                        f'fill="{COLORS["muted"]}">{_fmt_time(us, unit)}</text>')
        body.append(f'<text x="{LEFT - 8}" y="{y + 15}" text-anchor="end" font-size="10" '
                    f'fill="{COLORS["muted"]}">{"ms" if unit == "ms" else "µs"}</text>')
        y += 30
    height = y
    head = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}" font-family="ui-sans-serif, system-ui, -apple-system, Segoe UI, '
            f'Helvetica, Arial, sans-serif" fill="{COLORS["text"]}">')
    return "\n".join([head,
                      f'<rect width="{width}" height="{height}" fill="{COLORS["bg"]}"/>',
                      f'<text x="12" y="19" font-size="14" font-weight="600">{escape(caption)}</text>',
                      *body, "</svg>", ""])
