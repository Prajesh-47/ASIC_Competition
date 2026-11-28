# SPDX-FileCopyrightText: © 2026 Prajesh-47
# SPDX-License-Identifier: Apache-2.0
#
# Stress trial (lab/explore/stress-pool.md): the protocol candidates that trials 1 and 2 didn't use, hardest
# first, in firmware only on the v2.1 chip, with no RTL, ISA or assembler change. Every device model and
# checker here is written from the protocol's sources, quoted at the top of each section, not from the
# firmware. Kept out of the default run: make COCOTB_TEST_MODULES=test_stress_pool

import zlib

import cocotb
from cocotb.triggers import Edge, First, Timer

from test import assemble, firmware_path, load_program, reset, start, stop, write_reg
from test_trial2 import Host, LineLog, clear_contexts, cycles_now, pad, play, set_two, wait_cycles

CYCLE_NS = 20


def source(name):
    with open(firmware_path(name), encoding="utf-8") as f:
        return f.read()


async def run_image(dut, prog, nctx=1, pull=0, push=0, odrain=0):
    await stop(dut)
    await load_program(dut, prog.words)
    await write_reg(dut, 1, odrain)
    await set_two(dut, prog, pull_sel=pull, push_sel=push, nctx=nctx)
    await start(dut)


def wire_edges(changes, idle=0):
    """Level changes on the wire from (cycle, level or None for not driven) pad records: an undriven line
    sits at `idle`, so starting or stopping to drive at that level is not an edge."""
    out, level = [], idle
    for t, v in changes:
        v = idle if v is None else v
        if v != level:
            out.append((t, v))
            level = v
    return out


# ------------------------------------------------------------------ USB Power Delivery, BMC
# From the STM32G4 reference manual's UCPD chapter (RM0440, ch. 46, read for this trial): ordered sets
# SOP = Sync-1 Sync-1 Sync-1 Sync-2, SOP' = S1 S1 S3 S3, SOP'' = S1 S3 S1 S3, Hard Reset = RST-1 x3 RST-2,
# Cable Reset = RST-1 Sync-1 RST-1 Sync-3; a receiver accepts an ordered set with any 3 of its 4 K-codes
# right. 4b5b: 0-F = 11110 01001 10100 10101 01010 01011 01110 01111 10010 10011 10110 10111 11010 11011
# 11100 11101, Sync-1 11000, Sync-2 10001, Sync-3 00110, RST-1 00111, RST-2 11001, EOP 01101, written bit 4
# first and sent bit 0 first; K-code 1 first, and the low half of a wider field first. Bits are biphase-mark
# coded. A good message leaves the CRC-32 receiver residual constant.
# From the USB PD specification (from memory, not re-read for this trial): 300 kbit/s +-10% (270-330),
# preamble of 64 alternating bits starting with 0, CRC-32 as IEEE 802.3 over the header and data objects,
# sent least significant bit first, then EOP. The line idles low and ends low after the last edge.
PD_DATA = [0b11110, 0b01001, 0b10100, 0b10101, 0b01010, 0b01011, 0b01110, 0b01111,
           0b10010, 0b10011, 0b10110, 0b10111, 0b11010, 0b11011, 0b11100, 0b11101]
PD_K = {"S1": 0b11000, "S2": 0b10001, "S3": 0b00110, "R1": 0b00111, "R2": 0b11001, "EOP": 0b01101}
PD_SETS = [("S1", "S1", "S1", "S2"), ("S1", "S1", "S3", "S3"), ("S1", "S3", "S1", "S3"),
           ("R1", "R1", "R1", "R2"), ("R1", "S1", "R1", "S3")]
PD_UI = 166  # cycles a bit at 301 kbit/s


def pd_symbol_bits(code):
    return [(code >> k) & 1 for k in range(5)]


def pd_message_bits(kind, words=(), crc_flip=0, os_codes=None, tail=None):
    """Bits on the wire, in order: preamble, ordered set, payload nibbles low first, CRC-32, EOP."""
    bits = [k & 1 for k in range(64)]
    for name in os_codes or PD_SETS[kind]:
        bits += pd_symbol_bits(PD_K[name] if isinstance(name, str) else name)
    if kind >= 3:
        return bits
    data = b"".join(w.to_bytes(2, "little") for w in words)
    crc = zlib.crc32(data) ^ crc_flip
    nibbles = [(b >> s) & 15 for b in data + crc.to_bytes(4, "little") for s in (0, 4)]
    for n in nibbles:
        bits += pd_symbol_bits(PD_DATA[n])
    for code in tail if tail is not None else [PD_K["EOP"]]:
        bits += pd_symbol_bits(code)
    return bits


def bmc_edges(bits, ui=PD_UI, start=1000, jitter=None):
    """Biphase-mark: a change at every bit's start, a second one mid-bit for a 1. The line idles low, and if
    the last bit leaves it high it goes low one bit time later. Returns [(cycle, level)], ending low."""
    out, t, level = [], start, 0
    for k, b in enumerate(bits):
        j = jitter(k) if jitter else 0
        level ^= 1
        out.append((round(t + j), level))
        if b:
            level ^= 1
            out.append((round(t + ui / 2 + j), level))
        t += ui
    if level:
        out.append((round(t), 0))
    return out


