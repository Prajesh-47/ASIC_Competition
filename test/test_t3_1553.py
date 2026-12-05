# SPDX-FileCopyrightText: © 2026 Prajesh-47
# SPDX-License-Identifier: Apache-2.0
#
# Trial 3, primary 1: MIL-STD-1553B on the frozen v2.1 chip (lab/trial3/picks.md, lab/trial3/1553.md).
# Firmware only: model/firmware/trial3_1553_rt.s (remote terminal) and trial3_1553_bc.s (bus controller).
#
# The bus models and checkers below are written from the pass criteria in picks.md and from MIL-STD-1553B as
# I remember it (the standard itself was not re-read for this trial, so the section numbers given with the
# constants below are from memory too), never from the firmware:
#   - 1.000 Mbit/s, Manchester II bi-phase L: a 1 is positive then negative, a 0 negative then positive.
#   - A word is 20 bit times: a 3 us sync, 16 data bits MSB first, odd parity. Command and status syncs are
#     1.5 us positive then 1.5 us negative; a data sync is the inverse. The sync is not valid Manchester.
#   - Zero-crossing deviation: receivers take +-150 ns, transmitters stay within +-25 ns. 1553B measures both
#     from the previous zero crossing (intervals of 0.5, 1.0, 1.5 and 2.0 us); the "grid" model, every
#     crossing moved from an ideal grid, is tested too and reported separately.
#   - Command word: RT address (5 bits), T/R (1 = the RT transmits), subaddress or mode (5; 0 and 31 mean a
#     mode code), word count or mode code (5; a count of 0 means 32). Status word: RT address, then Message
#     Error (bit 10), Instrumentation (9), Service Request (8), reserved (7-5), Broadcast Command Received (4),
#     Busy (3), Subsystem Flag (2), Dynamic Bus Control Acceptance (1), Terminal Flag (0).
#   - RT response: status starts 4-12 us after the BC's last word, from the parity bit's mid-bit crossing to
#     the status word's mid-sync crossing. BC: no-response timeout at least 14 us, intermessage gap at least
#     4 us (the same two crossings).
#   - Formats: BC->RT (receive command and data; status), RT->BC (transmit command; status and data),
#     RT->RT (receive command to A, transmit command to B; B's status and data; A's status), broadcast to
#     address 31 (receivers set Broadcast Command Received and send no status), mode codes.
#   - Mode codes used here: 1 Synchronize (no data, T/R=1), 2 Transmit Status Word, 4 Transmitter Shutdown,
#     5 Override Transmitter Shutdown, 8 Reset Remote Terminal, 16 Transmit Vector Word (one data word from
#     the RT), 17 Synchronize with data word (T/R=0, one data word from the BC), 18 Transmit Last Command
#     (one data word: the last command). Transmit Status Word and Transmit Last Command don't change the
#     status word or the last command.
#   - An RT sends no status for a message with an invalid word (bad sync, Manchester error, parity error,
#     wrong bit count), a wrong word count or a gap between words, and sets Message Error. A valid new command
#     received during a message supersedes it. Commands to other RTs are ignored, with their data words.
#   - RT->RT: the receiving RT times out if the transmitting RT's status doesn't arrive (54-60 us in Notice 2,
#     from memory). Busy: the RT answers with its status only, no data.
#
# The chip sees the bus through a transceiver's logic pins, per bus: RX+ high while the bus is positive and
# RX- high while it is negative (both low when idle); TX+ and TX- drive it positive or negative, both low to
# leave it alone. Real transceivers echo the chip's own transmission onto its receive pins, and so do these.
#   bus A: TX+ line 0, TX- line 1, RX+ line 4, RX- line 6        bus B: TX+ 2, TX- 3, RX+ 5, RX- 7
# The RT's settable status bits are on AUX_IN, active low (a pin pulled low sets the bit):
#   AUX_IN0 (line 8) Service Request, AUX_IN1 Busy, AUX_IN2 Subsystem Flag, AUX_IN3 Terminal Flag.
#
# The same models run on the golden model (quick iteration: python test_t3_1553.py) and on RTL (cocotb).
# Kept out of the default run: make COCOTB_TEST_MODULES=test_t3_1553

import bisect
import os
import random
import sys

try:
    import cocotb
    from cocotb.triggers import Edge, FallingEdge, First, Timer
    from cocotb.utils import get_sim_time
    HAVE_COCOTB = True
except ImportError:
    HAVE_COCOTB = False

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "model"))
from splice.asm import assemble  # noqa: E402
from splice.model import Splice  # noqa: E402

CYCLE_NS = 20
US = 50          # cycles a microsecond at 50 MHz
HALF = 25        # cycles a half bit: 1.000 Mbit/s (1553B 4.3.3.3), Manchester II (4.3.3.2)
WORD = 40 * HALF  # cycles a word: 20 bit times (4.3.3.4)
# Timing limits the checkers apply, in us: response time 4.0-12.0 (4.3.3.9), intermessage gap >= 4.0
# (4.3.3.8), minimum no-response timeout 14.0 (4.3.3.10), transmitter zero crossings +-25 ns (4.5.1.1.2.3,
# from memory), receiver zero crossings +-150 ns (4.5.2.1.2.x / 4.5.2.2.2.x, from memory). RT->RT receive
# timeout (4.4.3.x, from memory) is not checked: the firmware's is 57 us.
FW = os.path.join(HERE, "..", "model", "firmware")

TX = [(0, 1), (2, 3)]   # (TX+, TX-) per bus
RXP = [4, 5]
RXN = [6, 7]

# Status word bits
ME, INSTR, SRQ, BCR, BUSY, SSF, DBCA, TF = 1 << 10, 1 << 9, 1 << 8, 1 << 4, 1 << 3, 1 << 2, 1 << 1, 1 << 0
# AUX_IN pin (0-3) for each settable status bit, active low
FLAG_PINS = {SRQ: 0, BUSY: 1, SSF: 2, TF: 3}


def firmware(name, **defines):
    with open(os.path.join(FW, name), encoding="utf-8") as f:
        return assemble(f.read(), defines)


def cocotb_test(*args, **kwargs):
    if HAVE_COCOTB:
        return cocotb.test(*args, **kwargs)
    return lambda f: f


def command(rt, tr, sa, wc):
    return (rt & 31) << 11 | (tr & 1) << 10 | (sa & 31) << 5 | (wc & 31)


def fields(cmd):
    """(rt, tr, subaddress, count or mode code, is a mode code, data words in the message)."""
    rt, tr, sa, wc = cmd >> 11, cmd >> 10 & 1, cmd >> 5 & 31, cmd & 31
    mode = sa in (0, 31)
    n = (1 if wc >= 16 else 0) if mode else (wc or 32)
    return rt, tr, sa, wc, mode, n


def odd_parity(value):
    """The parity bit that makes the 16 bits and itself hold an odd number of ones."""
    return 1 - bin(value & 0xFFFF).count("1") % 2


# ------------------------------------------------------------------ waveforms
class W:
    """One word to put on the bus. kind 'cmd' (command or status sync) or 'data'. Faults for the error cases:
    parity_flip, man (index of a bit, 0-16 with 16 the parity bit, whose two halves are made equal),
    bits (data bits sent: 15 or 17 for a bit-count error), sync (6 half-bit levels in place of the sync),
    gap (dead bus time before this word, in cycles)."""

    def __init__(self, value, kind="data", parity_flip=0, man=None, bits=16, sync=None, gap=0):
        self.value, self.kind = value & 0xFFFF, kind
        self.parity_flip, self.man, self.bits, self.sync, self.gap = parity_flip, man, bits, sync, gap

    def halves(self):
        sync = self.sync or ([1, 1, 1, -1, -1, -1] if self.kind == "cmd" else [-1, -1, -1, 1, 1, 1])
        data = [(self.value >> (15 - k)) & 1 for k in range(16)]
        data = data[:self.bits] if self.bits <= 16 else data + [0] * (self.bits - 16)
        bits = data + [odd_parity(self.value) ^ self.parity_flip]
        out = list(sync)
        for k, b in enumerate(bits):
            pair = [1, -1] if b else [-1, 1]
            if self.man is not None and (k == self.man or (self.man == 16 and k == len(bits) - 1)):
                pair = [pair[0], pair[0]]
            out += pair
        return out

    def __repr__(self):
        return f"W({self.value:#06x},{self.kind})"


def waveform(words, t0, jitter=0, rng=None, grid=False):
    """Bus levels (+1, -1, 0) for words sent back to back from cycle t0 (a word with a gap leaves the bus idle
    first). Each zero crossing (+ to - or - to +) is moved by up to `jitter` cycles, uniformly at random: from
    where it belongs after the previous crossing as sent (1553B's definition), or with grid=True from an ideal
    grid. Returns (changes [(t, level)], marks [(mid-sync crossing, mid-parity crossing)] per word)."""
    rng = rng or random.Random(0)
    changes, marks = [], []
    t_ideal = t0          # ideal start of the next half bit, before the walk
    walk = 0              # how far the previous crossing was moved from its ideal place
    level = 0
    for w in words:
        if w.gap:
            if level:
                changes.append((round(t_ideal + walk), 0))
                level = 0
            t_ideal += w.gap
        h = w.halves()
        mid_sync = mid_parity = None
        for k, v in enumerate(h):
            t = t_ideal + k * HALF
            if v != level:
                if level and v and jitter:
                    j = rng.randint(-jitter, jitter)
                    walk = j if grid else walk + j
                when = round(t + walk)
                changes.append((when, v))
                if k == 3:
                    mid_sync = when
                if k == len(h) - 1:
                    mid_parity = when
                level = v
            elif k == 3:
                mid_sync = round(t + walk)  # a malformed sync with no crossing here
            elif k == len(h) - 1:
                mid_parity = round(t + walk)
        marks.append((mid_sync, mid_parity))
        t_ideal += len(h) * HALF
    if level:
        changes.append((round(t_ideal + walk), 0))
    return changes, marks


