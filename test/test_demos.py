# SPDX-FileCopyrightText: © 2026 Prajesh-47
# SPDX-License-Identifier: Apache-2.0
#
# The submission demos' firmware on the real design (demo/run_demos.py runs the same files on the golden
# model). Device models and decoders here are written from each protocol's rules, not taken from demo/.
# Only top-level ports are used, so these also run on the gate-level netlist.
# Kept out of the default run: make COCOTB_TEST_MODULES=test_demos

import cocotb

from test import (capture, capture_lib, capture_pointer, fifo_read, fifo_write, firmware, load_program,
                  read_capture, reset, start, status, stop, write_reg)
from test_protocols import level
from test_contexts import clear_contexts, set_contexts, uart_decode, uart_wave

HDR = 0xAA


def sensor_frames(readings):
    """A sensor's 4-byte frames: header, sequence number from 1, reading, XOR of those three."""
    out = []
    for seq, value in enumerate(readings, 1):
        out += [HDR, seq, value, HDR ^ seq ^ value]
    return out


@cocotb.test()
async def test_uart_mitm_forges_the_reading_and_repairs_the_check(dut):
    """uart_mitm.s: every frame reaches B with the reading replaced and a check byte B accepts. Header and
    sequence number pass unchanged, and the host FIFO is never used."""
    await reset(dut)
    bit, forged = 40, 0x55
    prog = firmware("uart_mitm.s", BIT=bit, FORGED=forged)
    await load_program(dut, prog.words)
    await set_contexts(dut, prog, 2, pull_sel=1 << 2, push_sel=1)
    readings = [25, 26, 27, 0x55, 0xAA]  # also one already equal to the forgery, and one equal to the header
    sent = sensor_frames(readings)
    await start(dut)
    wave = uart_wave(sent, bit)
    st = {"b": []}

    def bus(t, out, oe):
        st["b"].append(level(out, oe, 4))
        return 0xFE | (wave[t] if t < len(wave) else 1)

    await capture(dut, len(wave) + 30 * bit, bus)
    got = uart_decode(st["b"], bit)
    assert len(got) == len(sent), f"B got {[hex(b) for b in got]}"
    for k in range(len(readings)):
        h, seq, value, chk = got[4 * k:4 * k + 4]
        assert (h, seq) == (HDR, k + 1), f"frame {k}: header and sequence changed: {got[4 * k:4 * k + 4]}"
        assert value == forged, f"frame {k}: reading {value:#x} reached B"
        assert chk == h ^ seq ^ value, f"frame {k}: B's check fails, {chk:#x}"
    assert (await status(dut)) & 0x10, "the host FIFO got data"
    await clear_contexts(dut)


class I2cTarget:
    """Open-drain I2C target at `addr`: ACKs its address with the write bit and each data byte after it.
    Lines are read from the chip's pins: a driven line is low, an undriven one is pulled up."""

    def __init__(self, addr):
        self.addr, self.pscl, self.psda = addr, 1, 1
        self.bits, self.ack, self.selected, self.first, self.got, self.events = [], False, False, True, [], []

    def step(self, out, oe):
        scl = level(out, oe, 4)
        sda_chip = level(out, oe, 5)
        if scl and self.pscl and self.psda and not sda_chip:
            self.events.append("S")
            self.bits, self.ack, self.selected, self.first = [], False, False, True
        elif scl and self.pscl and not self.psda and sda_chip:
            self.events.append("P")
            self.selected = False
        elif scl and not self.pscl and not self.ack:
            self.bits.append(sda_chip)
        elif self.pscl and not scl:
            if self.ack:
                self.ack, self.bits = False, []
            elif len(self.bits) == 8:
                byte = int("".join(map(str, self.bits)), 2)
                if self.first:
                    self.selected, self.first = byte == self.addr << 1, False
                elif self.selected:
                    self.got.append(byte)
                self.ack, self.bits = self.selected, []
        self.pscl, self.psda = scl, sda_chip
        sda = sda_chip & (0 if self.ack else 1)
        return 0xCF | (sda << 5) | (scl << 4)


async def uart_into_i2c(dut, data, target_addr):
    bit, q = 40, 12
    await write_reg(dut, 1, 0x30)  # SCL and SDA open drain
    prog = firmware("uart_i2c_bridge.s", BIT=bit, Q=q, ADDR=0x20)
    await load_program(dut, prog.words)
    await set_contexts(dut, prog, 2, pull_sel=1 << 2, push_sel=1)
    await start(dut)
    wave = uart_wave(data, bit)
    target = I2cTarget(target_addr)

    def bus(t, out, oe):
        return target.step(out, oe) & (0xFE | (wave[t] if t < len(wave) else 1))

    await capture(dut, len(wave) + len(data) * 24 * 4 * q, bus)
    return target


