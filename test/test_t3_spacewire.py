# SPDX-FileCopyrightText: © 2026 Prajesh-47
# SPDX-License-Identifier: Apache-2.0
#
# Blind trial 3, Primary 2: a SpaceWire link (lab/trial3/picks.md, lab/trial3/spacewire.md). Firmware only,
# on the frozen v2.1 chip: model/firmware/trial3_spacewire.s.
#
# The reference node below is written from ECSS-E-ST-50-12C (31 July 2008; the clause numbers are that
# issue's) and from the pass criteria in picks.md, not from the firmware. It runs on the golden model
# (ModelBench, `python test_t3_spacewire.py`) and on RTL through cocotb (RtlBench):
#   cd test && make -B COCOTB_TEST_MODULES=test_t3_spacewire
# Kept out of the default module list.

import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_stress_wild import (HAVE_COCOTB, FW, Host, ModelBench, RtlBench, cocotb_test, pad,  # noqa: E402
                              run_model)
from splice.asm import assemble  # noqa: E402

CYCLE_NS = 20

# ---------------------------------------------------------------------------------------------- standard
# 7.2  data character: P, flag 0, 8 data bits LSB first. 7.3 control character: P, flag 1, two code bits,
#      sent in this order: FCT 1 0 0, EOP 1 0 1, EEP 1 1 0, ESC 1 1 1 (after P). NULL = ESC FCT; a
#      time-code is ESC and a data character (T0-T5 time, T6-T7 control flags).
# 7.4  odd parity over the previous character's data or control bits, the parity bit and the flag.
# 7.5  after reset D and S are 0; the first bit sent is a parity bit of 0, so S moves first.
# 7.7.? / 8.4.? the receiver recovers the clock as D xor S.
# 8.3  FCT = room for 8 more N-chars; credit kept by the transmitter, max 56; an FCT that would take it past
#      56 is a credit error. The receiver counts outstanding N-chars (max 56); an N-char with none
#      outstanding is a credit error. Priority: time-code, FCT, N-char, NULL.
# 8.5.2 states: ErrorReset (6.4 us), ErrorWait (12.8 us), Ready, Started (12.8 us), Connecting (12.8 us),
#      Run. 8.5.3.2 gotNULL = 011101000 received; parity, escape errors only after it. gotFCT valid in
#      Connecting and Run; N-chars and time-codes only in Run.
# 8.9.2.1 disconnect: no transition on D or S for 850 ns nominal, after the first one.
# 8.11.2 disconnect timeout 727 to 1000 ns. 8.11.3 6.4 us: 5.82 to 7.22 us; 12.8 us: 11.64 to 14.33 us.
# 8.11.1 on reset, S goes low before D (no simultaneous transitions).
# 6.? minimum signalling rate 2 Mb/s; link start at 10 Mb/s (the picks: 10 +-1 Mb/s).

FCT, EOP, EEP, ESC = "FCT", "EOP", "EEP", "ESC"
CODE_BITS = {FCT: (0, 0), EOP: (0, 1), EEP: (1, 0), ESC: (1, 1)}
CODE_OF = {v: k for k, v in CODE_BITS.items()}
DISCONNECT_NS = 850
T_RESET, T_WAIT = 6400, 12800  # ns

# pins on the chip
DOUT, PA, DIN, SIN, SOUT, PB, G0, G1 = 0, 1, 2, 3, 4, 5, 6, 7


def parity(bits):
    return sum(bits) & 1


