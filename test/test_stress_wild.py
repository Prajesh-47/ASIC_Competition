# SPDX-FileCopyrightText: © 2026 Prajesh-47
# SPDX-License-Identifier: Apache-2.0
#
# Firmware-only stress trial with protocols from outside the project's own lists (lab/explore/stress-wild.md).
# No RTL, ISA or assembler change. Every device model, checker and host procedure here is written from the
# protocol's own specification (cited per section), not from the firmware.
#
# The same device models and hosts run on the golden model (ModelBench, for quick iteration: see
# `python -m test_stress_wild` notes in the report) and on RTL through cocotb (RtlBench).
# Kept out of the default run: make COCOTB_TEST_MODULES=test_stress_wild

import os
import sys

try:
    import cocotb
    from cocotb.triggers import FallingEdge, Timer
    from cocotb.utils import get_sim_time
    HAVE_COCOTB = True
except ImportError:  # the golden-model bench needs none of it
    HAVE_COCOTB = False

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "model"))
from splice.asm import assemble  # noqa: E402
from splice.model import Splice  # noqa: E402

CYCLE_NS = 20
FW = os.path.join(HERE, "..", "model", "firmware")


def firmware(name, **defines):
    with open(os.path.join(FW, name), encoding="utf-8") as f:
        return assemble(f.read(), defines)


def pad(out, oe, line, idle=1):
    return (out >> line) & 1 if (oe >> line) & 1 else idle


def cocotb_test(*args, **kwargs):
    if HAVE_COCOTB:
        return cocotb.test(*args, **kwargs)
    return lambda f: f


def readback(uio, out, oe):
    """A pad the chip drives reads back what it drives."""
    return (uio & ~oe | out & oe) & 0xFF


# ------------------------------------------------------------------ benches
# A bench runs one program with a device model on the pins and gives the host XFER exchanges.
# device.step(t, out, oe) returns uio_in for the next cycle.

