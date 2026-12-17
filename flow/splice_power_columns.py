# SPDX-FileCopyrightText: © 2026 Prajesh-47
# SPDX-License-Identifier: Apache-2.0
"""Power the SRAM macros by turning their supply columns into Metal4 stripes.

Metal4 is the only vertical power layer a CMOS5L Tiny Tapeout project has, and
it is also the layer of the macro's power pins, so the macro cannot be strapped
from above. Stripes crossing a macro are removed, and every supply column the
macro declares in its LEF becomes a stripe of the same height as the rest of the
grid. A missing pin or via is an error, never a silent skip.
"""
import click
import odb
from reader import click_odb

LAYER = "Metal4"
SUPPLY_PINS = {"VPWR": ("VDD!", "VDDARRAY!"), "VGND": ("VSS!",)}
RAIL_VIAS = ("via1_2_2100_440", "via2_3_2100_440", "via3_4_2100_440")
# Remove stripes this close to a macro as well (um), for Metal4 spacing.
CLEARANCE_UM = 0.5


def is_supply_macro(inst):
    master = inst.getMaster()
    return master.isBlock() and master.findMTerm("VSS!") is not None


def on_layer(box):
    layer = box.getTechLayer()
    return layer is not None and layer.getName() == LAYER


def supply_columns(inst, pin_names, ylo, yhi):
    """Die-frame (x0, x1, sy0, sy1) segments for each Metal4 column on the given macro pins.

    Columns whose pins are split by a Metal4 obstruction in the macro's LEF
    (VDD! and VDDARRAY! around the y=39.085..45.205 OBS bar) are emitted as
    separate segments extending to ylo/yhi so no stripe crosses the OBS box.
    """
    # MX mirrors the macro about its horizontal axis, which leaves x unchanged.
    if inst.getOrient() not in ("R0", "MX"):
        raise click.ClickException(f"{inst.getName()}: only R0 and MX are supported")
    macro = inst.getBBox()
    x_origin = macro.xMin()
    y_origin, y_top = macro.yMin(), macro.yMax()
    mx = inst.getOrient() == "MX"

    by_x = {}
    for name in pin_names:
        mterm = inst.getMaster().findMTerm(name)
        if mterm is None:
            raise click.ClickException(f"{inst.getName()}: no pin {name}")
        for mpin in mterm.getMPins():
            for box in mpin.getGeometry():
                if on_layer(box):
                    x0, x1 = x_origin + box.xMin(), x_origin + box.xMax()
                    if mx:
                        y0, y1 = y_top - box.yMax(), y_top - box.yMin()
                    else:
                        y0, y1 = y_origin + box.yMin(), y_origin + box.yMax()
                    by_x.setdefault((x0, x1), []).append((y0, y1))
    if not by_x:
        raise click.ClickException(f"{inst.getName()}: no {LAYER} on {pin_names}")

    segments = []
    for (x0, x1), spans in sorted(by_x.items()):
        spans.sort()
        merged = []
        for y0, y1 in spans:
            if merged and y0 <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], y1))
            else:
                merged.append((y0, y1))
        for y0, y1 in merged:
            sy0 = ylo if y0 <= y_origin else y0
            sy1 = yhi if y1 >= y_top else y1
            segments.append((x0, x1, sy0, sy1))
    return segments


def rewire_net(block, tech, net_name, macros, keepouts):
    net = block.findNet(net_name)
    swire = net.getSWires()[0]
    bpin = net.getBTerms()[0].getBPins()[0]
    layer = tech.findLayer(LAYER)

    wires = list(swire.getWires())
    stripes = [b for b in wires if on_layer(b) and b.yMax() - b.yMin() > b.xMax() - b.xMin()]
    rails = [
        b for b in wires
        if b.getTechLayer() is not None and b.getTechLayer().getName() == "Metal1"
    ]
    ylo = min(b.yMin() for b in stripes)
    yhi = max(b.yMax() for b in stripes)

    def in_keepout(box):
        return any(box.xMax() > x0 and box.xMin() < x1 for x0, x1 in keepouts)

    # The PDN generator adds a short strap to a channel between macros when the
    # channel's rows reach no stripe of this net. Precheck rejects such a port, and
    # the rows depend on it, so the floorplan has to give those rows both supplies.
    for box in stripes:
        if box.yMax() - box.yMin() < yhi - ylo and not in_keepout(box):
            raise click.ClickException(
                f"{net_name}: partial stripe at x={box.xMin() / block.getDefUnits()} um. "
                "Move the macros so the rows between them reach a stripe of this net."
            )

    removed = 0
    for box in wires:
        if box.getTechLayer() is None or on_layer(box):  # via stack or stripe
            if in_keepout(box):
                odb.dbSBox_destroy(box)
                removed += 1
    for box in list(bpin.getBoxes()):
        if on_layer(box) and in_keepout(box):
            odb.dbBox_destroy(box)

    vias = []
    for prefix in RAIL_VIAS:
        match = [v for v in block.getVias() if v.getName().startswith(prefix)]
        if not match:
            raise click.ClickException(f"no via master starting with {prefix}")
        vias.append(match[0])

    placed = 0
    for inst in macros:
        macro = inst.getBBox()
        for x0, x1, sy0, sy1 in supply_columns(inst, SUPPLY_PINS[net_name], ylo, yhi):
            odb.dbSBox_create(swire, layer, x0, sy0, x1, sy1, "STRIPE")
            odb.dbBox_create(bpin, layer, x0, sy0, x1, sy1)
            placed += 1
            cx = (x0 + x1) // 2
            for rail in rails:
                over_macro = rail.yMax() > macro.yMin() and rail.yMin() < macro.yMax()
                if not over_macro and rail.xMin() <= cx <= rail.xMax():
                    ry = (rail.yMin() + rail.yMax()) // 2
                    if sy0 <= ry <= sy1:
                        for via in vias:
                            odb.dbSBox_create(swire, via, cx, ry, "STRIPE")
    print(f"[INFO] {net_name}: removed {removed} shapes, placed {placed} column stripes")


@click.command()
@click_odb
def power_columns(reader):
    block = reader.block
    macros = [i for i in block.getInsts() if is_supply_macro(i)]
    if not macros:
        raise click.ClickException("no SRAM macros found")
    margin = int(CLEARANCE_UM * block.getDefUnits())
    keepouts = [(i.getBBox().xMin() - margin, i.getBBox().xMax() + margin) for i in macros]
    for net_name in SUPPLY_PINS:
        rewire_net(block, reader.tech, net_name, macros, keepouts)


if __name__ == "__main__":
    power_columns()
