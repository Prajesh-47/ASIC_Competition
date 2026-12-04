# SPDX-FileCopyrightText: © 2026 Prajesh-47
# SPDX-License-Identifier: Apache-2.0
#
# Trial 3, primary 4: Apple Desktop Bus (lab/trial3/picks.md, lab/trial3/adb.md). Firmware only, on the frozen
# v2.1 chip. Kept out of the default run: make COCOTB_TEST_MODULES=test_t3_adb
#
# Every model and checker below was written from these sources and from picks.md's pass criteria, before the
# firmware, and not from it:
#   picks.md, primary 4: one open-collector wire; bit cell 100 us, a 0 is ~65 us low then ~35 us high, a 1 is
#     ~35 us low then ~65 us high; attention ~800 us low then a sync ~65 us high; command byte = 4-bit
#     address, 2-bit command, 2-bit register, then a stop bit; global reset >= 3 ms low; host cells +-3%;
#     a device answers after Tlt (160-240 us, ~200) with a start bit, 2-8 data bytes and a stop bit, and must
#     accept host cells +-30% off; SendReset, Flush, Listen and Talk on registers 0-3; SRQ = a device holds
#     the stop bit of another device's command low to ~300 us, the host polls to find it, and register 3's
#     SRQ enable is honoured; a device that reads the line low while driving it high aborts; address
#     resolution with two devices sharing address 3.
#   Apple TN HW01 "ADB - The Untold Story" (read for this trial): Tlt "close to 200 us", devices faster than
#     the 140 us minimum fail; SRQ = hold the bus low for 300 us after the stop bit; collision = the bus low
#     while the device drives it high, then stop transmitting at once; Talk R3 returns a random 4-bit value in
#     the address field; a device that collided ignores the next Listen R3 $FE, and $FE moves a device only
#     if it has sent a complete packet since its last collision; never adopt $FE as a handler; obey a
#     handler change only for a protocol it speaks; no answer to Talk R0 without new data; SendReset puts
#     every device back to its default address and handler; the address-resolution walk (Talk R3, Listen R3
#     $FE to a free address, verify, repeat until the shared address is silent, move the last one back).
#   Inside Macintosh: Devices, ADB Manager (read for this trial): register 3 = bit 15 reserved 0, bit 14
#     exceptional event (1 if unused), bit 13 SRQ enable, bit 12 reserved 0, bits 11-8 address, 7-0
#     handler; handler $00 = change address and enable bit, $FD = move if the activator is pressed, $FE =
#     move if no collision, $FF = self-test; new addresses are $8-$E; command byte bits 7-4 address, 3-2
#     command, 1-0 register; Flush empties pending user input.
#   From memory, not re-read (marked here): Talk/Listen codes 11rr/10rr, Flush 0001, SendReset 0000;
#     Tlt 140-260 us from the 1985 FDB spec (found in search results, not opened); keyboard R0 = two key
#     bytes, bit 7 = key up, $FF = no key; mouse R0 = button (0 = down) + 7-bit Y, then 1 + 7-bit X;
#     keyboard R2 bits 2-0 are the LEDs.
#
# Simulation can't show: a real Macintosh or IIgs, real Apple peripherals, the real line's analogue edges
# (the bus below has a fixed pull-up rise), or 10 minutes of use. See lab/trial3/adb.md.

import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_stress_wild import Host, ModelBench, RtlBench, cocotb_test, firmware, run_model  # noqa: E402

US = 50  # cycles a microsecond at 50 MHz


def us(t):
    return t / US


# ------------------------------------------------------------------ a wired-AND bus of agents
class Delay:
    def __init__(self, n):
        self.n = max(int(round(n)), 1)


class Until:
    """Resume when the bus is at `level` (at once if it already is), or at `deadline` with None."""

    def __init__(self, level, deadline=None):
        self.level, self.deadline = level, deadline


class Agent:
    """A process on the bus: a generator that yields Delay or Until, and pulls the bus low with self.low."""

    def __init__(self, name):
        self.name, self.low, self.errors = name, False, []
        self.bus = self.gen = self.wait = None
        self.due = None

    def attach(self, bus):
        self.bus = bus
        self.gen = self.proc()
        self.advance(None)

    @property
    def t(self):
        return self.bus.t

    def advance(self, value):
        while True:
            w = self.gen.send(value)
            if isinstance(w, Delay):
                self.wait, self.due = w, self.bus.t + w.n
                return
            if self.bus.level == w.level:
                value = self.bus.t
                continue
            self.wait, self.due = w, w.deadline
            return

    def error(self, text):
        self.errors.append(f"{us(self.t):.1f} us: {text}")


class AdbBus:
    """One open-collector ADB wire with a pull-up: low if the chip pulls any of `lines` low or any agent pulls,
    and back high `rise` cycles after the last one lets go. step() is the bench's device interface."""

    def __init__(self, agents, lines=(0,), rise=10):
        self.agents, self.lines, self.rise = list(agents), tuple(lines), rise
        self.t, self.level, self.rise_at, self.chip = 0, 1, None, False
        self.edges = []  # (cycle, level) on the wire
        self.chip_edges = []  # (cycle, pulling low) per change of the chip's own drive
        for a in self.agents:
            a.attach(self)

    def _compute(self):
        if self.chip or any(a.low for a in self.agents):
            self.rise_at = None
            return 0
        if self.level == 0:
            if self.rise_at is None:
                self.rise_at = self.t + self.rise
            if self.t >= self.rise_at:
                self.rise_at = None
                return 1
            return 0
        return 1

    def step(self, t, out, oe):
        try:
            return self._step(t, out, oe)
        except BaseException:
            import traceback
            traceback.print_exc()      # an RTL bench task's exception is otherwise only seen as a cancel
            raise

    def _step(self, t, out, oe):
        self.t = t
        chip = any((oe >> n) & 1 and not (out >> n) & 1 for n in self.lines)
        if chip != self.chip:
            self.chip_edges.append((t, chip))
        self.chip = chip
        for _ in range(200):
            moved = False
            for a in self.agents:
                if a.due is not None and a.due <= t:
                    a.due = None
                    a.advance(t if isinstance(a.wait, Delay) else None)
                    moved = True
            level = self._compute()
            if level != self.level:
                self.level = level
                self.edges.append((t, level))
                for a in self.agents:
                    if isinstance(a.wait, Until) and a.wait.level == level:
                        a.due = None
                        a.advance(t)
                moved = True
            if not moved:
                break
        value = 0xFF
        for n in self.lines:
            if not self.level:
                value &= ~(1 << n)
        return value

    def wake(self, t):
        times = [a.due for a in self.agents if a.due is not None]
        if self.rise_at is not None:
            times.append(self.rise_at)
        return min(times) if times else None

    @property
    def errors(self):
        return [f"{a.name}: {e}" for a in self.agents for e in a.errors]