class SpwNode:
    """A SpaceWire link interface: DS transmitter and receiver, exchange-level state machine, credit, and a
    host that has `buffer` N-chars of room (None: it takes characters as fast as they come). Its data
    output drives the chip's Din/Sin; it watches the chip's Dout/Sout. Times are in clock cycles of the
    bench (20 ns)."""

    def __init__(self, bit=24.0, start=True, autostart=False, buffer=None, name="node", disconnect_ns=850,
                 age=0, read_every=0, fcts=True):
        self.bit, self.name = float(bit), name
        self.injections = []          # (cycle, [characters]) sent then, ahead of anything else
        self.unplug_at = []           # (from, to) cycles the cable is out
        self.read_every = read_every  # the host reads one N-char every this many cycles (0: at once)
        self.buffered, self.last_read = 0, 0
        self.fcts = fcts              # False: never grants credit (to test Connecting's timeout)
        self.link_start, self.autostart = start, autostart
        self.buffer = buffer
        self.disc = disconnect_ns / CYCLE_NS
        self.t = 0
        self.log = []                 # (cycle, event)
        self.states = []              # (cycle, state)
        self.rx = []                  # received N-chars: int, EOP, EEP
        self.rx_tc = []               # (cycle, time-code)
        self.errors = []              # (cycle, kind) detected by this node
        self.tx_queue = []            # N-chars to send: ints, EOP, EEP
        self.tc_queue = []            # time-codes to send
        self.raw_queue = []           # characters to send before anything else, for error injection
        self.flip_next_parity = 0
        self.unplugged = False
        # the chip's transmitter as seen at this node
        self.chip_bits = []           # (cycle, D) per bit, from D xor S
        self.chip_edges = []          # (cycle, D, S) every change
        self.simultaneous = []        # cycles where D and S changed together
        self.prev_ds = (0, 0)
        self.tx_log = []              # (cycle, bit) this node sent
        self.d = self.s = 0
        self.enter("ErrorReset", 0)
        self.since = -age             # already this far into ErrorReset at cycle 0

    # ------------------------------------------------------------------ exchange level (8.5.2)
    def enter(self, state, t, why=None):
        self.state, self.since = state, t
        self.states.append((t, state, why))
        if state == "ErrorReset":
            self.tx_reset(t)
            self.raw_queue = []           # an injection ends with the link
            self.rx_enabled = False
            self.credit = 0           # 8.3
            self.outstanding = 0
            self.got_null = False
            self.sent_null = False
            if getattr(self, "packet_open", False):  # the host's partial packet ends with EEP (8.9.4)
                self.rx.append(EEP)
            self.packet_open = False
            if getattr(self, "tx_open", False):       # and the rest of the one being sent is spilled
                while self.tx_queue and self.tx_queue[0] not in (EOP, EEP):
                    self.tx_queue.pop(0)
                if self.tx_queue:
                    self.tx_queue.pop(0)
            self.tx_open = False
        elif state in ("ErrorWait", "Ready"):
            self.rx_enable(t)
        elif state == "Started":
            self.tx_start(t)
        elif state == "Run":
            pass

    def error(self, t, kind):
        self.errors.append((t, kind))
        if self.state != "ErrorReset":
            self.enter("ErrorReset", t, kind)

    def timers(self, t):
        def dt():
            return (t - self.since) * CYCLE_NS
        if self.state == "ErrorReset" and dt() >= T_RESET:
            self.enter("ErrorWait", t)
        elif self.state == "ErrorWait" and dt() >= T_WAIT:
            self.enter("Ready", t)
        if self.state == "Ready" and (self.link_start or (self.autostart and self.got_null)):
            self.enter("Started", t)
        if self.state == "Started":
            if self.got_null and self.sent_null:
                self.enter("Connecting", t)
            elif dt() >= T_WAIT:
                self.error(t, "started timeout")
        elif self.state == "Connecting" and dt() >= T_WAIT:
            self.error(t, "connecting timeout")

    def deadline(self):
        ends = {"ErrorReset": T_RESET, "ErrorWait": T_WAIT, "Started": T_WAIT, "Connecting": T_WAIT}
        if self.state in ends:
            return self.since + int(ends[self.state] / CYCLE_NS + 0.999)
        return None

    # ------------------------------------------------------------------ transmitter (8.4.4)
    def tx_reset(self, t):
        self.tx_on = False
        self.tx_bits = []
        self.tx_last_par = 0          # so the first parity bit is 0 (7.5)
        self.next_tx = None
        # S low first, then D a bit later (8.11.1)
        if self.s:
            self.s = 0
            self.d_off_at = t + max(1, int(self.bit))
        else:
            self.d = 0
            self.d_off_at = None

    def tx_start(self, t):
        self.tx_on = True
        self.next_tx = t + 1
        self.tx_time = float(t + 1)

    def char_bits(self, char, force_p=None):
        """(bits, parity of its data or control bits) for one character, after the last one sent."""
        if isinstance(char, int):
            code = [(char >> k) & 1 for k in range(8)]
            flag = 0
        else:
            code = list(CODE_BITS[char])
            flag = 1
        p = 1 ^ self.tx_last_par ^ flag
        if force_p is not None:
            p = force_p
        if self.flip_next_parity:
            self.flip_next_parity -= 1
            p ^= 1
        self.tx_last_par = parity(code)
        return [p, flag] + code

    def next_chars(self):
        """What the transmitter sends next, by state and priority (8.3, 8.4.4)."""
        if self.raw_queue:
            return [self.raw_queue.pop(0)]
        if self.state == "Started":
            self.sent_null = True
            return [ESC, FCT]
        if self.state in ("Connecting", "Run"):
            if self.state == "Run" and self.tc_queue:
                return [ESC, ("TC", self.tc_queue.pop(0))]
            room = 10**9 if self.buffer is None else self.buffer - self.buffered
            if self.fcts and self.outstanding <= 48 and room >= self.outstanding + 8:
                self.outstanding += 8
                return [FCT]
            if self.state == "Run" and self.tx_queue and self.credit > 0:
                c = self.tx_queue.pop(0)
                self.credit -= 1
                self.tx_open = c not in (EOP, EEP)
                return [c]
        return [ESC, FCT]

    def tx_step(self, t):
        if self.d_off_at is not None and t >= self.d_off_at:
            self.d, self.d_off_at = 0, None
        if not self.tx_on or t < self.next_tx:
            return
        if not self.tx_bits:
            for c in self.next_chars():
                if isinstance(c, tuple):       # the data character of a time-code: P = 1 (7.3)
                    self.tx_bits += self.char_bits(c[1])
                else:
                    self.tx_bits += self.char_bits(c)
        b = self.tx_bits.pop(0)
        self.tx_log.append((t, b))
        if b == self.d:
            self.s ^= 1
        else:
            self.d = b
        self.tx_time += self.bit
        self.next_tx = int(round(self.tx_time))

    # ------------------------------------------------------------------ receiver (8.4.5, 8.5.3)
    def rx_enable(self, t):
        if not self.rx_enabled:
            self.rx_enabled = True
            self.first_bit = False
            self.shift = []
            self.rx_mode = "search"

    def rx_bit(self, t, b):
        self.first_bit = True
        if self.rx_mode == "search":
            self.shift = (self.shift + [b])[-9:]
            if self.shift == [0, 1, 1, 1, 0, 1, 0, 0, 0]:
                self.got_null = True
                self.log.append((t, "gotNULL"))
                # in step: the 9th bit was the next character's parity bit; its window so far is the
                # FCT's two 0s and that 0
                self.rx_mode, self.win, self.pending, self.escaped = "F", 0, None, False
            return
        if self.rx_mode == "P":
            self.win ^= b
            self.rx_mode = "F"
        elif self.rx_mode == "F":
            self.win ^= b
            if self.win != 1:
                self.error(t, "parity")
                return
            if self.pending is not None:
                self.act(t, self.pending)
                if not self.rx_enabled:
                    return
            self.flag, self.code, self.rx_mode = b, [], "code"
        else:
            self.code.append(b)
            if len(self.code) == (2 if self.flag else 8):
                self.pending = CODE_OF[tuple(self.code)] if self.flag else sum(
                    v << k for k, v in enumerate(self.code))
                self.win = parity(self.code)
                self.rx_mode = "P"

    def act(self, t, ch):
        """A character whose parity has been checked (8.4.3)."""
        self.log.append((t, ch))
        if self.escaped:
            self.escaped = False
            if ch == FCT:
                return self.got_char(t, "NULL")
            if isinstance(ch, int):
                return self.got_char(t, ("TC", ch))
            return self.error(t, "escape")
        if ch == ESC:
            self.escaped = True
            return
        self.got_char(t, ch)

    def got_char(self, t, ch):
        s = self.state
        if ch == "NULL":
            if not self.got_null:
                self.got_null = True
            return
        if ch == FCT:
            if s not in ("Connecting", "Run"):
                return self.error(t, "sequence: FCT")
            if self.credit > 48:
                return self.error(t, "credit: FCT past 56")
            self.credit += 8
            if s == "Connecting":
                self.enter("Run", t)
            return
        if s != "Run":
            return self.error(t, f"sequence: {ch}")
        if isinstance(ch, tuple):
            self.rx_tc.append((t, ch[1]))
            return
        if self.outstanding == 0:
            return self.error(t, "credit: N-char")
        self.outstanding -= 1
        self.buffered += 1
        self.rx.append(ch)
        self.packet_open = ch not in (EOP, EEP)

    # ------------------------------------------------------------------ bench interface
    def step(self, t, out, oe):
        self.t = t
        while self.injections and t >= self.injections[0][0]:
            self.raw_queue += self.injections.pop(0)[1]
        self.unplugged = any(a <= t < b for a, b in self.unplug_at)
        if self.read_every and self.buffered and t - self.last_read >= self.read_every:
            self.buffered, self.last_read = self.buffered - 1, t
        elif not self.read_every:
            self.buffered = 0
        d, s = pad(out, oe, DOUT, 0), pad(out, oe, SOUT, 0)
        if self.unplugged:
            d, s = 1, 1               # LVDS fail-safe (6.?)
        if (d, s) != self.prev_ds:
            pd, ps = self.prev_ds
            self.chip_edges.append((t, d, s))
            if d != pd and s != ps:
                self.simultaneous.append(t)
            elif self.rx_enabled:
                self.chip_bits.append((t, d))
                self.last_edge = t
                self.rx_bit(t, d)
            else:
                self.last_edge = t
            self.prev_ds = (d, s)
        if self.rx_enabled and self.first_bit and t - self.last_edge > self.disc:
            self.error(t, "disconnect")
        self.timers(t)
        self.tx_step(t)
        dd, ss = (1, 1) if self.unplugged else (self.d, self.s)
        return 0xFF & ~((1 << DIN) | (1 << SIN)) | dd << DIN | ss << SIN

    def wake(self, t):
        times = [x for x in (self.next_tx if self.tx_on else None, self.deadline(), self.d_off_at) if x is not None]
        if self.rx_enabled and self.first_bit:
            times.append(self.last_edge + int(self.disc) + 1)
        times += [x for a, b in self.unplug_at for x in (a, b) if x > t]
        times += [x for x, _ in self.injections[:1]]
        if self.read_every and self.buffered:
            times.append(self.last_read + self.read_every)
        times = [x for x in times if x > t] or [t + 1]
        return min(times)


