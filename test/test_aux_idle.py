# SPDX-FileCopyrightText: © 2026 Prajesh-47
# SPDX-License-Identifier: Apache-2.0
#
# AUX_OUT's idle level (host register 24, bits 3:0, v2.1). While the engine is stopped AUX_OUT shows the
# register, and a run's AUX state starts from it, so an active-low strobe on AUX (a chip select, WE#, RE#)
# stays inactive across STOP and START. It resets to 0, as AUX_OUT did before. From the stress trial's top
# gap (lab/explore/stress-wild.md, ONFI NAND).

import cocotb
from cocotb.triggers import ClockCycles, FallingEdge

import test as host
from test import assemble, load_program, read_reg, reset, start, stop, write_reg
from test_quad import enter_quad, leave_quad

# Drives AUX0 low after a while, so the first change on the pins is the program's own
ONE_STROBE = assemble("dly 100\nset 8, 0\nhalt\n").words


def aux(dut):
    return int(dut.uo_out.value) >> 4


class Watch:
    """Every AUX_OUT value, one per clock, run-length compressed: a glitch shows up as an extra entry."""

    def __init__(self, dut):
        self.dut, self.seen, self.on = dut, [], True
        cocotb.start_soon(self.run())

    async def run(self):
        while self.on:
            await FallingEdge(self.dut.clk)
            v = aux(self.dut)
            if not self.seen or self.seen[-1] != v:
                self.seen.append(v)

    def done(self):
        self.on = False
        return self.seen


@cocotb.test()
async def test_aux_idle_resets_to_zero_and_shows_while_stopped(dut):
    """Reset value 0, so every existing program sees what it did before. Stopped, AUX_OUT follows the register."""
    await reset(dut)
    assert await read_reg(dut, 24) == 0, "register 24 doesn't reset to 0"
    assert aux(dut) == 0, "AUX_OUT isn't 0 out of reset"
    await write_reg(dut, 24, 0xFA)
    assert await read_reg(dut, 24) == 0x0A, "register 24 should keep 4 bits"
    await ClockCycles(dut.clk, 2)
    assert aux(dut) == 0xA, f"stopped AUX_OUT is {aux(dut):x}, not register 24"
    await write_reg(dut, 24, 0x5)
    await ClockCycles(dut.clk, 2)
    assert aux(dut) == 0x5
    await load_program(dut, ONE_STROBE)
    await start(dut)
    await ClockCycles(dut.clk, 300)
    await stop(dut)
    await ClockCycles(dut.clk, 2)
    assert aux(dut) == 0x5, "AUX_OUT after STOP isn't the idle level"
    await write_reg(dut, 24, 0)


@cocotb.test()
async def test_aux_idle_no_glitch_at_start_or_stop(dut):
    """Every clock from before START to after STOP: the idle level, then the program's change, then the idle
    level again, with nothing in between. The second run starts from the new level, not the last one."""
    await reset(dut)
    await load_program(dut, ONE_STROBE)
    await write_reg(dut, 24, 0xF)
    await ClockCycles(dut.clk, 2)
    w = Watch(dut)
    await start(dut)
    await ClockCycles(dut.clk, 300)
    # Running, the engine owns AUX_OUT: a new idle level waits for STOP
    await write_reg(dut, 24, 0x3)
    await ClockCycles(dut.clk, 20)
    assert aux(dut) == 0xE, f"register 24 changed AUX_OUT while running: {aux(dut):x}"
    await stop(dut)
    await ClockCycles(dut.clk, 20)
    await start(dut)
    await ClockCycles(dut.clk, 300)
    await stop(dut)
    await ClockCycles(dut.clk, 20)
    seen = w.done()
    assert seen == [0xF, 0xE, 0x3, 0x2, 0x3], f"AUX_OUT went {[hex(v) for v in seen]}"
    await write_reg(dut, 24, 0)


@cocotb.test()
async def test_aux_idle_quad_mode_keeps_aux_out_0_2(dut):
    """Quad host mode still owns AUX_OUT0-2; AUX_OUT3 shows the idle level. Register 23 leaves 24 alone."""
    await reset(dut)
    await write_reg(dut, 24, 0xF)
    await enter_quad(dut)
    try:
        await ClockCycles(dut.clk, 10)
        assert aux(dut) == 0x8, f"quad, CS high: AUX_OUT is {aux(dut):x}, not 8"
        assert await read_reg(dut, 24) == 0xF, "register 23 changed register 24"
        await write_reg(dut, 24, 0x7)
        await ClockCycles(dut.clk, 10)
        assert aux(dut) == 0x0, f"quad, CS high: AUX_OUT is {aux(dut):x}, not 0"
    finally:
        await leave_quad(dut)
    assert not host.QUAD
    await ClockCycles(dut.clk, 10)
    assert aux(dut) == 0x7, "AUX_OUT0-2 didn't come back to the idle level after quad"
    await write_reg(dut, 24, 0)