def bmc_decode(edges, lo=270e3, hi=330e3, tol=0.05):
    """Bits from a BMC line's edges, checking that every interval is half a bit or a whole one (+-tol) at a
    bit rate in [lo, hi] measured on the preamble's first 16 bits. After the last edge the line is held, so
    a lone half interval at the end is a 1's first half, and the last edge starts one more bit (a 0, or the
    trailing edge that brings the line low): the message parser stops at EOP and ignores it."""
    times = [t for t, _ in edges]
    gaps = [b - a for a, b in zip(times, times[1:])]
    ui = sum(gaps[:24]) / 16  # 16 bits of 0101...: 8 whole and 16 halves
    rate = 50e6 / ui
    assert lo <= rate <= hi, f"bit rate {rate:.0f}"
    bits, k = [], 0
    while k < len(gaps):
        g = gaps[k]
        if abs(g - ui) <= tol * ui:
            bits.append(0)
            k += 1
        elif abs(g - ui / 2) <= tol * ui and (k + 1 == len(gaps) or abs(gaps[k + 1] - ui / 2) <= tol * ui):
            bits.append(1)
            k += 2
        else:
            raise AssertionError(f"interval {g} cycles at edge {k} (bit {len(bits)}, ui {ui:.1f})")
    if k == len(gaps):  # the last edge began a bit
        bits.append(0)
    return bits, ui


def pd_parse_bits(bits):
    """(kind, words, crc_ok) from a whole message's bits, as a receiver built from the spec reads them."""
    assert bits[:64] == [k & 1 for k in range(64)], f"preamble {bits[:64]}"
    syms = [sum(b << k for k, b in enumerate(bits[i:i + 5])) for i in range(64, len(bits) - 4, 5)]
    names = {v: k for k, v in PD_K.items()}
    os_ = tuple(names.get(s, "?") for s in syms[:4])
    kind = PD_SETS.index(os_)
    if kind >= 3:
        assert len(bits) - 84 <= 1, f"{len(bits) - 84} bits after a reset's ordered set"
        return kind, [], None
    assert PD_K["EOP"] in syms[4:], syms
    syms = syms[:syms.index(PD_K["EOP"], 4) + 1]
    assert len(bits) - 64 - 5 * len(syms) <= 1, f"{len(bits) - 64 - 5 * len(syms)} bits after EOP"
    assert syms[-1] == PD_K["EOP"], syms
    nibbles = [PD_DATA.index(s) for s in syms[4:-1]]
    data = bytes(nibbles[i] | nibbles[i + 1] << 4 for i in range(0, len(nibbles), 2))
    body, crc = data[:-4], int.from_bytes(data[-4:], "little")
    words = [int.from_bytes(body[i:i + 2], "little") for i in range(0, len(body), 2)]
    return kind, words, zlib.crc32(body) == crc


def pd_rx_parse(words):
    """The receiver firmware's host words, by the format in its header: [(kind, payload, status)]."""
    out, cur = [], None
    for w in words:
        if w < 0x100:
            assert cur is not None, f"payload byte {w:#x} outside a message: {words}"
            cur[1].append(w)
        elif w & 0xFF0F == 0xB000:
            cur = [(w >> 4) & 15, []]
            if cur[0] >= 3:
                out.append((cur[0], [], None))
                cur = None
        else:
            kind, data = cur if cur else (None, [])
            if w in (0xA000, 0xC000):
                body = data[:-4]
                data = [body[i] | body[i + 1] << 8 for i in range(0, len(body) - 1, 2)]
            out.append((kind, data, w))
            cur = None
    return out


PD_ROUTES_RX = dict(pull=4, push=1)   # context 0 pushes to link 0; context 1 pulls from it
PD_ROUTES_TX = dict(pull=1, push=4)   # context 1 pushes to link 0; context 0 pulls from it


def pd_tx_host(kind, words=()):
    return [kind] + ([len(words)] + list(words) if kind < 3 else [])


async def pd_tx_capture(dut, messages, cycles):
    prog = assemble(source("stress_pd_tx.s"))
    await run_image(dut, prog, nctx=2, **PD_ROUTES_TX)
    log = PadLog(dut, 0)
    host = Host(dut)
    await host.exchange()
    for m in messages:
        await host.send(m)
    await wait_cycles(cycles)
    log.close()
    await clear_contexts(dut)
    return log


def pd_split(edges, quiet=400):
    """Messages: runs of edges separated by more than `quiet` cycles of no change."""
    out, cur = [], []
    for e in edges:
        if cur and e[0] - cur[-1][0] > quiet:
            out.append(cur)
            cur = []
        cur.append(e)
    return out + ([cur] if cur else [])