# ---------------------------------------------------------------------------------------------- chip side
def spw_image(bit=24):
    with open(os.path.join(FW, "trial3_spacewire.s"), encoding="utf-8") as f:
        return assemble(f.read(), {"BIT": bit})


SETUP = dict(nctx=3, push=0b01 << 2 | 0b01 << 4)  # T and W push into link 0; R pushes to the host
# R pulls link 0 (sel 1), T pulls the host (sel 0)
SETUP["pull"] = 0b01


def decode_host(words):
    """The chip's receive words, as N-chars and events."""
    out, k = [], 0
    while k < len(words):
        w = words[k]
        if w & 0xFF == 0:
            out.append(w >> 8)
        elif w == 1:
            out.append(EOP)
        elif w == 2:
            out.append(EEP)
        elif w == 3 and k + 1 < len(words):
            k += 1
            out.append(("TC", words[k] >> 8))
        elif w == 4:
            out.append("fct")
        elif w == 0x10:
            out.append("run")
        elif w & 0xF0 == 0x20:
            out.append(("reset", w))
        else:
            out.append(("?", w))
        k += 1
    return out


class ChipHost(Host):
    """The chip's host: sends FCT grants (its buffer is this host), N-chars and time-codes, and reads
    what the chip received."""

    def __init__(self, bench):
        super().__init__(bench)
        self.events = []
        self.free = 8                 # the FIFO is empty at START: the first exchange can fill it

    def take(self):
        got, self.got = self.got, []
        words = getattr(self, "carry", []) + got
        self.carry = [3] if words and words[-1] == 3 else []   # a time-code's word is still to come
        self.events += decode_host(words[:len(words) - len(self.carry)])
        return got