class ModelBench:
    """The golden model, stepped in Python. An XFER takes the cycles it would take on SPI at core/10."""

    def __init__(self, prog, device, nctx=1, odrain=0, pull=0, push=0, sparse=False):
        self.sparse, self.last_pins, self.next_wake = sparse, None, 0
        self.m = Splice()
        self.m.load(prog.words)
        self.m.nctx = nctx
        self.m.ctx_pc = list(prog.ctx)
        self.m.odrain = odrain
        for k in range(4):
            self.m.pull_sel[k], self.m.push_sel[k] = (pull >> 2 * k) & 3, (push >> 2 * k) & 3
        self.device, self.t, self.uio = device, 0, 0xFF
        self.m.start()

    def now(self):
        return self.t

    async def wait(self, n):
        for _ in range(int(n)):
            p = self.m.step(ui=0xFF, uio=self.uio)
            pins = (p["out"], p["oe"], p["uo"] >> 4)
            # sparse: call the device only when the pins change or when it asked to be woken, as RtlBench
            # does, which checks that the device models are exact under that calling pattern
            if not self.sparse or pins != self.last_pins or (self.next_wake is not None and self.t >= self.next_wake):
                self.uio = readback(step_device(self.device, self.t, *pins), *pins[:2])
                self.next_wake = device_wake(self.device, self.t)
                self.last_pins = pins
            else:
                self.uio = readback(self.uio, *pins[:2])
            self.t += 1

    async def xfer(self, words, slots):
        level, free = len(self.m.e2h), self.m.FIFO_DEPTH - len(self.m.h2e)
        await self.wait((3 + 2 * slots) * 8 * 10 // 2)  # a rough SPI time, so the host can't be instant
        for w in words[:free]:
            self.m.host_push(w)
        got = [self.m.host_pop() for _ in range(min(level, slots))]
        return level, free, got

    async def close(self):
        pass


def step_device(device, t, out, oe, aux):
    """Devices that watch AUX_OUT (uo[7:4]) get it as a fourth argument."""
    if getattr(device, "uses_aux", False):
        return device.step(t, out, oe, aux)
    return device.step(t, out, oe)


def device_wake(device, t):
    wake = getattr(device, "wake", None)
    return wake(t) if wake else None


class RtlBench:
    """The RTL through its SPI port. The device is stepped when the chip's pins change and when it asks to be
    woken, not every clock: a per-clock Python callback ran at under 100 cycles a second on a loaded host."""

    def __init__(self, dut, device):
        self.dut, self.device = dut, device

    async def setup(self, prog, nctx=1, odrain=0, pull=0, push=0):
        from test import load_program, start, stop, write_reg, capture
        await stop(self.dut)
        await load_program(self.dut, prog.words)
        await write_reg(self.dut, 0, nctx - 1)
        for reg, pc in ((4, prog.ctx[0]), (16, prog.ctx[1]), (18, prog.ctx[2])):
            await write_reg(self.dut, reg, pc >> 8)
            await write_reg(self.dut, reg + 1, pc & 0xFF)
        await write_reg(self.dut, 1, odrain)
        await write_reg(self.dut, 20, pull)
        await write_reg(self.dut, 21, push)
        self.t0 = self.now()

        self.task = cocotb.start_soon(self.drive())
        await start(self.dut)
        return self

    async def drive(self):
        from cocotb.triggers import Edge, First
        dut = self.dut
        while True:
            await FallingEdge(dut.clk)
            t = self.now() - self.t0
            out, oe = int(dut.uio_out.value), int(dut.uio_oe.value)
            aux = int(dut.uo_out.value) >> 4
            dut.uio_in.value = readback(step_device(self.device, t, out, oe, aux), out, oe)
            wake = device_wake(self.device, t)
            if wake is not None and wake <= t + 1:
                continue
            triggers = [Edge(dut.uio_out), Edge(dut.uio_oe)]
            if getattr(self.device, "uses_aux", False):
                triggers.append(Edge(dut.uo_out))
            if wake is not None:  # lands inside cycle `wake`, before its falling edge
                triggers.append(Timer(CYCLE_NS * (wake - t) - 5, "ns"))
            await First(*triggers)

    def now(self):
        return int(get_sim_time("ns")) // CYCLE_NS

    async def wait(self, n):
        if n > 0:
            await Timer(int(n) * CYCLE_NS, "ns")

    async def xfer(self, words, slots):
        from test import fifo_xfer
        level, free, got, _ = await fifo_xfer(self.dut, words, slots=slots)
        return level, free, got

    async def close(self):
        from test import stop, write_reg
        self.task.cancel()
        await stop(self.dut)
        for reg in (0, 1, 20, 21):
            await write_reg(self.dut, reg, 0)


class Host:
    """A host that only uses XFER: it pushes what fits in the room the last exchange reported, and pops what
    the level said was waiting."""

    def __init__(self, bench):
        self.bench, self.got, self.free = bench, [], 0

    async def exchange(self, words=()):
        words = list(words)
        n = min(len(words), self.free)
        level, free, got = await self.bench.xfer(words[:n], max(n, 8))
        self.got.extend(got)
        self.free = max(free - n, 0)
        return words[n:]

    async def send(self, words, poll=300):
        words = list(words)
        while True:
            words = await self.exchange(words)
            if not words:
                return
            await self.bench.wait(poll)

    async def collect(self, count, poll=500, limit=10**9):
        """Poll until `count` words have come in, or `limit` cycles pass. Returns what came."""
        end = self.bench.now() + limit
        while len(self.got) < count and self.bench.now() < end:
            await self.exchange()
            if len(self.got) < count:
                await self.bench.wait(poll)
        out, self.got = self.got[:count], self.got[count:]
        return out


def run_model(coro):
    """Run a host coroutine on a ModelBench: nothing in it ever suspends, so one send() finishes it."""
    try:
        coro.send(None)
    except StopIteration as done:
        return done.value
    raise RuntimeError("the model bench suspended")


# ------------------------------------------------------------------ ISO/IEC 7816-3 smart card, T=0
# Sources, read for this trial: ETSI TS 102 221 V16.4.0, which restates ISO/IEC 7816-3 for the UICC:
#   5.1.4   the terminal supplies CLK, 1 to 5 MHz, duty cycle 40% to 60%.
#   7.2.1   a character: I/O in state H before it; a start bit in state L, 8 data bits, an even parity bit
#           (even number of 1s including parity). Direct convention: logical 1 is H; inverse: logical 1 is
#           L. Bit order set by TS. The time origin is the start bit's leading edge; the receiver confirms
#           the start bit before 0.7 etu, and samples bit n (start = bit 1) at (n + 0.5 +-0.2) etu; the
#           transmitter's nth bit ends at (n +-0.2) etu. Character duration 10 +-0.2 etu plus a guard time,
#           during which both sides are receiving (I/O in state H).
#   7.2.2.1 T=0: at least 12 etu between the leading edges of two consecutive characters.
#   7.2.2.3 T=0 procedure bytes: ACK = INS (all remaining data), ACK = INS ^ FF (one byte), NULL 60, SW1 6X
#           or 9X (except 60) then SW2.
#   7.2.2.4 error signal: the receiver sets I/O to L at (10.5 +-0.2) etu after the start bit's leading edge,
#           for at least 1 and at most 2 etu. The transmitter checks I/O at (11 +-0.2) etu, and repeats the
#           character after a minimum delay of 2 etu. Not mandatory for the terminal during the ATR.
# From the search results that quoted the standard (not the standard itself): inverse TS is
#   (H) L H H L L L L L L H (H), value 3F, and a direct reader sees it as 03.
# From ISO/IEC 7816-3 as commonly quoted, NOT read here: RST stays low for at least 400 clock cycles after
#   the clock starts; the ATR starts 400 to 40,000 clock cycles after RST rises; the initial etu is
#   372 / f; the Fi and Di tables below; PPS = PPSS (FF), PPS0, optional PPS1-3, PCK making the XOR of all
#   PPS bytes 0; an accepted PPS is echoed; 16 etu between leading edges of characters in opposite directions.

FI = {1: 372, 2: 558, 3: 744, 4: 1116, 5: 1488, 6: 1860, 9: 512, 10: 768, 11: 1024, 12: 1536, 13: 2048}
DI = {1: 1, 2: 2, 3: 4, 4: 8, 5: 16, 6: 32, 7: 64, 8: 12, 9: 20}


def iso_bits(byte, inverse):
    """The 10 line levels of a character, start bit first: start L, 8 data bits, even parity."""
    data = [(byte >> k) & 1 for k in range(8)]
    if inverse:
        data = data[::-1]
    parity = sum(data) & 1
    logical = data + [parity]
    return [0] + ([1 - b for b in logical] if inverse else logical)


def iso_value(levels, inverse):
    """Decode the 9 levels after a start bit: (byte, parity ok)."""
    logical = [1 - b for b in levels] if inverse else list(levels)
    data = logical[:8][::-1] if inverse else logical[:8]
    return sum(b << k for k, b in enumerate(data)), sum(logical) % 2 == 0


class Card:
    """An ISO 7816-3 card, T=0, clocked by the reader's CLK: all its timing is counted in CLK rising edges.

    atr: the ATR bytes after TS. inverse: the convention. tx_bad: {index of a character the card sends:
    how many times to send it with bad parity first}. rx_reject: {index of a character the card receives:
    how many times to signal an error on it}. nulls: NULL bytes before each ACK. one_by_one: UPDATE BINARY
    data acknowledged a byte at a time with INS ^ FF. Every rule the reader breaks goes in self.errors."""

    def __init__(self, atr, inverse=False, atr_delay=1000, tx_bad=None, rx_reject=None, nulls=0,
                 one_by_one=False, lines=(0, 1, 2), max_repeat=4, accept_pps=True):
        self.io, self.clk_line, self.rst_line = lines
        self.atr, self.inverse, self.atr_delay = list(atr), inverse, atr_delay
        self.tx_bad, self.rx_reject = dict(tx_bad or {}), dict(rx_reject or {})
        self.nulls, self.one_by_one, self.max_repeat, self.accept_pps = nulls, one_by_one, max_repeat, accept_pps
        self.errors, self.log = [], []
        self.memory = bytearray(range(256))
        self.clk = self.rst = 0
        self.drive = 1
        self.bus = 1
        self.nclk = 0                 # CLK rising edges so far
        self.rise_t = []              # core cycles of recent CLK rises, for the frequency check
        self.high_since = self.fall_t = None
        self.last_fall_t = 0
        self.reset_state()
        self.state = "unpowered"
        self.tx_count = self.rx_count = 0
        self.signals = []             # (start etu, length etu) of every error signal the reader sent
        self.last_start = None        # (clk of a character's leading edge, 'rx' or 'tx')

    def reset_state(self):
        self.etu = 372
        self.state = "reset"
        self.rst_low_clk = 0
        self.txq, self.tx = [], None
        self.rx = None
        self.rxbuf = []
        self.app = "atr"
        self.drive = 1

    # ---- wire
    def step(self, t, out, oe):
        chip_io = pad(out, oe, self.io, 1)
        clk, rst = pad(out, oe, self.clk_line, 0), pad(out, oe, self.rst_line, 0)
        bus = chip_io & self.drive
        if clk and not self.clk:
            self.rise_t.append(t)
            self.rises = getattr(self, "rises", 0) + 1
            if len(self.rise_t) > 1 and self.rises > 2:
                period = self.rise_t[-1] - self.rise_t[-2]
                f = 50e6 / period
                if not 1e6 <= f <= 5e6:
                    self.errors.append(f"CLK at {f / 1e6:.2f} MHz at cycle {t}")
                if self.high_since is not None and self.fall_t is not None:
                    duty = (self.fall_t - self.high_since) / period
                    if not 0.4 <= duty <= 0.6:
                        self.errors.append(f"CLK duty {duty:.2f} at cycle {t}")
                del self.rise_t[:-2]
            self.high_since, self.fall_t = t, None
            self.on_clock(t, rst, bus)
        elif self.clk and not clk:
            self.fall_t = t
        self.clk, self.rst = clk, rst
        bus = chip_io & self.drive
        if bus != self.bus:
            self.on_edge(t, bus)
        self.bus = bus
        value = 0xFF & ~(1 << self.io) | (bus << self.io)
        return value

    def on_edge(self, t, level):
        if not level:
            self.last_fall_t = t
        if self.rx is not None and self.rx.get("edges") is not None:
            self.rx["edges"].append((t, level))

    # ---- clocked behaviour
    def on_clock(self, t, rst, bus):
        self.nclk += 1
        n = self.nclk
        if not rst:
            if self.state != "reset":
                self.reset_state()
            self.rst_low_clk += 1
            return
        if self.state == "unpowered":
            return  # put in with RST already high: wait for a reset
        if self.state == "reset":
            if self.rst_low_clk < 400:
                self.errors.append(f"RST low for only {self.rst_low_clk} CLK")
            self.state, self.rst_rise = "run", n
            self.txq = [0x3F if self.inverse else 0x3B] + self.atr
            self.next_tx = n + self.atr_delay
            return
        if self.tx is not None:
            self.tx_clock(t, n, bus)
        elif self.rx is not None:
            self.rx_clock(t, n, bus)
        elif not bus:
            self.rx_start(t, n)
        elif self.txq and n >= self.next_tx:
            self.tx_start(n)

    def gap_ok(self, n, kind):
        """The interval rules between leading edges, checked on the reader's characters."""
        if self.last_start is None:
            return
        before, what = self.last_start
        need = 12 if what == kind else 16
        if kind == "rx" and n - before < need * self.etu:
            self.errors.append(f"reader's character {(n - before) / self.etu:.2f} etu after the last {what} "
                               f"leading edge, under {need}")

    # card transmits
    def tx_start(self, n):
        byte = self.txq[0]
        bad = self.tx_bad.get(self.tx_count, 0) > 0
        bits = iso_bits(byte, self.inverse)
        if bad:
            bits[9] ^= 1
        self.tx = {"c0": n, "bits": bits, "byte": byte, "bad": bad, "low_at": None}
        self.last_start = (n, "tx")
        self.drive = 0

    def tx_clock(self, t, n, bus):
        tx, e = self.tx, self.etu
        k = (n - tx["c0"]) // e
        if k < 10:
            self.drive = tx["bits"][k]
            return
        self.drive = 1
        pos = (n - tx["c0"]) / e
        if pos == 10:  # the bus seen at this edge is still the card's own last bit
            return
        if not bus and tx["low_at"] is None:
            tx["low_at"] = pos
        if bus and tx["low_at"] is not None and tx.get("high_at") is None:
            tx["high_at"] = pos
        if n - tx["c0"] == 11 * e:  # the transmitter checks for an error signal at 11 etu
            tx["rejected"] = not bus
        done = tx.get("rejected") is not None and (not tx["rejected"] or tx.get("high_at") is not None)
        if not done:
            if n - tx["c0"] > 14 * e:
                self.errors.append("reader's error signal longer than 3 etu")
                tx["high_at"] = pos
            return
        if tx["rejected"]:
            start, length = tx["low_at"], tx["high_at"] - tx["low_at"]
            self.signals.append((start, length))
            if not 10.3 <= start <= 10.7 or not 1 <= length <= 2:
                self.errors.append(f"reader's error signal at {start:.2f} etu for {length:.2f} etu")
            if not tx["bad"]:
                self.errors.append(f"reader rejected a good character {tx['byte']:#04x}")
            self.log.append(("tx-rejected", tx["byte"]))
            self.tx_bad[self.tx_count] = self.tx_bad.get(self.tx_count, 0) - 1
            # repeat after at least 2 etu, from the end of the error signal
            self.next_tx = n + 2 * e + 1
        else:
            if tx["bad"]:
                self.errors.append(f"reader accepted bad parity on {tx['byte']:#04x}")
            self.log.append(("tx", tx["byte"]))
            self.txq.pop(0)
            self.tx_count += 1
            self.next_tx = tx["c0"] + 12 * e
            if not self.txq:
                self.tx_done()
        self.tx = None

    # card receives
    def rx_start(self, t, n):
        self.gap_ok(n, "rx")
        self.last_start = (n, "rx")
        self.rx = {"c0": n, "t0": self.last_fall_t, "levels": [], "edges": [], "sig": None}

    def rx_clock(self, t, n, bus):
        rx, e = self.rx, self.etu
        d = n - rx["c0"]
        if d == e // 2 and bus:
            self.errors.append("reader's start bit gone at 0.5 etu")
            self.rx = None
            return
        for k in range(1, 10):
            if d == k * e + e // 2:
                rx["levels"].append(bus)
        if d == 10 * e + e // 2 - 1:  # just before 10.5: decide on the error signal
            byte, ok = iso_value(rx["levels"], self.inverse)
            rx["byte"], rx["ok"] = byte, ok
            if not ok:
                self.errors.append(f"reader sent bad parity on {byte:#04x}")
            rx["reject"] = not ok or self.rx_reject.get(self.rx_count, 0) > 0
            # the line is the reader's until 10 etu: it must be released (H) by then
            for et, lv in rx["edges"]:
                pos = (et - rx["t0"]) * 1.0
                rx.setdefault("edge_pos", []).append((pos, lv))
            self.check_tx_edges(rx)
            if rx["reject"]:
                self.drive = 0
        if d == 12 * e and rx.get("reject"):
            self.drive = 1  # 1.5 etu of error signal
        if d == 11 * e and not rx.get("reject") and not bus:
            self.errors.append("I/O low in the guard time")
        if d >= 12 * e:
            byte = rx["byte"]
            if rx["reject"]:
                self.log.append(("rx-rejected", byte))
                if self.rx_reject.get(self.rx_count, 0) > 0:
                    self.rx_reject[self.rx_count] -= 1
            else:
                self.log.append(("rx", byte))
                self.rx_count += 1
                self.rx = None
                self.on_byte(byte, n)
                return
            self.rx = None

    def check_tx_edges(self, rx):
        """The reader's edges: each at a whole etu (+-0.2) from the leading edge, and none after 10 etu."""
        etu_cycles = self.etu * self.clk_period()
        for pos, lv in rx.get("edge_pos", []):
            if pos == 0:
                continue
            k = round(pos / etu_cycles)
            if abs(pos - k * etu_cycles) > 0.2 * etu_cycles or not 1 <= k <= 10:
                self.errors.append(f"reader's edge at {pos / etu_cycles:.3f} etu")

    def clk_period(self):
        return self.rise_t[-1] - self.rise_t[-2] if len(self.rise_t) > 1 else 12

    # ---- T=0 application, ISO 7816-3 and 7816-4 as far as it goes here
    def send(self, data, after):
        self.txq.extend(data)
        # the card answers no sooner than 16 etu after the reader's last leading edge (its own rule)
        self.next_tx = max(after - 0 * self.etu, self.last_start[0] + 16 * self.etu)

    def tx_done(self):
        if self.app == "atr":
            self.app = "first"
        elif self.app == "pps-echo":
            fi, di = FI[self.pps[2] >> 4], DI[self.pps[2] & 15]
            self.etu = fi // di
            self.app = "cmd"
        elif self.app == "data-out":
            pass

    def on_byte(self, b, n):
        self.rxbuf.append(b)
        buf = self.rxbuf
        if self.app == "first":
            if buf[0] == 0xFF and self.accept_pps:
                self.app = "pps"
            else:
                self.app = "cmd"
        if self.app == "pps":
            if len(buf) >= 2:
                need = 3 + bin(buf[1] & 0x70).count("1")
                if len(buf) == need:
                    x = 0
                    for v in buf:
                        x ^= v
                    if x:
                        self.errors.append(f"PPS check byte wrong: {buf}")
                    self.pps = list(buf)
                    self.rxbuf = []
                    self.app = "pps-echo"
                    self.send(list(buf), n)
            return
        if self.app == "cmd" and len(buf) == 5:
            self.header = list(buf)
            self.rxbuf = []
            cla, ins, p1, p2, p3 = buf
            self.log.append(("header", tuple(buf)))
            if ins == 0xB0:
                data = list(self.memory[p2:p2 + (p3 or 256)])
                self.app = "cmd"
                self.send([0x60] * self.nulls + [ins] + data + [0x90, 0x00], n)
            elif ins == 0xD6:
                self.app, self.want = "data-in", p3 or 256
                self.got = []
                self.send([0x60] * self.nulls + [ins ^ 0xFF if self.one_by_one else ins], n)
            else:
                self.send([0x6D, 0x00], n)
            return
        if self.app == "data-in":
            self.got.append(buf.pop())
            if len(self.got) == self.want:
                p2 = self.header[3]
                self.memory[p2:p2 + self.want] = bytes(self.got)
                self.app = "cmd"
                self.send([0x90, 0x00], n)
            elif self.one_by_one:
                self.send([self.header[1] ^ 0xFF], n)


# The terminal: ATR, PPS and T=0 TPDUs, from the same sources, on the reader firmware's character commands.
ISO_CLKH = 6


class Terminal:
    def __init__(self, bench):
        self.host = Host(bench)
        self.bench = bench
        self.events = []

    async def char(self, words, limit=4 * 10**6):
        """Send the commands, then wait for one character from the reader, skipping rejected copies."""
        await self.host.send(words)
        while True:
            got = await self.host.collect(1, poll=3000, limit=limit)
            assert got, "no word from the reader"
            w = got[0]
            if w >> 8 == 0x02:
                self.events.append(("rejected", w & 0xFF))
                continue
            return w

    async def chars(self, n, cmd=0x02):
        """Queue one receive of n characters and collect them."""
        out = [await self.char([cmd << 8 | n])]
        for _ in range(n - 1):
            out.append(await self.char([]))
        return out

    async def atr(self):
        ts = await self.char([0x0100])
        assert ts in (0x3B, 0x3F), f"TS {ts:#06x}"
        self.inverse = ts == 0x3F
        t0, = await self.chars(1)
        atr, y, k = [ts, t0], t0 >> 4, t0 & 15
        ta1, protocols, level = None, [], 1
        while True:
            got = await self.chars(bin(y).count("1")) if y else []
            assert all(w >> 8 == 0 for w in got), [hex(w) for w in got]
            atr += got
            fields = dict(zip([n for n in range(4) if (y >> n) & 1], got))
            if level == 1 and 0 in fields:
                ta1 = fields[0]
            if 3 not in fields:
                break
            protocols.append(fields[3] & 15)
            y, level = fields[3] >> 4, level + 1
        tck = any(protocols)  # TCK, when any protocol other than T=0 is offered
        rest = await self.chars(k + tck) if k + tck else []
        atr += rest
        self.atr_bytes, self.ta1, self.hist = atr, ta1, rest[:k]
        return atr

    async def pps(self, ta1):
        req = [0xFF, 0x10, ta1]
        req.append(req[0] ^ req[1] ^ req[2])
        await self.host.send([0x0400 | b for b in req])
        echo = await self.chars(4, cmd=0x03)
        assert all(w >> 8 == 0 for w in echo), [hex(w) for w in echo]
        echo = [w & 0xFF for w in echo]
        assert echo == req, f"PPS echo {echo}"
        etu = FI[ta1 >> 4] // DI[ta1 & 15]
        await self.host.send([0x0500, etu * 2 * ISO_CLKH])
        return etu

    async def tpdu(self, header, data=None):
        """One T=0 command: returns (data received, (SW1, SW2)). The reader takes each procedure (NULLs, and
        SW1 with its SW2) itself; the host acts on ACKs."""
        cla, ins, p1, p2, p3 = header
        reading = not data and p3
        await self.host.send([0x0400 | b for b in header] + [0x0700 | p3 if reading else 0x0600])
        out, data = [], list(data or [])
        while True:
            pb = await self.char([])
            assert pb >> 8 == 0, f"reader reported {pb:#06x}"
            if pb == 0x60:
                continue
            if pb == ins:  # all the remaining data
                if data:
                    await self.host.send([0x0400 | b for b in data] + [0x0600])
                    data = []
                else:  # the reader is already taking them, and the procedure after
                    for _ in range(p3):
                        out.append(await self.char([]) & 0xFF)
                continue
            if pb == ins ^ 0xFF:  # one byte
                await self.host.send([0x0400 | data.pop(0), 0x0600])
                continue
            if pb >> 4 in (6, 9):
                sw2 = await self.char([])
                return out, (pb, sw2 & 0xFF)
            raise AssertionError(f"procedure byte {pb:#04x}")


def iso_atr_bytes():
    """T0 = 0x13: TA1 present, 3 historical bytes. TA1 = 0x96: Fi 512, Di 32 offered."""
    return [0x13, 0x96, ord("S"), ord("P"), ord("L")]


async def iso_session(bench, card, pps=True):
    term = Terminal(bench)
    atr = await term.atr()
    assert atr[1:] == card.atr, f"ATR {atr}"
    etu = 372
    if pps:
        etu = await term.pps(term.ta1)
    data = [0xA5, 0x00, 0xFF, 0x3C, 0x81]
    _, sw = await term.tpdu([0x00, 0xD6, 0x00, 0x10, len(data)], data)
    assert sw == (0x90, 0x00), sw
    got, sw = await term.tpdu([0x00, 0xB0, 0x00, 0x0E, 8])
    assert sw == (0x90, 0x00), sw
    assert got == [0x0E, 0x0F] + data + [0x15], got
    _, sw = await term.tpdu([0x00, 0x12, 0, 0, 0])
    assert sw == (0x6D, 0x00), sw
    return term, etu


async def iso_error_session(bench, card):
    """Parity errors both ways after PPS: the card sends a data byte of READ BINARY with bad parity twice,
    and rejects a data byte of UPDATE BINARY twice. NULL procedure bytes and one-byte ACKs are on."""
    term = Terminal(bench)
    await term.atr()
    await term.pps(term.ta1)
    data = [0x11, 0x22, 0x33, 0x44, 0x55]
    _, sw = await term.tpdu([0x00, 0xD6, 0x00, 0x40, len(data)], data)
    assert sw == (0x90, 0x00), sw
    got, sw = await term.tpdu([0x00, 0xB0, 0x00, 0x40, 5])
    assert sw == (0x90, 0x00) and got == data, (got, sw)
    return term


def iso_bench_check(card, signals=0, rejected=0):
    assert not card.errors, card.errors[:5]
    assert len(card.signals) == signals, card.signals
    assert sum(1 for kind, _ in card.log if kind == "rx-rejected") == rejected, card.log


async def on_rtl(dut, prog, device, scenario, **setup):
    from test import reset
    await reset(dut)
    bench = await RtlBench(dut, device).setup(prog, **setup)
    try:
        return await scenario(bench)
    finally:
        await bench.close()


def on_model(prog, device, scenario, **setup):
    return run_model(scenario(ModelBench(prog, device, **setup)))


class Swap:
    """A device that can be replaced mid-test (a card pulled out and another put in)."""

    def __init__(self, device):
        self.device = device

    def step(self, t, out, oe):
        return self.device.step(t, out, oe)

    def wake(self, t):
        return device_wake(self.device, t)


async def iso_edges(bench, swap):
    """With no card (I/O stays high) the reset times out. A card with bad TS is reported. A bad ATR
    character isn't signalled (the terminal needn't during the ATR) but is reported. A card that rejects a
    byte more often than the reader repeats it ends with 0xE4bb."""
    host = Host(bench)
    await host.send([0x0100])
    assert await host.collect(1) == [0xE200]
    swap.device = Card([0x00], atr_delay=500)
    swap.device.step = _bad_ts(swap.device)
    await host.send([0x0100])
    got = await host.collect(1)
    assert got[0] >> 8 == 0xE1, [hex(w) for w in got]
    card = Card(iso_atr_bytes(), tx_bad={2: 1})
    swap.device = card
    term = Terminal(bench)
    term.host = host
    ts = await term.char([0x0100])
    assert ts == 0x3B
    got = await term.chars(5)
    assert got == [0x13, 0x0196, ord("S"), ord("P"), ord("L")], [hex(w) for w in got]
    card = Card(iso_atr_bytes(), rx_reject={4: 9})
    swap.device = card
    await term.atr()
    await host.send([0x0400 | b for b in (0x00, 0xB0, 0x00, 0x00, 0x01)])
    got = await host.collect(1)
    assert got == [0xE401], [hex(w) for w in got]  # P3, the 5th byte, given up on
    await bench.wait(20000)  # the card logs the last rejection at 12 etu
    return card


def _bad_ts(card):
    """TS replaced by a byte that is neither 3B nor 03 on the line."""
    step = card.step

    def wrapped(t, out, oe):
        if card.state == "run" and card.txq and card.txq[0] in (0x3B, 0x3F) and card.tx is None:
            card.txq[0] = 0x5A
        return step(t, out, oe)
    return wrapped


@cocotb_test()
async def test_iso7816_direct_session(dut):
    """Cold reset, ATR, PPS to Fi 512 / Di 32 (16 CLK an etu), UPDATE BINARY, READ BINARY and an unknown
    INS, direct convention. The card checks CLK's rate and duty, RST's low time, every edge of every
    character the reader sends to +-0.2 etu, the guard time and the gaps between leading edges."""
    card = Card(iso_atr_bytes())
    term, etu = await on_rtl(dut, firmware("stress_w_iso7816.s"), card, lambda b: iso_session(b, card),
                             nctx=2, odrain=1)
    assert etu == 16
    iso_bench_check(card)


@cocotb_test()
async def test_iso7816_inverse_with_errors(dut):
    """Inverse convention. After PPS the card sends a READ BINARY byte with bad parity twice (the reader
    must signal at 10.5 etu for 1 to 2 etu) and rejects an UPDATE BINARY byte twice (the reader must see
    it at 11 etu and repeat). NULL procedure bytes and one-byte ACKs (INS ^ FF)."""
    card = Card(iso_atr_bytes(), inverse=True, nulls=1, one_by_one=True, tx_bad={21: 2}, rx_reject={11: 2})
    term = await on_rtl(dut, firmware("stress_w_iso7816.s"), card, lambda b: iso_error_session(b, card),
                        nctx=2, odrain=1)
    iso_bench_check(card, signals=2, rejected=2)
    assert term.events == [("rejected", 0x22), ("rejected", 0x22)], term.events


@cocotb_test()
async def test_iso7816_failures(dut):
    """No card, a bad TS, an unsignalled ATR parity error, and a byte rejected past the reader's 5 tries."""
    swap = Swap(Card([], atr_delay=10**9))
    card = await on_rtl(dut, firmware("stress_w_iso7816.s", TSU=1), swap, lambda b: iso_edges(b, swap),
                        nctx=2, odrain=1)
    assert sum(1 for kind, _ in card.log if kind == "rx-rejected") == 5, card.log


# ------------------------------------------------------------------ Modbus RTU, inline
# Source, read for this trial: MODBUS over Serial Line Specification and Implementation Guide V1.02
# (Modbus.org, 2006):
#   2.5.1     RTU characters: 1 start bit, 8 data bits LSB first, 1 parity bit, 1 stop bit; even parity
#             required and the default. The maximum RTU frame is 256 bytes.
#   2.5.1.1   frames are separated by at least 3.5 character times of silence (t3.5); a silence of more
#             than 1.5 character times between two characters makes the frame incomplete, to be discarded
#             (t1.5). Above 19,200 baud, fixed values: 750 us for t1.5 and 1.750 ms for t3.5.
#   2.5.1.2   CRC: a 16-bit register preset to FFFF; each byte XORed into the low byte, then 8 shifts right,
#             XORing A001 after each shift that shifted out a 1. Sent low byte first.
#   2.1       address 0 is broadcast, and no reply is returned to a broadcast.
# From the MODBUS Application Protocol (from memory, not re-read for this trial): function 06, Write Single
# Register, is address, 06, register (2 bytes), value (2 bytes), and its normal reply is an echo of the
# request; function 03, Read Holding Registers, is register and count, replied to with a byte count and
# the values; an unsupported function gets an exception reply: function | 0x80 and code 01.

def modbus_crc(data):
    reg = 0xFFFF
    for byte in data:
        reg ^= byte
        for _ in range(8):
            lsb = reg & 1
            reg >>= 1
            if lsb:
                reg ^= 0xA001
    return reg


def modbus_frame(body):
    c = modbus_crc(body)
    return list(body) + [c & 0xFF, c >> 8]


def modbus_times(bit):
    """(t1.5, t3.5) in cycles for a bit time in cycles."""
    if 50e6 / bit > 19200 * 1.01:
        return 37500, 87500
    return round(16.5 * bit), round(38.5 * bit)


class UartTx:
    """8E1 transmitter. Each character is scheduled when queued: after the last one ends, or `t` if later,
    plus `gap` cycles. Exact whether it is asked every cycle or only at its changes (wake)."""

    def __init__(self, bit):
        self.bit, self.chars, self.free_at = bit, [], 0

    def put(self, t, byte, gap=0, bad_parity=False):
        bits = [0] + [(byte >> k) & 1 for k in range(8)]
        bits.append((sum(bits[1:]) & 1) ^ bad_parity)
        start = max(self.free_at, t) + gap
        self.chars.append((start, bits + [1]))
        self.free_at = start + 11 * self.bit

    def busy(self, t):
        return t < self.free_at

    def level(self, t):
        while self.chars and t >= self.chars[0][0] + 11 * self.bit:
            self.chars.pop(0)
        if self.chars and t >= self.chars[0][0]:
            start, bits = self.chars[0]
            return bits[(t - start) // self.bit]
        return 1

    def wake(self, t):
        """The next cycle the level may change."""
        for start, _ in self.chars:
            if t < start:
                return start
            if t < start + 11 * self.bit:
                return start + ((t - start) // self.bit + 1) * self.bit
        return None


class UartRx:
    """8E1 receiver: samples each bit's middle, from the line's recorded changes, so it is exact however
    sparsely it is called. chars: (start cycle, byte, parity ok, stop ok)."""

    def __init__(self, bit):
        self.bit, self.chars, self.edges, self.idle_from = bit, [], [(0, 1)], 0

    def at(self, x):
        level = 1
        for t, v in self.edges:
            if t > x:
                break
            level = v
        return level

    def step(self, t, level):
        if level != self.edges[-1][1]:
            self.edges.append((t, level))
        while True:
            falls = [e for e in self.edges if e[1] == 0 and e[0] >= self.idle_from]
            if not falls:
                return
            s = falls[0][0]
            half = self.bit // 2
            if t < s + half + 10 * self.bit:
                return
            if self.at(s + half):  # a glitch, not a start bit
                self.idle_from = s + 1
                continue
            bits = [self.at(s + half + k * self.bit) for k in range(1, 11)]
            data = bits[:8]
            ok = (sum(data) + bits[8]) % 2 == 0
            self.chars.append((s, sum(b << k for k, b in enumerate(data)), ok, bits[9] == 1))
            self.idle_from = s + half + 10 * self.bit
            self.edges = [e for e in self.edges if e[0] >= self.idle_from - 1] or [self.edges[-1]]
            if self.edges[0][0] > self.idle_from:
                self.edges.insert(0, (self.idle_from, bits[9]))


def modbus_frames(chars, bit, t15, t35):
    """Split received characters into frames by t3.5, as V1.02 2.5.1.1. Each frame: dict with bytes, start,
    end, ok (every character's parity and stop right and no silence over t1.5 inside), and crc_ok."""
    frames = []
    for start, byte, par, stop in chars:
        end = start + 11 * bit
        if frames and start - frames[-1]["end"] < t35:
            f = frames[-1]
            if start - f["end"] > t15:
                f["ok"] = False
                f["gaps"].append(start - f["end"])
            f["gap_max"] = max(f["gap_max"], start - f["end"])
        else:
            f = {"bytes": [], "start": start, "ok": True, "gaps": [], "gap_max": 0}
            frames.append(f)
        f["bytes"].append(byte)
        f["end"] = end
        f["ok"] = f["ok"] and par and stop
    for f in frames:
        b = f["bytes"]
        f["crc_ok"] = len(b) >= 3 and modbus_crc(b) == 0  # the CRC over data and its own CRC is 0
    return frames


class ModbusBench:
    """A master on lines 0 (its TX) and 1 (its RX), a slave on 4 (its RX) and 5 (its TX), and SPLICE between.
    The master sends each request after the bus has been quiet for `pause`, then waits for a reply or
    `timeout` cycles. The slave answers a whole, good frame addressed to it after t3.5 of silence, plus
    `turnaround`."""

    def __init__(self, bit, requests, slave_addr=0x11, pause=100000, timeout=None, turnaround=5000):
        self.bit = bit
        self.t15, self.t35 = modbus_times(bit)
        self.requests = list(requests)  # (bytes, {"bad_parity": i, "gaps": {i: cycles}})
        self.addr, self.pause, self.turnaround = slave_addr, pause, turnaround
        self.timeout = timeout or 40 * 11 * bit + 4 * self.t35
        self.mtx, self.stx = UartTx(bit), UartTx(bit)
        self.to_slave, self.to_master = UartRx(bit), UartRx(bit)
        self.regs = {k: 0x1000 + k for k in range(16)}
        self.state, self.ready_at, self.sent = "idle", 3000, []
        self.slave_seen = 0
        self.served = []   # requests the slave acted on

    def step(self, t, out, oe):
        self.to_slave.step(t, pad(out, oe, 4))
        self.to_master.step(t, pad(out, oe, 1))
        self.master(t)
        self.slave(t)
        m, s = self.mtx.level(t + 1), self.stx.level(t + 1)  # the levels the chip samples next
        return 0xFF & ~1 & ~(1 << 5) | m | s << 5

    def wake(self, t):
        """The transmitters' next changes, and a coarse poll for the master's and slave's decisions."""
        times = [w - 1 for w in (self.mtx.wake(t + 1), self.stx.wake(t + 1)) if w is not None]
        return min(times + [t + 2000])

    def master(self, t):
        if self.state == "idle" and t >= self.ready_at and self.requests:
            body, opt = self.requests.pop(0)
            for i, b in enumerate(body):
                self.mtx.put(t, b, opt.get("gaps", {}).get(i, 0), opt.get("bad_parity") == i)
            self.sent.append((t, list(body)))
            self.state, self.n_reply = "sending", len(self.to_master.chars)
        elif self.state == "sending" and not self.mtx.busy(t):
            self.state, self.since = "waiting", t
        elif self.state == "waiting":
            chars = self.to_master.chars
            quiet = not chars or t - (chars[-1][0] + 11 * self.bit) > self.t35
            got = len(chars) > self.n_reply
            if (got and quiet) or t - self.since > self.timeout:
                self.state, self.ready_at = "idle", t + self.pause

    def slave(self, t):
        chars = self.to_slave.chars
        if len(chars) == self.slave_seen or self.stx.busy(t):
            return
        if t - (chars[-1][0] + 11 * self.bit) <= self.t35:
            return
        frames = modbus_frames(chars[self.slave_seen:], self.bit, self.t15, self.t35)
        self.slave_seen = len(chars)
        for f in frames:
            b = f["bytes"]
            if not f["ok"] or not f["crc_ok"] or b[0] not in (0, self.addr):
                continue
            body = b[:-2]
            self.served.append(body)
            reply = self.serve(body)
            if b[0] != 0 and reply:
                for i, x in enumerate(modbus_frame(reply)):
                    self.stx.put(t, x, self.turnaround if i == 0 else 0)

    def serve(self, body):
        fc = body[1]
        if fc == 6 and len(body) == 6:
            self.regs[body[2] << 8 | body[3]] = body[4] << 8 | body[5]
            return body
        if fc == 3 and len(body) == 6:
            start, n = body[2] << 8 | body[3], body[4] << 8 | body[5]
            data = []
            for k in range(start, start + n):
                v = self.regs.get(k, 0)
                data += [v >> 8, v & 0xFF]
            return body[:2] + [2 * n] + data
        return [body[0], fc | 0x80, 0x01]

    def wires(self):
        """Frames on SPLICE's two outputs: (to the slave, to the master)."""
        return (modbus_frames(self.to_slave.chars, self.bit, self.t15, self.t35),
                modbus_frames(self.to_master.chars, self.bit, self.t15, self.t35))

    def done(self):
        return not self.requests and self.state == "idle"


MODBUS_SETUP = dict(nctx=3, pull=0x24, push=0x09)


async def modbus_run(bench_, dev, limit=4 * 10**7):
    """Let the master run through its requests."""
    while not dev.done() and bench_.now() < limit:
        await bench_.wait(5000)
    await bench_.wait(2 * dev.t35)
    return dev


MB_A, MB_R, MB_V = 0x11, 0x0001, 0x00FF   # the rule assembled into the firmware by default


def modbus_firmware(bit, **extra):
    return firmware("stress_w_modbus_inline.s", BIT=bit, T15=modbus_times(bit)[0], **extra)


def modbus_check_wires(dev):
    """Every frame SPLICE put out is whole (parity, stop, no silence over t1.5 inside)."""
    to_slave, to_master = dev.wires()
    for f in to_slave + to_master:
        assert f["ok"], f"frame {[hex(x) for x in f['bytes']]} broken: gaps {f['gaps']}"
    return to_slave, to_master


def modbus_basic(bit):
    """A write to the forced register, a read, and a write to another register."""
    write = [MB_A, 6, 0, MB_R, 0x12, 0x34]
    reqs = [(modbus_frame(write), {}),
            (modbus_frame([MB_A, 3, 0, 0, 0, 3]), {}),
            (modbus_frame([MB_A, 6, 0, 2, 0xBE, 0xEF]), {})]
    return reqs


def modbus_basic_check(dev):
    to_slave, to_master = modbus_check_wires(dev)
    sent = [b for _, b in dev.sent]
    assert len(to_slave) == 3 and len(to_master) == 3, (len(to_slave), len(to_master))
    assert all(f["crc_ok"] for f in to_slave + to_master)
    # the slave got V, and the master got its own request back as the echo
    assert to_slave[0]["bytes"] == modbus_frame([MB_A, 6, 0, MB_R, MB_V >> 8, MB_V & 0xFF])
    assert dev.regs[MB_R] == MB_V and dev.regs[2] == 0xBEEF, dev.regs
    assert to_master[0]["bytes"] == sent[0], [hex(x) for x in to_master[0]["bytes"]]
    # everything else passes unchanged; the read shows the forced value (only the echo is rewritten)
    assert to_slave[1]["bytes"] == sent[1] and to_slave[2]["bytes"] == sent[2]
    assert to_master[1]["bytes"] == modbus_frame([MB_A, 3, 6, 0x10, 0x00, MB_V >> 8, MB_V & 0xFF, 0x10, 0x02])
    assert to_master[2]["bytes"] == sent[2]
    # latency: one character, plus the start bit's detection and a few instructions
    for (t, _), f in zip(dev.sent, to_slave):
        assert f["start"] - t < 1.2 * 11 * dev.bit, f["start"] - t


def modbus_faults():
    good = [MB_A, 6, 0, MB_R, 0x55, 0xAA]
    bad_crc = modbus_frame(good)
    bad_crc[-1] ^= 0x40
    return [(bad_crc, {}),                                   # bad CRC on a matching write
            (modbus_frame(good), {"bad_parity": 3}),         # parity error on a matching write
            (modbus_frame([0, 6, 0, MB_R, 0x77, 0x77]), {}),  # broadcast: no reply, not the rule's slave
            (modbus_frame([MB_A, 0x2B, 0x0E, 1, 0]), {}),     # unsupported function: exception reply
            (modbus_frame(good), {})]                         # and the rule still works afterwards


def modbus_faults_check(dev):
    to_slave, to_master = dev.wires()
    sent = [b for _, b in dev.sent]
    assert len(to_slave) == 5, len(to_slave)
    # the bad CRC stays bad after the rewrite, so the slave ignores it
    assert to_slave[0]["bytes"][4:6] == [MB_V >> 8, MB_V & 0xFF] and not to_slave[0]["crc_ok"]
    # the parity error goes on as a parity error
    assert not to_slave[1]["ok"], to_slave[1]
    assert to_slave[2]["bytes"] == sent[2] and to_slave[3]["bytes"] == sent[3]
    assert dev.served == [sent[2][:-2], sent[3][:-2], [MB_A, 6, 0, MB_R, MB_V >> 8, MB_V & 0xFF]], dev.served
    assert len(to_master) == 2, [[hex(x) for x in f["bytes"]] for f in to_master]
    assert to_master[0]["bytes"] == modbus_frame([MB_A, 0xAB, 1]) and to_master[0]["ok"]
    assert to_master[1]["bytes"] == sent[4] and to_master[1]["ok"]
    for f in to_slave[2:] + to_slave[:1]:
        assert f["ok"], f


def modbus_gaps(bit):
    """At 19,200 baud with t1.5 and t3.5 as character times: a 1.2-character silence inside a frame is
    allowed and must survive, and a 2-character one breaks the frame, which must not come out whole."""
    char = 11 * bit
    write = modbus_frame([MB_A, 6, 0, MB_R, 0x12, 0x34])
    return [(write, {"gaps": {3: int(1.2 * char)}}),
            (write, {"gaps": {3: 2 * char}}),
            (write, {})]


def modbus_gaps_check(dev):
    to_slave, to_master = dev.wires()
    v = [MB_A, 6, 0, MB_R, MB_V >> 8, MB_V & 0xFF]
    good = [f for f in to_slave if f["ok"] and f["crc_ok"]]
    assert [f["bytes"] for f in good] == [modbus_frame(v)] * 2, [[hex(x) for x in f["bytes"]] for f in to_slave]
    assert dev.served == [v, v], dev.served
    assert [f["bytes"] for f in to_master if f["ok"] and f["crc_ok"]] == [dev.sent[0][1], dev.sent[2][1]]


async def modbus_case(bench_, dev):
    return await modbus_run(bench_, dev)


@cocotb_test()
async def test_modbus_inline_forces_a_register(dut):
    """115,200 baud, fixed t1.5 and t3.5. A write of 0x1234 to register 1 of slave 0x11 reaches the slave as
    0x00FF with a valid CRC, and the slave's echo reaches the master as 0x1234 with a valid CRC. A read and
    a write to another register pass unchanged. Every output frame is whole; latency about one character."""
    dev = ModbusBench(434, modbus_basic(434))
    await on_rtl(dut, modbus_firmware(434), dev, lambda b: modbus_case(b, dev), **MODBUS_SETUP)
    modbus_basic_check(dev)


@cocotb_test()
async def test_modbus_inline_keeps_errors(dut):
    """A bad CRC stays bad after the rewrite, a parity error goes on, a broadcast and an exception reply
    pass, and the rule works again afterwards."""
    dev = ModbusBench(434, modbus_faults())
    await on_rtl(dut, modbus_firmware(434), dev, lambda b: modbus_case(b, dev), **MODBUS_SETUP)
    modbus_faults_check(dev)


@cocotb_test()
async def test_modbus_inline_19200_gaps(dut):
    """19,200 baud with t1.5 and t3.5 in character times: a 1.2-character silence inside a request survives,
    a 2-character one breaks it and it doesn't come out as a good frame."""
    dev = ModbusBench(2604, modbus_gaps(2604))
    await on_rtl(dut, modbus_firmware(2604), dev, lambda b: modbus_case(b, dev), **MODBUS_SETUP)
    modbus_gaps_check(dev)


# ------------------------------------------------------------------ ONFI NAND, asynchronous mode 0
# Source, read for this trial: ONFI 2.2 (Open NAND Flash Interface Specification, revision 2.2, 2009):
#   table 22  asynchronous timing mode 0, in ns: tWP >= 50, tWH >= 30, tWC >= 100, tCLS >= 50, tCLH >= 20,
#             tALS >= 50, tALH >= 20, tDS >= 40, tDH >= 20, tRP >= 50, tREH >= 30, tRC >= 100, tREA <= 40,
#             tWHR >= 120, tRHW >= 200, tADL >= 200, tCLR >= 20, tAR >= 25, tRHOH >= 0 (data may change
#             as soon as RE# rises).
#   5.1       command set: Reset FFh, Read ID 90h, Read Parameter Page ECh, Read Status 70h, Read 00h-30h,
#             Page Program 80h-10h, Block Erase 60h-D0h.
#   5.6       Read ID with address 20h returns the ONFI signature 4Fh 4Eh 46h 49h; address 00h the JEDEC
#             manufacturer and device IDs.
#   5.7.1     parameter page: "ONFI" at bytes 0-3, bytes per page at 80-83, spare bytes at 84-85, pages per
#             block at 92-95, blocks per LUN at 96-99, address cycles at 101; bytes 254-255 a CRC-16 over
#             bytes 0-253, polynomial 8005h, initial value 4F4Eh, MSB first, no final XOR.
#   5.13      status: bit 6 RDY, bit 5 ARDY, bit 0 FAIL, bit 7 WP#.
# Not from the spec: the busy times below are short stand-ins (a real tR is tens of microseconds), the
# IDs and names are made up, and 00h after Read Status resumes data output, which the spec describes for
# Read Status during a read.

T_NS = 20
ONFI0 = dict(tWP=50, tWH=30, tWC=100, tCLS=50, tCLH=20, tALS=50, tALH=20, tDS=40, tDH=20, tRP=50, tREH=30,
             tRC=100, tREA=40, tWHR=120, tRHW=200, tADL=200, tCLR=20, tAR=25)


def onfi_crc(data):
    reg = 0x4F4E
    for byte in data:
        for k in range(7, -1, -1):
            bit = (byte >> k) & 1
            top = (reg >> 15) & 1
            reg = (reg << 1) & 0xFFFF
            if top ^ bit:
                reg ^= 0x8005
    return reg


def onfi_param_page(page=2048, spare=64, ppb=64, blocks=16):
    p = bytearray(256)
    p[0:4] = b"ONFI"
    p[4:6] = (0x02).to_bytes(2, "little")          # ONFI 1.0
    p[32:44] = b"SPLICE TEST "
    p[44:64] = b"STRESS-WILD NAND    "
    p[80:84] = page.to_bytes(4, "little")
    p[84:86] = spare.to_bytes(2, "little")
    p[92:96] = ppb.to_bytes(4, "little")
    p[96:100] = blocks.to_bytes(4, "little")
    p[100] = 1
    p[101] = 0x23                                  # 3 row and 2 column address cycles
    p[102] = 1
    p[129:131] = (0x0001).to_bytes(2, "little")    # timing mode 0
    p[254:256] = onfi_crc(p[:254]).to_bytes(2, "little")
    return bytes(p)


class Nand:
    """An ONFI target on IO0-7 (uio), CLE/ALE/WE#/RE# on AUX_OUT 0-3, checking the host's mode 0 timing.
    Data out is valid tREA after RE# falls, and the inverse of it before then and after RE# rises, so a
    sample taken early or late reads wrong."""

    uses_aux = True

    def __init__(self, page=2048, spare=64, ppb=64, blocks=16, t_r=1000, t_prog=2000, t_bers=3000,
                 bad_blocks=(), timing=ONFI0):
        self.page_size, self.full = page, page + spare
        self.ppb, self.blocks = ppb, blocks
        self.t_r, self.t_prog, self.t_bers = t_r, t_prog, t_bers
        self.bad = set(bad_blocks)
        self.timing = {k: -(-v // T_NS) for k, v in timing.items()}  # in whole cycles, rounded up
        self.trea = timing["tREA"] // T_NS
        self.array = {}
        self.param = onfi_param_page(page, spare, ppb, blocks)
        self.errors, self.log = [], []
        self.prev = None
        self.last = {}                 # signal -> cycle of its last change
        self.busy_until = 0
        self.fail = 0
        self.mode, self.out, self.optr = "none", b"", 0
        self.cmd, self.addr, self.reg = None, [], bytearray(b"\xff" * self.full)
        self.col = 0
        self.re_low = False
        self.valid_at = None
        self.prev_cycle = None         # kind of the last WE# cycle: "cmd", "addr" or "data"
        self.last_addr_rise = None
        self.data_out = 0xFF

    def err(self, t, text):
        self.errors.append(f"cycle {t}: {text}")

    def since(self, name, t):
        return t - self.last.get(name, -10**9)

    def check(self, t, name, ref, rule):
        if self.since(ref, t) < self.timing[rule]:
            self.err(t, f"{rule}: {self.since(ref, t) * T_NS} ns, needs {self.timing[rule] * T_NS}")

    def step(self, t, out, oe, aux):
        cle, ale, we, re = aux & 1, (aux >> 1) & 1, (aux >> 2) & 1, (aux >> 3) & 1
        now = {"cle": cle, "ale": ale, "we": we, "re": re, "oe": oe, "io": out & oe}
        if self.prev is None:
            self.prev = now
            for k in now:
                self.last[k] = -10**9
        p = self.prev
        # hold times after WE# rises: CLE, ALE and IO may not change for tCLH, tALH, tDH
        for k, rule in (("cle", "tCLH"), ("ale", "tALH"), ("io", "tDH"), ("oe", "tDH")):
            if now[k] != p[k] and self.since("we_rise", t) < self.timing[rule]:
                self.err(t, f"{rule}: {k} changed {self.since('we_rise', t) * T_NS} ns after WE# rose")
        if p["we"] and not we:  # WE# falls
            self.check(t, "we", "we_rise", "tWH")
            self.check(t, "we", "we_fall", "tWC")
            self.check(t, "we", "re_rise", "tRHW")
            self.last["we_fall"] = t
        if not p["we"] and we:  # WE# rises: the target latches
            self.check(t, "we", "we_fall", "tWP")
            if cle:
                self.check(t, "cle", "cle", "tCLS")
            if ale:
                self.check(t, "ale", "ale", "tALS")
            if oe != 0xFF:
                self.err(t, f"WE# rose with IO not driven (oe {oe:#04x})")
                if "we_rise" not in self.last or self.last["we_rise"] < 0:
                    self.startup = self.errors[-1]  # the first WE# rise of the run
            self.check(t, "io", "io", "tDS")
            self.check(t, "io", "oe", "tDS")
            self.last["we_rise"] = t
            self.latch(t, cle, ale, out & oe)
        if p["re"] and not re:  # RE# falls
            self.check(t, "re", "re_rise", "tREH")
            self.check(t, "re", "re_fall", "tRC")
            self.check(t, "re", "we_rise", "tWHR")
            if not cle:
                self.check(t, "cle", "cle", "tCLR")
            else:
                self.err(t, "RE# fell with CLE high")
            if not ale:
                self.check(t, "ale", "ale", "tAR")
            else:
                self.err(t, "RE# fell with ALE high")
            self.last["re_fall"] = t
            self.re_low = True
            self.data_out = self.next_byte(t)
            self.valid_at = t + self.trea
        if not p["re"] and re:  # RE# rises: data may go at once (tRHOH 0)
            self.check(t, "re", "re_fall", "tRP")
            self.last["re_rise"] = t
            self.re_low = False
            self.valid_at = None
        if self.re_low and oe:
            self.err(t, f"host drives IO ({oe:#04x}) while RE# is low")
        for k in now:
            if now[k] != p[k]:
                self.last[k] = t
        self.prev = now
        # the bus as the chip sees it next cycle: the target's byte while RE# is low and tREA has passed
        if self.re_low:
            value = self.data_out if t + 1 >= self.valid_at else self.data_out ^ 0xFF
        else:
            value = 0xFF ^ (self.data_out if self.mode != "none" else 0)  # stale, so a late sample is wrong
        return value

    def wake(self, t):
        if self.valid_at is not None and t + 1 < self.valid_at:
            return self.valid_at - 1
        return None

    # ---- the target's command behaviour
    def busy(self, t):
        return t < self.busy_until

    def latch(self, t, cle, ale, v):
        kind = "cmd" if cle else "addr" if ale else "data"
        if kind == "data" and self.prev_cycle == "addr":
            if t - self.last_addr_rise < self.timing["tADL"]:
                self.err(t, f"tADL: {(t - self.last_addr_rise) * T_NS} ns")
        if kind == "addr":
            self.last_addr_rise = t
        self.prev_cycle = kind
        if self.busy(t) and not (kind == "cmd" and v in (0x70, 0xFF)):
            self.err(t, f"{kind} {v:#04x} while busy")
            return
        self.log.append((kind, v))
        if kind == "cmd":
            self.command(t, v)
        elif kind == "addr":
            self.addr.append(v)
            if self.cmd == 0x90 and len(self.addr) == 1:
                ids = {0x00: bytes([0x2C, 0xF1, 0x80, 0x95, 0x02]), 0x20: b"ONFI"}
                self.mode, self.out, self.optr = "data", ids.get(v, b"\x00" * 4), 0
            elif self.cmd == 0x80 and len(self.addr) == 2:
                self.col = self.addr[0] | self.addr[1] << 8  # data input starts at the column given
            elif self.cmd == 0xEC and len(self.addr) == 1:
                self.busy_until = t + self.t_r
                self.mode, self.out, self.optr = "data", self.param * 3, 0
        elif kind == "data" and self.cmd == 0x80:
            if self.col < self.full:
                self.reg[self.col] = v
            self.col += 1

    def row(self):
        a = self.addr
        r = a[2] | a[3] << 8 | a[4] << 16 if len(a) >= 5 else a[0] | a[1] << 8 | a[2] << 16
        return r // self.ppb, r % self.ppb

    def command(self, t, v):
        if v == 0xFF:
            self.busy_until, self.fail, self.mode, self.cmd, self.addr = t + 500, 0, "none", None, []
        elif v == 0x70:
            self.saved, self.mode = (self.mode, self.out, self.optr), "status"
        elif v == 0x00:
            if self.mode == "status" and getattr(self, "saved", None):
                self.mode, self.out, self.optr = self.saved  # back to data output
            self.cmd, self.addr = 0x00, []
        elif v == 0x30 and self.cmd == 0x00 and len(self.addr) == 5:
            block, page = self.row()
            self.col = self.addr[0] | self.addr[1] << 8
            data = self.array.get((block, page), b"\xff" * self.full)
            self.mode, self.out, self.optr = "data", data, self.col
            self.busy_until = t + self.t_r
            self.log.append(("read", block, page, self.col))
        elif v == 0x80:
            self.cmd, self.addr, self.reg = 0x80, [], bytearray(b"\xff" * self.full)
            self.mode = "none"
        elif v == 0x10 and self.cmd == 0x80 and len(self.addr) == 5:
            block, page = self.row()
            self.fail = int(block in self.bad)
            if not self.fail:  # programming only clears bits
                old = self.array.get((block, page), b"\xff" * self.full)
                self.array[(block, page)] = bytes(a & b for a, b in zip(old, self.reg))
            self.busy_until, self.cmd = t + self.t_prog, None
            self.log.append(("program", block, page))
        elif v == 0x60:
            self.cmd, self.addr = 0x60, []
        elif v == 0xD0 and self.cmd == 0x60 and len(self.addr) == 3:
            block, _ = self.row()
            self.fail = int(block in self.bad)
            if not self.fail:
                for pg in range(self.ppb):
                    self.array.pop((block, pg), None)
            self.busy_until, self.cmd = t + self.t_bers, None
            self.log.append(("erase", block))
        elif v in (0x90, 0xEC):
            self.cmd, self.addr = v, []
        else:
            self.err(t, f"unexpected command {v:#04x}")

    def next_byte(self, t):
        if self.mode == "status":
            ready = not self.busy(t)
            return 0x80 | ready << 6 | ready << 5 | (self.fail if ready else 0)
        if self.busy(t):
            self.err(t, "data read while busy")
            return 0x00
        if self.mode == "data":
            b = self.out[self.optr] if self.optr < len(self.out) else 0x00
            self.optr += 1
            return b
        self.err(t, "RE# with no data to give")
        return 0x00


class NandHost:
    """The host's side of ONFI, from the spec's command definitions, over the firmware's bus-cycle words."""

    def __init__(self, bench):
        self.host, self.bench = Host(bench), bench

    async def cycles(self, words):
        await self.host.send(words)

    async def read(self, n):
        await self.host.send([0x0400 | (n & 0xFF)])
        words = await self.host.collect(n // 2, poll=1000, limit=400000)
        assert len(words) == n // 2, f"read {len(words)} of {n // 2} words"
        return [b for w in words for b in (w & 0xFF, w >> 8)]

    async def status(self):
        await self.cycles([0x0170])
        return (await self.read(2))[1]

    async def wait_ready(self, limit=200):
        for _ in range(limit):
            st = await self.status()
            if st & 0x40:
                return st
        raise AssertionError("never ready")

    async def reset(self):
        await self.cycles([0x01FF])
        return await self.wait_ready()

    async def read_id(self, addr, n):
        await self.cycles([0x0190, 0x0200 | addr])
        return await self.read(n)

    async def param_page(self):
        await self.cycles([0x01EC, 0x0200])
        await self.wait_ready()
        await self.cycles([0x0100])  # back to data output after Read Status
        return bytes(await self.read(256))

    def address(self, block, page, col, ppb):
        row = block * ppb + page
        return [0x0200 | col & 0xFF, 0x0200 | col >> 8, 0x0200 | row & 0xFF, 0x0200 | (row >> 8) & 0xFF,
                0x0200 | row >> 16]

    async def read_page(self, block, page, col, n, ppb):
        await self.cycles([0x0100] + self.address(block, page, col, ppb) + [0x0130])
        await self.wait_ready()
        await self.cycles([0x0100])
        return await self.read(n)

    async def program(self, block, page, col, data, ppb):
        await self.cycles([0x0180] + self.address(block, page, col, ppb) + [0x0300 | b for b in data] + [0x0110])
        return await self.wait_ready()

    async def erase(self, block, ppb):
        row = block * ppb
        await self.cycles([0x0160, 0x0200 | row & 0xFF, 0x0200 | (row >> 8) & 0xFF, 0x0200 | row >> 16, 0x01D0])
        return await self.wait_ready()


async def nand_session(bench, nand):
    h = NandHost(bench)
    st = await h.reset()
    assert st & 0x60 == 0x60 and not st & 1, hex(st)
    assert bytes(await h.read_id(0x20, 4)) == b"ONFI"
    assert (await h.read_id(0x00, 2)) == [0x2C, 0xF1]
    pp = await h.param_page()
    assert pp[:4] == b"ONFI" and onfi_crc(pp[:254]) == int.from_bytes(pp[254:256], "little"), pp[:8]
    page = int.from_bytes(pp[80:84], "little")
    ppb = int.from_bytes(pp[92:96], "little")
    assert (page, ppb) == (2048, 64)
    st = await h.erase(1, ppb)
    assert not st & 1, hex(st)
    data = [(k * 37 + 5) & 0xFF for k in range(32)]
    st = await h.program(1, 3, 0, data, ppb)
    assert not st & 1, hex(st)
    st = await h.program(1, 3, 2040, [0xA5, 0x5A, 0x00, 0xFF], ppb)  # partial page, at the end
    assert not st & 1
    got = await h.read_page(1, 3, 0, 32, ppb)
    assert got == data, got
    got = await h.read_page(1, 3, 2038, 8, ppb)
    assert got == [0xFF, 0xFF, 0xA5, 0x5A, 0x00, 0xFF, 0xFF, 0xFF], got
    st = await h.program(5, 0, 0, [0], ppb)  # a bad block: the target reports FAIL
    assert st & 1, hex(st)
    return h


def nand_errors(nand):
    """Every timing or protocol error, less the one stray WE# pulse at START: AUX_OUT reads 0 at reset and
    while stopped, so the active-low WE# and RE# on it are asserted until the firmware's first instruction."""
    return [e for e in nand.errors if e != getattr(nand, "startup", None)]


@cocotb_test()
async def test_onfi_nand_mode0(dut):
    """Reset, Read ID (ONFI signature and JEDEC IDs), the parameter page with its CRC, block erase, page
    program (and a partial program at the page's end), page reads at two columns, and FAIL from a bad
    block. The target checks every mode 0 timing of every bus cycle and that the host never drives IO
    while RE# is low."""
    nand = Nand(bad_blocks={5})
    await on_rtl(dut, firmware("stress_w_onfi_nand.s"), nand, lambda b: nand_session(b, nand))
    assert not nand_errors(nand), nand_errors(nand)[:5]
    assert getattr(nand, "startup", None), "expected the stray WE# pulse at START (AUX_OUT is 0 when stopped)"