def pd_check_tx(changes):
    """Decodes every message on a transmitter's pad records [(cycle, level or None)], checking that the line
    ends low, is let go within tEndDriveBMC (23 us) of the last edge, and stays quiet tInterFrameGap
    (25 us) before the next message."""
    edges = wire_edges(changes)
    releases = [t for (t, v), (_, prev) in zip(changes[1:], changes) if v is None and prev is not None]
    got, chunks = [], pd_split(edges)
    for k, chunk in enumerate(chunks):
        assert chunk[-1][1] == 0, f"message {k} ends high"
        rel = [t for t in releases if t >= chunk[-1][0]]
        assert rel and rel[0] - chunk[-1][0] <= 23e-6 * 50e6, f"message {k} not let go: {rel[:1]}"
        if k + 1 < len(chunks):
            assert chunks[k + 1][0][0] - chunk[-1][0] >= 25e-6 * 50e6, f"inter-frame gap after message {k}"
        bits, _ = bmc_decode(chunk)
        got.append(pd_parse_bits(bits))
    return got


class PadLog:
    """Every change of a line's pad, as (cycle, level), or (cycle, None) while the chip doesn't drive it."""

    def __init__(self, dut, line):
        self.dut, self.line, self.changes = dut, line, []
        self.task = cocotb.start_soon(self.watch())

    async def watch(self):
        while True:
            out, oe = int(self.dut.uio_out.value), int(self.dut.uio_oe.value)
            v = (out >> self.line) & 1 if (oe >> self.line) & 1 else None
            if not self.changes or self.changes[-1][1] != v:
                self.changes.append((cycles_now(), v))
            await First(Edge(self.dut.uio_out), Edge(self.dut.uio_oe))
            await Timer(1, "ns")  # let out and oe settle: they change in the same step, in either order

    def close(self):
        self.task.cancel()


PD_TX_MSGS = [(0, [0x0041]), (1, [0x1042, 0x2C91, 0x1304]), (3, []), (2, [0xFFFF, 0x0000, 0xA5C3])]


@cocotb.test()
async def test_pd_tx_messages(dut):
    """A header-only SOP message, a Request with one data object on SOP', a Hard Reset, and SOP'' with
    awkward data: BMC timing to 5% at 270-330 kbit/s, the preamble, ordered set, 4b5b payload and CRC-32 by
    zlib, EOP, the line low and let go after, and the inter-frame gap."""
    await reset(dut)
    log = await pd_tx_capture(dut, [pd_tx_host(k, w) for k, w in PD_TX_MSGS], 110000)
    got = pd_check_tx(log.changes)
    assert got == [(k, w, None if k >= 3 else True) for k, w in PD_TX_MSGS], got


async def pd_receive(dut, edges, cycles):
    prog = assemble(source("stress_pd_rx.s"))
    await run_image(dut, prog, nctx=2, **PD_ROUTES_RX)
    dut.uio_in.value = 0xEF  # CC idles low
    host = Host(dut)
    await host.exchange()
    player = cocotb.start_soon(play(dut, edges, [4], base=0xEF))
    await host.poll_for(cycles, poll=3000)
    await player
    await host.exchange()
    await clear_contexts(dut)
    return pd_rx_parse(host.got), host.got


def pd_stream(messages, ui=PD_UI, gap=3000, jitter=None):
    """Line edges for [(kind, words, options for pd_message_bits)], `gap` cycles apart."""
    edges, t = [], 1000
    for kind, words, *opts in messages:
        e = bmc_edges(pd_message_bits(kind, words, **(opts[0] if opts else {})), ui=ui, start=t, jitter=jitter)
        edges += e
        t = e[-1][0] + gap
    return edges


@cocotb.test()
async def test_pd_rx_messages(dut):
    """SOP, SOP' and SOP'' messages, a Hard Reset and a Cable Reset at 301 kbit/s: the ordered set, the
    payload, and the CRC-32 residual."""
    await reset(dut)
    msgs = [(0, [0x0041]), (1, [0x1042, 0x2C91, 0x1304]), (3, []), (2, [0xFFFF, 0x0000, 0xA5C3]), (4, [])]
    edges = pd_stream(msgs)
    got, raw = await pd_receive(dut, edges, edges[-1][0] + 3000)
    assert got == [(k, w, 0xA000 if k < 3 else None) for k, w in msgs], [hex(w) for w in raw]


@cocotb.test()
async def test_pd_rx_rate_and_jitter(dut):
    """At 270 and 330 kbit/s (the spec's limits) with every edge moved up to 5 cycles (100 ns) either way."""
    await reset(dut)
    import random
    rng = random.Random(7)
    msgs = [(0, [0x1161, 0x2C91, 0x0104]), (0, [0x0041])]
    for ui in (50e6 / 270e3, 50e6 / 330e3):
        edges = pd_stream(msgs, ui=ui, jitter=lambda k: rng.randint(-5, 5))
        got, raw = await pd_receive(dut, edges, edges[-1][0] + 3000)
        assert got == [(k, w, 0xA000) for k, w in msgs], (ui, [hex(w) for w in raw])