def run_agents(bus, cycles):
    """The bus with no chip on it, stepped from wake to wake."""
    t = getattr(bus, "cursor", 0)
    end = t + cycles
    while t < end:
        bus.step(t, 0xFF, 0)
        w = bus.wake(t)
        t = end if w is None else max(w, t + 1)
    bus.cursor = t


# ------------------------------------------------------------------ bit cells
def bits_of(value, n):
    return [(value >> (n - 1 - k)) & 1 for k in range(n)]


def value_of(bits):
    v = 0
    for b in bits:
        v = v << 1 | b
    return v


def receive_cells(agent, first_fall, end_gap=160 * US, stuck=400 * US):
    """Cells on the wire from a known falling edge until the line stays high `end_gap` after a rise.
    Returns (bits, lows, cells, stop_low): every cell closed by a fall is decoded as low < high (the ratio,
    so any cell time decodes); the last cell, with no fall after it, is the stop bit and its low time."""
    falls, lows, highs = [first_fall], [], []
    while True:
        r = yield Until(1, agent.t + stuck)
        if r is None:
            agent.error("line stuck low inside a frame")
            return None
        lows.append(r - falls[-1])
        f = yield Until(0, r + end_gap)
        if f is None:
            break
        highs.append(f - r)
        falls.append(f)
    bits = [int(lo < hi) for lo, hi in zip(lows, highs)]
    cells = [b - a for a, b in zip(falls, falls[1:])]
    return bits, lows[:len(highs)], cells, lows[-1]


# ------------------------------------------------------------------ reference host
class Op:
    def __init__(self, kind, cmd=0, data=None, scale=1.0, tlt=200):
        self.kind, self.cmd, self.data, self.scale, self.tlt = kind, cmd, data, scale, tlt
        self.done = False
        self.reply = None      # Talk: the data bytes, or None for no answer
        self.srq = False
        self.srq_low = None    # stop bit low time, us, when extended
        self.tlt_seen = None   # device's stop-to-start, us
        self.cells = []        # device's bit cells, us
        self.lows = []
        self.bad = None        # why a device frame was rejected


def talk(addr, reg):
    return addr << 4 | 0xC | reg


def listen(addr, reg):
    return addr << 4 | 0x8 | reg


def flush(addr):
    return addr << 4 | 0x1


SEND_RESET = 0x00


class RefHost(Agent):
    """An ADB host built from the sources above: attention, sync, command, stop, then for Talk the device's
    answer (or a timeout) and for Listen its own data after Tlt. `scale` stretches every host time, for the
    device's +-30% acceptance test. It checks the device's Tlt and cells and reports SRQ."""

    def __init__(self, name="host", gap=400):
        super().__init__(name)
        self.queue, self.gap = [], gap

    def submit(self, op):
        self.queue.append(op)
        return op

    def proc(self):
        while True:
            if not self.queue:
                yield Delay(10 * US)
                continue
            op = self.queue.pop(0)
            if op.kind == "reset":
                self.low = True
                yield Delay(3200 * US)
                self.low = False
                yield Until(1)
                yield Delay(5000 * US)  # devices come back
            else:
                yield from self.transaction(op)
            op.done = True
            yield Delay(self.gap * US)

    def send_bit(self, bit, cell, s):
        self.low = True
        lo = round((35 if bit else 65) * US * s)
        yield Delay(lo)
        self.low = False
        yield Delay(cell - lo)

    def transaction(self, op):
        s = op.scale
        cell = round(100 * US * s)
        self.low = True
        yield Delay(800 * US * s)
        self.low = False
        yield Delay(65 * US * s)
        for b in bits_of(op.cmd, 8):
            yield from self.send_bit(b, cell, s)
        stop_fall = self.t
        self.low = True
        yield Delay(65 * US * s)
        self.low = False
        rise = yield Until(1, self.t + 1000 * US)
        if rise is None:
            self.error("bus held low after the stop bit")
            return
        low = rise - stop_fall
        if low > (65 * s + 30) * US:
            op.srq, op.srq_low = True, us(low)
        code = (op.cmd >> 2) & 3
        if code == 3:      # Talk: a start bit within Tlt, or nothing
            f = yield Until(0, rise + 300 * US)
            if f is None:
                return
            op.tlt_seen = us(f - rise)
            got = yield from receive_cells(self, f)
            if got is None:
                op.bad = "stuck"
                return
            bits, lows, cells, stop_low = got
            op.cells, op.lows = [us(c) for c in cells], [us(x) for x in lows]
            data = bits[1:]
            if not bits or bits[0] != 1:
                op.bad = f"no start bit: {bits}"
            elif len(data) % 8 or not 2 <= len(data) // 8 <= 8:
                op.bad = f"{len(data)} data bits"
            elif not 40 <= us(stop_low) <= 90:
                op.bad = f"stop bit low {us(stop_low):.1f} us"
            else:
                op.reply = [value_of(data[i:i + 8]) for i in range(0, len(data), 8)]
        elif code == 2 and op.data is not None:   # Listen: our own start bit, data, stop bit after Tlt
            yield Delay(op.tlt * US * s)
            yield from self.send_bit(1, cell, s)
            for byte in op.data:
                for b in bits_of(byte, 8):
                    yield from self.send_bit(b, cell, s)
            self.low = True
            yield Delay(65 * US * s)
            self.low = False
            yield Until(1)


# ------------------------------------------------------------------ reference devices
KEYBOARD, MOUSE = "keyboard", "mouse"