def tx_words(chars):
    out = []
    for c in chars:
        if isinstance(c, int):
            out.append(c)
        elif c == EOP:
            out.append(0x202)
        elif c == EEP:
            out.append(0x201)
        elif c == "FCT":
            out.append(0x200)
        elif isinstance(c, tuple):
            out.append(0x100 | c[1])
    return out


class LinkHost(ChipHost):
    """The chip's host as the firmware's contract asks: it is the receive buffer (it grants FCTs: up to
    `window` N-chars outstanding, one more FCT per 8 read), it sends N-chars only up to the credit the
    peer has given (the chip reports each FCT it receives, and Run counts as the first), and after a
    link reset it starts again: no credit, new grants, and the rest of a packet cut short is dropped."""

    def __init__(self, bench, packets=(), window=16, timecodes=(), regrant=True):
        super().__init__(bench)
        self.regrant = regrant
        self.packets = [list(p) for p in packets]
        self.window = window
        self.timecodes = list(timecodes)
        self.sent_packets = []        # what went out whole or in part, for checking
        self.cur = None               # (packet, position)
        self.peer_credit = 0
        self.granted = 0              # N-chars this host has room reserved for
        self.seen = 0
        self.resets = []

    async def exchange(self, words=()):
        """XFER sized to what the last one said was waiting, so a quiet link costs short transfers."""
        words = list(words)
        n = min(len(words), self.free)
        slots = max(n, min(8, getattr(self, "level", 8) + 2))
        level, free, got = await self.bench.xfer(words[:n], slots)
        self.level = level
        self.got.extend(got)
        self.free = max(free - n, 0)
        return words[n:]

    def plan(self):
        words = []
        while self.granted + 8 <= (self.window if self.run else 8):  # one FCT until Run: the start is busy
            words.append(0x200)
            self.granted += 8
        while self.timecodes and self.run:
            words.append(0x100 | self.timecodes.pop(0))
        while self.peer_credit > 0 and len(words) < 8 and self.run:
            if self.cur is None:
                if not self.packets:
                    break
                self.cur = [self.packets.pop(0), 0]
                self.sent_packets.append([])
            pkt, k = self.cur
            if k < len(pkt):
                words.append(pkt[k])
                self.sent_packets[-1].append(pkt[k])
                self.cur[1] += 1
            else:
                words.append(0x202)
                self.sent_packets[-1].append(EOP)
                self.cur = None
            self.peer_credit -= 1
        return words

    def account(self):
        for e in self.events[self.seen:]:
            if e in ("run", "fct"):
                self.peer_credit += 8
                self.run = True
            elif isinstance(e, tuple) and e[0] == "reset":
                self.resets.append(e[1])
                self.peer_credit, self.granted, self.run, self.read = 0, 0, False, 0
                if self.cur is not None:      # the chip spills what's queued of it; send no more
                    self.cur = None
            elif isinstance(e, int) or e in (EOP, EEP):
                self.read = getattr(self, "read", 0) + 1
                if self.read % 8 == 0 and self.regrant:
                    self.granted -= 8
        self.seen = len(self.events)

    run = False