@cocotb.test()
async def test_pd_rx_errors_and_three_of_four(dut):
    """A flipped CRC bit, an ordered set with one K-code wrong (accepted: 3 of 4), one with two wrong
    (rejected), an invalid 5b code in the payload, and a message cut off before EOP; then a good one."""
    await reset(dut)
    good = [0x0041]
    msgs = [(0, good, dict(crc_flip=1 << 9)),
            (0, good, dict(os_codes=["S1", "S1", 0b00000, "S2"])),
            (1, good, dict(os_codes=["S3", "S1", "S3", "S3"])),
            (0, good, dict(os_codes=["S1", "S2", "S2", "S2"])),
            (0, good, dict(tail=[0b11111, PD_K["EOP"]])),
            (0, good, dict(tail=[])),
            (0, [0x1234])]
    edges = pd_stream(msgs)
    got, raw = await pd_receive(dut, edges, edges[-1][0] + 3000)
    assert [s for _, _, s in got] == [0xC000, 0xA000, 0xA000, 0xE400, 0xE100, 0xE200, 0xA000], \
        [hex(w) for w in raw]
    assert [k for k, _, _ in got] == [0, 0, 1, None, 0, 0, 0], got
    assert got[1][1] == good and got[2][1] == good and got[6][1] == [0x1234], got


def namespaced(text, suffix):
    """A program's text with every label and .equ name it defines renamed, so two programs can share one
    image. The assembler has no local labels or scopes (trial 2's gap 12)."""
    import re
    names = set(re.findall(r"^\s*(\w+):", text, re.M)) | set(re.findall(r"^\s*\.equ\s+(\w+)", text, re.M))
    out = []
    for line in text.splitlines():
        code, sep, comment = line.partition(";")
        code = re.sub(r"\b(\w+)\b", lambda m: m.group(1) + suffix if m.group(1) in names else m.group(1), code)
        out.append(code + sep + comment)
    return "\n".join(out)


def pd_loopback_image():
    """Transmitter in contexts 0 and 1, receiver in 2 and 3."""
    tx = source("stress_pd_tx.s")
    rx = namespaced(source("stress_pd_rx.s"), "_rx").replace(".ctx1", ".ctx3")
    return assemble(tx + "\n.ctx2 rx_image\nrx_image:\n" + rx)


@cocotb.test()
async def test_pd_loopback_four_contexts(dut):
    """Transmitter and receiver at once, in all four contexts, CC wired from line 0 to line 4. Routes:
    context 1 pulls from the host and feeds context 0 through link 0; context 2 feeds context 3 through
    link 1, and context 3 pushes to the host."""
    await reset(dut)
    prog = pd_loopback_image()
    await run_image(dut, prog, nctx=4, pull=1 | 2 << 6, push=1 << 2 | 2 << 4)
    dut.uio_in.value = 0xEF

    async def wire():
        while True:
            await Edge(dut.uio_out)
            v = pad(int(dut.uio_out.value), int(dut.uio_oe.value), 0, idle=0)
            dut.uio_in.value = int(dut.uio_in.value) & ~0x10 | v << 4

    task = cocotb.start_soon(wire())
    host = Host(dut)
    await host.exchange()
    for k, w in PD_TX_MSGS:
        await host.send(pd_tx_host(k, w))
    await host.poll_for(110000, poll=3000)
    await host.exchange()
    task.cancel()
    await clear_contexts(dut)
    got = pd_rx_parse(host.got)
    assert got == [(k, w, 0xA000 if k < 3 else None) for k, w in PD_TX_MSGS], [hex(w) for w in host.got]


# ------------------------------------------------------------------ Bidirectional DShot
# From the Betaflight DShot wiki (read for this trial): DSHOT600's bit is 1.67 us, high 625 ns for a 0 and
# 1250 ns for a 1; a frame is 11 bits of throttle MSB first, a telemetry bit and a 4-bit check. In
# bidirectional DShot the levels are inverted (idle is 1) and the check is the complement of the XOR of the
# other three nibbles. The ESC answers 30 us after the frame, at 5/4 of the bit rate: 16 bits (12 of eRPM
# period as eee mmmmmmmmm, then a check by the same complemented-XOR rule), each nibble GCR-coded to 5 bits
# (0-F -> 19 1B 12 13 1D 15 16 17 1A 09 0A 0B 1E 0D 0E 0F), and the 20 bits sent as 21: a 0, then the
# previous level toggled for each 1. From symonb's BDShot write-up (read): the first of the 21 bits is
# always 0; the author measured the reply rate as 4/3, not 5/4, on his ESCs. The reply's nibble order (most
# significant first) is from memory of Betaflight's decoder, not re-read.
DS_GCR = [0x19, 0x1B, 0x12, 0x13, 0x1D, 0x15, 0x16, 0x17, 0x1A, 0x09, 0x0A, 0x0B, 0x1E, 0x0D, 0x0E, 0x0F]
DS_BIT = 50e6 / 600e3  # 83.3 cycles


def ds_check(v12):
    """The bidirectional check nibble: the complement of the XOR of the three nibbles of v12."""
    return ~(v12 ^ v12 >> 4 ^ v12 >> 8) & 0xF


def ds_reply_levels(v12, crc_flip=0, bad_group=None):
    """The 21 line levels of an ESC's reply carrying the eRPM period v12."""
    v16 = v12 << 4 | (ds_check(v12) ^ crc_flip)
    groups = [DS_GCR[(v16 >> s) & 15] for s in (12, 8, 4, 0)]
    if bad_group is not None:
        groups[bad_group] = 0b00000
    bits = [(g >> (4 - k)) & 1 for g in groups for k in range(5)]
    levels = [0]
    for b in bits:
        levels.append(levels[-1] ^ b)
    return levels