class RefDevice(Agent):
    """An ADB keyboard (address 2, handler 1) or mouse (address 3, handler 1) built from the sources above.
    It checks the host's timing to picks.md's +-3% (attention, sync, cells, low times, stop bit), Tlt before
    Listen data, and reset >= 3 ms, and logs every rule broken in self.errors."""

    HANDLERS = {KEYBOARD: (1, 2, 3), MOUSE: (1, 2)}

    def __init__(self, kind, name=None, seed=1, tlt=200, cell=100, srq_en=True):
        super().__init__(name or kind)
        self.kind, self.rng, self.tlt, self.cell = kind, random.Random(seed), tlt, cell
        self.default_addr = 2 if kind == KEYBOARD else 3
        self.events = []          # pending register 0 reports, 16 bits each
        self.log = []             # (us, what)
        self.listened = []        # (register, bytes) the host wrote to us
        self.answered = 0
        self.stats = {}           # what -> [min, max] of every host time checked, us
        self.resets = []          # global reset low times seen, us
        self.r1 = None            # register 1, as a list of 2-8 bytes, for the host's long-answer test
        self.reset_state()
        self.srq_en = srq_en

    def reset_state(self):
        self.addr, self.handler, self.srq_en = self.default_addr, 1, True
        self.r2 = 0xFFFF
        self.collided = False
        self.events = []

    def reg3(self):
        return 0x4000 | (0x2000 if self.srq_en else 0) | self.rng.randrange(16) << 8 | self.handler

    def check(self, what, got_us, want_us, tol=0.03 * 100):
        key = " ".join(w for w in what.split() if not w.isdigit())
        st = self.stats.setdefault(key, [got_us, got_us])
        st[0], st[1] = min(st[0], got_us), max(st[1], got_us)
        if abs(got_us - want_us) > tol:
            self.error(f"{what} {got_us:.2f} us, want {want_us} +-{tol}")

    def proc(self):
        while True:
            fall = yield Until(0)
            rise = yield Until(1)
            low = us(rise - fall)
            if low >= 3000:
                self.log.append((us(rise), "reset"))
                self.resets.append(low)
                self.reset_state()
                continue
            if low > 1100:
                self.error(f"low for {low:.0f} us: too long for attention, too short for reset")
                continue
            if low < 500:
                continue      # someone else's bits, or an SRQ
            self.check("attention", low, 800, 24)
            yield from self.command(rise)

    def command(self, att_rise):
        f = yield Until(0, self.t + 200 * US)
        if f is None:
            self.error("no sync end")
            return
        self.check("sync", us(f - att_rise), 65, 65 * 0.03)
        bits = []
        for k in range(8):
            r = yield Until(1, self.t + 200 * US)
            if r is None:
                self.error("cell stuck low")
                return
            nf = yield Until(0, self.t + 200 * US)
            if nf is None:
                self.error("command cut short")
                return
            lo, cell = us(r - f), us(nf - f)
            b = int(lo < cell - lo)
            self.check(f"command bit {k} cell", cell, 100)
            self.check(f"command bit {k} low", lo, 35 if b else 65)
            bits.append(b)
            f = nf
        cmd = value_of(bits)
        addr, code, reg = cmd >> 4, (cmd >> 2) & 3, cmd & 3
        mine = addr == self.addr
        stop_fall = f
        srq = self.srq_en and self.events and not mine and cmd & 0xF != 0
        if srq:
            self.low = True
            yield Delay(stop_fall + 300 * US - self.t)
            self.low = False
            self.log.append((us(stop_fall), f"srq on {cmd:02x}"))
        r = yield Until(1, self.t + 1000 * US)
        if r is None:
            self.error("stop bit stuck low")
            return
        stop_low = us(r - stop_fall)
        if not srq and stop_low < 100:
            self.check("stop bit low", stop_low, 65)
        if cmd & 0xF == 0:
            self.log.append((us(r), "SendReset"))
            self.reset_state()
            return
        if not mine:
            return
        if cmd & 0xF == 1:
            self.log.append((us(r), "flush"))
            self.events = []
        elif code == 3:
            yield from self.answer(reg, r)
        elif code == 2:
            yield from self.take(reg, r)

    def data_for(self, reg):
        if reg == 0:
            return self.events[0] if self.events else None
        if reg == 1:
            return self.r1
        if reg == 2 and self.kind == KEYBOARD:
            return self.r2
        if reg == 3:
            return self.reg3()
        return None

    def answer(self, reg, stop_rise):
        word = self.data_for(reg)
        if word is None:
            return
        data = word if isinstance(word, list) else [word >> 8, word & 0xFF]
        yield Delay(stop_rise + self.tlt * US - self.t)
        if not self.bus.level:
            self.log.append((us(self.t), "bus busy at start"))
            self.collided = True
            return
        cell = round(self.cell * US)
        for k, b in enumerate([1] + [x for byte in data for x in bits_of(byte, 8)]):
            start = self.t
            self.low = True
            lo = round(cell * (0.35 if b else 0.65))
            yield Delay(lo)
            self.low = False
            r = yield Until(1, self.t + 5 * US)       # driving high: the bus must follow
            if r is None:
                self.collided = True
                self.log.append((us(self.t), f"collision in bit {k}"))
                return
            f = yield Until(0, start + cell - 2 * US)
            if f is not None:
                self.collided = True
                self.log.append((us(self.t), f"collision in bit {k} (high part)"))
                return
            yield Delay(start + cell - self.t)
        self.low = True
        yield Delay(round(cell * 0.65))
        self.low = False
        self.collided = False
        self.answered += 1
        if reg == 0:
            self.events.pop(0)
        self.log.append((us(self.t), f"talk r{reg} {bytes(data).hex()}"))

    def take(self, reg, stop_rise):
        f = yield Until(0, stop_rise + 400 * US)
        if f is None:
            self.error("Listen without data")
            return
        tlt = us(f - stop_rise)
        if not 140 <= tlt <= 260:
            self.error(f"host Tlt before Listen data {tlt:.1f} us")
        got = yield from receive_cells(self, f)
        if got is None:
            return
        bits, lows, cells, stop_low = got
        for c in cells:
            self.check("listen cell", us(c), 100)
        data = bits[1:]
        if not bits or bits[0] != 1 or len(data) % 8 or not 2 <= len(data) // 8 <= 8:
            self.error(f"bad Listen frame {bits}")
            return
        self.check("listen stop bit low", us(stop_low), 65)
        data = [value_of(data[i:i + 8]) for i in range(0, len(data), 8)]
        self.listened.append((reg, data))
        word = data[0] << 8 | data[1]
        if reg == 2 and self.kind == KEYBOARD:
            self.r2 = (self.r2 & ~7) | (word & 7)
        elif reg == 3:
            h, new = word & 0xFF, (word >> 8) & 0xF
            if h == 0x00:
                self.addr, self.srq_en = new, bool(word & 0x2000)
            elif h == 0xFE:
                if not self.collided:
                    self.addr = new
            elif h in (0xFD, 0xFF):
                pass
            elif h in self.HANDLERS[self.kind]:
                self.handler = h
            self.log.append((us(self.t), f"listen r3 {word:04x} -> addr {self.addr} handler {self.handler}"))


class Jammer(Agent):
    """Pulls the bus low for 40 us, 45 us after the k-th falling edge it sees once armed: another device
    talking over a transmitter, to test that the transmitter sees the bus low while it drives high."""

    def __init__(self):
        super().__init__("jammer")
        self.k = None
        self.jams = []

    def proc(self):
        while True:
            if self.k is None:
                yield Delay(50 * US)
                continue
            n = 0
            while n < self.k:
                yield Until(0)
                n += 1
                if n < self.k:
                    yield Until(1)
            yield Delay(45 * US)
            self.low = True
            self.jams.append(self.t)
            yield Delay(40 * US)
            self.low = False
            self.k = None