@cocotb.test()
async def test_uart_to_i2c_bridge_without_the_host(dut):
    """uart_i2c_bridge.s: four UART bytes back to back become four I2C writes to 0x20, each START, address,
    byte, STOP and all ACKed. The UART is faster than I2C, so the bytes wait in link 0, not in the host."""
    await reset(dut)
    data = [0x48, 0x69, 0x00, 0xFF]
    target = await uart_into_i2c(dut, data, 0x20)
    assert target.got == data, f"target got {[hex(b) for b in target.got]}"
    assert target.events == ["S", "P"] * len(data), f"{target.events}"
    assert (await status(dut)) & 0x10, "the host FIFO got data"
    await clear_contexts(dut)
    await write_reg(dut, 1, 0)


@cocotb.test()
async def test_uart_to_i2c_bridge_reports_a_nack_to_the_host(dut):
    """Nobody at 0x20: each write is ended with a STOP after the address NACK, and the byte goes to the host."""
    await reset(dut)
    data = [0x12, 0x34]
    target = await uart_into_i2c(dut, data, 0x21)
    assert target.got == [] and target.events == ["S", "P"] * len(data), f"{target.events}"
    words = await fifo_read(dut, len(data))
    assert [w >> 8 for w in words] == data, f"host got {[hex(w) for w in words]}"
    await clear_contexts(dut)
    await write_reg(dut, 1, 0)


@cocotb.test()
async def test_spi_flash_read_captured_for_pulseview(dut):
    """spi_flash_capture.s reads a flash model and records the transaction in capture memory. Read back over
    the host port and decoded with host/splice_host/capture.py, the capture alone gives the command, the
    address and the data, and the VCD has the four named channels."""
    await reset(dut)
    half, addr, memory = 10, 0x012345, b"SPLI"
    command = [0x03, addr >> 16, (addr >> 8) & 0xFF, addr & 0xFF]
    await write_reg(dut, 6, 0x54)  # channels 0-3: SCK (4), MOSI (5), CS (6), MISO (7)
    await write_reg(dut, 7, 0x76)
    for reg in (8, 9, 10):  # prescaler 0, plain mode
        await write_reg(dut, reg, 0)
    await load_program(dut, firmware("spi_flash_capture.s", HALF=half, N=len(command) + len(memory)).words)
    await fifo_write(dut, [b << 8 for b in command + [0] * len(memory)])
    await start(dut)
    st = {"psck": 0, "pcs": 1, "n": 0, "shift": 0, "miso": 1}

    def flash(t, out, oe):  # mode 0, READ: 8 command and 24 address bits in, then data out, MSB first
        sck, cs, mosi = level(out, oe, 4, 0), level(out, oe, 6), level(out, oe, 5)
        if st["pcs"] and not cs:
            st.update(n=0, shift=0, miso=1)
        elif not cs and sck and not st["psck"]:
            if st["n"] < 32:  # command and address; after them MOSI is don't-care
                st["shift"] = (st["shift"] << 1) | mosi
            st["n"] += 1
        elif not cs and st["psck"] and not sck and st["n"] >= 32 and st["shift"] >> 24 & 0xFF == 0x03:
            k, base = st["n"] - 32, st["shift"] & 0xFFFFFF
            byte = memory[base + k // 8 - addr] if 0 <= base + k // 8 - addr < len(memory) else 0xFF
            st["miso"] = (byte >> (7 - k % 8)) & 1
        st["psck"], st["pcs"] = sck, cs
        pins = 0xFF & ~(oe & ~out) & 0x7F  # the bus: what the chip drives, which capture reads back
        return pins | ((1 if cs else st["miso"]) << 7)

    await capture(dut, (len(command) + len(memory)) * (16 * half + 40) + 200, flash)
    replies = [w & 0xFF for w in await fifo_read(dut, len(command) + len(memory))]
    assert bytes(replies[len(command):]) == memory, f"host got {[hex(b) for b in replies]}"
    await stop(dut)
    entries = await read_capture(dut, await capture_pointer(dut))
    edges, marks = capture_lib.decode(entries)
    assert not marks and edges[0][0] == 0
    # The first entry is the state at CAPON. The testbench only starts driving the bus once START's SPI
    # transaction has ended, so SCK and MOSI may read high there; CS must be high, before the transaction
    assert edges[0][1] & 4, f"start state {edges[0][1]:04b}: CS low"
    mosi, miso, prev = [], [], edges[0][1]
    for _, s in edges[1:]:
        if s & 1 and not prev & 1 and not s & 4:  # SCK rose with CS low
            mosi.append((s >> 1) & 1)
            miso.append((s >> 3) & 1)
        prev = s
    to_bytes = lambda bits: [int("".join(map(str, bits[k:k + 8])), 2) for k in range(0, len(bits), 8)]  # noqa: E731
    assert to_bytes(mosi) == command + [0] * len(memory), f"captured MOSI {[hex(b) for b in to_bytes(mosi)]}"
    assert bytes(to_bytes(miso)[len(command):]) == memory, f"captured MISO {[hex(b) for b in to_bytes(miso)]}"
    assert edges[-1][1] & 4, "capture stopped before CS rose"
    vcd = capture_lib.to_vcd(entries, 20, names=("SCK", "MOSI", "CS", "MISO"))
    for name in ("SCK", "MOSI", "CS", "MISO"):
        assert f" {name} $end" in vcd
