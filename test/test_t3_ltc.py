# SPDX-FileCopyrightText: © 2026 Prajesh-47
# SPDX-License-Identifier: Apache-2.0
#
# Third blind trial (lab/trial3), Alternate 1: SMPTE/EBU linear timecode (LTC), reader and generator, in
# firmware only on the frozen v2.1 chip. The device models and checks in this file (the LTC frame, timecode
# counting, a tape played at any speed in either direction with jitter and damage, and a reference decoder
# for the generator's output) were written from the sources below and picks.md, before the firmware, and
# not from it.
#
# Sources. EBU Tech 3097 and SMPTE ST 12-1, from memory (not re-read for this trial; no copy in the repo):
#  - 80 bits a frame, bit 0 first, biphase-mark: a transition at every bit-cell boundary and a second one
#    mid-cell for a 1. Bit rate = 80 x frame rate: 1920, 2000, 2400 bit/s, and 2397.6 at 29.97.
#  - Bits 0-3 frame units, 8-9 frame tens, 16-19 / 24-26 seconds, 32-35 / 40-42 minutes, 48-51 / 56-57
#    hours, all BCD. User bits: 8 groups of 4 at 4, 12, 20, 28, 36, 44, 52, 60 (group 1 at 4).
#  - Bit 10 drop-frame flag, bit 11 colour-frame flag, bit 58 BGF1 at every rate. At 30 (and 24 and 29.97)
#    frame/s: bit 27 the biphase polarity-correction bit, 43 BGF0, 59 BGF2. At 25 frame/s: 27 BGF0,
#    43 BGF2, 59 polarity correction. The polarity bit makes the 80 bits hold an even number of zeros
#    (picks.md), so each frame starts at the same level.
#  - Bits 64-79 the sync word 0011 1111 1111 1101 (bit 64 first). Played backwards it reads
#    1011 1111 1111 1100, which is how a reader sees reverse play.
#  - Drop frame (29.97): frame numbers 00 and 01 are skipped at the start of every minute except minutes
#    00, 10, 20, 30, 40 and 50.
#
# Golden model vs RTL. LTC at 1x is 1.67M cycles a frame (30 frame/s) and 20.8M at 0.1x and 24 frame/s, so
# the long sweeps (every rate, 0.1x to 10x, both directions, jitter, varispeed) run on the golden model, run
# as a script: python test/test_t3_ltc.py [quick|sweep]. The cocotb tests on RTL are kept short: a few
# frames at 1x to 10x. Kept out of the default run: make COCOTB_TEST_MODULES=test_t3_ltc

import bisect
import os
import random
import sys

try:
    import cocotb
    from cocotb.triggers import Edge, First
    HAVE_COCOTB = True
except ImportError:
    HAVE_COCOTB = False

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "model"))
from splice.asm import assemble  # noqa: E402
from splice.model import Splice  # noqa: E402

CLK = 50e6
FW = os.path.join(HERE, "..", "model", "firmware")

# ------------------------------------------------------------------ the frame (written before the firmware)
# name: (frames a second as counted, drop frame, real frame rate)
RATES = {"24": (24, False, 24.0), "25": (25, False, 25.0), "2997df": (30, True, 30000 / 1001),
         "30": (30, False, 30.0)}
SYNC = [0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 1]  # bits 64-79


def bitrate(rate):
    return 80 * RATES[rate][2]


def family(rate):
    """The flag layout: 25 for 25 frame/s, else 30 (24, 29.97 and 30 share the 30 frame/s layout)."""
    return 25 if RATES[rate][0] == 25 else 30


def flag_bits(fam):
    """Bit numbers of (polarity, BGF0, BGF1, BGF2)."""
    return (59, 27, 58, 43) if fam == 25 else (27, 43, 58, 59)


def tc_next(tc, rate):
    """The timecode after tc = (h, m, s, f), counting as a generator must."""
    base, df, _ = RATES[rate]
    h, m, s, f = tc
    f += 1
    if f == base:
        f, s = 0, s + 1
        if s == 60:
            s, m = 0, m + 1
            if m == 60:
                m, h = 0, h + 1
                if h == 24:
                    h = 0
            if df and m % 10:
                f = 2
    return (h, m, s, f)


def put(bits, at, value, n):
    for k in range(n):
        bits[at + k] = (value >> k) & 1