# ------------------------------------------------------------------ host procedures (Python, from TN HW01)
class AgentBench:
    """Reference agents only, no chip: checks the models against each other."""

    def __init__(self, bus):
        self.bus = bus

    def now(self):
        return self.bus.t

    async def wait(self, n):
        run_agents(self.bus, int(n))


async def do(bench, host, op):
    host.submit(op)
    while not op.done:
        await bench.wait(1000 * US)
    return op


async def talk_reg(bench, host, addr, reg, **kw):
    return await do(bench, host, Op("x", talk(addr, reg), **kw))


async def listen_reg(bench, host, addr, reg, word, **kw):
    return await do(bench, host, Op("x", listen(addr, reg), data=[word >> 8, word & 0xFF], **kw))


async def resolve(bench, host):
    """The address-resolution walk from TN HW01 and the ADB Manager: find who answers Talk R3, then for each
    used address move one device at a time to a free address with Listen R3 $FE until the address goes
    quiet, and move the last one moved back. Returns (addresses in use, moves)."""
    used = set()
    for a in range(1, 16):
        op = await talk_reg(bench, host, a, 3)
        if op.reply:
            used.add(a)
    moves = []
    for a in sorted(used):
        last = None
        while True:
            free = [n for n in range(14, 7, -1) if n not in used]
            if not free:
                break
            new = free[0]
            await listen_reg(bench, host, a, 3, (0x20 | new) << 8 | 0xFE)
            op = await talk_reg(bench, host, new, 3)
            if not op.reply:
                break
            used.add(new)
            moves.append((a, new))
            last = new
            op = await talk_reg(bench, host, a, 3)
            if not op.reply:
                break
        if last is not None:
            await listen_reg(bench, host, last, 3, (0x20 | a) << 8 | 0xFE)
            used.discard(last)
            moves.append((last, a))
    return used, moves


async def srq_poll(bench, host, addrs, active):
    """Talk R0 to the active device; while an SRQ comes back, poll the others in turn (ADB Manager)."""
    got = []
    op = await talk_reg(bench, host, active, 0)
    if op.reply:
        got.append((active, op.reply))
    srq = op.srq
    for a in [x for x in addrs if x != active]:
        if not srq:
            break
        op = await talk_reg(bench, host, a, 0)
        if op.reply:
            got.append((a, op.reply))
        srq = op.srq
    return got, op.srq


def mouse_word(dx, dy, button=False):
    return (0 if button else 0x8000) | (dy & 0x7F) << 8 | 0x80 | (dx & 0x7F)


def key_word(code, up=False):
    return (code | (0x80 if up else 0)) << 8 | 0xFF


def check_models():
    """The reference host against the reference devices: a keyboard and two mice at address 3."""
    host, kb = RefHost(), RefDevice(KEYBOARD)
    m1, m2 = RefDevice(MOUSE, "mouse1", seed=5), RefDevice(MOUSE, "mouse2", seed=9, tlt=190)
    bus = AdbBus([host, kb, m1, m2])
    bench = AgentBench(bus)

    async def scenario():
        await do(bench, host, Op("reset"))
        used, moves = await resolve(bench, host)
        kb.events.append(key_word(0x00))
        got, srq = await srq_poll(bench, host, sorted(used), 3)
        return used, moves, got, srq
    used, moves, got, srq = run_model(scenario())
    print("used", sorted(used), "moves", moves, "got", got, "srq", srq)
    print("addresses", kb.addr, m1.addr, m2.addr, "logs", m1.log[-3:], m2.log[-3:])
    assert not bus.errors, bus.errors[:5]
    assert len({kb.addr, m1.addr, m2.addr}) == 3


# ------------------------------------------------------------------ benches for the chip
DEV_SETUP = dict(nctx=2, odrain=1, pull=1 << 2, push=1)   # keyboard: host FIFO -> link 0 -> mouse


async def on_rtl(dut, prog, bus, scenario, **setup):
    from test import reset
    await reset(dut)
    bench = await RtlBench(dut, bus).setup(prog, **setup)
    try:
        return await scenario(bench)
    finally:
        await bench.close()


def on_model(prog, bus, scenario, **setup):
    return run_model(scenario(ModelBench(prog, bus, sparse=True, **setup)))


def key_event(code, up=False):
    """The device firmware's host word for a key: the code in the high byte, bit 7 clear."""
    return (code | (0x80 if up else 0)) << 8


def word_of(reply):
    return reply[0] << 8 | reply[1] if reply else None


def check_device_frames(ops, tlt=(160, 240)):
    """Every answer the chip gave: Tlt inside picks.md's window, cells 100 us +-3%, low times right."""
    out = []
    for op in ops:
        assert op.bad is None, (hex(op.cmd), op.bad)
        if op.tlt_seen is not None:
            assert tlt[0] <= op.tlt_seen <= tlt[1], (hex(op.cmd), op.tlt_seen)
            assert all(97 <= c <= 103 for c in op.cells), (hex(op.cmd), op.cells)
            out.append((op.tlt_seen, min(op.cells), max(op.cells)))
    return out


# ------------------------------------------------------------------ device role
def dev_bus(extra=(), lines=(0,)):
    host = RefHost()
    return host, AdbBus([host, *extra], lines=lines)