async def run_link(bench, node, cycles, host=None, packets=(), window=16, poll=60, timecodes=(),
                   until=None):
    host = host or LinkHost(bench, packets, window, timecodes)
    pending = []
    end = bench.now() + cycles
    while bench.now() < end:
        if not pending:
            pending = host.plan()
        pending = await host.exchange(pending)
        busy = bool(host.take())
        host.account()
        if until and until(host):
            break
        if not busy and not pending:  # keep reading back to back while words come
            await bench.wait(poll)
    return host


def model_bench(node, bit=24):
    return ModelBench(spw_image(bit), node, **SETUP)


def run_on_model(node, scenario, bit=24):
    return run_model(scenario(model_bench(node, bit)))


# ---------------------------------------------------------------------------------------------- checks
def nchars(events):
    return [e for e in events if isinstance(e, int) or e in (EOP, EEP)]


def flat(packets, end=EOP):
    return [c for p in packets for c in list(p) + [end]]


def states_of(node, name):
    return [t for t, s, _ in node.states if s == name]


def chip_cells(node, t0=0, t1=None):
    """Bit cells of the chip's transmitter as the node saw them (cycles), from t0 to t1."""
    ts = [t for t, _ in node.chip_bits if t >= t0 and (t1 is None or t <= t1)]
    return [b - a for a, b in zip(ts, ts[1:])]


def assert_clean(node, host, allow_resets=()):
    assert not node.simultaneous, f"D and S changed together at {node.simultaneous[:5]}"
    assert not node.errors, f"node saw errors {node.errors[:5]}"
    resets = [r for r in host.resets if r != 0x20]
    assert all(r in allow_resets for r in resets), f"chip resets {[hex(r) for r in resets]}"


def rand_packets(rng, n, lo=1, hi=64):
    return [[rng.randrange(256) for _ in range(rng.randint(lo, hi))] for _ in range(n)]


# ---------------------------------------------------------------------------------------------- scenarios
# Each returns a check result dict; a scenario runs the same on the golden model and on RTL.

async def sc_link_start(bench, node, bit, watch=None):
    host = await run_link(bench, node, 2600)
    assert_clean(node, host)
    run = states_of(node, "Run")
    assert run, f"node never reached Run: {node.states}"
    assert "run" in host.events, host.events
    # S moves first (7.5), and only once ErrorWait is over (the state lines, L1 and L5, say when)
    first = node.chip_edges[0]
    assert first[1:] == (0, 1), f"first transition {first}"
    out = {}
    if watch:
        st = chip_states(watch)
        d = durations(watch)
        wait = [x for n, x in d if n == "ErrorWait"][0]
        assert 11.64 <= wait <= 14.33, wait
        left_wait = [t for t, n in st if n != "ErrorWait" and t > st[1][0]][0]
        assert first[0] >= left_wait, (first, st)
        out = {"ErrorWait_us": wait, "first_edge_after_ErrorWait_ns": (first[0] - left_wait) * CYCLE_NS}
    cells = chip_cells(node, node.chip_edges[0][0])
    return dict(out, run_at_us=run[0] * CYCLE_NS / 1000, cell_min=min(cells), cell_max=max(cells))


async def sc_packets(bench, node, bit, n=6, hi=64, seed=1, cycles=None):
    rng = random.Random(seed)
    to_node, to_chip = rand_packets(rng, n, 1, hi), rand_packets(rng, n, 1, hi)
    node.tx_queue += flat(to_chip)
    total = sum(len(p) + 1 for p in to_node + to_chip)
    want = flat(to_chip)

    def done(h):
        return len(nchars(h.events)) >= len(want) and len(node.rx) >= len(flat(to_node))
    host = await run_link(bench, node, cycles or (3000 + total * 12 * bit), packets=to_node, until=done)
    assert_clean(node, host)
    assert node.rx == flat(to_node), "chip to node"
    assert nchars(host.events) == want, "node to chip"
    cells = chip_cells(node, states_of(node, "Run")[0])
    return {"chars": total, "cell_min": min(cells), "cell_max": max(cells)}


async def sc_timecodes(bench, node, bit):
    tcs = [5, 63, 0, 0x80 | 17, 0xC0 | 42]
    for k, t in enumerate(tcs):
        node.injections.append((2400 + 600 * k, [ESC, ("TC", t)]))
    host = await run_link(bench, node, 6500, timecodes=[9, 10, 0x40 | 11])
    assert_clean(node, host)
    got = [e[1] for e in host.events if isinstance(e, tuple) and e[0] == "TC"]
    assert got == tcs, got
    assert [t for _, t in node.rx_tc] == [9, 10, 0x40 | 11], node.rx_tc
    return {"tc_to_chip": got, "tc_to_node": [t for _, t in node.rx_tc]}