# ------------------------------------------------------------------ the chip's transmissions
class Burst:
    def __init__(self, bus, changes):
        self.bus, self.changes = bus, changes   # [(t, level)], from the first non-zero to the return to 0
        self.start, self.end = changes[0][0], changes[-1][0]


def decode_burst(burst, tol=1):
    """Words from a transmission of the chip's, as a strict receiver: every crossing must lie a whole number
    of half bits after the previous one, within `tol` cycles (25 ns is 1.25 cycles), and every half bit must
    be +1 or -1. Returns ([{"kind", "value", "parity_ok", "mid_sync", "mid_parity"}], worst deviation in
    cycles, problems)."""
    ch = burst.changes
    problems, worst = [], 0
    crossings = [t for (t, v), (_, p) in zip(ch[1:], ch) if v and p and v != p]
    for a, b in zip(crossings, crossings[1:]):
        n = round((b - a) / HALF)
        dev = abs(b - a - n * HALF)
        worst = max(worst, dev)
        if n not in (1, 2, 3, 4) or dev > tol:
            problems.append(f"crossing interval {b - a} at {b}")
    length = burst.end - burst.start
    if length % WORD > tol and WORD - length % WORD > tol:
        problems.append(f"burst of {length} cycles is not whole words")
    nwords = round(length / WORD)
    times = [t for t, _ in ch]

    def level(t):
        k = bisect.bisect_right(times, t) - 1
        return ch[k][1] if k >= 0 else 0

    words = []
    for w in range(nwords):
        base = burst.start + w * WORD
        h = [level(base + k * HALF + HALF // 2) for k in range(40)]
        if tuple(h[:6]) == (1, 1, 1, -1, -1, -1):
            kind = "cmd"
        elif tuple(h[:6]) == (-1, -1, -1, 1, 1, 1):
            kind = "data"
        else:
            problems.append(f"sync {h[:6]} at {base}")
            kind = "?"
        bits = []
        for k in range(17):
            pair = (h[6 + 2 * k], h[7 + 2 * k])
            if pair not in ((1, -1), (-1, 1)):
                problems.append(f"bit {k} halves {pair} in the word at {base}")
            bits.append(1 if pair == (1, -1) else 0)
        value = sum(b << (15 - k) for k, b in enumerate(bits[:16]))
        words.append(dict(kind=kind, value=value, parity_ok=bits[16] == odd_parity(value),
                          mid_sync=base + 3 * HALF, mid_parity=base + 39 * HALF, bus=burst.bus))
    return words, worst, problems


# ------------------------------------------------------------------ the bus
class Bus:
    """One or two 1553 buses between the chip's transceiver pins and the models. Models add timed level
    changes; the chip's TX pins are watched, its transmissions cut into bursts (from leaving 0 to returning to
    0) and handed to the agents. Both driving at once is a collision, logged."""

    def __init__(self, nbus=1):
        self.nbus = nbus
        self.model = [[(0, 0)] for _ in range(nbus)]   # sorted [(t, level)] the models drive
        self.chip_level = [0] * nbus
        self.cur = [[] for _ in range(nbus)]           # the chip's burst in progress
        self.bursts = []
        self.agents = []
        self.errors = []
        self.both_high = []
        self.ui_aux = 0xF                               # AUX_IN pins (active low flags), as the bench reads them
        self.idx = [0] * nbus

    def add(self, bus, changes):
        m = self.model[bus]
        if changes and changes[0][0] < m[-1][0]:
            self.errors.append(f"model overlap on bus {bus} at {changes[0][0]}")
        m.extend(changes)

    def model_level(self, bus, t):
        m, k = self.model[bus], self.idx[bus]
        while k + 1 < len(m) and m[k + 1][0] <= t:
            k += 1
        self.idx[bus] = k
        return m[k][1]

    def model_busy_until(self, bus):
        return self.model[bus][-1][0]

    def step(self, t, out, oe):
        uio = 0
        for b in range(self.nbus):
            p, n = TX[b]
            hi_p = (out >> p) & (oe >> p) & 1
            hi_n = (out >> n) & (oe >> n) & 1
            if hi_p and hi_n:
                self.both_high.append((b, t))
            lv = 0 if hi_p == hi_n else (1 if hi_p else -1)
            if lv != self.chip_level[b]:
                self.chip_level[b] = lv
                self.cur[b].append((t, lv))
                if lv == 0:
                    burst = Burst(b, self.cur[b])
                    self.cur[b] = []
                    self.bursts.append(burst)
                    for a in self.agents:
                        a.on_burst(t, burst)
            ml = self.model_level(b, t)
            if ml and self.chip_level[b]:
                if not self.errors or not self.errors[-1].startswith(f"collision on bus {b}"):
                    self.errors.append(f"collision on bus {b} at {t}")
            level = ml + self.chip_level[b]
            uio |= (1 if level > 0 else 0) << RXP[b] | (1 if level < 0 else 0) << RXN[b]
        for a in self.agents:
            a.step(t)
        return uio

    def wake(self, t):
        cands = []
        for b in range(self.nbus):
            m = self.model[b]
            k = bisect.bisect_right(m, (t, 9))
            if k < len(m):
                cands.append(m[k][0])
        for a in self.agents:
            w = a.wake(t)
            if w is not None:
                cands.append(w)
        return min(cands) if cands else None


class Agent:
    def on_burst(self, t, burst):
        pass

    def step(self, t):
        pass

    def wake(self, t):
        return None


class ScriptBC(Agent):
    """A bus controller model for testing the chip's RT, run from a script of steps:
      ("send", [W...], dict(gap=us, bus=0, jitter=cycles, grid=False))   the BC transmits, its first mid-sync
            `gap` us after the last mid-parity on the bus (default 10)
      ("reply", [W...], dict(delay=us, ...))   another (model) RT answers, mid-sync `delay` us after the last
            mid-parity on the bus
      ("chip", n, dict(timeout=us))   the chip must answer with n words; n=0: it must stay quiet for
            `timeout` us (default 20)
    Every chip transmission outside a "chip" step is an error. Results are in .log: one entry per step."""

    def __init__(self, bus, steps, seed=1):
        self.bus, self.steps, self.rng = bus, list(steps), random.Random(seed)
        self.k, self.state, self.log, self.errors = 0, None, [], []
        self.last_mid_parity = 2000  # the chip is started over SPI after t = 0
        self.until = None
        self.pending = []

    def done(self):
        return self.k >= len(self.steps)

    def on_burst(self, t, burst):
        st = self.steps[self.k] if self.k < len(self.steps) else None
        if st is None or st[0] != "chip" or self.state != "waiting":
            self.errors.append(f"unexpected transmission by the chip at {burst.start} (step {self.k})")
            words, _, _ = decode_burst(burst)
            self.log.append(("unexpected", words))
            return
        self.pending.append(burst)

    def _finish_chip(self, n):
        words, worst, problems = [], 0, []
        for b in self.pending:
            w, d, p = decode_burst(b)
            words += w
            worst = max(worst, d)
            problems += p
        resp = (words[0]["mid_sync"] - self.last_mid_parity) / US if words else None
        gaps = [(b["mid_sync"] - a["mid_parity"]) for a, b in zip(words, words[1:])]
        if any(g != 2 * US for g in gaps):
            problems.append(f"words not contiguous: {gaps}")
        if len(self.pending) > 1:
            problems.append(f"{len(self.pending)} bursts")
        if words:
            self.last_mid_parity = words[-1]["mid_parity"]
        self.log.append(("chip", dict(words=words, response_us=resp, worst=worst, problems=problems, n=n)))
        if n != len(words):
            self.errors.append(f"step {self.k}: expected {n} words from the chip, got {len(words)}: "
                               f"{[hex(w['value']) for w in words]}")
        if problems:
            self.errors.append(f"step {self.k}: {problems}")
        self.pending = []
        self.k += 1
        self.state = None

    def step(self, t):
        while self.k < len(self.steps):
            kind, arg, opt = self.steps[self.k]
            if kind == "aux":   # the RT's flag pins, set by the test
                self.bus.ui_aux = arg
                self.log.append(("aux", dict(value=arg)))
                self.k += 1
                continue
            if kind in ("send", "reply"):
                bus = opt.get("bus", 0)
                after = opt.get("gap", 10) if kind == "send" else opt.get("delay", 8)
                start = self.last_mid_parity + round(after * US) - 3 * HALF
                start = max(start, t + 2, self.bus.model_busy_until(bus) + 1)
                if self.bus.chip_level[bus] or self.bus.cur[bus]:
                    return
                ch, marks = waveform(arg, start, opt.get("jitter", 0), self.rng, opt.get("grid", False))
                self.bus.add(bus, ch)
                self.log.append((kind, dict(words=arg, marks=marks, start=start)))
                self.last_mid_parity = marks[-1][1]
                self.until = ch[-1][0]
                self.k += 1
                continue
            if kind == "chip":
                if self.until is not None and t < self.until:
                    return  # our own transmission is still going
                if self.state is None:
                    self.state = "waiting"
                    self.deadline = max(t, self.last_mid_parity) + round(opt.get("timeout", 20) * US)
                if self.pending and not self.bus.cur[opt.get("bus", 0)]:
                    words = sum(len(decode_burst(b)[0]) for b in self.pending)
                    if words >= arg:
                        self._finish_chip(arg)
                        continue
                if t >= self.deadline and not any(self.bus.cur):
                    self._finish_chip(arg)
                    continue
                return

    def wake(self, t):
        if self.k >= len(self.steps):
            return None
        kind, arg, opt = self.steps[self.k]
        if kind in ("send", "reply"):
            return max(t + 1, self.last_mid_parity + round(opt.get("gap" if kind == "send" else "delay", 10) * US) - 3 * HALF)
        if kind == "chip" and self.state == "waiting":
            return self.deadline
        if kind == "chip" and self.until is not None:
            return max(t + 1, self.until)
        return t + 1


class RtModels(Agent):
    """Remote terminals answering the chip's bus controller. rts: {address: dict(delay=us (None: never
    answers), flags=status bits, vector=word, data=function(subaddress, n) -> words)}. Each decodes the chip's
    command bursts and answers per 1553B; broadcast (31) messages get no status. Records every message as
    the RTs saw it, the intermessage gaps the BC left, and how long the BC waited before its next command
    when no one answered. fault= injects an error into the RT's reply: "parity" (status parity), "dparity"
    (the last data word's parity), "addr" (the status carries another address), "short" (one data word
    fewer), "long" (one more)."""

    def __init__(self, bus, rts, seed=2):
        self.bus, self.rts, self.rng = bus, rts, random.Random(seed)
        self.log, self.errors, self.gaps, self.silences = [], [], [], []
        self.last_cmd = {a: 0 for a in rts}
        self.last_mid_parity = None
        self.unanswered = False
        self.received = {a: [] for a in rts}
        self.worst = 0

    def rt_data(self, a, sa, n):
        f = self.rts[a].get("data")
        return f(sa, n) if f else [(a << 12 | sa << 6 | k) & 0xFFFF for k in range(n)]

    def answer(self, bus, a, words, after):
        """RT a answers: status (and data words) with its mid-sync `delay` us after `after`."""
        cfg = self.rts[a]
        if cfg.get("delay") is None:
            return after, False
        start = after + round(cfg["delay"] * US) - 3 * HALF
        if cfg.get("flags", 0) & BUSY:              # busy: the status word alone
            words = []
        fault = cfg.get("fault")                     # injected for the BC's error tests
        if fault == "short" and words:
            words = words[:-1]
        elif fault == "long":
            words = list(words) + [0x5555]
        addr = a ^ 1 if fault == "addr" else a
        ws = [W(addr << 11 | cfg.get("flags", 0), "cmd", parity_flip=int(fault == "parity"))]
        ws += [W(v, "data", parity_flip=int(fault == "dparity" and k == len(words) - 1)) for k, v in enumerate(words)]
        ch, marks = waveform(ws, start, cfg.get("jitter", 0), self.rng)
        self.bus.add(bus, ch)
        return marks[-1][1], True

    def on_burst(self, t, burst):
        words, worst, problems = decode_burst(burst)
        self.worst = max(self.worst, worst)
        if problems:
            self.errors.append(f"BC burst at {burst.start}: {problems}")
            return
        if not words or words[0]["kind"] != "cmd":
            self.errors.append(f"BC burst at {burst.start} doesn't start with a command")
            return
        if any(not w["parity_ok"] for w in words):
            self.errors.append(f"BC parity error at {burst.start}")
        first = words[0]
        if self.last_mid_parity is not None:
            gap = (first["mid_sync"] - self.last_mid_parity) / US
            self.gaps.append(gap)
            if self.unanswered:
                self.silences.append(gap)
        end = words[-1]["mid_parity"]
        cmd = first["value"]
        rt, tr, sa, wc, mode, n = fields(cmd)
        entry = dict(cmd=cmd, words=[w["value"] for w in words], kinds=[w["kind"] for w in words],
                     t=burst.start, answered=[])
        self.log.append(entry)
        answered = True
        if len(words) >= 2 and words[1]["kind"] == "cmd":           # RT->RT: A receives, B transmits
            cmd_b = words[1]["value"]
            b, _, sa_b, _, _, n_b = fields(cmd_b)
            data = self.rt_data(b, sa_b, n_b) if b in self.rts else []
            if b in self.rts:
                self.last_cmd[b] = cmd_b
                end, ok = self.answer(burst.bus, b, data, end)
                answered = ok
                entry["answered"].append(b)
            else:
                answered = False
            if b in self.rts and (self.rts[b].get("fault") or self.rts[b].get("flags", 0) & BUSY):
                answered = False                # the receiving RT saw a bad transfer: no status (4.4.3.6)
            if answered and rt in self.rts:
                self.received[rt].append((cmd, data))
                self.last_cmd[rt] = cmd
                end, answered = self.answer(burst.bus, rt, [], end)
                entry["answered"].append(rt)
            elif answered and rt == 31:
                for a in self.rts:
                    self.received[a].append((cmd, data))
        elif rt == 31:                                                 # broadcast
            for a in self.rts:
                self.received[a].append((cmd, [w["value"] for w in words[1:]]))
            answered = True
        elif rt in self.rts:
            cfg = self.rts[rt]
            reply = []
            if mode and tr and wc == 2:          # Transmit Status Word
                pass
            elif mode and tr and wc == 18:       # Transmit Last Command
                reply = [self.last_cmd[rt]]
            elif mode and tr and wc == 16:       # Transmit Vector Word
                reply = [cfg.get("vector", 0x1553)]
            elif tr and not mode:
                reply = self.rt_data(rt, sa, n)
            else:
                got = [w["value"] for w in words[1:]]
                self.received[rt].append((cmd, got))
                if len(got) != n:
                    self.errors.append(f"RT {rt}: {len(got)} data words for a count of {n}")
            if not (mode and tr and wc in (2, 18)):
                self.last_cmd[rt] = cmd
            end, answered = self.answer(burst.bus, rt, reply, end)
            entry["answered"].append(rt)
        else:
            answered = False
        self.unanswered = not answered
        self.last_mid_parity = end


# ------------------------------------------------------------------ benches
def readback(uio, out, oe):
    return (uio & ~oe | out & oe) & 0xFF


class ModelBench:
    """The golden model stepped in Python, with the bus stepped every cycle."""

    def __init__(self, prog, bus, nctx=None):
        self.m = Splice()
        self.m.load(prog.words)
        self.m.nctx = nctx or prog.nctx
        self.m.ctx_pc = list(prog.ctx)
        self.bus, self.t, self.uio = bus, 0, 0
        self.m.start()

    def now(self):
        return self.t

    async def wait(self, n):
        for _ in range(int(n)):
            p = self.m.step(ui=(self.bus.ui_aux << 4) | 0x0F, uio=self.uio)
            self.uio = readback(self.bus.step(self.t, p["out"], p["oe"]), p["out"], p["oe"])
            self.t += 1

    async def xfer(self, words, slots):
        level, free = len(self.m.e2h), self.m.FIFO_DEPTH - len(self.m.h2e)
        await self.wait((3 + 2 * slots) * 8 * 10 // 4)
        for w in words[:free]:
            self.m.host_push(w)
        got = [self.m.host_pop() for _ in range(min(level, slots))]
        return level, free, got

    async def close(self):
        pass


class RtlBench:
    """The RTL through its SPI port; the bus is stepped when the chip's pins change and when it asks."""

    def __init__(self, dut, bus):
        self.dut, self.bus = dut, bus

    async def setup(self, prog, nctx=None):
        from test import load_program, start, stop, write_reg
        await stop(self.dut)
        await load_program(self.dut, prog.words)
        await write_reg(self.dut, 0, (nctx or prog.nctx) - 1)
        for reg, pc in ((4, prog.ctx[0]), (16, prog.ctx[1]), (18, prog.ctx[2])):
            await write_reg(self.dut, reg, pc >> 8)
            await write_reg(self.dut, reg + 1, pc & 0xFF)
        for reg in (1, 20, 21):
            await write_reg(self.dut, reg, 0)
        self.t0 = self.now()
        self.task = cocotb.start_soon(self.drive())
        await self.spi([0x10])
        return self

    def ui_high(self):
        return (self.bus.ui_aux << 4) & 0xF0

    async def spi(self, data):
        from test import spi_xfer
        return await spi_xfer(self.dut, data, ui_high=self.ui_high())

    async def drive(self):
        dut = self.dut
        while True:
            await FallingEdge(dut.clk)
            t = self.now() - self.t0
            out, oe = int(dut.uio_out.value), int(dut.uio_oe.value)
            dut.uio_in.value = readback(self.bus.step(t, out, oe), out, oe)
            ui = int(dut.ui_in.value)
            want = (ui & 0x0F) | self.ui_high()
            if ui != want:
                dut.ui_in.value = want
            wake = self.bus.wake(t)
            if wake is not None and wake <= t + 1:
                continue
            triggers = [Edge(dut.uio_out), Edge(dut.uio_oe)]
            if wake is not None:
                triggers.append(Timer(CYCLE_NS * (wake - t) - 5, "ns"))
            else:
                triggers.append(Timer(CYCLE_NS * 2000, "ns"))
            await First(*triggers)

    def now(self):
        return int(get_sim_time("ns")) // CYCLE_NS

    async def wait(self, n):
        if n > 0:
            await Timer(int(n) * CYCLE_NS, "ns")

    async def xfer(self, words, slots):
        from test import word_bytes
        nw = len(words)
        slots = max(slots, nw)
        data = await self.spi([0x22, nw, 0] + word_bytes(list(words) + [0] * (slots - nw)))
        level, free = data[1], data[2]
        got = [data[3 + 2 * i] << 8 | data[4 + 2 * i] for i in range(slots)]
        return level, free, got[:min(level, slots)]

    async def close(self):
        from test import stop, write_reg
        self.task.cancel()
        await stop(self.dut)
        for reg in (0, 1, 20, 21):
            await write_reg(self.dut, reg, 0)


class Host:
    """The host side of the FIFOs, through XFER only. `feed` words go to the chip as room allows."""

    def __init__(self, bench):
        self.bench, self.got, self.free, self.feed = bench, [], 0, []

    async def exchange(self):
        n = min(len(self.feed), self.free)
        level, free, got = await self.bench.xfer(self.feed[:n], max(n, 8))
        self.feed = self.feed[n:]
        self.got.extend(got)
        self.free = max(free - n, 0)

    async def run_until(self, done, poll=400, limit=10**8):
        end = self.bench.now() + limit
        while not done() and self.bench.now() < end:
            await self.exchange()
            await self.bench.wait(poll)
        for _ in range(3):
            await self.bench.wait(2000)
            await self.exchange()


def run_model(coro):
    try:
        coro.send(None)
    except StopIteration as done:
        return done.value
    raise RuntimeError("the model bench suspended")


def parse_records(words):
    """The chip's host records: [first word, data words..., result]. 0xFFFF in data is sent twice; 0xFFFF
    then a non-0xFFFF word is the end of the record, that word being its result."""
    out, k = [], 0
    while k < len(words):
        head, data, k = words[k], [], k + 1
        while k < len(words):
            w = words[k]
            if w == 0xFFFF and k + 1 < len(words) and words[k + 1] == 0xFFFF:
                data.append(0xFFFF)
                k += 2
            elif w == 0xFFFF:
                out.append((head, data, words[k + 1] if k + 1 < len(words) else None))
                k += 2
                break
            else:
                data.append(w)
                k += 1
        else:
            out.append((head, data, None))
    return out


# ------------------------------------------------------------------ running the chip's RT
_RESET = set()


async def rtl_reset(dut):
    """test.reset starts a clock, so only once per test."""
    from test import reset
    if id(dut) not in _RESET or True:
        await reset(dut)


class Run:
    """One run of a script: the bus, the BC model and what the host got."""

    def __init__(self, bus, bc, got, rts=None):
        self.bus, self.bc, self.got, self.rts = bus, bc, got, rts
        every = parse_records(got)
        # the bus monitor's records (other RTs' traffic) end in 0xF0kk; the RT's own never do
        self.monitor = [r for r in every if r[2] is not None and r[2] >> 8 == 0xF0]
        self.records = [r for r in every if r not in self.monitor]

    def chip_steps(self):
        return [e[1] for e in self.bc.log if e[0] == "chip"]

    def answers(self):
        """The chip's words per "chip" step, as (kind, value) lists."""
        return [[(w["kind"], w["value"]) for w in e["words"]] for e in self.chip_steps()]

    def responses(self):
        return [e["response_us"] for e in self.chip_steps() if e["words"]]

    def check_clean(self):
        assert not self.bc.errors, self.bc.errors[:5]
        assert not self.bus.errors, self.bus.errors[:5]
        assert not self.bus.both_high, self.bus.both_high[:5]
        for e in self.chip_steps():
            assert e["worst"] <= 1, e
        assert all(4.0 <= r <= 12.0 for r in self.responses()), self.responses()


def rt_parts(steps, rt, aux, seed, defines):
    bus = Bus()
    bus.ui_aux = aux
    bc = ScriptBC(bus, steps, seed)
    bus.agents.append(bc)
    return bus, bc, firmware("trial3_1553_rt.s", RT=rt, **defines)


def rt_on_model(steps, feed=(), rt=5, aux=0xF, seed=1, limit=10**7, **defines):
    bus, bc, prog = rt_parts(steps, rt, aux, seed, defines)
    bench = ModelBench(prog, bus)
    host = Host(bench)
    host.feed = list(feed)
    run_model(host.run_until(bc.done, limit=limit))
    return Run(bus, bc, host.got)


async def rt_on_rtl(dut, steps, feed=(), rt=5, aux=0xF, seed=1, limit=10**7, **defines):
    bus, bc, prog = rt_parts(steps, rt, aux, seed, defines)
    bench = await RtlBench(dut, bus).setup(prog)
    host = Host(bench)
    host.feed = list(feed)
    try:
        await host.run_until(bc.done, limit=limit)
    finally:
        await bench.close()
    return Run(bus, bc, host.got)


def send(*words, **opt):
    return ("send", list(words), opt)


def chip(n, **opt):
    return ("chip", n, opt)


def reply(*words, **opt):
    return ("reply", list(words), opt)


def cw(rt, tr, sa, wc, **faults):
    return W(command(rt, tr, sa, wc), "cmd", **faults)


def dws(values, **faults):
    return [W(v, "data", **faults) for v in values]


def status(rt, flags=0):
    return ("cmd", rt << 11 | flags)


# ------------------------------------------------------------------ RT scenarios (model and RTL)
def sc_basic():
    """Receive 2 words, transmit 2 words (from the host), and a message to RT 7 that must be ignored."""
    steps = [send(cw(5, 0, 3, 2), *dws([0x1234, 0xFFFF])), chip(1),
             send(cw(5, 1, 4, 2)), chip(3),
             send(cw(7, 0, 3, 1), *dws([0xAAAA])), chip(0)]
    feed = [0xBEEF, 0x0042]

    def check(r):
        r.check_clean()
        assert r.answers() == [[status(5)], [status(5), ("data", 0xBEEF), ("data", 0x0042)], []], r.answers()
        assert r.records == [(command(5, 0, 3, 2), [0x1234, 0xFFFF], 0xA002),
                             (command(5, 1, 4, 2), [], 0xA002)], r.records
    return steps, feed, check


def run_scenario_model(sc, **kw):
    steps, feed, check = sc()
    r = rt_on_model(steps, feed, **kw)
    check(r)
    return r


async def run_scenario_rtl(dut, sc, **kw):
    steps, feed, check = sc()
    r = await rt_on_rtl(dut, steps, feed, **kw)
    try:
        check(r)
    except AssertionError:
        dut._log.info(f"host got {[hex(w) for w in r.got]}; bursts {[(b.start, b.end) for b in r.bus.bursts]}; "
                      f"log {[(e[0], e[1].get('marks') or e[1].get('words')) for e in r.bc.log]}")
        raise
    return r


def tsw(rt=5):
    return send(cw(rt, 1, 0, 2))


def sc_formats():
    """Every message format, the RT at address 5: BC->RT with 1 and 32 (count 0) words, RT->BC with 1 and
    32 words (the host keeps the FIFO fed), broadcast receive (no status; Broadcast Command Received shows
    in the next Transmit Status Word), RT->RT with this RT receiving (model RT 9 transmits 4 words) and
    transmitting (model RT 9 receives 3 and answers), and a broadcast RT->RT."""
    big = [(k * 0x0951 + 0x1234) & 0xFFFF for k in range(32)]
    tx32 = [(k * 0x3131 + 7) & 0xFFFF for k in range(32)]
    rtrt = [0x0101, 0x0202, 0xFFFF, 0x0404]
    steps = [send(cw(5, 0, 1, 1), *dws([0x5A5A])), chip(1),
             send(cw(5, 0, 2, 0), *dws(big)), chip(1),
             send(cw(5, 1, 3, 1)), chip(2),
             send(cw(5, 1, 4, 0)), chip(33),
             send(cw(31, 0, 5, 2), *dws([0x1111, 0x2222])), chip(0),
             tsw(), chip(1),
             tsw(), chip(1),                                       # BCR cleared? no: TSW doesn't change it
             send(cw(5, 0, 6, 4), cw(9, 1, 7, 4)), reply(W(9 << 11, "cmd"), *dws(rtrt), delay=6), chip(1),
             send(cw(9, 0, 8, 3), cw(5, 1, 9, 3)), chip(4), reply(W(9 << 11, "cmd"), delay=5),
             send(cw(31, 0, 10, 2), cw(9, 1, 11, 2)), reply(W(9 << 11, "cmd"), *dws([0xCAFE, 0xF00D]), delay=7),
             chip(0, timeout=30),
             tsw(), chip(1)]
    feed = [0x7777] + tx32 + [0xA001, 0xA002, 0xA003]

    def check(r):
        r.check_clean()
        assert r.answers() == [
            [status(5)], [status(5)], [status(5), ("data", 0x7777)],
            [status(5)] + [("data", v) for v in tx32],
            [], [status(5, BCR)], [status(5, BCR)],
            [status(5)],
            [status(5), ("data", 0xA001), ("data", 0xA002), ("data", 0xA003)],
            [], [status(5, BCR)]], r.answers()
        assert r.records == [
            (command(5, 0, 1, 1), [0x5A5A], 0xA001),
            (command(5, 0, 2, 0), big, 0xA020),
            (command(5, 1, 3, 1), [], 0xA001),
            (command(5, 1, 4, 0), [], 0xA020),
            (command(31, 0, 5, 2), [0x1111, 0x2222], 0xB002),
            (command(5, 1, 0, 2), [], 0xA000), (command(5, 1, 0, 2), [], 0xA000),
            (command(5, 0, 6, 4), rtrt, 0xA004),
            (command(5, 1, 9, 3), [], 0xA003),
            (command(31, 0, 10, 2), [0xCAFE, 0xF00D], 0xB002),
            (command(5, 1, 0, 2), [], 0xA000)], r.records
    return steps, feed, check


def sc_modes():
    """Mode codes: Transmit Status Word, Transmit Last Command (twice: it doesn't change the last command),
    Synchronize without and with a data word, Transmit Vector Word (the vector from the host), Reset Remote
    Terminal, each on subaddress 0 and 31, and broadcast Synchronize (both kinds) and Reset."""
    steps = [send(cw(5, 0, 1, 2), *dws([1, 2])), chip(1),
             send(cw(5, 1, 0, 18)), chip(2),                      # TLC: the receive command
             send(cw(5, 1, 31, 18)), chip(2),                     # again: still that command
             send(cw(5, 1, 0, 1)), chip(1),                       # Synchronize
             send(cw(5, 1, 31, 18)), chip(2),                     # TLC: now the Synchronize
             send(cw(5, 0, 31, 17), *dws([0x1234])), chip(1),     # Synchronize with data
             send(cw(5, 1, 0, 16)), chip(2),                      # Transmit Vector Word
             send(cw(5, 1, 31, 8)), chip(1),                      # Reset
             send(cw(5, 1, 0, 2)), chip(1),
             send(cw(31, 1, 0, 1)), chip(0),                      # broadcast Synchronize
             tsw(), chip(1),
             send(cw(31, 0, 31, 17), *dws([0x4321])), chip(0),    # broadcast Synchronize with data
             send(cw(5, 1, 0, 18)), chip(2),
             send(cw(31, 1, 0, 8)), chip(0),                      # broadcast Reset
             tsw(), chip(1)]
    feed = [0x0BAD]

    def check(r):
        r.check_clean()
        s = status(5)
        assert r.answers() == [
            [s], [s, ("data", command(5, 0, 1, 2))], [s, ("data", command(5, 0, 1, 2))],
            [s], [s, ("data", command(5, 1, 0, 1))], [s], [s, ("data", 0x0BAD)], [s], [s],
            [], [status(5, BCR)], [], [status(5, BCR), ("data", command(31, 0, 31, 17))], [],
            [status(5, BCR)]], r.answers()
        assert [(h, d, x) for h, d, x in r.records] == [
            (command(5, 0, 1, 2), [1, 2], 0xA002),
            (command(5, 1, 0, 18), [], 0xA001), (command(5, 1, 31, 18), [], 0xA001),
            (command(5, 1, 0, 1), [], 0xA000), (command(5, 1, 31, 18), [], 0xA001),
            (command(5, 0, 31, 17), [0x1234], 0xA001), (command(5, 1, 0, 16), [], 0xA001),
            (command(5, 1, 31, 8), [], 0xA000), (command(5, 1, 0, 2), [], 0xA000),
            (command(31, 1, 0, 1), [], 0xB000), (command(5, 1, 0, 2), [], 0xA000),
            (command(31, 0, 31, 17), [0x4321], 0xB001), (command(5, 1, 0, 18), [], 0xA001),
            (command(31, 1, 0, 8), [], 0xB000), (command(5, 1, 0, 2), [], 0xA000)], r.records
    return steps, feed, check


def sc_flags():
    """Each settable status bit from its pin (Service Request, Busy, Subsystem Flag, Terminal Flag), all
    four together, and Busy on a transmit command: status only, no data."""
    def pins(*bits):
        v = 0xF
        for b in bits:
            v &= ~(1 << FLAG_PINS[b])
        return ("aux", v, {})
    steps = [pins(SRQ), send(cw(5, 0, 1, 1), *dws([7])), chip(1),
             pins(BUSY), send(cw(5, 0, 1, 1), *dws([7])), chip(1),
             pins(SSF), send(cw(5, 0, 1, 1), *dws([7])), chip(1),
             pins(TF), send(cw(5, 0, 1, 1), *dws([7])), chip(1),
             pins(SRQ, BUSY, SSF, TF), tsw(), chip(1),
             pins(BUSY), send(cw(5, 1, 2, 3)), chip(1),
             pins(), send(cw(5, 1, 2, 1)), chip(2)]
    feed = [0x1357]

    def check(r):
        r.check_clean()
        assert r.answers() == [[status(5, SRQ)], [status(5, BUSY)], [status(5, SSF)], [status(5, TF)],
                               [status(5, SRQ | BUSY | SSF | TF)], [status(5, BUSY)],
                               [status(5), ("data", 0x1357)]], r.answers()
        assert r.records[-2:] == [(command(5, 1, 2, 3), [], 0xC000), (command(5, 1, 2, 1), [], 0xA001)]
    return steps, feed, check


def sc_errors():
    """The error cases picks.md lists. Each bad message gets no status, and the next Transmit Status Word
    shows Message Error, except where the command itself is invalid (then the RT never saw a message)."""
    ok = [send(cw(5, 0, 1, 1), *dws([1])), chip(1)]       # clears Message Error
    me = [tsw(), chip(1)]
    half_sync = [1, 1, -1, -1, -1, -1]                        # a sync whose first half is 1.0 us
    flat_sync = [1, 1, 1, 1, 1, 1]
    steps = (ok + [send(cw(5, 0, 1, 2), W(1), W(2, parity_flip=1)), chip(0)] + me      # parity, data
             + ok + [send(cw(5, 0, 1, 2), W(1, man=5), W(2)), chip(0)] + me            # Manchester, data
             + ok + [send(cw(5, 0, 1, 2), W(1), W(2, man=16)), chip(0)] + me           # Manchester, parity bit
             + ok + [send(cw(5, 0, 1, 2), W(1, bits=15), W(2)), chip(0)] + me          # 15 bits
             + ok + [send(cw(5, 0, 1, 2), W(1), W(2, bits=17)), chip(0)] + me          # 17 bits, last word
             + ok + [send(cw(5, 0, 1, 2), W(1), W(2, sync=half_sync)), chip(0)] + me   # bad data sync
             + ok + [send(cw(5, 0, 1, 2), W(1), W(2, sync=[1, 1, 1, -1, -1, -1])), chip(0)] + me  # cmd sync
             + ok + [send(cw(5, 0, 1, 3), *dws([1, 2, 3, 4])), chip(0)] + me           # count high
             + ok + [send(cw(5, 0, 1, 3), *dws([1, 2])), chip(0)] + me                 # count low
             + ok + [send(cw(5, 0, 1, 3), W(1), W(2, gap=2 * US), W(3)), chip(0)] + me  # 2 us gap
             + ok + [send(cw(5, 0, 1, 3), W(1), W(2, gap=US // 2), W(3)), chip(0)] + me  # 0.5 us gap
             + ok + [send(cw(5, 1, 1, 2), W(9)), chip(0)] + me                         # data after transmit
             + ok + [send(cw(5, 0, 1, 2, parity_flip=1), *dws([1, 2])), chip(0)] + [tsw(), chip(1)]
             + [send(cw(5, 0, 1, 2, man=3), *dws([1, 2])), chip(0)]
             + [send(cw(5, 0, 1, 2, bits=15), *dws([1, 2])), chip(0)]
             + [send(cw(5, 1, 1, 2, bits=17)), chip(0)]
             + [send(cw(5, 1, 1, 2, sync=half_sync)), chip(0)]
             + [send(cw(5, 1, 1, 2, sync=flat_sync)), chip(0)]
             + [send(W(command(5, 1, 1, 2), "data")), chip(0)]                         # a data sync
             + [tsw(), chip(1)])
    feed = []

    def check(r):
        r.check_clean()
        s, e = [status(5)], [status(5, ME)]
        want = [s, [], e] * 12 + [s, [], s] + [[]] * 6 + [s]
        assert r.answers() == want, r.answers()
        results = [x for _, _, x in r.records]
        # A 17-bit word whose 17th bit happens to equal its parity decodes as valid, and the real parity bit is
        # then a crossing where none may be (0xE102: 2 words, then a bad one). A command sync where data
        # belongs is another RT's command in the middle of ours (0xE701). Too many words: 0xE304 counts 4.
        assert results == [0xA001, 0xE101, 0xA000] + [0xA001, 0xE100, 0xA000] + [0xA001, 0xE101, 0xA000] \
            + [0xA001, 0xE100, 0xA000] + [0xA001, 0xE102, 0xA000] + [0xA001, 0xE101, 0xA000] \
            + [0xA001, 0xE701, 0xA000] \
            + [0xA001, 0xE304, 0xA000] + [0xA001, 0xE202, 0xA000] + [0xA001, 0xE201, 0xA000] \
            + [0xA001, 0xE201, 0xA000] + [0xA001, 0xE600, 0xA000] + [0xA001, 0xA000] + [0xE900, 0xA000], results
    return steps, feed, check


def sc_supersede():
    """A new command for this RT in the middle of a message is obeyed: straight after a data word, and after
    an intermessage gap (the BC gave up). Then another RT's command in the middle of ours, and commands to
    other RTs whose data words hold this RT's commands (a data sync, so they are data)."""
    steps = [send(cw(5, 0, 1, 4), *dws([1, 2]), cw(5, 1, 2, 1)), chip(2),
             send(cw(5, 0, 1, 4), *dws([1, 2])), send(cw(5, 0, 3, 1), *dws([0x33]), gap=5), chip(1),
             send(cw(5, 0, 1, 4), *dws([1]), cw(6, 0, 3, 1), *dws([0x66])), chip(0),
             tsw(), chip(1),
             send(cw(6, 0, 1, 3), *dws([command(5, 1, 0, 2), command(5, 1, 1, 1), 0])), chip(0),
             send(cw(7, 1, 1, 2)), reply(W(7 << 11, "cmd"), *dws([command(5, 1, 0, 2), 0x1234])), chip(0),
             send(cw(5, 0, 4, 1), *dws([0x44])), chip(1)]
    feed = [0x2222]

    def check(r):
        r.check_clean()
        s = [status(5)]
        assert r.answers() == [[status(5), ("data", 0x2222)], s, [], [status(5, ME)], [], [], s], r.answers()
        assert r.records == [(command(5, 0, 1, 4), [1, 2], 0xE402), (command(5, 1, 2, 1), [], 0xA001),
                             (command(5, 0, 1, 4), [1, 2], 0xE202), (command(5, 0, 3, 1), [0x33], 0xA001),
                             (command(5, 0, 1, 4), [1], 0xE701), (command(5, 1, 0, 2), [], 0xA000),
                             (command(5, 0, 4, 1), [0x44], 0xA001)], r.records
    return steps, feed, check


def sc_jitter(n=12, jitter=8, grid=False, seed=3, sizes=(1, 4, 32)):
    """Receive messages with every zero crossing moved by up to `jitter` cycles (8 cycles = 160 ns, past
    the 150 ns required), from the previous crossing as 1553B measures it (or from an ideal grid)."""
    rng = random.Random(seed)
    steps, want = [], []
    for k in range(n):
        size = sizes[k % len(sizes)]
        data = [rng.getrandbits(16) for _ in range(size)]
        steps += [send(cw(5, 0, 1, size), *dws(data), jitter=jitter, grid=grid), chip(1)]
        want.append((command(5, 0, 1, size), data, 0xA000 | size % 32 or 0xA020))
    return steps, [], want


def sc_jitter_check(want):
    def check(r):
        r.check_clean()
        assert r.records == [(c, d, 0xA000 | len(d)) for c, d, _ in want], (r.records, want)
    return check


def sc_jitter160():
    """BC->RT messages of 1, 4 and 32 words with every zero crossing moved up to 160 ns (8 cycles) from where
    it belongs after the previous crossing (1553B's receiver figure is 150 ns)."""
    steps, feed, want = sc_jitter(n=12, jitter=8, seed=3)
    return steps, feed, sc_jitter_check(want)


def sc_jitter_grid(jitter=4):
    """The harder reading: every crossing up to `jitter` cycles from an ideal grid, so one interval can be off
    by twice that. Reported, not required."""
    steps, feed, want = sc_jitter(n=12, jitter=jitter, grid=True, seed=4)
    return steps, feed, sc_jitter_check(want)



def sc_hunt(n=16, seed=5, jitter=8):
    """Hunting for a sync in the middle of a message: another RT's 32-word messages, at 160 ns jitter, with a
    parity error in the first data word, so the RT hunts through 31 data words. Their data syncs must never
    pass for a command (a data sync then a 1 holds the bus 2.0 us; a data sync then a 0 is followed by 0.5
    us). The data words hold this RT's commands, so a false sync could answer. Then a Transmit Status Word."""
    rng = random.Random(seed)
    steps = []
    for _ in range(n):
        data = [rng.choice([command(5, 1, 0, 2), command(5, 0, 1, 1), rng.getrandbits(16)]) for _ in range(32)]
        ws = dws(data)
        ws[0].parity_flip = 1
        steps += [send(cw(6, 0, 1, 0), *ws, jitter=jitter), chip(0)]
    steps += [tsw(), chip(1)]

    def check(r):
        r.check_clean()
        assert r.answers() == [[]] * n + [[status(5)]], r.answers()
        assert r.records == [(command(5, 1, 0, 2), [], 0xA000)], r.records
    return steps, [], check


def sc_monitor(n=40, seed=9, jitter=8):
    """The bus monitor alongside the RT (stretch): random traffic between the BC and other RTs (receive,
    transmit, RT->RT, mode codes, a parity error), model RTs answering 4-12 us late, every crossing up to 160
    ns off, mixed with messages to this RT. The monitor must report every word of the other traffic, as
    bursts, and nothing else; the RT must answer its own messages as before."""
    rng = random.Random(seed)
    others = [1, 6, 17, 30]
    steps, mon, recs, answers = [], [], [], []

    def words(k):
        return [rng.getrandbits(16) for _ in range(k)]

    def rep(a, flags=0, data=()):
        # 4.2 us at least: the jitter moves the mid-sync up to 160 ns, and 1553B's minimum is 4.0
        return reply(W(a << 11 | flags, "cmd"), *dws(data), delay=rng.uniform(4.2, 12.0), jitter=jitter)

    # first, other RTs answering at exactly 4.0 us, no jitter: the monitor must hunt at once
    for last in (0x0000, 0x0001):
        cmd = command(6, 0, 1, 1)
        steps += [send(W(cmd, "cmd"), W(last)), reply(W(6 << 11, "cmd"), delay=4.0), chip(0, timeout=14)]
        mon += [(cmd, [last], 0xF000), (6 << 11, [], 0xF000)]
        cmd = command(6, 1, 1, 2)
        steps += [send(W(cmd, "cmd")), reply(W(6 << 11, "cmd"), W(last), W(7), delay=4.0), chip(0, timeout=14)]
        mon += [(cmd, [], 0xF000), (6 << 11, [last, 7], 0xF000)]

    for _ in range(n):
        kind = rng.choice(["rx", "tx", "rtrt", "mode", "bad", "ours"])
        a = rng.choice(others)
        wc = rng.randrange(32)
        cnt = wc or 32
        opt = dict(gap=rng.uniform(4.0, 12.0), jitter=jitter)
        flags = rng.choice([0, 0, SRQ, BUSY | TF])
        if kind == "rx":
            cmd, data = command(a, 0, rng.randrange(1, 31), wc), words(cnt)
            steps += [send(W(cmd, "cmd"), *dws(data), **opt), rep(a, flags), chip(0, timeout=14)]
            mon += [(cmd, data, 0xF000), (a << 11 | flags, [], 0xF000)]
        elif kind == "tx":
            cmd, data = command(a, 1, rng.randrange(1, 31), wc), words(cnt)
            steps += [send(W(cmd, "cmd"), **opt), rep(a, flags, data), chip(0, timeout=14)]
            mon += [(cmd, [], 0xF000), (a << 11 | flags, data, 0xF000)]
        elif kind == "rtrt":
            b = rng.choice([x for x in others if x != a])
            ca, cb, data = command(a, 0, 3, wc), command(b, 1, 4, wc), words(cnt)
            steps += [send(W(ca, "cmd"), W(cb, "cmd"), **opt), rep(b, 0, data), rep(a, flags), chip(0, timeout=14)]
            mon += [(ca, [], 0xF003), (cb, [], 0xF000), (b << 11, data, 0xF000), (a << 11 | flags, [], 0xF000)]
        elif kind == "mode":
            cmd = command(a, 1, rng.choice([0, 31]), rng.choice([1, 2, 8]))
            steps += [send(W(cmd, "cmd"), **opt), rep(a, flags), chip(0, timeout=14)]
            mon += [(cmd, [], 0xF000), (a << 11 | flags, [], 0xF000)]
        elif kind == "bad":
            wc = rng.randrange(1, 32)
            cmd, data = command(a, 0, 1, wc), words(wc)
            k = rng.randrange(wc)
            ws = dws(data)
            ws[k].parity_flip = 1
            steps += [send(W(cmd, "cmd"), *ws, **opt), chip(0, timeout=14)]
            mon += [(cmd, data[:k], 0xF004)]
        else:
            cmd, data = command(5, 0, 2, wc), words(cnt)
            steps += [send(W(cmd, "cmd"), *dws(data), **opt), chip(1)]
            recs.append((cmd, data, 0xA000 | cnt))
            answers.append(len(steps))

    def check(r):
        r.check_clean()
        assert r.records == recs, (len(r.records), len(recs))
        assert len(r.monitor) == len(mon), (len(r.monitor), len(mon))
        bad = [(k, a, b) for k, (a, b) in enumerate(zip(r.monitor, mon)) if a != b]
        assert not bad, bad[:3]
    return steps, [], check

class RtRef:
    """What a 1553B RT at address `rt` answers, kept from the standard (status flags, last command), for the
    random message mix. Each method returns (BC steps, the chip's expected words, the expected host record or
    None) and updates the state."""

    def __init__(self, rt, rng, jitter):
        self.rt, self.rng, self.jitter = rt, rng, jitter
        self.flags, self.last = 0, None
        self.feed = []

    def words(self, n):
        return [self.rng.getrandbits(16) for _ in range(n)]

    def opt(self):
        return dict(gap=self.rng.uniform(4.0, 20.0), jitter=self.jitter)

    def bc_rt(self):
        wc = self.rng.randrange(32)
        n, data, cmd = wc or 32, None, command(self.rt, 0, self.rng.randrange(1, 31), wc)
        data = self.words(n)
        self.flags, self.last = 0, cmd
        return [send(W(cmd, "cmd"), *dws(data), **self.opt()), chip(1)], [status(self.rt)], (cmd, data, 0xA000 | n)

    def rt_bc(self):
        wc = self.rng.randrange(32)
        n, cmd = wc or 32, command(self.rt, 1, self.rng.randrange(1, 31), wc)
        data = self.words(n)
        self.feed += data
        self.flags, self.last = 0, cmd
        return ([send(W(cmd, "cmd"), **self.opt()), chip(1 + n)], [status(self.rt)] + [("data", v) for v in data],
                (cmd, [], 0xA000 | n))

    def mode(self):
        code = self.rng.choice([1, 2, 8, 16, 17, 18])
        sa = self.rng.choice([0, 31])
        tr = 0 if code == 17 else 1
        cmd = command(self.rt, tr, sa, code)
        if code == 2:                       # Transmit Status Word: the status as it was, nothing changes
            return [send(W(cmd, "cmd"), **self.opt()), chip(1)], [status(self.rt, self.flags)], (cmd, [], 0xA000)
        if code == 18:                      # Transmit Last Command: likewise, plus the last command
            last = self.last if self.last is not None else 0
            return ([send(W(cmd, "cmd"), **self.opt()), chip(2)], [status(self.rt, self.flags), ("data", last)],
                    (cmd, [], 0xA001))
        self.flags, self.last = 0, cmd
        if code == 17:                      # Synchronize with data word
            d = self.words(1)
            return [send(W(cmd, "cmd"), *dws(d), **self.opt()), chip(1)], [status(self.rt)], (cmd, d, 0xA001)
        if code == 16:                      # Transmit Vector Word
            v = self.words(1)
            self.feed += v
            return ([send(W(cmd, "cmd"), **self.opt()), chip(2)], [status(self.rt), ("data", v[0])],
                    (cmd, [], 0xA001))
        return [send(W(cmd, "cmd"), **self.opt()), chip(1)], [status(self.rt)], (cmd, [], 0xA000)

    def broadcast(self):
        if self.rng.random() < 0.5:
            wc = self.rng.randrange(32)
            n, cmd = wc or 32, command(31, 0, self.rng.randrange(1, 31), wc)
            data = self.words(n)
            rec = (cmd, data, 0xB000 | n)
            st = [send(W(cmd, "cmd"), *dws(data), **self.opt()), chip(0, timeout=14)]
        else:
            cmd = command(31, 1, self.rng.choice([0, 31]), self.rng.choice([1, 8]))
            rec = (cmd, [], 0xB000)
            st = [send(W(cmd, "cmd"), **self.opt()), chip(0, timeout=14)]
        self.flags, self.last = BCR, cmd
        return st, [], rec

    def other(self):
        a = self.rng.choice([a for a in range(31) if a != self.rt])
        wc = self.rng.randrange(32)
        n = wc or 32
        if self.rng.random() < 0.5:
            cmd = command(a, 0, self.rng.randrange(1, 31), wc)
            st = [send(W(cmd, "cmd"), *dws(self.words(n)), **self.opt()), chip(0, timeout=14)]
        else:
            cmd = command(a, 1, self.rng.randrange(1, 31), wc)
            st = [send(W(cmd, "cmd"), **self.opt()),
                  reply(W(a << 11, "cmd"), *dws(self.words(n)), delay=self.rng.uniform(4.0, 12.0),
                        jitter=self.jitter),
                  chip(0, timeout=14)]
        return st, [], None

    def bad_parity(self):
        wc = self.rng.randrange(1, 32)
        cmd = command(self.rt, 0, self.rng.randrange(1, 31), wc)
        data = dws(self.words(wc))
        k = self.rng.randrange(wc)
        data[k].parity_flip = 1
        self.flags, self.last = ME, cmd
        return [send(W(cmd, "cmd"), *data, **self.opt()), chip(0, timeout=14)], [], (cmd, None, 0xE100 | k)


def sc_stress(n=100, seed=7, jitter=8):
    """A random mix of `n` messages, every crossing moved up to `jitter` cycles, BC gaps 4-20 us, model RTs
    answering 4-12 us late: BC->RT and RT->BC of every count, every required mode code on subaddress 0 and 31,
    broadcasts, other RTs' messages, and receives with a parity error. Checks every answer against RtRef and
    every response time (4-12 us)."""
    rng = random.Random(seed)
    ref = RtRef(5, rng, jitter)
    kinds = [ref.bc_rt] * 3 + [ref.rt_bc] * 3 + [ref.mode] * 3 + [ref.broadcast, ref.other, ref.other, ref.bad_parity]
    steps, answers, records = [], [], []
    for _ in range(n):
        st, ans, rec = rng.choice(kinds)()
        steps += st
        answers.append(ans)
        if rec:
            records.append(rec)

    def check(r):
        r.check_clean()
        assert r.answers() == answers, [(k, a, b) for k, (a, b) in enumerate(zip(r.answers(), answers)) if a != b][:3]
        assert len(r.records) == len(records), (len(r.records), len(records))
        got = [(c, d if want[1] is not None else None, x) for (c, d, x), want in zip(r.records, records)]
        assert got == records, [(k, a, b) for k, (a, b) in enumerate(zip(got, records)) if a != b][:3]
    return steps, ref.feed, check


@cocotb_test()
async def test_rt_first_frame(dut):
    """BC->RT, RT->BC and another RT's message: the first full frames on RTL."""
    await rtl_reset(dut)
    r = await run_scenario_rtl(dut, sc_basic)
    dut._log.info(f"response times {r.responses()} us")



async def rt_rtl(dut, sc, **kw):
    await rtl_reset(dut)
    r = await run_scenario_rtl(dut, sc, **kw)
    rs = r.responses()
    if rs:
        dut._log.info(f"{len(rs)} responses, {min(rs):.2f}-{max(rs):.2f} us (mid-parity to mid-sync)")
    return r


@cocotb_test()
async def test_rt_formats(dut):
    """BC->RT, RT->BC (1 and 32 words, count 0 = 32), broadcast, RT->RT receiving and transmitting."""
    await rt_rtl(dut, sc_formats)


@cocotb_test()
async def test_rt_mode_codes(dut):
    """Transmit Status Word, Transmit Last Command, Synchronize with and without data, Reset, Transmit Vector
    Word, on subaddress 0 and 31, and broadcast."""
    await rt_rtl(dut, sc_modes)


@cocotb_test()
async def test_rt_status_flags(dut):
    """Service Request, Busy, Subsystem Flag and Terminal Flag from the test's pins, and Busy's status-only."""
    await rt_rtl(dut, sc_flags)


@cocotb_test()
async def test_rt_errors(dut):
    """Bad sync, Manchester, parity, bit count, word count high and low, gaps, data after a transmit command:
    no status, Message Error; an invalid command is ignored."""
    await rt_rtl(dut, sc_errors)


@cocotb_test()
async def test_rt_supersede_and_other_rts(dut):
    """A superseding command is obeyed; other RTs' commands and their data words are ignored."""
    await rt_rtl(dut, sc_supersede)


@cocotb_test()
async def test_rt_hunt_through_data(dut):
    """Hunting through another RT's data words after an error finds no false command."""
    await rt_rtl(dut, sc_hunt)


@cocotb_test()
async def test_rt_with_bus_monitor(dut):
    """Stretch: the bus monitor reports every word of other RTs' traffic while the RT works."""
    await rt_rtl(dut, sc_monitor)


@cocotb_test()
async def test_rt_jitter_160ns(dut):
    """Receive with every zero crossing up to 160 ns off (1553B: 150 ns)."""
    await rt_rtl(dut, sc_jitter160)


@cocotb_test()
async def test_rt_random_mix(dut):
    """100 random messages at 160 ns jitter: answers, records and every response time."""
    await rt_rtl(dut, sc_stress)


# ------------------------------------------------------------------ running the chip's BC
def parse_bc(words):
    """The BC's host records: the words the RTs sent (0xFFFF twice for one), then 0xFFFF and a result."""
    out, cur, k = [], [], 0
    while k + 1 < len(words):
        if words[k] == 0xFFFF and words[k + 1] == 0xFFFF:
            cur.append(0xFFFF)
            k += 2
        elif words[k] == 0xFFFF:
            out.append((cur, words[k + 1]))
            cur, k = [], k + 2
        else:
            cur.append(words[k])
            k += 1
    return out


def bc_msg(cmd, data=(), gap=0):
    """One message for the chip's BC: header (extra gap in us), the command, the BC's data words."""
    return [gap & 0xFFF, cmd] + list(data)


def bc_rtrt(cmd_rx, cmd_tx, gap=0):
    return [0x8000 | gap & 0xFFF, cmd_rx, cmd_tx]


class BcRun:
    def __init__(self, bus, rts, got):
        self.bus, self.rts, self.got = bus, rts, got
        self.records = parse_bc(got)

    def check_clean(self):
        assert not self.rts.errors, self.rts.errors[:5]
        assert not self.bus.errors, self.bus.errors[:5]
        assert not self.bus.both_high, self.bus.both_high[:5]
        assert self.rts.worst <= 1, self.rts.worst
        assert all(g >= 4.0 for g in self.rts.gaps), min(self.rts.gaps)


def bc_parts(rts, seed):
    bus = Bus()
    models = RtModels(bus, rts, seed)
    bus.agents.append(models)
    return bus, models, firmware("trial3_1553_bc.s")


def bc_done(host, n):
    return lambda: len(parse_bc(host.got)) >= n


def bc_on_model(msgs, rts, seed=2, limit=10**7):
    bus, models, prog = bc_parts(rts, seed)
    bench = ModelBench(prog, bus)
    host = Host(bench)
    host.feed = [w for m in msgs for w in m]
    run_model(host.run_until(bc_done(host, len(msgs)), limit=limit))
    return BcRun(bus, models, host.got)


async def bc_on_rtl(dut, msgs, rts, seed=2, limit=10**7):
    bus, models, prog = bc_parts(rts, seed)
    bench = await RtlBench(dut, bus).setup(prog)
    host = Host(bench)
    host.feed = [w for m in msgs for w in m]
    try:
        await host.run_until(bc_done(host, len(msgs)), limit=limit)
    finally:
        await bench.close()
    return BcRun(bus, models, host.got)


def model_data(a, sa, n):
    return [(a << 12 | sa << 6 | k) & 0xFFFF for k in range(n)]


def sc_bc_formats():
    """The chip as BC, model RTs 3 (answers in 6 us), 9 (11.5 us) and 12 (4.2 us; flags SRQ): BC->RT of 2 and
    32 (count 0) words, RT->BC of 3 and 32, every required mode code on subaddress 0 and 31, broadcast
    receive and broadcast Synchronize, RT->RT (3 receives from 9) and broadcast RT->RT, and a message to an
    RT that isn't there (no response). Checks what every RT received, the BC's records, its gaps (4 us at
    least) and its words (25 ns)."""
    rts = {3: dict(delay=6.0), 9: dict(delay=11.5, vector=0x0BEE), 12: dict(delay=4.2, flags=SRQ)}
    big = [(k * 0x0777 + 0x0101) & 0xFFFF for k in range(32)]
    msgs = [bc_msg(command(3, 0, 1, 2), [0x1234, 0xFFFF]),
            bc_msg(command(12, 0, 2, 0), big),
            bc_msg(command(9, 1, 3, 3)),
            bc_msg(command(12, 1, 4, 0), gap=10),
            bc_msg(command(9, 1, 0, 2)),                   # Transmit Status Word
            bc_msg(command(9, 1, 31, 18)),                 # Transmit Last Command
            bc_msg(command(3, 1, 0, 1)),                   # Synchronize
            bc_msg(command(3, 0, 31, 17), [0x5A5A]),       # Synchronize with data
            bc_msg(command(9, 1, 0, 16)),                  # Transmit Vector Word
            bc_msg(command(12, 1, 31, 8)),                 # Reset Remote Terminal
            bc_msg(command(31, 0, 5, 3), [7, 8, 9]),       # broadcast
            bc_msg(command(31, 1, 0, 1)),                  # broadcast Synchronize
            bc_rtrt(command(3, 0, 6, 4), command(9, 1, 7, 4)),
            bc_rtrt(command(31, 0, 8, 2), command(12, 1, 9, 2)),
            bc_msg(command(20, 1, 1, 1)),                  # nobody there
            bc_msg(command(3, 1, 0, 2))]
    want = [([3 << 11], 0xA001),
            ([12 << 11 | SRQ], 0xA001),
            ([9 << 11] + model_data(9, 3, 3), 0xA004),
            ([12 << 11 | SRQ] + model_data(12, 4, 32), 0xA021),
            ([9 << 11], 0xA001),
            ([9 << 11, command(9, 1, 3, 3)], 0xA002),
            ([3 << 11], 0xA001),
            ([3 << 11], 0xA001),
            ([9 << 11, 0x0BEE], 0xA002),
            ([12 << 11 | SRQ], 0xA001),
            ([], 0xB000),
            ([], 0xB000),
            ([9 << 11] + model_data(9, 7, 4) + [3 << 11], 0xA006),
            ([12 << 11 | SRQ] + model_data(12, 9, 2), 0xB003),
            ([], 0xD000),
            ([3 << 11], 0xA001)]

    def check(r):
        r.check_clean()
        assert r.records == want, [(k, a, b) for k, (a, b) in enumerate(zip(r.records, want)) if a != b]
        rx = r.rts.received
        assert rx[3] == [(command(3, 0, 1, 2), [0x1234, 0xFFFF]), (command(3, 1, 0, 1), []),
                         (command(3, 0, 31, 17), [0x5A5A]), (command(31, 0, 5, 3), [7, 8, 9]),
                         (command(31, 1, 0, 1), []), (command(3, 0, 6, 4), model_data(9, 7, 4)),
                         (command(31, 0, 8, 2), model_data(12, 9, 2))], rx[3]
        assert rx[12][0] == (command(12, 0, 2, 0), big), rx[12][0]
        assert len(r.rts.silences) == 1 and r.rts.silences[0] >= 14.0, r.rts.silences
    return msgs, rts, check


def sc_bc_timeout():
    """The no-response timeout: RTs answering 4.0, 12.0, 13.0 and 14.0 us late are all taken; one that never
    answers gets 0xD000, and the BC's next command comes after at least 14 us. The same for the receiving RT
    of an RT->RT transfer. (Measured on the model: a mid-sync up to 15.4 us after the mid-parity is taken,
    15.6 us is not; RT->RT's second status 15.2 and 15.4.)"""
    rts = {1: dict(delay=4.0), 2: dict(delay=12.0), 4: dict(delay=13.0), 5: dict(delay=14.0), 6: dict(delay=None)}
    msgs = [bc_msg(command(a, 1, 1, 1)) for a in (1, 2, 4, 5, 6, 1)]
    msgs += [bc_rtrt(command(5, 0, 2, 2), command(1, 1, 2, 2)),       # the receiving RT answers at 14 us
             bc_rtrt(command(6, 0, 2, 2), command(1, 1, 2, 2)),       # and never
             bc_msg(command(2, 1, 1, 1))]
    want = [([a << 11, model_data(a, 1, 1)[0]], 0xA002) for a in (1, 2, 4, 5)] + [([], 0xD000)] + \
        [([1 << 11, model_data(1, 1, 1)[0]], 0xA002)] + \
        [([1 << 11] + model_data(1, 2, 2) + [5 << 11], 0xA004), ([1 << 11] + model_data(1, 2, 2), 0xD003),
         ([2 << 11, model_data(2, 1, 1)[0]], 0xA002)]

    def check(r):
        r.check_clean()
        assert r.records == want, r.records
        assert len(r.rts.silences) == 2 and min(r.rts.silences) >= 14.0, r.rts.silences
    return msgs, rts, check


def sc_bc_errors():
    """Replies with faults, each between two good messages: status parity (0xE100), the wrong address
    (0xE300), a bad last data word (0xE1nn), one word short (0xE2nn), one word long (0xE5nn), Busy (status
    only: 0xE201, the status in the record shows Busy), and a short RT->RT transmission (0xE2nn)."""
    rts = {1: dict(delay=5.0), 2: dict(delay=6.0, fault="parity"), 3: dict(delay=6.0, fault="addr"),
           4: dict(delay=7.0, fault="dparity"), 5: dict(delay=8.0, fault="short"), 6: dict(delay=9.0, fault="long"),
           7: dict(delay=5.0, flags=BUSY)}
    ok = bc_msg(command(1, 1, 1, 2))
    okw = ([1 << 11] + model_data(1, 1, 2), 0xA003)
    msgs = [ok, bc_msg(command(2, 1, 1, 2)), ok, bc_msg(command(3, 1, 1, 2)), ok, bc_msg(command(4, 1, 1, 3)), ok,
            bc_msg(command(5, 1, 1, 3)), ok, bc_msg(command(6, 1, 1, 3)), ok, bc_msg(command(7, 1, 1, 3)), ok,
            bc_rtrt(command(1, 0, 2, 3), command(5, 1, 2, 3)), ok]
    want = [okw, ([], 0xE100), okw, ([], 0xE300), okw, ([4 << 11] + model_data(4, 1, 2), 0xE103), okw,
            ([5 << 11] + model_data(5, 1, 2), 0xE203), okw, ([6 << 11] + model_data(6, 1, 3), 0xE504), okw,
            ([7 << 11 | BUSY], 0xE201), okw, ([5 << 11] + model_data(5, 2, 2), 0xE203), okw]

    def check(r):
        assert not r.bus.errors and not r.bus.both_high, r.bus.errors[:5]
        assert all(g >= 4.0 for g in r.rts.gaps), min(r.rts.gaps)
        assert r.records == want, [(k, a, b) for k, (a, b) in enumerate(zip(r.records, want)) if a != b]
    return msgs, rts, check



def sc_bc_mix(n=60, seed=11, jitter=8):
    """A random mix of `n` BC messages to model RTs answering 4-12 us late with every crossing up to `jitter`
    cycles off: BC->RT and RT->BC of every count, mode codes, broadcasts, RT->RT. Checks every record and
    what every RT received, and the BC's gaps and words."""
    rng = random.Random(seed)
    addrs = [1, 7, 18, 30]
    rts = {a: dict(delay=rng.uniform(4.0, 12.0), jitter=jitter, vector=0x1000 + a) for a in addrs}
    last = {a: 0 for a in addrs}
    msgs, want, rx = [], [], {a: [] for a in addrs}
    for _ in range(n):
        kind = rng.choice(["rx", "rx", "tx", "tx", "mode", "bcast", "rtrt"])
        a = rng.choice(addrs)
        wc = rng.randrange(32)
        cnt = wc or 32
        sa = rng.randrange(1, 31)
        if kind == "rx":
            cmd = command(a, 0, sa, wc)
            data = [rng.getrandbits(16) for _ in range(cnt)]
            msgs.append(bc_msg(cmd, data))
            want.append(([a << 11], 0xA001))
            rx[a].append((cmd, data))
            last[a] = cmd
        elif kind == "tx":
            cmd = command(a, 1, sa, wc)
            msgs.append(bc_msg(cmd))
            want.append(([a << 11] + model_data(a, sa, cnt), 0xA001 + cnt))
            last[a] = cmd
        elif kind == "mode":
            code = rng.choice([1, 2, 8, 16, 17, 18])
            cmd = command(a, 0 if code == 17 else 1, rng.choice([0, 31]), code)
            if code == 17:
                d = [rng.getrandbits(16)]
                msgs.append(bc_msg(cmd, d))
                rx[a].append((cmd, d))
                want.append(([a << 11], 0xA001))
            else:
                msgs.append(bc_msg(cmd))
                extra = {16: [0x1000 + a], 18: [last[a]]}.get(code, [])
                want.append(([a << 11] + extra, 0xA001 + len(extra)))
                if code not in (16, 18, 2):
                    rx[a].append((cmd, []))
            if code not in (2, 18):
                last[a] = cmd
        elif kind == "bcast":
            cmd = command(31, 0, sa, wc)
            data = [rng.getrandbits(16) for _ in range(cnt)]
            msgs.append(bc_msg(cmd, data))
            want.append(([], 0xB000))
            for b in addrs:
                rx[b].append((cmd, data))
        else:
            b = rng.choice([x for x in addrs if x != a])
            cmd_rx, cmd_tx = command(a, 0, sa, wc), command(b, 1, rng.randrange(1, 31), wc)
            msgs.append(bc_rtrt(cmd_rx, cmd_tx))
            data = model_data(b, cmd_tx >> 5 & 31, cnt)
            want.append(([b << 11] + data + [a << 11], 0xA002 + cnt))
            rx[a].append((cmd_rx, data))
            last[a], last[b] = cmd_rx, cmd_tx

    def check(r):
        r.check_clean()
        assert len(r.records) == len(want)
        assert r.records == want, [(k, a, b) for k, (a, b) in enumerate(zip(r.records, want)) if a != b][:3]
        for a in addrs:
            assert r.rts.received[a] == rx[a], a
    return msgs, rts, check

def run_bc_model(sc, **kw):
    msgs, rts, check = sc()
    r = bc_on_model(msgs, rts, **kw)
    check(r)
    return r


async def run_bc_rtl(dut, sc, **kw):
    await rtl_reset(dut)
    msgs, rts, check = sc()
    r = await bc_on_rtl(dut, msgs, rts, **kw)
    dut._log.info(f"BC gaps {min(r.rts.gaps):.2f}-{max(r.rts.gaps):.2f} us; no-response waits {r.rts.silences}")
    check(r)
    return r


@cocotb_test()
async def test_bc_formats(dut):
    """The chip as BC: every message format, every required mode code, broadcast, RT->RT, no response."""
    await run_bc_rtl(dut, sc_bc_formats)


@cocotb_test()
async def test_bc_no_response_timeout(dut):
    """RTs answering 4-14 us late are taken, a missing one times out (and the next command waits 14 us)."""
    await run_bc_rtl(dut, sc_bc_timeout)


@cocotb_test()
async def test_bc_reply_errors(dut):
    """Bad status parity, wrong address, bad data word, short and long replies, Busy, short RT->RT."""
    await run_bc_rtl(dut, sc_bc_errors)


@cocotb_test()
async def test_bc_random_mix(dut):
    """60 random BC messages, model RTs answering 4-12 us late at 160 ns jitter."""
    await run_bc_rtl(dut, sc_bc_mix)

MODEL_SCENARIOS = [("basic", sc_basic), ("formats", sc_formats), ("modes", sc_modes), ("flags", sc_flags),
                   ("errors", sc_errors), ("supersede", sc_supersede), ("jitter160", sc_jitter160),
                   ("hunt", sc_hunt), ("monitor", sc_monitor), ("stress", sc_stress)]

BC_SCENARIOS = [("bc_formats", sc_bc_formats), ("bc_timeout", sc_bc_timeout), ("bc_errors", sc_bc_errors),
                ("bc_mix", sc_bc_mix)]

if __name__ == "__main__":
    import traceback
    only = sys.argv[1:]
    for name, sc in BC_SCENARIOS:
        if only and name not in only:
            continue
        try:
            r = run_bc_model(sc)
            print(name, "ok", f"gaps {min(r.rts.gaps):.2f}-{max(r.rts.gaps):.2f}", r.rts.silences)
        except AssertionError as err:
            print(name, "FAIL", str(err)[:3000])
            traceback.print_exc(limit=1)
    for name, sc in MODEL_SCENARIOS:
        if only and name not in only:
            continue
        try:
            r = run_scenario_model(sc)
            print(name, "ok", sorted(set(r.responses())))
        except AssertionError as err:
            print(name, "FAIL", str(err)[:3000])
            traceback.print_exc(limit=1)