async def dev_basic(bench, bus, host, scale=1.0):
    """Talk R3 to both, Talk R0 with and without data, Listen R2 then Talk R2, Talk R1, Flush, Listen R0,
    SendReset, an empty address. Returns the ops for the timing checks."""
    spi = Host(bench)
    ops = []

    async def t(addr, reg):
        op = await talk_reg(bench, host, addr, reg, scale=scale)
        ops.append(op)
        return op

    async def li(addr, reg, word):
        op = await listen_reg(bench, host, addr, reg, word, scale=scale)
        ops.append(op)
        return op

    await bench.wait(1000 * US)
    await spi.send([key_event(0x0C)])            # 'q' down (the first frame)
    op = await t(2, 0)
    assert op.reply == [0x0C, 0xFF], op.reply
    import datetime
    print(f"first Talk R0 round trip at {datetime.datetime.now(datetime.timezone.utc):%Y-%m-%dT%H:%M:%SZ}")
    op = await t(2, 3)
    assert op.reply and op.reply[0] & 0xF0 == 0x60 and op.reply[1] == 1, op.reply
    op = await t(3, 3)
    assert op.reply and op.reply[0] & 0xF0 == 0x60 and op.reply[1] == 1, op.reply
    assert (await t(2, 0)).reply is None
    assert (await t(3, 0)).reply is None
    await spi.send([mouse_word(5, -3)])
    await bench.wait(10 * US)
    op = await t(3, 0)                          # the keyboard passed it on at this attention
    assert word_of(op.reply) == mouse_word(5, -3), op.reply
    await spi.send([key_event(0x0C, up=True), mouse_word(-64, 63, button=True)])
    op2 = await t(3, 0)                          # mouse's word is behind the key: the key first
    op1 = await t(2, 0)
    op3 = await t(3, 0)
    assert op1.reply == [0x8C, 0xFF], op1.reply
    assert word_of(op2.reply or op3.reply) == mouse_word(-64, 63, button=True), (op2.reply, op3.reply)
    assert (await t(2, 2)).reply == [0xFF, 0xFF]
    await li(2, 2, 0x0005)                       # LEDs: Num Lock and Scroll Lock bits
    assert (await t(2, 2)).reply == [0xFF, 0xFD]
    assert (await t(2, 1)).reply is None
    assert (await t(3, 2)).reply is None
    await li(3, 0, 0x1234)                       # taken and dropped
    await li(2, 1, 0x5678)
    await spi.send([key_event(0x01)])
    await t(5, 0)                                # nobody at 5; the keyboard takes its key here
    await do(bench, host, Op("x", flush(2), scale=scale))
    assert (await t(2, 0)).reply is None
    await li(2, 3, 0x2A00)                       # $00: address 10, SRQ enable kept on
    op = await t(10, 3)
    assert op.reply and op.reply[0] & 0x0F <= 15 and op.reply[1] == 1, op.reply
    assert (await t(2, 3)).reply is None
    await do(bench, host, Op("x", SEND_RESET, scale=scale))
    assert (await t(2, 3)).reply is not None
    assert (await t(10, 3)).reply is None
    return ops


async def dev_reset_pulse(bench, bus, host):
    """A device moved away comes back to its default address after a 3 ms global reset."""
    await bench.wait(1000 * US)
    await listen_reg(bench, host, 3, 3, 0x2C00)
    assert (await talk_reg(bench, host, 12, 3)).reply
    await do(bench, host, Op("reset"))
    assert (await talk_reg(bench, host, 12, 3)).reply is None
    assert (await talk_reg(bench, host, 3, 3)).reply


async def dev_srq(bench, bus, host):
    """SRQ: a device with data holds another device's stop bit to ~300 us; the host polls and finds it;
    with register 3's enable bit cleared it doesn't ask; the mouse asks on the keyboard's commands too."""
    spi = Host(bench)
    await bench.wait(1000 * US)
    out = []
    await spi.send([key_event(0x24)])
    op = await talk_reg(bench, host, 3, 0)
    assert op.reply is None and op.srq and 290 <= op.srq_low <= 310, (op.reply, op.srq, op.srq_low)
    out.append(op.srq_low)
    got, srq = await srq_poll(bench, host, [2, 3], 3)
    assert got == [(2, [0x24, 0xFF])] and not srq, (got, srq)
    await listen_reg(bench, host, 2, 3, 0x0200)          # $00: address 2, SRQ enable off
    op = await talk_reg(bench, host, 2, 3)
    assert op.reply[0] & 0x20 == 0 and op.reply[0] & 0x40, op.reply
    await spi.send([key_event(0x25)])
    op = await talk_reg(bench, host, 3, 0)
    assert not op.srq, op.srq_low
    assert (await talk_reg(bench, host, 2, 0)).reply == [0x25, 0xFF]
    await listen_reg(bench, host, 2, 3, 0x2200)          # back on
    await spi.send([mouse_word(1, 1)])
    op = await talk_reg(bench, host, 2, 0)               # the mouse asks during the keyboard's command
    assert op.reply is None and op.srq and 290 <= op.srq_low <= 310, (op.reply, op.srq_low)
    out.append(op.srq_low)
    got, srq = await srq_poll(bench, host, [2, 3], 2)
    assert got == [(3, [0x81, 0x81])] and not srq, (got, srq)
    # both ask at once on a third address. Host words reach the devices in order, and the keyboard takes
    # the next word only while its own R0 is empty, so the mouse's word goes first (one attention passes it on)
    await spi.send([mouse_word(2, 2)])
    await bench.wait(10 * US)
    await talk_reg(bench, host, 7, 0)
    await spi.send([key_event(0x26)])
    await bench.wait(10 * US)
    op = await talk_reg(bench, host, 7, 0)
    assert op.srq, op.srq_low
    out.append(op.srq_low)
    got, srq = await srq_poll(bench, host, [2, 3], 3)
    assert sorted(got) == [(2, [0x26, 0xFF]), (3, [0x82, 0x82])] and not srq, (got, srq)
    return out


async def dev_tolerance(bench, bus, host, scale):
    """The basic set and an SRQ with every host time stretched or shrunk by `scale`."""
    spi = Host(bench)
    await bench.wait(1000 * US)
    ops = []
    await spi.send([key_event(0x31)])
    op = await talk_reg(bench, host, 2, 0, scale=scale)
    assert op.reply == [0x31, 0xFF], op.reply
    ops.append(op)
    op = await talk_reg(bench, host, 3, 3, scale=scale)
    assert op.reply and op.reply[1] == 1, op.reply
    ops.append(op)
    await listen_reg(bench, host, 2, 2, 0x0003, scale=scale)
    op = await talk_reg(bench, host, 2, 2, scale=scale)
    assert op.reply == [0xFF, 0xFB], op.reply
    ops.append(op)
    await listen_reg(bench, host, 3, 3, 0x2D00, scale=scale)
    op = await talk_reg(bench, host, 13, 3, scale=scale)
    assert op.reply, op.reply
    ops.append(op)
    await spi.send([mouse_word(7, 9)])
    op = await talk_reg(bench, host, 2, 0, scale=scale)
    assert op.srq and op.reply is None, (op.srq, op.reply)
    op = await talk_reg(bench, host, 13, 0, scale=scale)
    assert word_of(op.reply) == mouse_word(7, 9), op.reply
    ops.append(op)
    return ops


def spl_mouse_addr(used, ref):
    left = sorted(set(used) - {2, ref.addr})
    assert len(left) == 1, (used, ref.addr)
    return left[0]