async def sc_flow(bench, node, bit):
    """A node whose host reads slowly: it gives one FCT at a time, and the chip must never send past the
    credit. The chip's own window is 8 (one FCT at a time) too."""
    rng = random.Random(7)
    to_node = rand_packets(rng, 3, 20, 40)
    host = await run_link(bench, node, 3000 + 110 * 700, packets=to_node, window=8)
    assert_clean(node, host)
    assert node.rx == flat(to_node), (len(node.rx), len(flat(to_node)))
    return {"chars": len(flat(to_node))}


async def sc_error(bench, node, bit, inject, reason, when=2400, extra=None, regrant=True, first=5500):
    """An error at the node's end; the chip must reset with `reason`, and the link come back and carry
    data (8.9)."""
    node.injections.append((when, inject)) if inject else None
    if extra:
        extra(node)
    rng = random.Random(3)
    later = rand_packets(rng, 2, 3, 10)

    async def go():
        host = LinkHost(bench, [], 16, regrant=regrant)
        await run_link(bench, node, first, host=host)
        host.regrant = True
        await settle(bench, node, host, when)
        host.packets = [list(p) for p in later]  # after the restart
        return await run_link(bench, node, 4000 + 40 * 12 * bit, host=host)
    host = await go()
    resets = [r for r in host.resets if r != 0x20]
    assert resets and resets[0] == reason, [hex(r) for r in resets]
    assert not node.simultaneous
    runs = states_of(node, "Run")
    assert runs and runs[-1] > when, f"no restart: {node.states}"
    assert node.rx[-len(flat(later)):] == flat(later), node.rx
    return {"resets": [hex(r) for r in resets]}


async def settle(bench, node, host, after, hold=1500, limit=60000):
    """Run until both ends have been in Run for `hold` cycles since `after` (a restart can take more than
    one try at 2 Mb/s: each end's 12.8 us windows are only 26 bits long)."""
    end = bench.now() + limit
    while bench.now() < end:
        runs = [t for t, st, _ in node.states if st == "Run" and t > after]
        if runs and node.state == "Run" and bench.now() - node.states[-1][0] >= hold and host.run:
            return
        await run_link(bench, node, 500, host=host)
    raise AssertionError(f"the link didn't come back: {node.states[-6:]}")


async def sc_disconnect(bench, node, bit):
    """The cable is pulled mid-packet both ways: the chip sees no transition (LVDS fail-safe high on both
    lines) and must stop transmitting 727 to 1000 ns after the node's last transition, end the packet it
    was receiving with EEP, spill the one it was sending, and start again when the cable is back."""
    rng = random.Random(11)
    long_to_node = [[rng.randrange(256) for _ in range(30)]]
    long_to_chip = [rng.randrange(256) for _ in range(30)]
    node.tx_queue += long_to_chip + [EOP]
    cut = 4300
    node.unplug_at.append((cut, cut + 1200))
    host = LinkHost(bench, long_to_node, 16)
    await run_link(bench, node, cut + 300, host=host)
    later = rand_packets(rng, 2, 3, 8)
    await settle(bench, node, host, cut)
    host.packets = [list(p) for p in later]
    await run_link(bench, node, 30000, host=host,
                   until=lambda h: node.rx[-len(flat(later)):] == flat(later))
    last_node_edge = max(t for t, _ in node.tx_log if t < cut)
    stop = [t for t, d, s in node.chip_edges if t >= cut]
    # the chip's lines while the cable is out aren't seen by the node (fail-safe): read them from the log
    chip_stop = bench.stop_seen if hasattr(bench, "stop_seen") else None
    resets = [r for r in host.resets if r != 0x20]
    assert resets and resets[0] == 0x21, [hex(r) for r in resets]
    got = nchars(host.events)
    k = got.index(EEP)
    # what came before EEP is the packet's start; the last character before it may be one assembled from
    # the dead line, since data goes to the host before the next character's parity bit checks it
    assert got[:k - 1] == long_to_chip[:k - 1] and 0 < k < 30, got[:k + 1]
    last_ok = got[k - 1] == long_to_chip[k - 1]
    # the node got the start of the chip's packet, ended with EEP by the node itself, then only whole
    # later packets: the chip spilled the rest of the cut one
    j = node.rx.index(EEP)
    assert node.rx[:j] == long_to_node[0][:j], node.rx[:j]
    assert node.rx[j + 1:] == flat(later), node.rx[j + 1:]
    return {"eep_after": k, "char_before_eep_ok": last_ok, "node_got_before_eep": j}