class DshotEsc:
    """An ESC on the far end of the line. It reads the chip's frames from the pad's changes (chip(): the
    level, or None when the chip lets go), checks their timing to `tol` of a bit and their check nibble,
    and answers 30 us after each with the next entry of `replies`: an eRPM period, a dict of
    ds_reply_levels options with "v", or None for no answer. `clock` scales its reply bit time (an ESC's
    own oscillator) and `rate` is the reply's rate over the command's (5/4 by Betaflight)."""

    def __init__(self, replies, bit=DS_BIT, clock=1.0, tol=0.08, rate=5 / 4):
        self.replies, self.bit, self.clock, self.tol, self.rate = list(replies), bit, clock, tol, rate
        self.frames, self.errors = [], []
        self.fall = None
        self.cur = []  # (fall time, low width) of this frame's bits
        self.chip_level = None

    def chip(self, t, level):
        """Returns reply edges [(cycle, level, or None to let go)] once a frame is complete."""
        before, self.chip_level = self.chip_level, level
        was = 1 if before is None else before
        now = 1 if level is None else level
        if was == 1 and now == 0:
            if self.cur and t - self.cur[-1][0] > 3 * self.bit:
                self.errors.append(f"frame of {len(self.cur)} bits ended at {t}")
                self.cur = []
            self.fall = t
        elif was == 0 and now == 1 and self.fall is not None:
            self.cur.append((self.fall, t - self.fall))
            self.fall = None
            if len(self.cur) == 16:
                return self.frame()
        return []

    def frame(self):
        bits, b = self.cur, self.bit
        self.cur = []
        for k, (t0, w) in enumerate(bits):
            if k and abs(t0 - bits[k - 1][0] - b) > self.tol * b:
                self.errors.append(f"bit period {t0 - bits[k - 1][0]} at bit {k}")
            if not (abs(w - 0.375 * b) <= self.tol * b or abs(w - 0.75 * b) <= self.tol * b):
                self.errors.append(f"low for {w} at bit {k}")
        value = sum((w > 0.5625 * b) << (15 - k) for k, (_, w) in enumerate(bits))
        v12, check = value >> 4, value & 15
        self.frames.append((v12, check == ds_check(v12)))
        reply = self.replies.pop(0) if self.replies else None
        if reply is None:
            return []
        opts = dict(reply) if isinstance(reply, dict) else {"v": reply}
        levels = ds_reply_levels(opts.pop("v"), **opts)
        start = bits[-1][0] + b + 30e-6 * 50e6
        rb = b / self.rate * self.clock
        edges = [(round(start + k * rb), v) for k, v in enumerate(levels)]
        return edges + [(round(start + 21 * rb), None)]


class DshotBench:
    """Puts a DshotEsc on line 0 of the RTL: the line is the ESC's level while it drives, else the chip's,
    else pulled up. Flags any moment when both drive."""

    def __init__(self, dut, esc):
        self.dut, self.esc, self.esc_level, self.clash = dut, esc, None, []
        self.task = cocotb.start_soon(self.watch())
        self.players, self.changes = [], []

    def update(self):
        out, oe = int(self.dut.uio_out.value), int(self.dut.uio_oe.value)
        chip = (out & 1) if oe & 1 else None
        if chip is not None and self.esc_level is not None:
            self.clash.append(cycles_now())
        v = self.esc_level if self.esc_level is not None else 1 if chip is None else chip
        self.dut.uio_in.value = int(self.dut.uio_in.value) & ~1 | v

    async def play(self, edges):
        for t, v in edges:
            now = cycles_now()
            if t > now:
                await wait_cycles(t - now)
            self.esc_level = v
            self.update()

    async def watch(self):
        last = None
        while True:
            out, oe = int(self.dut.uio_out.value), int(self.dut.uio_oe.value)
            chip = (out & 1) if oe & 1 else None
            if chip != last:
                last = chip
                self.changes.append((cycles_now(), chip))
                edges = self.esc.chip(cycles_now(), chip)
                if edges:
                    self.players.append(cocotb.start_soon(self.play(edges)))
                self.update()
            await First(Edge(self.dut.uio_out), Edge(self.dut.uio_oe))
            await Timer(1, "ns")  # let out and oe settle: they change in the same step, in either order

    def close(self):
        self.task.cancel()


async def ds_session(dut, commands, esc, cycles_each=6000, **defines):
    prog = assemble(source("stress_dshot.s"), defines)
    await run_image(dut, prog)
    bench = DshotBench(dut, esc)
    host = Host(dut)
    await host.exchange()
    for c in commands:
        await host.send([c])
        await wait_cycles(cycles_each)
    words = await host.collect(2 * len(commands), poll=1000, limit=50)
    bench.close()
    await clear_contexts(dut)
    return [(words[i], words[i + 1]) for i in range(0, len(words) - 1, 2)], bench


def ds_cmd(throttle, telemetry=0):
    return throttle << 1 | telemetry