async def dev_collision(bench, bus, host, ref, jam):
    """Address resolution with the chip's mouse and a reference mouse both at address 3, twice (the reference
    mouse's random field differs each round, so the chip both wins and loses); then handler changes; then a
    jammer talks over the keyboard's answer: it must let go at once, keep its data, and refuse the next
    Listen R3 $FE until it has sent a complete packet."""
    spi = Host(bench)
    await bench.wait(1000 * US)
    rounds = []
    for k in range(2):
        await do(bench, host, Op("reset"))
        ref.rng.seed(11 + 7 * k)
        used, moves = await resolve(bench, host)
        assert 2 in used and len(used) == 3, (used, moves)
        first = [new for a, new in moves if a == 3][0]
        rounds.append((sorted(used), moves, ref.addr, "chip lost" if ref.addr == first else "chip won"))
        m = spl_mouse_addr(used, ref)
        await spi.send([mouse_word(3, 4)])
        op = await talk_reg(bench, host, m, 0)
        if op.reply is None:   # the keyboard passed it on during this command: next poll
            op = await talk_reg(bench, host, m, 0)
        assert word_of(op.reply) == mouse_word(3, 4), op.reply
        assert (await talk_reg(bench, host, ref.addr, 0)).reply is None
    assert {r[3] for r in rounds} == {"chip lost", "chip won"}, rounds
    # handlers
    hs = []
    for h in (2, 4, 0xFF, 0xFD, 3, 1):
        await listen_reg(bench, host, m, 3, (0x20 | m) << 8 | h)
        hs.append((await talk_reg(bench, host, m, 3)).reply[1])
    assert hs == [2, 2, 2, 2, 2, 1], hs
    await listen_reg(bench, host, 2, 3, 0x2203)
    assert (await talk_reg(bench, host, 2, 3)).reply[1] == 3
    # a collision on the keyboard's answer
    await spi.send([key_event(0x40)])
    jam.k = 14
    op = await talk_reg(bench, host, 2, 0)
    assert op.reply is None and jam.jams, (op.reply, jam.jams)
    t_jam = jam.jams[-1]
    later = [t for t, low in bus.chip_edges if low and t_jam < t < t_jam + 2000 * US]
    assert not later, f"the chip pulled low again {us(later[0] - t_jam):.0f} us after the jam"
    await listen_reg(bench, host, 2, 3, 0x29FE)          # collided: must stay at 2
    assert (await talk_reg(bench, host, 9, 3)).reply is None
    op = await talk_reg(bench, host, 2, 0)               # data kept, sent whole: the mark clears
    assert op.reply == [0x40, 0xFF], op.reply
    await listen_reg(bench, host, 2, 3, 0x29FE)
    assert (await talk_reg(bench, host, 9, 3)).reply
    return rounds, hs


def model_dev(scenario, extra=(), **kw):
    host, bus = dev_bus(extra)
    prog = firmware("trial3_adb_dev.s")
    out = on_model(prog, bus, lambda b: scenario(b, bus, host, **kw), **DEV_SETUP)
    assert not bus.errors, bus.errors[:5]
    return out, bus, host


# ------------------------------------------------------------------ host role
HOST_SETUP = dict(nctx=1, odrain=1)


class AdbHost:
    """Drives trial3_adb_host.s over the host FIFO: 01cc (+ Listen data), 0200 reset, 0300 resolution,
    04aa autopoll. Replies: 01bb per byte, then a status word."""

    def __init__(self, bench):
        self.bench, self.spi = bench, Host(bench)

    async def word(self, limit=40000 * US):
        got = await self.spi.collect(1, poll=20 * US, limit=limit)
        assert got, "no reply from the host firmware"
        return got[0]

    async def xact(self, cmd, data=None):
        """One transaction. Returns (bytes, status)."""
        await self.spi.send([0x0100 | cmd] + ([data] if data is not None else []))
        out = []
        while True:
            w = await self.word()
            if w >> 8 == 0x01:
                out.append(w & 0xFF)
                continue
            assert w >> 12 == 0xA, hex(w)
            assert (w >> 8) & 0x0C == cmd & 0x0C, (hex(cmd), hex(w))
            return out, w

    async def talk(self, addr, reg):
        return await self.xact(talk(addr, reg))

    async def listen(self, addr, reg, word):
        return await self.xact(listen(addr, reg), word)

    async def reset(self):
        await self.spi.send([0x0200])
        assert await self.word() == 0xF002

    async def resolve(self):
        """Returns (moves, bitmap): moves as ('move', from, to) and ('back', from, to)."""
        await self.spi.send([0x0300])
        moves = []
        while True:
            w = await self.word(limit=400000 * US)
            if w >> 8 == 0xC0:
                moves.append(("move", w & 15, (w >> 4) & 15))
            elif w >> 8 == 0xC1:
                moves.append(("back", w & 15, (w >> 4) & 15))
            elif w == 0xD000:
                return moves, await self.word()
            else:
                raise AssertionError(hex(w))


def status_count(st):
    return st & 0x0F


def addrs_of(bitmap):
    return sorted(a for a in range(16) if bitmap >> a & 1)


def host_bus(devices, extra=()):
    return AdbBus([*devices, *extra])


def chip_timing(bus):
    """The chip's own drive, from its edges: every low time and every cell (fall to fall inside a frame)."""
    lows, cells = [], []
    e = bus.chip_edges
    for (t0, a), (t1, b) in zip(e, e[1:]):
        if a and not b:
            lows.append(us(t1 - t0))
    falls = [t for t, low in e if low]
    for f0, f1 in zip(falls, falls[1:]):
        if f1 - f0 <= 130 * US:
            cells.append(us(f1 - f0))
    return lows, cells


async def host_basic(bench, bus, kb, mouse):
    """Reset, Talk R0 with and without data, Talk R3, Listen R2 then Talk R2, an 8-byte and a 2-byte
    register 1, Flush, Listen R3 $00 (address change), SendReset."""
    h = AdbHost(bench)
    await bench.wait(500 * US)
    await h.reset()
    assert kb.resets and mouse.resets, "no global reset seen"
    kb.events.append(key_word(0x0C))
    got, st = await h.talk(2, 0)
    assert got == [0x0C, 0xFF] and st == 0xAC02, (got, hex(st))
    import datetime
    print(f"host: first Talk R0 at {datetime.datetime.now(datetime.timezone.utc):%Y-%m-%dT%H:%M:%SZ}")
    got, st = await h.talk(2, 0)
    assert got == [] and st == 0xAC00, (got, hex(st))
    got, st = await h.talk(2, 3)
    assert len(got) == 2 and got[0] & 0xF0 == 0x60 and got[1] == 1 and st == 0xAC02, (got, hex(st))
    got, st = await h.talk(3, 3)
    assert len(got) == 2 and got[1] == 1, (got, hex(st))
    for reg, word in ((0, 0x1234), (1, 0x5678)):
        _, st = await h.listen(2, reg, word)
        assert st == 0xA800 and kb.listened[-1] == (reg, [word >> 8, word & 0xFF]), (hex(st), kb.listened)
    _, st = await h.listen(2, 2, 0x0005)
    assert st == 0xA800 and kb.listened[-1] == (2, [0x00, 0x05]), (hex(st), kb.listened)
    assert (await h.talk(2, 2))[0] == [0xFF, 0xFD]
    kb.r1 = [0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77, 0x88]
    got, st = await h.talk(2, 1)
    assert got == kb.r1 and st == 0xAC08, (got, hex(st))
    mouse.r1 = [0xA5, 0x5A]
    got, st = await h.talk(3, 1)
    assert got == [0xA5, 0x5A] and st == 0xAC02, (got, hex(st))
    kb.events.append(key_word(0x0D))
    _, st = await h.xact(flush(2))
    assert st == 0xA000 and kb.events == [], (hex(st), kb.events)
    assert (await h.talk(2, 0))[0] == []
    _, st = await h.listen(2, 3, 0x2A00)                 # $00: address 10, SRQ enable on
    assert kb.addr == 10
    assert len((await h.talk(10, 3))[0]) == 2
    assert (await h.talk(2, 3))[0] == []
    _, st = await h.xact(SEND_RESET)
    assert st == 0xA000 and kb.addr == 2
    assert len((await h.talk(2, 3))[0]) == 2


