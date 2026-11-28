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

    def __init__(self, prog, device, nctx=1, odrain=0, pull=0, push=0):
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
            self.uio = readback(self.device.step(self.t, p["out"], p["oe"]), p["out"], p["oe"])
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


class RtlBench:
    """The RTL through its SPI port, with the device stepped every clock."""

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

        def stim(t, out, oe):
            return readback(self.device.step(self.now() - self.t0, out, oe), out, oe)
        self.task = cocotb.start_soon(capture(self.dut, 10**9, stim))
        await start(self.dut)
        return self

    def now(self):
        return get_sim_time("ns") // CYCLE_NS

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
            got = await self.host.collect(1, poll=400, limit=limit)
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
    """8E1 transmitter: characters queued with the idle time before each, in cycles."""

    def __init__(self, bit):
        self.bit, self.q, self.cur, self.level = bit, [], None, 1

    def put(self, byte, gap=0, bad_parity=False):
        bits = [0] + [(byte >> k) & 1 for k in range(8)]
        bits.append((sum(bits[1:]) & 1) ^ bad_parity)
        self.q.append((gap, bits + [1]))

    def busy(self):
        return bool(self.q) or self.cur is not None

    def step(self, t):
        if self.cur is None and self.q:
            gap, bits = self.q.pop(0)
            self.cur = [t + gap, bits]
        if self.cur is not None:
            start, bits = self.cur
            k = (t - start) // self.bit
            if t < start:
                self.level = 1
            elif k < len(bits):
                self.level = bits[k]
            else:
                self.level, self.cur = 1, None
        return self.level


class UartRx:
    """8E1 receiver sampling mid-bit. chars: (start cycle, byte, parity ok, stop ok)."""

    def __init__(self, bit):
        self.bit, self.chars, self.prev, self.start = bit, [], 1, None

    def step(self, t, level):
        if self.start is None:
            if self.prev and not level:
                self.start, self.bits = t, []
        else:
            d = t - self.start
            if d == self.bit // 2 and level:
                self.start = None  # a glitch
            elif d > self.bit // 2 and (d - self.bit // 2) % self.bit == 0:
                self.bits.append(level)
                if len(self.bits) == 10:
                    data = self.bits[:8]
                    ok = (sum(data) + self.bits[8]) % 2 == 0
                    self.chars.append((self.start, sum(b << k for k, b in enumerate(data)), ok, self.bits[9] == 1))
                    self.start = None
        self.prev = level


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
        m, s = self.mtx.step(t), self.stx.step(t)
        return 0xFF & ~1 & ~(1 << 5) | m | s << 5

    def master(self, t):
        if self.state == "idle" and t >= self.ready_at and self.requests:
            body, opt = self.requests.pop(0)
            for i, b in enumerate(body):
                self.mtx.put(b, opt.get("gaps", {}).get(i, 0), opt.get("bad_parity") == i)
            self.sent.append((t, list(body)))
            self.state, self.n_reply = "sending", len(self.to_master.chars)
        elif self.state == "sending" and not self.mtx.busy():
            self.state, self.since = "waiting", t
        elif self.state == "waiting":
            chars = self.to_master.chars
            quiet = not chars or t - (chars[-1][0] + 11 * self.bit) > self.t35
            got = len(chars) > self.n_reply
            if (got and quiet) or t - self.since > self.timeout:
                self.state, self.ready_at = "idle", t + self.pause

    def slave(self, t):
        chars = self.to_slave.chars
        if len(chars) == self.slave_seen or self.stx.busy():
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
                    self.stx.put(x, self.turnaround if i == 0 else 0)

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