def ds_reply16(v12, crc_flip=0):
    return v12 << 4 | (ds_check(v12) ^ crc_flip)


@cocotb.test()
async def test_dshot600_commands_and_telemetry(dut):
    """DShot600, bidirectional: four commands, each frame's timing and inverted check read by the ESC
    model, and its 21-bit GCR answer at 5/4 of the rate decoded and checked by the chip."""
    await reset(dut)
    replies = [0x1F3, 0xFFF, 0x000, 0xA5C]
    cmds = [ds_cmd(48), ds_cmd(1046, 1), ds_cmd(2047), ds_cmd(0)]
    esc = DshotEsc(replies)
    got, bench = await ds_session(dut, cmds, esc)
    assert not esc.errors and not bench.clash, (esc.errors, bench.clash)
    assert esc.frames == [(c, True) for c in cmds], esc.frames
    assert got == [(0xA000, ds_reply16(v)) for v in replies], [(hex(a), hex(b)) for a, b in got]


def ds_rate(kbit):
    """Firmware constants for DShot at kbit kbit/s."""
    bit = 50e3 / kbit
    return dict(BIT=round(bit), T0=round(bit * 0.375), T1=round(bit * 0.75), RB=round(bit * 0.8))


@cocotb.test()
async def test_dshot_reply_clock_and_rates(dut):
    """The ESC's reply clock 5% slow and 5% fast, and at 4/3 of the rate instead of 5/4 (what symonb
    measured); then DShot300 and DShot1200 with the same file, only the timing constants changed."""
    await reset(dut)
    replies = [0x1F3, 0x2A7]
    cmds = [ds_cmd(48), ds_cmd(1500)]
    for kbit, clock, rate in ((600, 0.95, 5 / 4), (600, 1.05, 5 / 4), (600, 1.0, 4 / 3),
                              (300, 1.0, 5 / 4), (1200, 0.95, 5 / 4), (1200, 1.05, 5 / 4)):
        d = ds_rate(kbit)
        esc = DshotEsc(replies, bit=50e3 / kbit, clock=clock, rate=rate)
        got, bench = await ds_session(dut, cmds, esc, cycles_each=int(50e3 / kbit * 46) + 3000, **d)
        assert not esc.errors and not bench.clash, (kbit, clock, esc.errors, bench.clash)
        assert esc.frames == [(c, True) for c in cmds], (kbit, esc.frames)
        assert got == [(0xA000, ds_reply16(v)) for v in replies], (kbit, clock, rate, got)


@cocotb.test()
async def test_dshot_reply_errors(dut):
    """A reply with a wrong check nibble, one with a 5-bit group that isn't GCR, and no reply at all, then a
    good one: each reported, and the master carries on."""
    await reset(dut)
    replies = [dict(v=0x010, crc_flip=1), dict(v=0x010, bad_group=2), None, 0x055]
    esc = DshotEsc(replies)
    got, bench = await ds_session(dut, [ds_cmd(100)] * 4, esc)
    assert not esc.errors and not bench.clash, (esc.errors, bench.clash)
    assert [s for s, _ in got] == [0xC000, 0xE002, 0xE001, 0xA000], got
    assert got[3][1] == ds_reply16(0x055), got


# ------------------------------------------------------------------ MIL-STD-1553B
# From RF Cafe's MIL-STD-1553 summary (read for this trial): 1 Mbit/s +-0.1%, Manchester II with a 1 sent
# as a positive pulse then a negative one; a word is 20 bit times: a 3-bit-time sync, 16 bits MSB first,
# a parity bit; command and status words share one sync and data words have the opposite polarity; a
# command is RT address (5), T/R (1), subaddress (5), word count (5); a status is the RT address then 11
# status bits; up to 32 data words; the RT answers 4-12 us after the controller's last word.
# From memory of the standard (not re-read): the command/status sync is positive for 1.5 bit times then
# negative for 1.5, parity is odd, a word count of 0 means 32, T/R = 1 means the RT transmits, data words
# follow a command or status with no gap, response time is measured from the mid-bit crossing of the last
# parity bit to the mid-sync crossing of the status word, and an RT doesn't answer a message with an error.
# The bus is seen through a transceiver's logic pins: RXA high while the bus is positive (line 4 here), and
# TXA/TXB (lines 0, 1) driving it positive or negative, both low to leave it idle.
MB_HALF = 25  # cycles a half bit


def mb_parity(v):
    return 1 - bin(v).count("1") % 2  # odd parity over the 16 bits and itself


def mb_halves(value, sync, parity_flip=0):
    """A word's 40 half-bit bus levels, +1 or -1."""
    out = [1, 1, 1, -1, -1, -1] if sync == "cmd" else [-1, -1, -1, 1, 1, 1]
    bits = [(value >> (15 - k)) & 1 for k in range(16)] + [mb_parity(value) ^ parity_flip]
    for b in bits:
        out += [1, -1] if b else [-1, 1]
    return out


def mb_command(rt, tr, sub, count):
    return rt << 11 | tr << 10 | sub << 5 | (count & 31)