async def host_srq(bench, bus, kb, mouse):
    """SRQ: Talk to the mouse while the keyboard has a key; the status shows the SRQ; with the keyboard's SRQ
    enable cleared through Listen R3 $00 it doesn't. Then autopoll finds the asking device by itself."""
    h = AdbHost(bench)
    await bench.wait(500 * US)
    kb.events.append(key_word(0x24))
    got, st = await h.talk(3, 0)
    assert got == [] and st == 0xAC80, (got, hex(st))
    got, st = await h.talk(2, 0)
    assert got == [0x24, 0xFF] and st == 0xAC02, (got, hex(st))
    await h.listen(2, 3, 0x0200)                         # $00: address 2, SRQ enable off
    assert not kb.srq_en
    kb.events.append(key_word(0x25))
    got, st = await h.talk(3, 0)
    assert st == 0xAC00, hex(st)
    assert (await h.talk(2, 0))[0] == [0x25, 0xFF]
    await h.listen(2, 3, 0x2200)
    # autopoll: find who's there, then poll the mouse; keys and moves arrive by SRQ
    moves, bitmap = await h.resolve()
    assert addrs_of(bitmap) == [2, 3], (moves, hex(bitmap))
    await h.spi.send([0x0403])
    seen = []
    for dev, ev in [(kb, key_word(0x31)), (mouse, mouse_word(4, -2)), (kb, key_word(0xB1))]:
        await h.spi.collect(2, poll=50 * US, limit=6000 * US)     # the active device's empty polls
        dev.events.append(ev)
        words = []
        while not (len(words) >= 3 and words[-1] == 0xAC02):
            words.append(await h.word())
            assert len(words) < 40, [hex(w) for w in words]
        assert words[-3:-1] == [0x100 | ev >> 8, 0x100 | ev & 0xFF], [hex(w) for w in words]
        assert 0xAC80 in words and not dev.events, [hex(w) for w in words]
        seen.append(len(words))
    await h.spi.send([0x0000])
    for _ in range(40):
        if await h.word() == 0xF004:
            break
    else:
        raise AssertionError("autopoll didn't stop")
    return seen


async def host_resolve(bench, bus, kb, m1, m2, rounds=2):
    """The chip's walk with the keyboard and two mice at address 3: every device ends at its own address,
    the bitmap matches, and both mice still answer Talk R0 where they ended up."""
    h = AdbHost(bench)
    await bench.wait(500 * US)
    out = []
    for k in range(rounds):
        await h.reset()
        m1.rng.seed(100 + 4 * k)     # first Talk R3 fields: 4 against 1, then 0 against 12, so each mouse
        m2.rng.seed(200 + 12 * k)    # wins the collision once
        moves, bitmap = await h.resolve()
        addrs = sorted([kb.addr, m1.addr, m2.addr])
        assert len(set(addrs)) == 3 and addrs_of(bitmap) == addrs, (moves, hex(bitmap), addrs)
        for dev, ev in ((m1, mouse_word(1, 2)), (m2, mouse_word(-3, 4))):
            dev.events.append(ev)
            got, st = await h.talk(dev.addr, 0)
            assert word_of(got) == ev, (dev.name, got, hex(st))
        out.append((moves, addrs, m1.addr, m2.addr))
    assert out[0][2:] != out[1][2:] if rounds == 2 else True, out
    # handler changes on the moved mouse: 2 taken, 4 not spoken, $FF and $FD ignored, $FE moves it
    m = max(m1, m2, key=lambda d: d.addr)
    hs = []
    for hd in (2, 4, 0xFF, 0xFD, 1):
        await h.listen(m.addr, 3, (0x20 | m.addr) << 8 | hd)
        hs.append((await h.talk(m.addr, 3))[0][1])
    assert hs == [2, 2, 2, 2, 1], hs
    await h.listen(m.addr, 3, 0x29FE)
    assert m.addr == 9 and len((await h.talk(9, 3))[0]) == 2
    return out, hs


async def host_tolerance(bench, bus, *devs):
    """Devices whose cells are 30% fast or slow, and whose Tlt is 160 or 240 us: the host reads them all."""
    h = AdbHost(bench)
    await bench.wait(500 * US)
    out = []
    for d in devs:
        d.events.append(key_word(0x12) if d.kind == KEYBOARD else mouse_word(9, -9))
        want = d.events[0]
        got, st = await h.talk(d.addr, 0)
        assert word_of(got) == want and status_count(st) == 2 and not st & 0x40, (d.name, got, hex(st))
        out.append((d.name, d.cell, d.tlt))
    return out


async def host_errors(bench, bus, kb, jam):
    """A jammer pulls the line low inside the keyboard's answer: the keyboard aborts (collision), the host
    flags the short frame (0x40), and the next Talk R0 gets the key whole."""
    h = AdbHost(bench)
    await bench.wait(500 * US)
    kb.events.append(key_word(0x40))
    jam.k = 13                       # inside the answer: the command's 9 falls, then the start bit and 3 more
    got, st = await h.talk(2, 0)
    assert jam.jams and st & 0x40 and len(got) < 2, (got, hex(st), jam.jams)
    assert kb.collided and kb.events, kb.log[-2:]
    got, st = await h.talk(2, 0)
    assert got == [0x40, 0xFF] and st == 0xAC02, (got, hex(st))
    return st


def model_host(scenario, devices, extra=(), **kw):
    bus = host_bus(devices, extra)
    prog = firmware("trial3_adb_host.s")
    out = on_model(prog, bus, lambda b: scenario(b, bus, *devices, **kw), **HOST_SETUP)
    assert not bus.errors, bus.errors[:5]
    return out, bus