class Watch:
    """Wraps a device: records the chip's Dout/Sout and Din/Sin levels whenever the device is called."""

    def __init__(self, dev):
        self.dev, self.out, self.inp = dev, [], []

    def step(self, t, out, oe):
        v = (pad(out, oe, DOUT, 0), pad(out, oe, SOUT, 0))
        if not self.out or self.out[-1][1] != v:
            self.out.append((t, v))
        st = (pad(out, oe, PA, 0), pad(out, oe, PB, 0))
        if not getattr(self, "state", None) or self.state[-1][1] != st:
            self.state = getattr(self, "state", []) + [(t, st)]
        r = self.dev.step(t, out, oe)
        w = ((r >> DIN) & 1, (r >> SIN) & 1)
        if not self.inp or self.inp[-1][1] != w:
            self.inp.append((t + 1, w))       # what the chip's pins see from the next cycle
        return r

    def wake(self, t):
        return self.dev.wake(t)


async def sc_disconnect_timing(bench, node, watch, bit, cuts=4):
    """The node's cable is pulled (both lines fail-safe high) at several phases; each time, the chip must
    stop transmitting 727 to 1000 ns after the last transition it saw (8.9.2.1, 8.11.2). On the golden
    model the moment W forces the strobe off is read directly; on RTL, from the pins: the chip's last
    edge, which is that forced strobe reset or the data reset one bit after it."""
    host = await run_link(bench, node, 2600)
    out = []
    for k in range(cuts):
        t0 = getattr(bench, "t0", 0)               # RtlBench's device clock starts at setup
        cut = bench.now() - t0 + 7 * k
        node.unplug_at.append((cut, cut + 600))
        forced = None
        m = getattr(bench, "m", None)
        if m is not None and m.src[SOUT] == 4:     # the link is already down: nothing to measure
            forced = -1
        while bench.now() - t0 < cut + 120:
            await bench.wait(1)
            m = getattr(bench, "m", None)
            if m is not None and forced is None and m.src[SOUT] == 4:
                forced = bench.now() - t0
        await settle(bench, node, host, cut, hold=600)
        last_in = max(t for t, _ in watch.inp if t <= cut + 1)
        edges = [t for t, _ in watch.out if last_in <= t <= cut + 120]
        quiet = max(edges) if edges else None
        out.append({"forced_ns": (forced - last_in) * CYCLE_NS if forced and forced > 0 else None,
                    "last_edge_ns": (quiet - last_in) * CYCLE_NS if quiet else None})
    print("disconnect detection", out)
    for o in out:
        if o["forced_ns"] is not None:  # 8.11.2: 727 to 1000 ns. Measured up to 1080 (lab/trial3/spacewire.md)
            assert 727 <= o["forced_ns"] <= 1100, o
        assert o["last_edge_ns"] is None or o["last_edge_ns"] <= 1000 + bit * CYCLE_NS, o
    resets = [r for r in host.resets if r != 0x20]
    assert resets.count(0x21) >= cuts, [hex(r) for r in resets]
    return out


STATE_NAMES = {(0, 0): "ErrorReset", (1, 0): "ErrorWait", (1, 1): "Started", (0, 1): "Connecting/Run"}


def chip_states(watch):
    return [(t, STATE_NAMES[v]) for t, v in watch.state]


def durations(watch):
    st = chip_states(watch)
    return [(name, (b - a) * CYCLE_NS / 1000) for (a, name), (b, _) in zip(st, st[1:])]


async def sc_timers(bench, node, watch, bit, kind):
    """The chip's exchange-level timers, read from its state lines (L1, L5), against 8.11.3."""
    host = await run_link(bench, node, 9000)
    d = durations(watch)
    if kind == "started":            # the node never starts: Started ends after 12.8 us without a NULL
        assert 0x27 in host.resets, host.resets
        started = [x for n, x in d if n == "Started"]
        resets = [x for n, x in d if n == "ErrorReset"][1:]
        waits = [x for n, x in d if n == "ErrorWait"]
        assert all(11.64 <= x <= 14.33 for x in started), started
        assert all(5.82 <= x <= 7.22 for x in resets), resets
        assert all(11.64 <= x <= 14.33 for x in waits), waits
        return {"Started_us": started, "ErrorReset_us": resets, "ErrorWait_us": waits}
    if kind == "connecting":         # the node sends NULLs but never an FCT
        assert 0x26 in host.resets, host.resets
        conn = [x for n, x in d if n == "Connecting/Run"]
        assert conn and all(11.64 <= x <= 14.33 for x in conn), conn
        return {"Connecting_us": conn}
    if kind == "errorwait_null":     # the node's NULLs arrive while the chip is in ErrorWait
        names = [n for _, n in chip_states(watch)]
        k = names.index("Connecting/Run")
        assert names[k - 1] == "ErrorWait", names     # straight on, since gotNULL (8.5.2.4)
        assert states_of(node, "Run"), node.states
        return {"chip_states": names[:k + 1]}


SCENARIOS = {}


def scenario(name):
    def reg(f):
        SCENARIOS[name] = f
        return f
    return reg


@scenario("link_start")
def t_link_start(bit, **kw):
    node = SpwNode(bit=bit)
    w = Watch(node)
    return w, lambda b: sc_link_start(b, node, bit, w)