def mb_bc_edges(words, start, half=MB_HALF, jitter=None, relative=False):
    """RXA's edges for words sent back to back by the bus controller, [(value, sync, options)]. Returns
    (edges, the cycle of the last parity bit's mid-bit crossing). jitter(k) moves each edge: from its
    ideal place on the bit grid, or with relative=True from where it should be after the previous edge
    as sent (Holt's tutorial measures zero-crossing deviation from the previous zero crossing)."""
    levels = []
    for value, sync, *opts in words:
        levels += mb_halves(value, sync, **(opts[0] if opts else {}))
    edges, prev, last = [], 0, None
    for k, v in enumerate(levels):
        rxa = 1 if v > 0 else 0
        if rxa != prev:
            j = jitter(k) if jitter else 0
            if relative and last is not None:
                t = last[0] + (k - last[1]) * half + j
            else:
                t = start + k * half + j
            edges.append((round(t), rxa))
            last = (t, k)
            prev = rxa
    shift = last[0] - (start + last[1] * half) if relative and last else 0  # how far the walk has gone
    end = start + len(levels) * half + shift
    if prev:
        edges.append((round(end), 0))
    return edges, round(start + (len(levels) - 1) * half + shift)


def mb_decode_rt(txa, txb, after, half=MB_HALF):
    """The words an RT drove after cycle `after`, from TXA and TXB's pad records [(cycle, level or None)]:
    [(start cycle, sync kind, value, parity ok)]. Checks TXA and TXB are never both high, every half bit
    holds its level from 3 cycles in to 3 before its end, and words follow each other with no gap."""
    def level(changes, t):
        v = 0
        for when, lv in changes:
            if when > t:
                break
            v = lv or 0
        return v

    def bus(t):
        a, b = level(txa, t), level(txb, t)
        assert not (a and b), f"TXA and TXB both high at {t}"
        return a - b

    times = sorted({t for t, _ in txa + txb if t > after})
    if not times:
        return []
    t0 = next((t for t in times if bus(t) != 0), None)
    words = []
    while t0 is not None and bus(t0 + 3) != 0:
        h = []
        for k in range(40):
            a, b = bus(t0 + k * half + 3), bus(t0 + (k + 1) * half - 3)
            assert a == b != 0, f"half bit {k} of the word at {t0}: {a} then {b}"
            h.append(a)
        sync = {(1, 1, 1, -1, -1, -1): "cmd", (-1, -1, -1, 1, 1, 1): "data"}.get(tuple(h[:6]))
        assert sync, f"sync {h[:6]} at {t0}"
        bits = []
        for k in range(17):
            pair = h[6 + 2 * k: 8 + 2 * k]
            assert pair in ([1, -1], [-1, 1]), f"bit {k} {pair} at {t0}"
            bits.append(int(pair == [1, -1]))
        value = sum(b << (15 - k) for k, b in enumerate(bits[:16]))
        words.append((t0, sync, value, bits[16] == mb_parity(value)))
        t0 += 40 * half
    assert t0 is None or bus(t0 + 3) == 0
    return words


def mb_answer_cycles(words):
    """Long enough for any answer: 12 us, then a status and, for a transmit command, its data words."""
    cmd = words[0][0]
    n = ((cmd & 31) or 32) if cmd >> 10 & 1 else 0
    return 600 + (n + 1) * 40 * MB_HALF + 200


def mb_parse_host(words):
    """The RT's host words: [(command, data words, status)], using the command's count."""
    out, k = [], 0
    while k < len(words):
        cmd = words[k]
        n = 0 if cmd >> 10 & 1 else (cmd & 31) or 32
        out.append((cmd, words[k + 1:k + 1 + n], words[k + 1 + n] if k + 1 + n < len(words) else None))
        k += n + 2
    return out


async def mb_session(dut, messages, host_words=(), rt=5, gap=2000, jitter=None, relative=False):
    """Runs the RT. messages: lists of BC words; each goes out `gap` cycles after the previous message (and
    any answer) ended. Returns (host words, [(end of BC message, RT words)])."""
    prog = assemble(source("stress_1553_rt.s"), dict(RT=rt))
    await run_image(dut, prog)
    dut.uio_in.value = 0xEF  # RXA low: the bus idle
    txa, txb = PadLog(dut, 0), PadLog(dut, 1)
    host = Host(dut)
    await host.exchange()
    await host.send(list(host_words))
    ends = []
    for words in messages:
        t = cycles_now()
        edges, end = mb_bc_edges(words, gap, jitter=jitter, relative=relative)
        ends.append(t + end)
        player = cocotb.start_soon(play(dut, edges, [4], base=0xEF))
        await host.poll_for(edges[-1][0] + mb_answer_cycles(words), poll=1500)
        await player
    await host.poll_for(3000, poll=1000)
    await host.exchange()
    txa.close()
    txb.close()
    await clear_contexts(dut)
    answers = []
    for k, end in enumerate(ends):
        nxt = ends[k + 1] if k + 1 < len(ends) else 10**12
        a = [c for c in txa.changes if c[0] < nxt - 1000]
        b = [c for c in txb.changes if c[0] < nxt - 1000]
        answers.append((end, mb_decode_rt(a, b, end)))
    return host.got, answers