def host_stats(devices):
    st = {}
    for d in devices:
        for k, (a, b) in d.stats.items():
            s = st.setdefault(k, [a, b])
            s[0], s[1] = min(s[0], a), max(s[1], b)
    return {k: (round(a, 2), round(b, 2)) for k, (a, b) in st.items()}


@cocotb_test()
async def test_adb_dev_basic(dut):
    host, bus = dev_bus()
    ops = await on_rtl(dut, firmware("trial3_adb_dev.s"), bus, lambda b: dev_basic(b, bus, host), **DEV_SETUP)
    assert not bus.errors, bus.errors[:5]
    frames = check_device_frames(ops)
    dut._log.info(f"ADB device: {len(frames)} answers, Tlt {min(f[0] for f in frames):.2f}-"
                  f"{max(f[0] for f in frames):.2f} us, cells {min(f[1] for f in frames):.2f}-"
                  f"{max(f[2] for f in frames):.2f} us")



@cocotb_test()
async def test_adb_dev_srq_and_reset(dut):
    host, bus = dev_bus()

    async def sc(b):
        lows = await dev_srq(b, bus, host)
        await dev_reset_pulse(b, bus, host)
        return lows
    lows = await on_rtl(dut, firmware("trial3_adb_dev.s"), bus, sc, **DEV_SETUP)
    assert not bus.errors, bus.errors[:5]
    dut._log.info(f"ADB device SRQ stop-bit lows: {lows} us")


@cocotb_test()
async def test_adb_dev_tolerance(dut):
    for scale in (0.7, 1.3):
        host, bus = dev_bus()
        ops = await on_rtl(dut, firmware("trial3_adb_dev.s"), bus,
                           lambda b: dev_tolerance(b, bus, host, scale), **DEV_SETUP)
        assert not bus.errors, bus.errors[:5]
        frames = check_device_frames(ops)
        dut._log.info(f"ADB device, host times x{scale}: {len(frames)} answers, Tlt "
                      f"{min(f[0] for f in frames):.2f}-{max(f[0] for f in frames):.2f} us")


@cocotb_test()
async def test_adb_dev_collision_and_resolution(dut):
    ref, jam = RefDevice(MOUSE, "ref_mouse"), Jammer()
    host, bus = dev_bus((ref, jam))
    rounds, hs = await on_rtl(dut, firmware("trial3_adb_dev.s"), bus,
                              lambda b: dev_collision(b, bus, host, ref, jam), **DEV_SETUP)
    assert not bus.errors, bus.errors[:5]
    dut._log.info(f"ADB device resolution rounds: {rounds}, handlers {hs}")


async def rtl_host(dut, scenario, devices, extra=()):
    bus = host_bus(devices, extra)
    out = await on_rtl(dut, firmware("trial3_adb_host.s"), bus, lambda b: scenario(b, bus, *devices), **HOST_SETUP)
    assert not bus.errors, bus.errors[:5]
    return out, bus


@cocotb_test()
async def test_adb_host_basic(dut):
    kb, mo = RefDevice(KEYBOARD), RefDevice(MOUSE)
    _, bus = await rtl_host(dut, host_basic, (kb, mo))
    lows, cells = chip_timing(bus)
    dut._log.info(f"ADB host timing seen by the devices: {host_stats((kb, mo))}; resets {kb.resets} us; "
                  f"chip cells {min(cells):.2f}-{max(cells):.2f} us")


@cocotb_test()
async def test_adb_host_srq_and_autopoll(dut):
    seen, _ = await rtl_host(dut, host_srq, (RefDevice(KEYBOARD), RefDevice(MOUSE)))
    dut._log.info(f"ADB host autopoll: words per event {seen}")


@cocotb_test()
async def test_adb_host_address_resolution(dut):
    kb, m1, m2 = RefDevice(KEYBOARD), RefDevice(MOUSE, "mouse1"), RefDevice(MOUSE, "mouse2")
    (rounds, hs), _ = await rtl_host(dut, host_resolve, (kb, m1, m2))
    dut._log.info(f"ADB host resolution: {rounds}, handlers {hs}")


@cocotb_test()
async def test_adb_host_device_tolerance_and_errors(dut):
    devs = (RefDevice(KEYBOARD, cell=70, tlt=160), RefDevice(MOUSE, cell=130, tlt=240))
    await rtl_host(dut, host_tolerance, devs)
    kb, jam = RefDevice(KEYBOARD), Jammer()
    bus = host_bus((kb,), (jam,))
    st = await on_rtl(dut, firmware("trial3_adb_host.s"), bus, lambda b: host_errors(b, bus, kb, jam), **HOST_SETUP)
    assert not bus.errors, bus.errors[:5]

if __name__ == "__main__":
    import time
    t0 = time.time()
    if "models" in sys.argv:
        check_models()
    if "dev" in sys.argv:
        ops, bus, host = model_dev(dev_basic)
        print(check_device_frames(ops))
    if "srq" in sys.argv:
        print(model_dev(dev_srq)[0])
    if "dreset" in sys.argv:
        print(model_dev(dev_reset_pulse)[0])
    if "tol" in sys.argv:
        for s_ in (0.7, 1.3):
            ops, bus, host = model_dev(dev_tolerance, scale=s_)
            print(s_, check_device_frames(ops))
    if "hbasic" in sys.argv:
        kb, mo = RefDevice(KEYBOARD), RefDevice(MOUSE)
        model_host(host_basic, (kb, mo))
        print(host_stats((kb, mo)), kb.resets)
    if "hsrq" in sys.argv:
        print(model_host(host_srq, (RefDevice(KEYBOARD), RefDevice(MOUSE)))[0])
    if "hres" in sys.argv:
        kb, m1, m2 = RefDevice(KEYBOARD), RefDevice(MOUSE, "mouse1"), RefDevice(MOUSE, "mouse2")
        print(model_host(host_resolve, (kb, m1, m2))[0])
    if "htol" in sys.argv:
        devs = (RefDevice(KEYBOARD, cell=70, tlt=160), RefDevice(MOUSE, cell=130, tlt=240))
        print(model_host(host_tolerance, devs)[0])
    if "herr" in sys.argv:
        kb, jam = RefDevice(KEYBOARD), Jammer()
        print(model_host(host_errors, (kb,), extra=(jam,), jam=jam)[0])
    if "coll" in sys.argv:
        ref, jam = RefDevice(MOUSE, "ref_mouse"), Jammer()
        print(model_dev(dev_collision, extra=(ref, jam), ref=ref, jam=jam)[0])
    print(f"{time.time() - t0:.0f} s")