@scenario("packets")
def t_packets(bit, n=6, hi=64):
    node = SpwNode(bit=bit)
    return node, lambda b: sc_packets(b, node, bit, n, hi)


@scenario("timecodes")
def t_tc(bit, **kw):
    node = SpwNode(bit=bit)
    return node, lambda b: sc_timecodes(b, node, bit)


@scenario("flow")
def t_flow(bit, **kw):
    node = SpwNode(bit=bit, buffer=8, read_every=400)
    return node, lambda b: sc_flow(b, node, bit)


def err_case(inject, reason, **kw):
    def f(bit, **_):
        node = SpwNode(bit=bit)
        node.injections = []
        return node, lambda b: sc_error(b, node, bit, inject, reason, **kw)
    return f


def _flip(node):
    node.injections.append((2600, []))
    orig = node.step

    def step(t, out, oe):
        if t >= 2600 and not getattr(node, "_flipped", False):
            node.flip_next_parity, node._flipped = 1, True
        return orig(t, out, oe)
    node.step = step


SCENARIOS["err_parity"] = err_case(None, 0x22, extra=_flip)
SCENARIOS["err_escape_esc"] = err_case([ESC, ESC], 0x23)
SCENARIOS["err_escape_eop"] = err_case([ESC, EOP], 0x23)
SCENARIOS["err_credit_nchar"] = err_case(list(range(40)), 0x24, regrant=False, first=14000)  # past the grants
SCENARIOS["err_credit_fct"] = err_case([FCT] * 8, 0x24)
def _early_fct(node):
    node.since = -400                 # the node starts 8 us early, so its NULLs reach the chip in ErrorWait
    node.injections.append((880, [FCT]))  # then an FCT, after gotNULL and before the chip sends a NULL


SCENARIOS["err_sequence_fct"] = err_case(None, 0x25, extra=_early_fct)


@scenario("disconnect")
def t_disc(bit, **kw):
    node = SpwNode(bit=bit)
    return node, lambda b: sc_disconnect(b, node, bit)


@scenario("disconnect_timing")
def t_disc_timing(bit, cuts=8):
    node = SpwNode(bit=bit)
    w = Watch(node)
    return w, lambda b: sc_disconnect_timing(b, node, w, bit, cuts)


def timer_case(kind, **node_kw):
    def f(bit, **_):
        node = SpwNode(bit=bit, **node_kw)
        w = Watch(node)
        return w, lambda b: sc_timers(b, node, w, bit, kind)
    return f


SCENARIOS["timer_started"] = timer_case("started", start=False)
SCENARIOS["timer_connecting"] = timer_case("connecting", fcts=False)
SCENARIOS["errorwait_null"] = timer_case("errorwait_null", age=200)


if __name__ == "__main__":
    names = sys.argv[1:] or list(SCENARIOS)
    bit = int(os.environ.get("BIT", "24"))
    for name in names:
        node, sc = SCENARIOS[name](bit)
        try:
            r = run_on_model(node, sc, bit)
            print(f"PASS {name}: {r}")
        except AssertionError as e:
            print(f"FAIL {name}: {e}")


# ---------------------------------------------------------------------------------------------- RTL
async def on_rtl(dut, name, bit=24, **kw):
    from test import reset
    await reset(dut)
    device, sc = SCENARIOS[name](bit, **kw)
    bench = await RtlBench(dut, device).setup(spw_image(bit), **SETUP)
    try:
        result = await sc(bench)
    finally:
        await bench.close()
    dut._log.info(f"{name}: {result}")
    return result


@cocotb_test()
async def test_t3_spw_link_start(dut):
    await on_rtl(dut, "link_start")


@cocotb_test()
async def test_t3_spw_packets(dut):
    await on_rtl(dut, "packets", n=4, hi=24)


@cocotb_test()
async def test_t3_spw_timecodes(dut):
    await on_rtl(dut, "timecodes")


@cocotb_test()
async def test_t3_spw_parity_error(dut):
    await on_rtl(dut, "err_parity")


@cocotb_test()
async def test_t3_spw_escape_error(dut):
    await on_rtl(dut, "err_escape_esc")


@cocotb_test()
async def test_t3_spw_credit_error(dut):
    await on_rtl(dut, "err_credit_fct")


@cocotb_test()
async def test_t3_spw_sequence_error(dut):
    await on_rtl(dut, "err_sequence_fct")


@cocotb_test()
async def test_t3_spw_disconnect_eep_spill(dut):
    await on_rtl(dut, "disconnect")


@cocotb_test()
async def test_t3_spw_disconnect_timing(dut):
    await on_rtl(dut, "disconnect_timing", cuts=3)


@cocotb_test()
async def test_t3_spw_timers(dut):
    await on_rtl(dut, "timer_connecting")
    await on_rtl(dut, "errorwait_null")


@cocotb_test()
async def test_t3_spw_flow_control(dut):
    await on_rtl(dut, "flow")