def mb_response_us(end, words):
    """Response time: from the last parity bit's mid-bit crossing to the status word's mid-sync crossing."""
    return (words[0][0] + 3 * MB_HALF - end) / 50


@cocotb.test()
async def test_1553_rt_receive_and_transmit(dut):
    """RT 5: a receive command with 3 data words, a transmit command for 2 words (taken from the host), a
    message for RT 7 (ignored), and a 32-word receive (count 0). The RT's status words are decoded from its
    TXA/TXB pins and must start 4-12 us after the controller stops."""
    await reset(dut)
    C = mb_command
    big = [(k * 0x0951 + 0x1234) & 0xFFFF for k in range(32)]
    msgs = [[(C(5, 0, 3, 3), "cmd"), (0x1234, "data"), (0xFFFF, "data"), (0x0000, "data")],
            [(C(5, 1, 4, 2), "cmd")],
            [(C(7, 0, 3, 1), "cmd"), (0xAAAA, "data")],
            [(C(5, 0, 9, 0), "cmd")] + [(w, "data") for w in big]]
    got, answers = await mb_session(dut, msgs, host_words=[0xBEEF, 0x0042])
    assert mb_parse_host(got) == [(C(5, 0, 3, 3), [0x1234, 0xFFFF, 0x0000], 0xA003),
                                  (C(5, 1, 4, 2), [], 0xA002),
                                  (C(5, 0, 9, 0), big, 0xA020)], [hex(w) for w in got]
    status = (5 << 11, "cmd")
    assert [[(s, v, p) for _, s, v, p in a] for _, a in answers] == [
        [("cmd", 5 << 11, True)],
        [("cmd", 5 << 11, True), ("data", 0xBEEF, True), ("data", 0x0042, True)],
        [],
        [("cmd", 5 << 11, True)]], answers
    times = [mb_response_us(end, a) for end, a in answers if a]
    assert all(4 <= t <= 12 for t in times), times
    dut._log.info(f"response times {times} us; status sync {status}")


@cocotb.test()
async def test_1553_rt_errors_and_distortion(dut):
    """A parity error in a data word and a command cut short by a new command (no answer to either, and
    the host told why), then three messages with every bus edge moved up to 100 ns (5 cycles) either way."""
    await reset(dut)
    import random
    C = mb_command
    msgs = [[(C(5, 0, 3, 2), "cmd"), (0x1111, "data", dict(parity_flip=1)), (0x2222, "data")],
            [(C(5, 0, 3, 3), "cmd"), (0x3333, "data"), (C(5, 0, 1, 1), "cmd"), (0x4444, "data")],
            [(C(5, 0, 1, 1), "cmd"), (0x0F0F, "data")]]
    got, answers = await mb_session(dut, msgs)
    assert mb_parse_host(got) == [(C(5, 0, 3, 2), [0, 0], 0xE100), (C(5, 0, 3, 3), [0x3333, 0, 0], 0xE201),
                                  (C(5, 0, 1, 1), [0x0F0F], 0xA001)], [hex(w) for w in got]
    assert [len(a) for _, a in answers] == [0, 0, 1], answers
    words = [random.Random(k).getrandbits(16) for k in range(4)]
    rng = random.Random(5)
    msg = [(C(5, 0, 3, 4), "cmd")] + [(w, "data") for w in words]
    got, answers = await mb_session(dut, [msg] * 3, jitter=lambda k: rng.randint(-5, 5))
    assert mb_parse_host(got) == [(C(5, 0, 3, 4), words, 0xA004)] * 3, [hex(w) for w in got]


@cocotb.test()
async def test_1553_rt_zero_crossing_150ns(dut):
    """Receivers must decode with zero crossings up to 150 ns off (Holt's tutorial, ch. 3), measured from
    the previous crossing. Every crossing the controller sends is moved independently, uniformly, up to
    8 cycles (160 ns) from where it belongs after the one before: four seeds of three 4-word messages, one
    32-word message (a long walk), and one seed at 10 cycles (200 ns). Each must be answered, in 4-12 us."""
    await reset(dut)
    import random
    C = mb_command
    words = [random.Random(k).getrandbits(16) for k in range(4)]
    msg = [(C(5, 0, 3, 4), "cmd")] + [(w, "data") for w in words]
    big = [random.Random(100 + k).getrandbits(16) for k in range(32)]
    runs = [(8, s, [msg] * 3) for s in range(4)] + [(8, 9, [[(C(5, 0, 9, 0), "cmd")] + [(w, "data") for w in big]]),
                                                   (10, 4, [msg] * 3)]
    for j, seed, msgs in runs:
        rng = random.Random(1000 * j + seed)
        got, answers = await mb_session(dut, msgs, jitter=lambda k: rng.randint(-j, j), relative=True)
        want = [(m[0][0], [w for w, _ in m[1:]], 0xA000 | len(m[1:]) & 0xFF) for m in msgs]
        assert mb_parse_host(got) == want, (j, seed, [hex(w) for w in got])
        times = [mb_response_us(end, a) for end, a in answers]
        assert all(4 <= t <= 12 for t in times), (j, seed, times)