def frame_bits(tc, rate, user=0, df=None, cf=0, bgf=(0, 0, 0), polarity=True):
    """The 80 bits of a frame, bit 0 first. user: 32 bits, group 1 in the low nibble."""
    h, m, s, f = tc
    bits = [0] * 80
    put(bits, 0, f % 10, 4)
    put(bits, 8, f // 10, 2)
    put(bits, 16, s % 10, 4)
    put(bits, 24, s // 10, 3)
    put(bits, 32, m % 10, 4)
    put(bits, 40, m // 10, 3)
    put(bits, 48, h % 10, 4)
    put(bits, 56, h // 10, 2)
    for g in range(8):
        put(bits, 4 + 8 * g, (user >> 4 * g) & 15, 4)
    bits[10] = int(RATES[rate][1] if df is None else df)
    bits[11] = cf
    pol, b0, b1, b2 = flag_bits(family(rate))
    bits[b0], bits[b1], bits[b2] = bgf
    bits[64:80] = SYNC
    if polarity:
        bits[pol] = 0
        bits[pol] = (80 - sum(bits)) % 2  # a 1 here when the zeros are odd without it
    return bits


def fields(bits, fam):
    """What a reader reports from a frame's first 64 bits (and the frame's zeros, if all 80 are given)."""
    def get(at, n):
        return sum(bits[at + k] << k for k in range(n))
    pol, b0, b1, b2 = flag_bits(fam)
    out = {"tc": (get(56, 2) * 10 + get(48, 4), get(40, 3) * 10 + get(32, 4), get(24, 3) * 10 + get(16, 4),
                  get(8, 2) * 10 + get(0, 4)),
           "user": sum(get(4 + 8 * g, 4) << 4 * g for g in range(8)),
           "df": bits[10], "cf": bits[11], "bgf": (bits[b0], bits[b1], bits[b2]), "pol": bits[pol]}
    if len(bits) == 80:
        out["zeros_even"] = (80 - sum(bits)) % 2 == 0
    return out


def words_bits(words):
    """64 bits from 4 words, bit k of word j being frame bit 16j + k."""
    return [(words[k // 16] >> (k % 16)) & 1 for k in range(64)]


def bits_words(bits):
    return [sum(bits[16 * j + k] << k for k in range(16)) for j in range(4)]


# ------------------------------------------------------------------ the tape and the player
class Tape:
    """A recorded LTC track: the positions (in bit cells) of its transitions. Damage and jitter are
    properties of the recording, so they play back the same at any speed and in either direction."""

    def __init__(self, frames_bits, jitter=0.0, rng=None, level0=0):
        self.bits = [b for fr in frames_bits for b in fr]
        self.level0 = level0
        pos = []
        for k, b in enumerate(self.bits):
            pos.append(float(k))
            if b:
                pos.append(k + 0.5)
        if jitter:
            rng = rng or random.Random(1)
            pos = [p + rng.uniform(-jitter, jitter) for p in pos]
        self.pos = pos

    def worst_jitter(self, j):
        """Every transition moved by j cells, alternately late and early: a half cell is then 0.5 - 2j or
        0.5 + 2j, and a whole one 1 + 2j or 1 - 2j, the worst a reader can see at +-j."""
        self.pos = [p + (j if i % 2 == 0 else -j) for i, p in enumerate(self.pos)]

    def drop(self, i):
        """Lose one transition (a dropout)."""
        del self.pos[i]

    def glitch(self, at, width=0.08):
        """A short spike: two extra transitions."""
        k = bisect.bisect(self.pos, at)
        self.pos[k:k] = [at, at + width]

    def cut(self, start, end):
        """Splice out [start, end) cells, as an edit would."""
        keep = [p for p in self.pos if p < start] + [p - (end - start) for p in self.pos if p >= end]
        self.pos = keep

    def length(self):
        return len(self.bits)

    def level_at(self, x):
        return (self.level0 + bisect.bisect(self.pos, x)) & 1


def play(tape, x0, program, rate, start=2000):
    """Edges [(cycle, level)] from playing the tape from position x0 (cells). program: list of
    (cycles, speed) or (cycles, speed from, speed to) pieces; a negative speed plays backwards. Ramps are
    made of steps of 2000 cycles."""
    cells_per_cycle = bitrate(rate) / CLK
    pieces, t, x = [], start, x0
    for item in program:
        n, a = item[0], item[1]
        b = item[2] if len(item) > 2 else a
        steps = max(1, int(n // 2000)) if b != a else 1
        for k in range(steps):
            d = n / steps
            v = (a + (b - a) * (k + 0.5) / steps) * cells_per_cycle
            pieces.append((t, x, v, d))
            t, x = t + d, x + v * d
    edges = []
    level = tape.level_at(x0)
    for t0, xa, v, d in pieces:
        xb = xa + v * d
        if v > 0:
            lo, hi = bisect.bisect_right(tape.pos, xa), bisect.bisect_right(tape.pos, xb)
            idx = range(lo, hi)
        elif v < 0:
            lo, hi = bisect.bisect_left(tape.pos, xb), bisect.bisect_left(tape.pos, xa)
            idx = range(hi - 1, lo - 1, -1)
        else:
            continue
        for i in idx:
            tc = t0 + (tape.pos[i] - xa) / v
            level ^= 1
            edges.append((int(round(tc)), level))
    return edges, int(t)


# ------------------------------------------------------------------ reference decoder for the generator
def ref_decode(edges, rate, tol=0.02, speed=1.0):
    """Bits from a generator's output edges, checking every interval is half a cell or a whole one within
    tol at the nominal bit rate. Returns (bits, measured bit rate)."""
    cell = CLK / (bitrate(rate) * speed)
    times = [t for t, _ in edges]
    gaps = [b - a for a, b in zip(times, times[1:])]
    bits, k, cells, spent = [], 0, 0, 0
    while k < len(gaps):
        g = gaps[k]
        if abs(g - cell) <= tol * cell:
            bits.append(0)
            cells, spent = cells + 1, spent + g
            k += 1
        elif abs(g - cell / 2) <= tol * cell and k + 1 < len(gaps) and abs(gaps[k + 1] - cell / 2) <= tol * cell:
            bits.append(1)
            cells, spent = cells + 1, spent + g + gaps[k + 1]
            k += 2
        elif k + 1 == len(gaps):
            break  # the last half: the capture ended mid-bit
        else:
            raise AssertionError(f"interval {g} cycles at edge {k}, bit {len(bits)} (cell {cell:.1f})")
    return bits, CLK * cells / spent


def ref_frames(bits, rate):
    """Frames found in a forward bit stream: each 64 data bits between two sync words."""
    out, k = [], 0
    while k + 16 <= len(bits):
        if bits[k:k + 16] == SYNC and k + 96 <= len(bits) and bits[k + 80:k + 96] == SYNC:
            out.append(bits[k + 16:k + 96])
            k += 80
        else:
            k += 1
    return out


# ------------------------------------------------------------------ the firmware, routes and host side
def source(name):
    with open(os.path.join(FW, name), encoding="utf-8") as f:
        return f.read()


def namespaced(text, suffix):
    import re
    names = set(re.findall(r"^\s*(\w+):", text, re.M)) | set(re.findall(r"^\s*\.equ\s+(\w+)", text, re.M))
    out = []
    for line in text.splitlines():
        code, sep, comment = line.partition(";")
        code = re.sub(r"\b(\w+)\b", lambda m: m.group(1) + suffix if m.group(1) in names else m.group(1), code)
        out.append(code + sep + comment)
    return "\n".join(out)


def reader_image(**defines):
    return assemble(source("trial3_ltc_reader.s"), defines)


def gen_image(**defines):
    return assemble(source("trial3_ltc_gen.s"), defines)


def both_image(**defines):
    """Reader in contexts 0-2, generator in context 3."""
    gen = namespaced(source("trial3_ltc_gen.s"), "_g")
    return assemble(source("trial3_ltc_reader.s") + "\n.ctx3 gen_image\ngen_image:\n" + gen, defines)


# Routes, 2 bits a context (0 host, 1 link 0, 2 link 1): context 0 pushes to link 0; context 1 pulls link 0
# and pushes link 1; context 2 pulls link 1 and pushes to the host; context 3 (generator) uses the host.
PULL = 1 << 2 | 2 << 4
PUSH = 1 | 2 << 2
RX, TX = 0, 4


def reader_frames(words):
    """The reader's host words, 5 a frame: 4 data words in frame order, then a status (bit 1 reverse)."""
    out = []
    for i in range(0, len(words) - 4, 5):
        out.append((words_bits(words[i:i + 4]), words[i + 4]))
    return out


def gen_config(tc, rate, user=0, cf=0, bgf=(0, 0, 0), half=None):
    """The host's 5 words for the generator: the half-cell period in cycles, then frame words 0-3 of the
    first frame (the polarity bit is the generator's job)."""
    half = half or round(CLK / bitrate(rate) / 2)
    return [half] + bits_words(frame_bits(tc, rate, user=user, cf=cf, bgf=bgf, polarity=False))


# ------------------------------------------------------------------ golden model bench
def model_run(prog, nctx, cycles, edges=(), push=(), loop=False, watch_tx=False):
    """Run prog on the golden model, RX driven from edges [(cycle, level)] (idle high before the first),
    or from TX when loop. Returns (host words, TX edges)."""
    m = Splice()
    m.load(prog.words)
    m.nctx = nctx
    m.ctx_pc = list(prog.ctx)
    for k in range(4):
        m.pull_sel[k], m.push_sel[k] = (PULL >> 2 * k) & 3, (PUSH >> 2 * k) & 3
    for w in push:
        m.host_push(w)
    m.start()
    got, tx, ei, rx, last_tx = [], [], 0, 1, None
    edges = list(edges)
    for t in range(cycles):
        while ei < len(edges) and edges[ei][0] <= t:
            rx = edges[ei][1]
            ei += 1
        uio = 0xFF & ~(1 << RX) | (rx << RX)
        p = m.step(ui=0xFF, uio=uio)
        v = (p["out"] >> TX) & 1 if (p["oe"] >> TX) & 1 else None
        if v != last_tx:
            tx.append((t, v))
            last_tx = v
            if loop and v is not None:
                rx = v
        while (w := m.host_pop()) is not None:
            got.append(w)
    return got, tx


def tape_frames(start_tc, n, rate, rng=None, user=None, **kw):
    """n consecutive frames from start_tc: (tc, user bits, colour frame, BGFs), with random user bits
    unless given, and random colour-frame and BGF flags."""
    rng = rng or random.Random(5)
    out, tc = [], start_tc
    for _ in range(n):
        u = rng.getrandbits(32) if user is None else user
        out.append((tc, u, rng.getrandbits(1), tuple(rng.getrandbits(1) for _ in range(3))))
        tc = tc_next(tc, rate)
    return out


def tape_bits(frames, rate):
    return [frame_bits(tc, rate, user=u, cf=cf, bgf=bgf) for tc, u, cf, bgf in frames]


def check_reader(got, frames, rate, reverse=False, min_frames=1, skip_ok=False):
    """Every frame the reader reported must be one on the tape, in order, with the right direction, and at
    least min_frames of them. Consecutive, unless skip_ok (damage, or a sudden speed step, may lose frames,
    but never reorder or invent one). Returns the reported frames."""
    fam = family(rate)
    on_tape = {f[0]: f for f in frames}
    rep = reader_frames(got)
    seen = []
    for bits, status in rep:
        fl = fields(bits, fam)
        assert status == (2 if reverse else 0), (hex(status), fl)
        assert fl["tc"] in on_tape, fl
        tc, u, cf, bgf = on_tape[fl["tc"]]
        assert fl["user"] == u, (fl, hex(u))
        assert (fl["df"], fl["cf"], fl["bgf"]) == (int(RATES[rate][1]), cf, bgf), (fl, cf, bgf)
        seen.append(fl["tc"])
    order = [tc for tc, *_ in frames]
    idx = [order.index(tc) for tc in seen]
    step = -1 if reverse else 1
    assert all((b - a == step) or (skip_ok and (b - a) * step > 0) for a, b in zip(idx, idx[1:])), seen
    assert len(seen) >= min_frames, (len(seen), seen)
    return seen


def reader_case(rate, speed, nframes=4, reverse=False, jitter=0.0, worst=0.0, image="reader", seed=1,
                program=None, frames_on_tape=None):
    """Play nframes worth of tape at speed and check what the reader reports. Golden model."""
    rng = random.Random(seed)
    start_tc = (1, 59, 58, 20) if rate != "2997df" else (0, 0, 59, 25)
    total = nframes + 2
    frames = tape_frames(start_tc, total, rate, rng)
    tape = Tape(tape_bits(frames, rate), jitter=jitter, rng=rng)
    if worst:
        tape.worst_jitter(worst)
    cells = nframes * 80 + 70
    x0 = 60.0 if not reverse else tape.length() - 60.0
    sp = -speed if reverse else speed
    cycles = int(cells / (bitrate(rate) * speed) * CLK)
    edges, end = play(tape, x0, program or [(cycles, sp)], rate)
    prog = reader_image() if image == "reader" else both_image()
    got, _ = model_run(prog, prog.nctx, end + 4000, edges)
    return check_reader(got, frames, rate, reverse=reverse, min_frames=max(1, nframes - 2)), got


def gen_case(rate, tc, nframes=4, user=0x8765ABCD, cf=1, bgf=(1, 0, 1), image="gen"):
    """Run the generator for nframes, decode its line with the reference decoder, and check each frame:
    counting (drop frame included), user bits and flags carried, polarity, timing. Golden model."""
    prog = gen_image() if image == "gen" else both_image()
    cycles = int((nframes + 0.3) * 80 / bitrate(rate) * CLK) + 30000
    _, tx = model_run(prog, prog.nctx, cycles, push=gen_config(tc, rate, user=user, cf=cf, bgf=bgf))
    return gen_check(tx, rate, tc, nframes, user, cf, bgf)


def gen_check(tx, rate, tc, nframes, user, cf, bgf, speed=1.0):
    """The generator's line, [(cycle, level or None)], against the reference decoder."""
    edges = [(t, v) for t, v in tx if v is not None]
    assert edges[0][1] == 0, edges[:2]  # driven low first, then every cell starts with a transition
    bits, measured = ref_decode(edges[1:], rate, speed=speed)
    frames = ref_frames(SYNC + bits, rate)  # the first frame has no sync before it
    fam = family(rate)
    want, out = tc, []
    for fb in frames:
        f = fields(fb, fam)
        assert f["tc"] == want, (f["tc"], want)
        assert f["user"] == user and f["cf"] == cf and f["bgf"] == tuple(bgf), f
        assert f["df"] == int(RATES[rate][1]), f
        assert f["zeros_even"], f
        out.append(f["tc"])
        want = tc_next(want, rate)
    assert len(out) >= nframes - 1, out
    ppm = (measured / (bitrate(rate) * speed) - 1) * 1e6
    return out, ppm


# ------------------------------------------------------------------ RTL tests (cocotb, Icarus)
def cocotb_test(*args, **kwargs):
    if HAVE_COCOTB:
        return cocotb.test(*args, **kwargs)
    return lambda f: f


async def rtl_run(dut, prog, push=()):
    from test import load_program, start, stop
    from test_trial2 import set_two
    await stop(dut)
    await load_program(dut, prog.words)
    await set_two(dut, prog, pull_sel=PULL, push_sel=PUSH, nctx=prog.nctx)
    await start(dut)


async def rtl_reader(dut, prog, edges, cycles):
    from test_trial2 import Host, clear_contexts, play
    await rtl_run(dut, prog)
    host = Host(dut)
    await host.exchange()
    player = cocotb.start_soon(play(dut, edges, [RX], base=0xFF))
    await host.poll_for(cycles, poll=20000)
    await player
    await host.exchange()
    await clear_contexts(dut)
    return host.got


def stamp(dut, what):
    import datetime
    dut._log.info(f"{what}: {datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}")


def rtl_tape(rate, speed, nframes, reverse=False, jitter=0.0, worst=0.0, seed=1, damage=None):
    rng = random.Random(seed)
    start_tc = (1, 59, 58, 20) if rate != "2997df" else (0, 0, 59, 25)
    frames = tape_frames(start_tc, nframes + 2, rate, rng)
    tape = Tape(tape_bits(frames, rate), jitter=jitter, rng=rng)
    if worst:
        tape.worst_jitter(worst)
    if damage:
        damage(tape)
    cells = nframes * 80 + 70
    x0 = 60.0 if not reverse else tape.length() - 60.0
    cycles = int(cells / (bitrate(rate) * speed) * CLK)
    edges, end = play(tape, x0, [(cycles, -speed if reverse else speed)], rate)
    return frames, edges, end


@cocotb_test()
async def test_ltc_reader_10x_forward_and_reverse(dut):
    """Reader alone (3 contexts): 30 frame/s tape at 10x forward, then 29.97 drop frame at 8x backward.
    Every frame it reports must be on the tape, in order, with its user bits, flagged by direction."""
    from test import reset
    await reset(dut)
    prog = reader_image()
    frames, edges, end = rtl_tape("30", 10.0, 4)
    got = await rtl_reader(dut, prog, edges, end + 4000)
    seen = check_reader(got, frames, "30", min_frames=3)
    stamp(dut, f"first frames decoded on RTL {seen}")
    frames, edges, end = rtl_tape("2997df", 8.0, 4, reverse=True)
    got = await rtl_reader(dut, prog, edges, end + 4000)
    seen = check_reader(got, frames, "2997df", reverse=True, min_frames=3)
    dut._log.info(f"backward: {seen}")


async def rtl_gen(dut, prog, config, cycles):
    """Run the generator image; returns TX's pad changes [(cycle, level)]."""
    from test_trial2 import Host, LineLog, clear_contexts, wait_cycles
    await rtl_run(dut, prog)
    log = LineLog(dut, [TX], idle=0)
    host = Host(dut)
    await host.exchange()
    await host.send(config)
    await host.poll_for(cycles, poll=50000)
    log.close()
    await clear_contexts(dut)
    return log.edges[TX], host.got


@cocotb_test()
async def test_ltc_generator_drop_frame_fast(dut):
    """Generator at 10x 30 frame/s (half cell 1042 cycles; still the 30 frame/s family, so the counting is
    the 29.97 drop-frame code path at 1x): 00:00:59:28 on, across minute 1 (frames 00 and 01 dropped),
    with user bits, colour frame and BGFs carried, the polarity bit right in every frame, and every interval
    within 2% of a half or whole cell, by the reference decoder."""
    from test import reset
    await reset(dut)
    user, bgf = 0x2468ACE1, (0, 1, 1)
    cfg = gen_config((0, 0, 59, 28), "2997df", user=user, cf=1, bgf=bgf, half=1042)
    edges, _ = await rtl_gen(dut, gen_image(), cfg, int(5.4 * 80 * 2083))
    out, ppm = gen_check(edges, "2997df", (0, 0, 59, 28), 5, user, 1, bgf, speed=CLK / bitrate("2997df") / 2084)
    dut._log.info(f"frames {out}, rate error {ppm:.0f} ppm")
    assert (0, 1, 0, 2) in out


@cocotb_test()
async def test_ltc_generator_25_at_1x(dut):
    """Generator at 25 frame/s, 1x: across 23:59:59:24 to 00:00:00:00, the polarity bit at 59, BGF0 at 27."""
    from test import reset
    await reset(dut)
    user, bgf = 0x0F1E2D3C, (1, 1, 0)
    tc = (23, 59, 59, 24)
    edges, _ = await rtl_gen(dut, gen_image(), gen_config(tc, "25", user=user, cf=0, bgf=bgf), int(2.3 * 80 * 25000))
    out, ppm = gen_check(edges, "25", tc, 2, user, 0, bgf)
    dut._log.info(f"frames {out}, rate error {ppm:.1f} ppm")
    assert (0, 0, 0, 0) in out and abs(ppm) < 50


@cocotb_test()
async def test_ltc_loopback_four_contexts(dut):
    """Reader (contexts 0-2) and generator (context 3) in one image, TX wired to RX, at 10x 30 frame/s
    drop-frame counting: the reader reports the generator's frames, in order, with its user bits."""
    from test import reset
    from test_trial2 import Host, clear_contexts, pad
    await reset(dut)
    prog = both_image()
    await rtl_run(dut, prog)
    dut.uio_in.value = 0xFF

    async def wire():
        while True:
            await First(Edge(dut.uio_out), Edge(dut.uio_oe))
            v = pad(int(dut.uio_out.value), int(dut.uio_oe.value), TX, idle=0)
            dut.uio_in.value = int(dut.uio_in.value) & ~(1 << RX) | v << RX

    task = cocotb.start_soon(wire())
    host = Host(dut)
    await host.exchange()
    tc, user = (0, 9, 59, 27), 0x13579BDF
    await host.send(gen_config(tc, "2997df", user=user, half=1042))
    await host.poll_for(int(6.3 * 80 * 2083), poll=20000)
    await host.exchange()
    task.cancel()
    await clear_contexts(dut)
    seq, want = [], tc
    for _ in range(8):
        seq.append(want)
        want = tc_next(want, "2997df")
    seen = []
    for bits, status in reader_frames(host.got):
        fl = fields(bits, 30)
        assert status == 0 and fl["user"] == user and fl["df"] == 1, (fl, status)
        seen.append(fl["tc"])
    dut._log.info(f"reader saw {seen}")
    assert len(seen) >= 4 and seen == seq[seq.index(seen[0]):seq.index(seen[0]) + len(seen)], (seen, seq)


@cocotb_test()
async def test_ltc_reader_jitter_and_damage(dut):
    """Reader at 25 frame/s and 4x with every transition moved 10% of a cell, alternately late and early
    (at 1x picks.md asks for +-10%: the timing ratios are the same at 4x, where the sample clock has 4x
    fewer samples a cell, so this is the harder case for the counter); then 5x with frame 3 damaged by a
    lost cell-boundary transition: that frame is dropped, the next ones reported."""
    from test import reset
    await reset(dut)
    prog = reader_image()
    frames, edges, end = rtl_tape("25", 4.0, 4, worst=0.10)
    got = await rtl_reader(dut, prog, edges, end + 4000)
    seen = check_reader(got, frames, "25", min_frames=3)
    dut._log.info(f"jitter: {seen}")

    def lose(tape):
        tape.drop(bisect.bisect_left(tape.pos, 3 * 80 + 30.0))
    frames, edges, end = rtl_tape("25", 5.0, 5, damage=lose)
    got = await rtl_reader(dut, prog, edges, end + 4000)
    seen = check_reader(got, frames, "25", min_frames=2, skip_ok=True)  # the damaged frame leaves a gap
    assert frames[3][0] not in seen and frames[4][0] in seen, seen
    dut._log.info(f"damage: {seen}")


# ------------------------------------------------------------------ golden-model sweep (python test_t3_ltc.py sweep)
def damaged_case(kind, rate="25", speed=1.0, seed=3):
    """A tape with frame 3 damaged: the reader must not report it, and must report frames after it."""
    rng = random.Random(seed)
    frames = tape_frames((10, 20, 30, 5), 7, rate, rng)
    fb = tape_bits(frames, rate)
    if kind == "flip":  # one data bit flipped after the polarity bit was set: biphase-valid, zeros odd
        fb[3][20] ^= 1
    tape = Tape(fb)
    base = 3 * 80
    if kind == "drop_edge":  # a cell-boundary transition lost
        i = bisect.bisect_left(tape.pos, base + 30.0)
        tape.drop(i)
    elif kind == "drop_mid":  # a 1's mid-cell transition lost: becomes a 0, zeros odd
        i = next(i for i, p in enumerate(tape.pos) if p > base + 4 and p != int(p))
        tape.drop(i)
    elif kind == "glitch":
        tape.glitch(base + 40.3)
    elif kind == "cut":  # 10 cells spliced out of frame 3
        tape.cut(base + 30, base + 40)
    elif kind == "dropout":  # 3 cells of silence: no transitions
        tape.pos = [p for p in tape.pos if not base + 25 < p < base + 28]
    cells = 6 * 80
    cycles = int(cells / (bitrate(rate) * speed) * CLK)
    edges, end = play(tape, 60.0, [(cycles, speed)], rate)
    prog = reader_image()
    got, _ = model_run(prog, prog.nctx, end + 4000, edges)
    seen = check_reader(got, frames, rate, min_frames=1, skip_ok=True)
    bad = frames[3][0]
    assert bad not in seen, (kind, seen)
    after = [tc for tc, *_ in frames[4:6]]
    assert all(tc in seen for tc in after), (kind, seen, after)
    return seen


def scrub_case(rate="25"):
    """Forward at 2x, a stop, backward at 3x, forward at 0.5x: every frame reported is on the tape with its
    user bits, in the direction the tape was moving."""
    rng = random.Random(9)
    frames = tape_frames((5, 6, 7, 8), 12, rate, rng)
    tape = Tape(tape_bits(frames, rate))
    cyc = CLK / bitrate(rate)
    prog = [(4 * 80 * cyc / 2, 2.0), (2 * 80 * cyc / 2, 2.0, -3.0), (3 * 80 * cyc / 3, -3.0),
            (1 * 80 * cyc, -3.0, 0.5), (3 * 80 * cyc / 0.5, 0.5)]
    edges, end = play(tape, 60.0, prog, rate)
    p = reader_image()
    got, _ = model_run(p, p.nctx, end + 4000, edges)
    on_tape = {f[0]: f for f in frames}
    dirs = []
    for bits, status in reader_frames(got):
        fl = fields(bits, family(rate))
        assert fl["tc"] in on_tape and on_tape[fl["tc"]][1] == fl["user"], fl
        assert status in (0, 2), status
        dirs.append((fl["tc"], "rev" if status else "fwd"))
    assert any(d == "fwd" for _, d in dirs) and any(d == "rev" for _, d in dirs), dirs
    return dirs


def ramp_case(rate, a, b, nframes=6, reverse=False):
    """Varispeed: the speed ramps from a to b across the tape, with no rate preset."""
    rng = random.Random(11)
    frames = tape_frames((2, 3, 4, 5), nframes + 2, rate, rng)
    tape = Tape(tape_bits(frames, rate))
    cells = nframes * 80 + 70
    avg = (a + b) / 2
    cycles = cells / (bitrate(rate) * avg) * CLK
    sgn = -1 if reverse else 1
    x0 = 60.0 if not reverse else tape.length() - 60.0
    edges, end = play(tape, x0, [(cycles, sgn * a, sgn * b)], rate)
    p = reader_image()
    got, _ = model_run(p, p.nctx, end + 4000, edges)
    return check_reader(got, frames, rate, reverse=reverse, min_frames=nframes - 3)


def sweep_cases(kind):
    cases = []
    if kind in ("sweep", "speed"):
        for rate in RATES:
            for speed in (0.1, 0.2, 0.5, 1.0, 2.0, 5.0, 10.0, 12.0):
                for rev in (False, True):
                    nf = 1 if speed < 0.15 else 2 if speed < 0.6 else 4
                    cases.append(("speed", (rate, speed, rev, nf)))
    if kind in ("sweep", "jitter"):
        for rate in RATES:
            for rev in (False, True):
                cases.append(("jitter_rand", (rate, 0.10, rev)))
                cases.append(("jitter_worst", (rate, 0.10, rev)))
    if kind == "limits":  # beyond picks.md, to find where the reader stops: reported, not pass/fail
        for j in (0.11, 0.12, 0.14, 0.16):
            cases.append(("limit", ("jitter_worst", ("30", j, False))))
            cases.append(("limit", ("jitter_rand", ("30", j, False))))
        for rate, speed in (("24", 0.05), ("24", 0.04), ("30", 15.0), ("30", 20.0), ("30", 25.0)):
            cases.append(("limit", ("speed", (rate, speed, False, 1 if speed < 0.15 else 3))))
    if kind in ("sweep", "damage"):
        for k in ("flip", "drop_edge", "drop_mid", "glitch", "cut", "dropout"):
            cases.append(("damage", (k,)))
    if kind in ("sweep", "vari"):
        cases += [("scrub", ()), ("ramp", ("30", 0.5, 10.0, 8, False)), ("ramp", ("25", 10.0, 0.3, 4, False)),
                  ("ramp", ("24", 1.0, 6.0, 6, True)), ("step", ("2997df", 1.0, 10.0)),
                  ("step", ("2997df", 10.0, 0.25))]
    if kind in ("sweep", "gen"):
        cases += [("gen", ("2997df", (0, 0, 59, 27), 4)), ("gen", ("2997df", (0, 9, 59, 28), 4)),
                  ("gen", ("30", (23, 59, 59, 28), 4)), ("gen", ("25", (23, 59, 59, 23), 4)),
                  ("gen", ("24", (13, 59, 59, 22), 4)), ("gen", ("2997df", (9, 59, 59, 28), 4)),
                  ("gen_both", ("25", (1, 2, 3, 4), 3)), ("loop", ("2997df", (0, 0, 59, 26), 6))]
    return cases


def step_case(rate, a, b):
    """A sudden speed change mid-tape, a to b."""
    rng = random.Random(13)
    frames = tape_frames((7, 8, 9, 10), 10, rate, rng)
    tape = Tape(tape_bits(frames, rate))
    cyc = CLK / bitrate(rate)
    edges, end = play(tape, 60.0, [(3 * 80 * cyc / a, a), (4 * 80 * cyc / b, b)], rate)
    p = reader_image()
    got, _ = model_run(p, p.nctx, end + 4000, edges)
    seen = check_reader(got, frames, rate, min_frames=4)
    return seen


def loop_case(rate, tc, nframes):
    """Generator and reader in one image (4 contexts), TX wired to RX."""
    prog = both_image()
    cycles = int((nframes + 0.5) * 80 / bitrate(rate) * CLK)
    user = 0x13579BDF
    got, tx = model_run(prog, prog.nctx, cycles, push=gen_config(tc, rate, user=user), loop=True)
    want, seq = tc, []
    for _ in range(nframes + 1):
        seq.append(want)
        want = tc_next(want, rate)
    seen = []
    for bits, status in reader_frames(got):
        fl = fields(bits, family(rate))
        assert status == 0 and fl["user"] == user and fl["df"] == int(RATES[rate][1]), (fl, status)
        seen.append(fl["tc"])
    assert seen and all(s in seq for s in seen) and len(seen) >= nframes - 2, (seen, seq)
    return seen


def run_one(case):
    import time
    name, args = case
    if name == "limit":
        n, a, ok, r, sec = run_one(args)
        return f"limit-{n}", a, ok, r, sec
    t0 = time.time()
    try:
        if name == "speed":
            rate, speed, rev, nf = args
            r = reader_case(rate, speed, nframes=nf, reverse=rev)[0]
        elif name == "jitter_rand":
            rate, j, rev = args
            r = reader_case(rate, 1.0, nframes=4, reverse=rev, jitter=j, seed=int(j * 100))[0]
        elif name == "jitter_worst":
            rate, j, rev = args
            r = reader_case(rate, 1.0, nframes=4, reverse=rev, worst=j)[0]
        elif name == "damage":
            r = damaged_case(*args)
        elif name == "scrub":
            r = scrub_case()
        elif name == "ramp":
            r = ramp_case(*args)
        elif name == "step":
            r = step_case(*args)
        elif name == "gen":
            r = gen_case(*args)
        elif name == "gen_both":
            r = gen_case(*args, image="both")
        elif name == "loop":
            r = loop_case(*args)
        ok = True
    except AssertionError as err:
        ok, r = False, f"FAIL {str(err)[:300]}"
    return name, args, ok, r, time.time() - t0


if __name__ == "__main__":
    import multiprocessing
    import time
    what = sys.argv[1] if len(sys.argv) > 1 else "quick"
    t0 = time.time()
    if what == "quick":
        print(reader_case("25", 1.0, nframes=3))
    else:
        cases = sweep_cases(what)
        cases.sort(key=lambda c: c[0] != "speed" or c[1][1] > 0.15)  # the slowest first
        with multiprocessing.Pool(int(os.environ.get("JOBS", "12"))) as pool:
            for name, args, ok, r, sec in pool.imap_unordered(run_one, cases):
                verdict = ("LIMIT-OK" if ok else "LIMIT-NO") if name.startswith("limit") else "PASS" if ok else "FAIL"
                print(f"{verdict} {name} {args} {sec:.0f}s {r}", flush=True)
    print(f"{time.time() - t0:.0f} s")
