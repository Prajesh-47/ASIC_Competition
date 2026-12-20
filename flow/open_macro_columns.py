#!/usr/bin/env python3
# SPDX-FileCopyrightText: © 2026 Prajesh-47
# SPDX-License-Identifier: Apache-2.0
"""Derive a macro LEF whose supply columns are open from edge to edge.

IHP's LEF splits 16 of the SRAM's supply columns into VDD! below and VDDARRAY!
above, with a Metal4 obstruction across the 6 um between them. Our stripes run
the full height of those columns: precheck rejects a power port that stops short
of either die edge. From LibreLane 3.1.0.dev8, OpenROAD counts a stripe over an
obstruction as a short and stops the flow.

This drops an obstruction only if all of it, apart from the column gaps and their
spacing, is still covered by the obstructions that stay, and only after reading
the macro GDS to show that each gap holds no Metal4 and no via to it. Anything
else is an error. Every other line of the LEF is copied unchanged.

Usage: open_macro_columns.py IN.lef MACRO.gds OUT.lef      (needs gdstk)
       open_macro_columns.py --check IN.lef MACRO.gds OUT.lef   compare, don't write
"""
import re
import sys

import gdstk

METAL4 = (50, 0)
VIA3 = (49, 0)
PINS = ("VDD!", "VDDARRAY!")
SPACING = 0.27  # widest gap the LEF leaves between a column and its side obstructions
GRID = 1e-4
RECT = re.compile(r"\s*RECT ([\d.-]+) ([\d.-]+) ([\d.-]+) ([\d.-]+) ;")


def area(polygons):
    return sum(p.area() for p in polygons)


def column_gaps(text):
    """(x0, y0, x1, y1) between the supply pins that share a column."""
    columns = {}
    for pin in PINS:
        body = re.search(rf"PIN {re.escape(pin)}\s(.*?)END {re.escape(pin)}", text, re.S).group(1)
        for line in body.splitlines():
            if m := RECT.match(line):
                x0, y0, x1, y1 = map(float, m.groups())
                columns.setdefault((x0, x1), []).append((y0, y1))
    gaps = []
    for (x0, x1), spans in sorted(columns.items()):
        spans.sort()
        gaps += [(x0, a[1], x1, b[0]) for a, b in zip(spans, spans[1:]) if b[0] > a[1]]
    return gaps


def metal4_obstructions(lines):
    """{line number: rectangle} for the Metal4 shapes in the OBS section."""
    found, in_obs, layer = {}, False, None
    for number, line in enumerate(lines):
        words = line.split()
        if words == ["OBS"]:
            in_obs = True
        elif in_obs and words == ["END"]:
            in_obs = False
        elif in_obs and words[:1] == ["LAYER"]:
            layer = words[1]
        elif in_obs and layer == "Metal4" and (m := RECT.match(line)):
            found[number] = tuple(map(float, m.groups()))
    return found


def derive(lef, gds):
    text = open(lef, encoding="utf-8").read()
    lines = text.splitlines(keepends=True)
    gaps = column_gaps(text)
    if not gaps:
        sys.exit("no split supply columns found")

    top = gdstk.read_gds(gds).top_level()[0]
    gap_shapes = [gdstk.rectangle(g[:2], g[2:]) for g in gaps]
    for name, (layer, datatype) in (("Metal4", METAL4), ("Via3", VIA3)):
        inside = gdstk.boolean(
            top.get_polygons(layer=layer, datatype=datatype), gap_shapes, "and", precision=GRID
        )
        if area(inside) > 1e-6:
            sys.exit(f"{name} found in a column gap: {inside[0].bounding_box()}")

    def box(r):
        return gdstk.rectangle(r[:2], r[2:])

    obstructions = metal4_obstructions(lines)
    crossing = {
        n for n, r in obstructions.items()
        if any(r[0] < g[2] and r[2] > g[0] and r[1] < g[3] and r[3] > g[1] for g in gaps)
    }
    kept = [box(r) for n, r in obstructions.items() if n not in crossing]
    allowed = [gdstk.rectangle((g[0] - SPACING, g[1]), (g[2] + SPACING, g[3])) for g in gaps]
    for n in crossing:
        lost = gdstk.boolean(gdstk.boolean(box(obstructions[n]), kept, "not", precision=GRID),
                             allowed, "not", precision=GRID)
        if area(lost) > 1e-6:
            sys.exit(f"line {n + 1}: dropping it would expose {lost[0].bounding_box()}")
    print(f"{len(gaps)} column gaps, all empty in the GDS; {len(crossing)} obstructions dropped")
    return "".join(line for n, line in enumerate(lines) if n not in crossing)


def main(args):
    check = args[:1] == ["--check"]
    args = args[check:]
    if len(args) != 3:
        sys.exit(__doc__)
    lef, gds, out = args
    result = derive(lef, gds)
    if check:
        if open(out, encoding="utf-8").read() != result:
            sys.exit(f"{out} doesn't match what {lef} and the GDS give")
        print(f"{out} is up to date")
    else:
        with open(out, "w", encoding="utf-8") as f:
            f.write(result)


if __name__ == "__main__":
    main(sys.argv[1:])
