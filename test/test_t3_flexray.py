# SPDX-FileCopyrightText: © 2026 Prajesh-47
# SPDX-License-Identifier: Apache-2.0
#
# Blind trial 3, primary 3: FlexRay at 2.5 Mbit/s, channel A (lab/trial3/picks.md, lab/trial3/flexray.md).
# Firmware only: no RTL, ISA or assembler change. Every model here (encoder, the spec's decoder, the two coldstart
# nodes, the cluster schedule and the checkers) is written from the FlexRay Protocol Specification, not from the
# firmware. The text read for this trial is v2.1 Rev A (15 Dec 2005), the newest public one found; picks.md cites
# v3.0.1, which isn't publicly downloadable. Sections are cited next to each constant. Where v3.0.1 is known to
# differ, it says so.
#
# Golden-model bench (ModelBench) for iteration, RTL (RtlBench) under cocotb:
#   cd test && make -B COCOTB_TEST_MODULES=test_t3_flexray
#   cd test && ../.venv/bin/python test_t3_flexray.py      # the same scenarios on the golden model

import os
import random
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_stress_wild import (HAVE_COCOTB, Host, ModelBench, RtlBench, cocotb_test, run_model,  # noqa: E402
                              assemble)

FW = os.path.join(HERE, "..", "model", "firmware")

# ------------------------------------------------------------------ physical layer and coding constants
CYCLE_NS = 20                # 50 MHz engine clock
BIT_NS = 400                 # gdBit at 2.5 Mbit/s (B.2, v2.1 Rev A Appendix B: gdBit = cSamplesPerBit *
                             # gdSampleClockPeriod = 8 * 50 ns)
BIT = BIT_NS // CYCLE_NS     # 20 cycles
SAMPLE_NS = 50               # gdSampleClockPeriod at 2.5 Mbit/s
SAMPLES_PER_BIT = 8          # cSamplesPerBit (A.1)
VOTING_SAMPLES = 5           # cVotingSamples (A.1): majority of the last 5 samples (3.2.2)
STROBE_OFFSET = 5            # cStrobeOffset (A.1): strobe when the sample counter is 5 (3.2.3)
IDLE_DELIMITER = 11          # cChannelIdleDelimiter (A.1): 11 strobed HIGH bits are channel idle (3.2.4)
HCRC_POLY, HCRC_INIT = 0x385, 0x01A          # 4.2.8, 4.5.2: 11 bits
FCRC_POLY, FCRC_INIT_A = 0x5D6DCB, 0xFEDCBA  # 4.4, 4.5.3: 24 bits, channel A
FCRC_INIT_B = 0xABCDEF


def crc(bits, size, poly, init):
    """4.5.1: shift left, feedback = next bit XOR the register's top bit, no final XOR."""
    reg, top, mask = init, 1 << (size - 1), (1 << size) - 1
    for b in bits:
        fb = b ^ (1 if reg & top else 0)
        reg = (reg << 1) & mask
        if fb:
            reg ^= poly
    return reg


def bits_of(value, n):
    return [(value >> (n - 1 - k)) & 1 for k in range(n)]


def header_crc(sync, startup, fid, length):
    """4.2.8: over the sync bit, startup bit, frame ID and payload length, in that order, MSB first."""
    return crc([sync, startup] + bits_of(fid, 11) + bits_of(length, 7), 11, HCRC_POLY, HCRC_INIT)


def frame_bytes(fid, cycle, payload, sync=0, startup=0, null=1, ppi=0, reserved=0, length=None, hcrc=None,
                fcrc_init=FCRC_INIT_A, fcrc_xor=0, hcrc_xor=0):
    """Header (4.2), payload (4.3) and frame CRC (4.4) as bytes. null=1 means "not a null frame" (4.2.3). length
    and hcrc override the header's fields; *_xor corrupt the CRCs."""
    assert len(payload) % 2 == 0 and len(payload) <= 254
    length = len(payload) // 2 if length is None else length
    if hcrc is None:
        hcrc = header_crc(sync, startup, fid, length)
    hcrc ^= hcrc_xor
    hbits = [reserved, ppi, null, sync, startup] + bits_of(fid, 11) + bits_of(length, 7) + bits_of(hcrc, 11) + \
        bits_of(cycle, 6)
    head = [int("".join(map(str, hbits[8 * k:8 * k + 8])), 2) for k in range(5)]
    body = head + list(payload)
    fcrc = crc([b for byte in body for b in bits_of(byte, 8)], 24, FCRC_POLY, fcrc_init) ^ fcrc_xor
    return body + [fcrc >> 16, (fcrc >> 8) & 0xFF, fcrc & 0xFF]


def frame_bitstream(data, tss=5, fes=True):
    """3.2.1.1: TSS (LOW for gdTSSTransmitter bits), FSS (one HIGH), each byte as BSS (HIGH, LOW) and 8 bits MSB
    first, then FES (LOW, HIGH). Static segment: nothing after the FES."""
    bits = [0] * tss + [1]
    for byte in data:
        bits += [1, 0] + bits_of(byte, 8)
    if fes:
        bits += [0, 1]
    return bits


class Wave:
    """A line's level as edges [(time in ns, level)], HIGH before the first. Idle is HIGH (the bus driver's RxD is
    HIGH when the bus is idle, TJA1080A data sheet)."""

    def __init__(self):
        self.edges, self.glitches = [], []

    def add_bits(self, t0, bits, bit_ns=BIT_NS, rise=0.0, fall=0.0):
        """Bits from t0 (ns), each bit_ns long. rise/fall delay rising/falling edges (asymmetric delay, 3.2.7)."""
        level = self.level_after()
        for k, b in enumerate(bits + [1]):
            if b != level:
                t = t0 + k * bit_ns + (rise if b else fall)
                self.edges.append((t, b))
                level = b
        return t0 + len(bits) * bit_ns

    def level_after(self):
        return self.edges[-1][1] if self.edges else 1

    def glitch(self, t, width):
        """Invert the line from t for width ns, whatever the edges underneath do (an XOR overlay)."""
        self.glitches.append((t, t + width))

    def resolved(self):
        """Edges with the glitches applied."""
        base = sorted(self.edges)
        times = sorted(set([te for te, _ in base] + [x for g in self.glitches for x in g]))
        out, last = [], 1
        for te in times:
            lv = self.base_at(base, te) ^ any(a <= te < b for a, b in self.glitches)
            if lv != last:
                out.append((te, lv))
                last = lv
        return out

    @staticmethod
    def base_at(base, t):
        level = 1
        for te, lv in base:
            if te > t:
                break
            level = lv
        return level

    def at(self, t):
        level = 1
        for te, lv in self.resolved():
            if te > t:
                break
            level = lv
        return level

    def compile(self):
        """Edge times in cycles (a cycle sees the level at its start) for the device model."""
        out, level = [], 1
        for te, lv in self.resolved():
            c = int(-(-te // CYCLE_NS))  # first cycle starting at or after the edge
            if out and out[-1][0] == c:
                out[-1] = (c, lv)
            elif lv != (out[-1][1] if out else 1):
                out.append((c, lv))
        # collapse runs that came back to the previous level within one cycle
        clean, level = [], 1
        for c, lv in out:
            if lv != level:
                clean.append((c, lv))
                level = lv
        return clean


# ------------------------------------------------------------------ the spec's decoder, as a reference
class SpecDecoder:
    """FlexRay CSP v2.1 Rev A: sampling and majority voting (3.2.2), bit clock alignment and strobing (3.2.3,
    Figure 3-35), channel idle (3.2.4), frame decoding (3.2.6.1, Figures 3-24 to 3-34). Samples the wave every 50 ns
    from `phase`. Returns frames as (secondary TRP time in ns, bytes, status), status "ok" or the decoding error.
    It aborts at the first wrong bit, as the spec does, and checks both CRCs and the byte count from the length."""

    def __init__(self, tss_max=15, fcrc_init=FCRC_INIT_A):
        self.tss_max, self.fcrc_init = tss_max, fcrc_init

    def strobes(self, wave, t_end, phase=0.0):
        """(time, bit) at each strobe, with the edge-detection rule of Figure 3-35 driven by the decoder."""
        window = [1] * VOTING_SAMPLES
        counter, voted, prev = 1, 1, 1
        self.enable = True
        edges = wave.resolved()
        k, level, t = 0, 1, phase
        while t < t_end:
            while k < len(edges) and edges[k][0] <= t:
                level = edges[k][1]
                k += 1
            window = window[1:] + [level]
            voted = 1 if sum(window) * 2 > VOTING_SAMPLES else 0
            if self.enable and prev == 1 and voted == 0:
                self.enable = False
                counter = 2   # 3.2.3: set to two "for the next sample", so the edge sample counts as 1
                edge_sample = True
            else:
                edge_sample = False
            prev = voted
            if not edge_sample:
                if counter == STROBE_OFFSET:
                    yield t, voted
                counter += 1
                if counter > SAMPLES_PER_BIT:
                    counter = 1
            t += SAMPLE_NS

    def decode(self, wave, t_end, phase=0.0):
        frames = []
        gen = self.strobes(wave, t_end, phase)
        state, ones = "idle", 0

        def nxt():
            t, b = next(gen)
            return t, b

        try:
            while True:
                # channel idle: 11 strobed HIGH in a row (3.2.4); edge detection is enabled while idle
                self.enable = True
                ones = 0
                while ones < IDLE_DELIMITER:
                    t, b = nxt()
                    ones = ones + 1 if b else 0
                    if b:
                        self.enable = True
                # CE start: the first strobed LOW (3.2.6.1). TSS: 1 to gdTSSTransmitter + 1 LOW (Figure 3-26)
                while True:
                    t, b = nxt()
                    if b:
                        self.enable = True
                    else:
                        break
                low = 1
                while True:
                    t, b = nxt()
                    if b:
                        break
                    low += 1
                if low > self.tss_max + 1:
                    frames.append((t, [], "tss"))
                    continue
                # FSS_BSS (Figure 3-28): up to 3 HIGH, then the LOW whose strobe is the secondary TRP. Edge
                # detection is on after each HIGH strobe outside a byte (3.2.3)
                self.enable = True
                highs, err = 1, False
                while True:
                    t, b = nxt()
                    if b:
                        highs += 1
                        self.enable = True
                        if highs > 3:
                            err = True
                            break
                    else:
                        break
                if err:
                    frames.append((t, [], "fss"))
                    continue
                trp = t
                data, status = [], "ok"
                n_expected = None
                while True:
                    # byte (Figure 3-30): 8 bits, edge detection off
                    self.enable = False
                    byte = 0
                    for _ in range(8):
                        t, b = nxt()
                        byte = byte << 1 | b
                    data.append(byte)
                    if len(data) == 5:
                        h = [bt for x in data for bt in bits_of(x, 8)]
                        if crc(h[3:34], 11, HCRC_POLY, HCRC_INIT) != 0:
                            status = "hcrc"
                            break
                        n_expected = 5 + 2 * (data[2] >> 1) + 3
                    if n_expected is not None and len(data) == n_expected:
                        # FES (Figure 3-32): LOW then HIGH
                        t, b = nxt()
                        if b:
                            status = "fes"
                            break
                        t, b = nxt()
                        if not b:
                            status = "fes"
                        elif crc([bt for x in data for bt in bits_of(x, 8)], 24, FCRC_POLY, self.fcrc_init):
                            status = "fcrc"
                        break
                    # BSS (Figure 3-31): HIGH, then (edge detection on) LOW
                    t, b = nxt()
                    if not b:
                        status = "bss"
                        break
                    self.enable = True
                    t, b = nxt()
                    if b:
                        status = "bss"
                        break
                frames.append((trp, data, status))
        except StopIteration:
            return frames


# ------------------------------------------------------------------ the line, as a device on the bench
class RxLine:
    """Drives RxD (L0) from compiled edges [(cycle, level)]. Ignores the chip's outputs."""

    def __init__(self, edges, line=0):
        self.edges, self.line, self.k, self.level = edges, line, 0, 1

    def step(self, t, out, oe):
        while self.k < len(self.edges) and self.edges[self.k][0] <= t:
            self.level = self.edges[self.k][1]
            self.k += 1
        return 0xFF & ~(1 << self.line) | (self.level << self.line)

    def wake(self, t):
        return self.edges[self.k][0] if self.k < len(self.edges) else None


def firmware_text(*names):
    out = []
    for name in names:
        with open(os.path.join(FW, name), encoding="utf-8") as f:
            out.append(f.read())
    return "\n".join(out)


def monitor_program():
    return assemble(firmware_text("trial3_flexray_rx.s", "trial3_flexray_mon.s"))


MON_SETUP = dict(nctx=2, push=0b01, pull=0b0100)  # ctx0 pushes to link 0; ctx1 pulls link 0, pushes to the host


def monitor_expect(data, coding=0, flags=0):
    return [0x0300] + [0x0200 | b for b in data] + [0x0100 | coding << 6 | flags]


def parse_monitor(words):
    """Host side: words to frames [(bytes, status)]. A TSS/FSS error is ([], status) with no start word."""
    frames, cur = [], None
    for w in words:
        if w == 0x0300:
            cur = []
        elif w >> 8 == 2 and cur is not None:
            cur.append(w & 0xFF)
        elif w >> 8 == 1:
            frames.append((cur or [], w & 0xFF))
            cur = None
        else:
            raise AssertionError(f"unexpected word {w:#06x}")
    return frames


def describe(data):
    """Frame ID, cycle count, flags, payload from bytes (the monitor's report, 4.2)."""
    h = [b for x in data[:5] for b in bits_of(x, 8)]
    if len(h) < 40:
        return None
    num = lambda bs: int("".join(map(str, bs)), 2)  # noqa: E731
    return dict(reserved=h[0], ppi=h[1], null=h[2], sync=h[3], startup=h[4], fid=num(h[5:16]), length=num(h[16:23]),
                hcrc=num(h[23:34]), cycle=num(h[34:40]), payload=data[5:-3])


async def monitor_session(bench, n_frames, budget):
    host = Host(bench)
    end = bench.now() + budget
    while bench.now() < end:
        before = len(host.got)
        await host.exchange()
        if sum(1 for w in host.got if w >> 8 == 1) >= n_frames:
            break
        if len(host.got) == before:
            await bench.wait(200)
    return host.got


def schedule(frames, start_ns=8000, gap_bits=16, **kw):
    """Frames back to back on one wave: each item is (bytes, bitstream kwargs, wave kwargs)."""
    wave, t = Wave(), start_ns
    for data, bkw, wkw in frames:
        t = wave.add_bits(t, frame_bitstream(data, **bkw), **wkw) + gap_bits * BIT_NS
    return wave, t


def run_monitor(frames, on, n=None, **kw):
    wave, t_end = schedule(frames, **kw)
    return run_wave(wave, t_end, on, n if n is not None else len(frames))


def run_wave(wave, t_end, on, n):
    edges = wave.compile()
    prog = monitor_program()
    budget = t_end // CYCLE_NS + 4000
    return on(prog, RxLine(edges), lambda b: monitor_session(b, n, budget), **MON_SETUP)


async def rtl_on(dut, prog, device, scenario, quad=True, **setup):
    """On RTL. The host runs in quad mode (host register 23): the monitor sends a word per byte, one every 4 us,
    and single-lane XFER at this bench's SCK = core/10 needs 3.8 us a word, too close to keep up."""
    import test as host_lib
    from test import reset, write_reg
    await reset(dut)
    bench = await RtlBench(dut, device).setup(prog, **setup)
    if quad:
        host_lib.QUAD = False
        await write_reg(dut, 23, 1)
        host_lib.QUAD = True
    try:
        return await scenario(bench)
    finally:
        if quad:
            await write_reg(dut, 23, 0)
            host_lib.QUAD = False
        await bench.close()


def model_on(prog, device, scenario, **setup):
    return run_model(scenario(ModelBench(prog, device, **setup)))


# ------------------------------------------------------------------ scenarios (each runs on the model and RTL)
def frame_set_basic():
    return [frame_bytes(1, 0, [0x11, 0x22, 0x33, 0x44], sync=1, startup=1),
            frame_bytes(7, 63, []),
            frame_bytes(0x7FF, 21, list(range(16)), ppi=1, reserved=1, null=0)]


def check_basic(words):
    frames = parse_monitor(words)
    want = frame_set_basic()
    assert [f[0] for f in frames] == want, frames
    assert all(f[1] == 0 for f in frames), frames
    d = describe(frames[0][0])
    assert (d["fid"], d["cycle"], d["sync"], d["startup"], d["payload"]) == (1, 0, 1, 1, [0x11, 0x22, 0x33, 0x44])


def payload_for(n, seed=0):
    rnd = random.Random(seed * 1000 + n)
    return [rnd.randrange(256) for _ in range(n)]


def lengths_frames(lengths):
    return [frame_bytes(1 + n // 2, n // 2 % 64, payload_for(n), sync=int(n % 3 == 0), startup=int(n % 6 == 0),
                        null=int(n % 5 != 0), ppi=int(n % 7 == 0), reserved=int(n % 11 == 0)) for n in lengths]


def check_lengths(words, lengths):
    got = parse_monitor(words)
    want = lengths_frames(lengths)
    assert len(got) == len(want), (len(got), len(want))
    for (data, st), w, n in zip(got, want, lengths):
        assert st == 0 and data == w, (n, hex(st), len(data))
        d = describe(data)
        assert d["payload"] == w[5:-3] and d["length"] == n // 2 and d["cycle"] == n // 2 % 64


def mutate(data, tss=5, flips=()):
    """The bitstream with chosen bits inverted. Positions: ("bss1"|"bss2", byte k) or ("fes1"|"fes2",)."""
    bits = frame_bitstream(data, tss=tss)
    for f in flips:
        if f[0] in ("bss1", "bss2"):
            i = tss + 1 + 10 * f[1] + (0 if f[0] == "bss1" else 1)
        else:
            i = len(bits) - (2 if f[0] == "fes1" else 1)
        bits[i] ^= 1
    return bits


PAY = [0xA5, 0x5A, 0x00, 0xFF, 0x0F, 0xF0]


def error_cases():
    """(name, bitstream, check(frames)), every kind the examiner injects, one at a time."""
    ok = frame_bytes(5, 2, PAY)
    hc = frame_bytes(5, 2, PAY, hcrc_xor=0x400)
    fc = frame_bytes(5, 2, PAY, fcrc_xor=0x000100)
    ln = frame_bytes(5, 2, PAY, length=2)            # 6 bytes of payload, length says 4
    ln2 = frame_bytes(5, 2, PAY, length=4)           # says 8
    return [
        ("clean", frame_bitstream(ok), [(ok, 0x00)]),
        ("header CRC", frame_bitstream(hc), [(hc, 0x10)]),
        ("frame CRC", frame_bitstream(fc), [(fc, 0x20)]),
        ("length long", frame_bitstream(ln), [(ln, 0x04)]),
        ("length short", frame_bitstream(ln2), [(ln2, 0x04)]),
        ("BSS 2nd bit HIGH", mutate(ok, flips=[("bss2", 7)]), [(ok[:7], 0x40 | 0x20 | 0x04)]),
        ("BSS 1st bit LOW", mutate(ok, flips=[("bss1", 7)]), [(ok[:7], 0x80 | 0x20 | 0x04)]),
        ("FES 1st bit HIGH", mutate(ok, flips=[("fes1",)]), [(ok, 0x40)]),
        ("FES 2nd bit LOW", mutate(ok, flips=[("fes2",)]), [(ok, 0x80)]),
        ("TSS 3 bits", frame_bitstream(ok, tss=3), [(ok, 0x00)]),
        ("TSS 15 bits", frame_bitstream(ok, tss=15), [(ok, 0x00)]),
        ("TSS 16 bits (gdTSSTransmitter + 1)", frame_bitstream(ok, tss=16), [(ok, 0x00)]),
        ("TSS 17 bits, too long", frame_bitstream(ok, tss=17), [([], 0xC0)]),
        ("BSS 2nd bit HIGH in the header", mutate(ok, flips=[("bss2", 1)]), [(ok[:1], 0x40 | 0x20 | 0x10 | 0x0C)]),
    ]


def errors_wave():
    wave, t, want = Wave(), 8000, []
    for name, bits, exp in error_cases():
        t = wave.add_bits(t, bits) + 16 * BIT_NS
        want += [(name,) + e for e in exp]
    return wave, t, want


def check_errors(words, want):
    got = parse_monitor(words)
    assert len(got) == len(want), (got, want)
    for (data, st), (name, wdata, wst) in zip(got, want):
        assert (data, st) == (wdata, wst), (name, data, hex(st), wdata, hex(wst))


PHASES = (0, 7, 14, 21, 29, 36, 43)   # sample-clock phases (ns) the spec decoder is run at


def spec_results(wave, t_end):
    """For each frame start, the spec decoder's (bytes, status) at every phase."""
    runs = [SpecDecoder().decode(wave, t_end, ph) for ph in PHASES]
    return runs


def glitch_wave(seed, n_frames=12, width=(10, 50), per_bit=0.25):
    """Frames with glitches: at most one per bit cell, `width` ns, anywhere in the cell (3.2.7's tolerance is
    one glitch of up to one sample period, 50 ns, per bit cell)."""
    rnd = random.Random(seed)
    wave, t, frames = Wave(), 8000, []
    for k in range(n_frames):
        data = frame_bytes(rnd.randrange(1, 2048), rnd.randrange(64), [rnd.randrange(256) for _ in range(2 * rnd.randrange(1, 9))])
        bits = frame_bitstream(data)
        t1 = wave.add_bits(t, bits)
        for b in range(len(bits) + 1):
            if rnd.random() < per_bit:
                w = rnd.uniform(*width)
                wave.glitch(t + b * BIT_NS + rnd.uniform(0, BIT_NS - w), w)
        frames.append(data)
        t = t1 + 16 * BIT_NS
    return wave, t, frames


def asym_wave(delays):
    """One frame per (rise, fall) delay pair: rising edges late by `rise` ns, falling by `fall` (negative: early).
    3.2.7: asymmetric delays move edges; the spec copes while they don't change the majority at the strobe."""
    wave, t, frames = Wave(), 8000, []
    for k, (r, f) in enumerate(delays):
        data = frame_bytes(1 + k, k % 64, [0x55, 0xAA, 0x0F, 0xF0, 0x00, 0xFF, 0x81, 0x7E])
        t = wave.add_bits(t, frame_bitstream(data), rise=r, fall=f) + 16 * BIT_NS
        frames.append(data)
    return wave, t, frames


def compare_with_spec(words, wave, t_end, frames):
    """Per frame: did the spec decoder (every phase) and the firmware decode it, with the right bytes?
    Returns rows (spec_ok_all, spec_ok_any, fw_ok). The firmware's frames are matched to the sent ones in order;
    a frame the firmware lost entirely counts as not decoded."""
    fw = parse_monitor(words)
    fw_ok = {}
    for data, st in fw:
        for k, f in enumerate(frames):
            if data == f and st == 0 and k not in fw_ok:
                fw_ok[k] = True
                break
    runs = spec_results(wave, t_end)
    rows = []
    for k, f in enumerate(frames):
        per = [any(d == f and s == "ok" for _, d, s in run) for run in runs]
        rows.append((all(per), any(per), fw_ok.get(k, False)))
    return rows


@cocotb_test()
async def test_monitor_first_frames(dut):
    """Three frames (a startup/sync frame, an empty one with the top cycle count, one with every header flag and
    16 bytes) decode with every byte and both CRCs right."""
    async def on(prog, device, scenario, **setup):
        return await rtl_on(dut, prog, device, scenario, **setup)
    check_basic(await run_monitor_async([(f, {}, {}) for f in frame_set_basic()], on))


async def run_monitor_async(frames, on, n=None, **kw):
    wave, t_end = schedule(frames, **kw)
    edges = wave.compile()
    budget = t_end // CYCLE_NS + 4000
    n = n if n is not None else len(frames)
    return await on(monitor_program(), RxLine(edges), lambda b: monitor_session(b, n, budget), **MON_SETUP)


def model_errors():
    wave, t_end, want = errors_wave()
    check_errors(run_wave(wave, t_end, model_on, len(want)), want)


def model_lengths(lengths, **kw):
    check_lengths(run_monitor([(f, {}, kw) for f in lengths_frames(lengths)], model_on), lengths)


CLOCK_DEV = 0.0015   # cClockDeviationMax (A.1, v2.1 Rev A: 0.0015), the most a node's clock may be off


def deviation_frames():
    big = frame_bytes(0x155, 33, payload_for(254, 3))
    return [(big, {}, dict(bit_ns=BIT_NS * (1 + CLOCK_DEV))), (big, {}, dict(bit_ns=BIT_NS * (1 - CLOCK_DEV))),
            (big, {}, dict(bit_ns=BIT_NS * (1 + 2 * CLOCK_DEV))), (big, {}, dict(bit_ns=BIT_NS * (1 - 2 * CLOCK_DEV)))]


def check_deviation(words):
    got = parse_monitor(words)
    big = deviation_frames()[0][0]
    assert got == [(big, 0)] * 4, [(len(d), hex(st)) for d, st in got]


def check_spec_superset(rows, what):
    """Every frame the spec's decoder decodes at every sample phase, the firmware decodes."""
    bad = [k for k, r in enumerate(rows) if r[0] and not r[2]]
    assert not bad, (what, bad, rows)


SWEEP = list(range(-200, 201, 20))


def asym_delays():
    return [(d, 0) for d in SWEEP] + [(0, d) for d in SWEEP]


RTL_LENGTHS = [0, 2, 4, 6, 8, 16, 32, 62, 64, 126, 128, 200, 250, 252, 254]


async def rtl_monitor(dut, wave, t_end, n):
    async def on(prog, device, scenario, **setup):
        return await rtl_on(dut, prog, device, scenario, **setup)
    budget = t_end // CYCLE_NS + 4000
    return await on(monitor_program(), RxLine(wave.compile()), lambda b: monitor_session(b, n, budget), **MON_SETUP)


@cocotb_test()
async def test_monitor_error_injection(dut):
    """Each injected error flagged on its own: header CRC, frame CRC, length long and short, BSS and FES coding
    errors in either bit, a coding error inside the header, TSS of 3, 15 and 16 bits accepted and 17 rejected."""
    wave, t_end, want = errors_wave()
    check_errors(await rtl_monitor(dut, wave, t_end, len(want)), want)


@cocotb_test()
async def test_monitor_payload_lengths(dut):
    """Payload lengths from 0 to 254 bytes, with every header flag varied: 15 lengths here, or all 128 with
    FLEXRAY_ALL_LENGTHS=1 (about 25 minutes; the golden model runs all 128 in `python test_t3_flexray.py`)."""
    lengths = range(0, 255, 2) if os.environ.get("FLEXRAY_ALL_LENGTHS") else RTL_LENGTHS
    wave, t_end = schedule([(f, {}, {}) for f in lengths_frames(lengths)])
    check_lengths(await rtl_monitor(dut, wave, t_end, len(lengths)), lengths)


@cocotb_test()
async def test_monitor_clock_deviation(dut):
    """254-byte frames from a sender whose clock is off by cClockDeviationMax (0.15%) either way, and by twice that."""
    wave, t_end = schedule(deviation_frames())
    check_deviation(await rtl_monitor(dut, wave, t_end, 4))


@cocotb_test()
async def test_monitor_glitches_like_the_spec_decoder(dut):
    """Random frames with glitches of 10-50 ns (at most one per bit cell, 3.2.7's tolerance) at a quarter of the
    bit cells: every frame the spec's decoder (8 samples a bit, 5-sample vote, strobe at 5) decodes at all 7
    sample phases, the firmware decodes too, with the same bytes."""
    wave, t_end, frames = glitch_wave(0)
    rows = compare_with_spec(await rtl_monitor(dut, wave, t_end, len(frames)), wave, t_end, frames)
    check_spec_superset(rows, "glitch")
    assert sum(r[0] for r in rows) == len(frames)


@cocotb_test()
async def test_monitor_asymmetric_delay_like_the_spec_decoder(dut):
    """Rising or falling edges moved -200 to +200 ns in 20 ns steps (3.2.7 asymmetric delay): the firmware decodes
    every frame the spec's decoder decodes at all phases. Margins are printed for the report."""
    delays = asym_delays()
    wave, t_end, frames = asym_wave(delays)
    rows = compare_with_spec(await rtl_monitor(dut, wave, t_end, len(frames)), wave, t_end, frames)
    for (r, f), row in zip(delays, rows):
        dut._log.info(f"asym rise {r:+4d} fall {f:+4d}: spec all phases {row[0]}, some phase {row[1]}, fw {row[2]}")
    check_spec_superset(rows, "asym")


# ------------------------------------------------------------------ the cluster: two coldstart nodes and the schedule
# The examiner supplies a cluster configuration; this one is defined here and in flexray.md (all within the
# ranges of CSP v2.1 Rev A Appendix B):
MT_NS = 1000                 # gdMacrotick: 1 us
SLOT_MT = 64                 # gdStaticSlot
AP_MT = 3                    # gdActionPointOffset
N_STATIC = 4                 # gNumberOfStaticSlots; no dynamic segment, no symbol window
NIT_MT = 64                  # gdNIT
CYCLE_MT = N_STATIC * SLOT_MT + NIT_MT   # gMacroPerCycle = 320: a 320 us cycle
PAYLOAD_WORDS = 2            # gPayloadLengthStatic: 4 bytes
TSS_BITS = 5                 # gdTSSTransmitter
OFFSET_OUT_NS = 3000         # pOffsetCorrectionOut (limit), local ns
RATE_OUT_NS = 600            # pRateCorrectionOut
FID_A, FID_B, FID_DUT = 1, 2, 3
DUT_PAYLOAD = [0x12, 0x34, 0x56, 0x78]
SLOT_NS, AP_NS, CYCLE_NS_ = SLOT_MT * MT_NS, AP_MT * MT_NS, CYCLE_MT * MT_NS


def ftm(values):
    """8.6.1: sort, drop the k largest and k smallest (k from Table 8-1), average the extremes, truncate to zero."""
    v = sorted(values)
    k = 0 if len(v) <= 2 else 1 if len(v) <= 7 else 2
    v = v[k:len(v) - k]
    s = v[0] + v[-1]
    return int(s / 2)


def static_header(fid, sync, startup):
    """Header bytes 0-4 of a static frame (cycle 0): byte 4's cycle bits are filled per cycle."""
    return frame_bytes(fid, 0, [0] * 2 * PAYLOAD_WORDS, sync=sync, startup=startup)[:5]


def decoding_correction():
    """pDecodingCorrection (B.4): from the start of the TSS (the action point) to the secondary TRP, as this
    bench's spec decoder sees an ideal frame, averaged over sample phases."""
    data = frame_bytes(1, 0, [0] * 4, sync=1, startup=1)
    vals = []
    for ph in PHASES:
        w = Wave()
        w.add_bits(10000, frame_bitstream(data, tss=TSS_BITS))
        (trp, d, st), = SpecDecoder().decode(w, 10000 + 200 * BIT_NS, ph)
        vals.append(trp - 10000)
    return sum(vals) / len(vals)


DEC_CORR = None


class Coldstart:
    """A coldstart node already in normal operation (CSP 7.2, 8): it sends its sync+startup frame in its slot at
    the action point, measures the other sync node's frames (8.5), and corrects offset (odd cycles, in the NIT)
    and rate (per double cycle) with the FTM, its own deviation counting as 0 (8.5.2). Its oscillator is off by
    `ppm`; times here are global ns."""

    def __init__(self, name, fid, ppm, start_ns, phase, silent=False):
        self.name, self.fid, self.k, self.phase, self.silent = name, fid, 1 + ppm * 1e-6, phase, silent
        self.starts = [start_ns]       # global start of each cycle
        self.lens = []                 # local length of each cycle
        self.rate = 0.0                # vRateCorrection, local ns per cycle
        self.offset = 0.0
        self.dev = {}                  # (cycle, slot) -> deviation (local ns) of a sync frame
        self.dut = []                  # per cycle: what this node saw in slot 3
        self.errors = []

    def macro(self, n):
        """Global ns per local macrotick in cycle n (rate correction spread over the cycle)."""
        return (CYCLE_NS_ + self.rate) / CYCLE_MT / self.k

    def slot_start(self, n, slot):
        return self.starts[n] + (slot - 1) * SLOT_MT * self.macro(n)

    def ap(self, n, slot):
        return self.slot_start(n, slot) + AP_MT * self.macro(n)

    def frame(self, n, cycle0):
        payload = [self.fid * 16 + (n % 16), 0x5A, (n * 7) & 0xFF, 0xC3]
        return frame_bytes(self.fid, (cycle0 + n) % 64, payload, sync=1, startup=1)

    def tx_edges(self, n, cycle0):
        if self.silent:
            return []
        w = Wave()
        w.add_bits(self.ap(n, self.fid), frame_bitstream(self.frame(n, cycle0), tss=TSS_BITS), bit_ns=BIT_NS / self.k)
        return w.edges

    def end_cycle(self, n, frames, other):
        """Cycle n's static segment is over: measure, correct, and fix cycle n+1's start. frames: the spec
        decoder's output over this node's cycle n, with the bus edges for slot checks."""
        for slot in (other.fid,):
            hits = [f for f in frames if self.slot_start(n, slot) <= f[0] < self.slot_start(n, slot + 1)]
            for trp, data, st in hits:
                d = describe(data)
                if st == "ok" and d and d["sync"] and d["fid"] == slot:
                    self.dev[(n, slot)] = (trp - DEC_CORR - self.ap(n, slot)) * self.k
        # offset (8.6.2): every cycle's values, applied at the end of odd cycles; rate (8.6.3): odd cycles
        cyc_odd = (n + self.cycle0) % 2 == 1
        length = CYCLE_NS_ + self.rate
        if cyc_odd:
            devs = [0.0] + [self.dev[(n, other.fid)]] if (n, other.fid) in self.dev else [0.0]
            self.offset = max(-OFFSET_OUT_NS, min(OFFSET_OUT_NS, ftm(devs)))
            pairs = [0.0]
            if (n, other.fid) in self.dev and (n - 1, other.fid) in self.dev:
                pairs.append(self.dev[(n, other.fid)] - self.dev[(n - 1, other.fid)])
            self.rate = max(-RATE_OUT_NS, min(RATE_OUT_NS, self.rate + ftm(pairs)))
            length += self.offset
        self.lens.append(length)
        self.starts.append(self.starts[n] + length / self.k)

    def check_dut(self, n, frames, bus_edges, cycle0):
        """The DUT's frame in slot 3: decoded right (header, payload, both CRCs, coding), the right cycle count,
        and entirely inside the slot: CE start after the slot start, channel idle (FES + 11 bits) before its end.
        Records the action-point deviation (local ns) like a sync frame's."""
        s3, s4 = self.slot_start(n, 3), self.slot_start(n, 4)
        hits = [f for f in frames if s3 - 2 * SLOT_NS < f[0] < s4 + SLOT_NS and describe(f[1]) and
                describe(f[1])["fid"] == FID_DUT]
        rec = dict(cycle=(cycle0 + n) % 64, seen=bool(hits))
        if hits:
            trp, data, st = hits[0]
            want = frame_bytes(FID_DUT, (cycle0 + n) % 64, DUT_PAYLOAD)
            lows = [t for t, lv in bus_edges if lv == 0 and trp - (TSS_BITS + 4) * BIT_NS < t < trp]
            ce_start = lows[0] if lows else None
            frame_end = ce_start + (TSS_BITS + 1 + 10 * len(want) + 2) * BIT_NS if ce_start else None
            rec.update(status=st, right=data == want, dev=(trp - DEC_CORR - self.ap(n, 3)) * self.k,
                       inside=ce_start is not None and ce_start >= s3 and frame_end + IDLE_DELIMITER * BIT_NS <= s4)
            if st != "ok" or data != want:
                self.errors.append((n, "content", st, data, want))
            if not rec["inside"]:
                self.errors.append((n, "slot boundary", ce_start, s3, s4))
        self.dut.append(rec)


class Cluster:
    """Bus = AND of every transmitter's TxD while its TxEN is LOW (idle HIGH). Two coldstart nodes, already
    synchronized and running, and the DUT on L1 (TxD) / L2 (TxEN, active LOW) with RxD on L0."""

    def __init__(self, ppm_a=120, ppm_b=-90, offset_b_ns=350, start_ns=20000, cycle0=58, dut_on=True, b_silent=False):
        global DEC_CORR
        if DEC_CORR is None:
            DEC_CORR = decoding_correction()
        self.cycle0 = cycle0
        self.a = Coldstart("A", FID_A, ppm_a, start_ns, 13)
        self.b = Coldstart("B", FID_B, ppm_b, start_ns + offset_b_ns, 31, silent=b_silent)
        for x in (self.a, self.b):
            x.cycle0 = cycle0
        self.tx = {"A": [], "B": []}
        self.n = 0                      # next cycle to process
        self.dut_edges = []             # the DUT's contribution to the bus, global ns
        self.dut_level, self.dut_on = 1, dut_on
        self.ptr = {"A": 0, "B": 0}
        self.level = {"A": 1, "B": 1}
        self.dut_tx_windows = []
        for x in (self.a, self.b):
            self.tx[x.name] += x.tx_edges(0, cycle0)

    def process_due(self):
        n = self.n
        return max(x.slot_start(n, N_STATIC + 1) for x in (self.a, self.b)) + 2 * MT_NS

    def bus_edges(self, lo, hi):
        """The bus between lo and hi (ns)."""
        srcs = [[e for e in self.tx["A"] if lo - 1e5 < e[0] < hi], [e for e in self.tx["B"] if lo - 1e5 < e[0] < hi],
                [e for e in self.dut_edges if lo - 1e5 < e[0] < hi]]
        times = sorted(set(t for src in srcs for t, _ in src))
        out, last = [], 1
        for t in times:
            lv = 1
            for src in srcs:
                cur = 1
                for te, l in src:
                    if te > t:
                        break
                    cur = l
                lv &= cur
            if lv != last:
                out.append((t, lv))
                last = lv
        return out

    def process(self):
        n = self.n
        lo = min(x.starts[n] for x in (self.a, self.b)) - 5 * MT_NS
        hi = self.process_due()
        edges = self.bus_edges(lo, hi)
        w = Wave()
        w.edges = [(lo, 1)] + edges if edges else []
        for x, other in ((self.a, self.b), (self.b, self.a)):
            frames = SpecDecoder(tss_max=TSS_BITS).decode(w, hi, x.phase)
            x.end_cycle(n, frames, other)
            x.check_dut(n, frames, edges, self.cycle0)
        self.n += 1
        for x in (self.a, self.b):
            self.tx[x.name] += x.tx_edges(self.n, self.cycle0)

    def level_of(self, name, g):
        edges, k = self.tx[name], self.ptr[name]
        while k < len(edges) and edges[k][0] <= g:
            self.level[name] = edges[k][1]
            k += 1
        self.ptr[name] = k
        return self.level[name]

    def step(self, t, out, oe):
        g = t * CYCLE_NS
        while g >= self.process_due():
            self.process()
        txd = (out >> 1) & 1 if (oe >> 1) & 1 else 1
        txen = (out >> 2) & 1 if (oe >> 2) & 1 else 1
        lv = txd if (txen == 0 and self.dut_on) else 1
        if lv != self.dut_level:
            self.dut_edges.append((g, lv))
            self.dut_level = lv
        if txen == 0:
            if not self.dut_tx_windows or self.dut_tx_windows[-1][1] is not None:
                self.dut_tx_windows.append([g, None])
        elif self.dut_tx_windows and self.dut_tx_windows[-1][1] is None:
            self.dut_tx_windows[-1][1] = g
        bus = self.level_of("A", g) & self.level_of("B", g) & lv
        return 0xFE | bus

    def wake(self, t):
        g = t * CYCLE_NS
        nxt = [self.process_due()]
        for name in ("A", "B"):
            k = self.ptr[name]
            while k < len(self.tx[name]) and self.tx[name][k][0] <= g:
                k += 1
            if k < len(self.tx[name]):
                nxt.append(self.tx[name][k][0])
        return int(-(-min(nxt) // CYCLE_NS))


def node_defines(**over):
    """The cluster configuration as the firmware's .equ values (the examiner's configuration)."""
    ha, hb, hd = static_header(FID_A, 1, 1), static_header(FID_B, 1, 1), static_header(FID_DUT, 0, 0)
    d = dict(SLOT=SLOT_MT * MT_NS // CYCLE_NS, TSSBITS=TSS_BITS, ODDMASK=0x0100, PAYB=2 * PAYLOAD_WORDS, COUNTDOWN=3,
             FID_A=FID_A, HA2=ha[2], HA3=ha[3], HA4H=ha[4] >> 6, FID_B=FID_B, HB_2=hb[2], HB_3=hb[3], HB_4H=hb[4] >> 6,
             HB0=hd[0], HB1=hd[1], HB2=hd[2], HB3=hd[3], HB4H=hd[4] & 0xC0,
             PAY0=DUT_PAYLOAD[0], PAY1=DUT_PAYLOAD[1], PAY2=DUT_PAYLOAD[2], PAY3=DUT_PAYLOAD[3])
    d.update(NODE_TIMING)
    d.update(over)
    return d


# Timing constants of this firmware on this chip, measured on the golden model (see flexray.md): the TPHASE value
# at integration (next tick = slot 2's start), the poll countdown of an on-time sync frame, the delay from slot 3's
# tick to the TSS, and the NIT's TPHASE value for no correction.
NODE_TIMING = dict(PH_INT=2884, V0=204, TXDLY=57, NITPH=3192)


def node_program(**over):
    return assemble(firmware_text("trial3_flexray_rx.s", "trial3_flexray_node.s"), node_defines(**over))


NODE_SETUP = dict(nctx=2, push=0b01, pull=0b0100)


async def node_session(bench, cluster, cycles):
    """Run until the coldstart nodes have finished `cycles` cycles (the cluster counts in the device's own
    time, which starts at START), draining the node's per-cycle report words."""
    host = Host(bench)
    while cluster.n < cycles:
        await host.exchange()
        await bench.wait(4000)
    return host.got


def node_report(cluster):
    rows = []
    for k in range(min(len(cluster.a.dut), len(cluster.b.dut))):
        a, b = cluster.a.dut[k], cluster.b.dut[k]
        rows.append((k, a["cycle"], a.get("seen"), a.get("status"), a.get("right"), a.get("inside"),
                     round(a.get("dev", 0)), round(b.get("dev", 0)),
                     round(cluster.a.starts[k] - cluster.b.starts[k])))
    return rows


AP_LIMIT_NS = AP_NS   # the DUT's frame must start within the action-point offset of its slot's start


def check_node(cl, words, cycles, joined_by=8):
    """What the coldstart nodes logged, and the DUT's pins: from the first cycle it transmits, it transmits in
    every cycle, every frame decodes right (header, payload, both CRCs, coding, cycle count) in both coldstart
    nodes, inside slot 3, with its action point within AP_LIMIT_NS of theirs; TxEN is never LOW outside slot 3.
    Returns the deviations seen, for the report."""
    assert not cl.a.errors and not cl.b.errors, (cl.a.errors[:3], cl.b.errors[:3])
    seen = [k for k, r in enumerate(cl.a.dut) if r.get("seen")]
    assert seen, "the DUT never transmitted"
    first = seen[0]
    assert first <= joined_by, f"joined only in cycle {first}"
    assert first >= 3, f"transmitted in cycle {first}, before two double cycles of consistency check"
    n = min(len(cl.a.dut), len(cl.b.dut))
    assert n >= cycles, n
    devs = []
    for k in range(first, n):
        for x in (cl.a, cl.b):
            r = x.dut[k]
            assert r.get("seen") and r["status"] == "ok" and r["right"] and r["inside"], (x.name, k, r)
            assert abs(r["dev"]) <= AP_LIMIT_NS, (x.name, k, r["dev"])
            devs.append(r["dev"])
    for g0, g1 in cl.dut_tx_windows:
        g1 = g1 if g1 is not None else g0
        ok = any(cl.a.slot_start(k, 3) - 2 * MT_NS <= g0 and g1 <= cl.a.slot_start(k, 4) for k in range(len(cl.a.starts) - 1))
        assert ok, ("TxEN LOW outside slot 3", g0, g1)
    return first, devs


@cocotb_test()
async def test_node_joins_and_transmits(dut):
    """A non-coldstart node joins a running two-node cluster (coldstart nodes A +120 ppm and B -90 ppm, 350 ns
    apart, cycle counter passing 63 -> 0), checks two double cycles of startup frames, then sends its frame in
    static slot 3 every cycle: decoded right by both coldstart nodes, inside the slot, at their action point."""
    cl = Cluster()

    async def on(prog, device, scenario, **setup):
        return await rtl_on(dut, prog, device, scenario, quad=False, **setup)
    words = await on(node_program(), cl, lambda b: node_session(b, cl, 12), **NODE_SETUP)
    first, devs = check_node(cl, words, 12)
    dut._log.info(f"joined: first frame in cycle {first}; action point deviation {min(devs):.0f} to {max(devs):.0f} ns")


@cocotb_test()
async def test_node_offset_correction_fast_cluster(dut):
    """The cluster runs 1400 ppm fast against the node (A +1500, B +1300 ppm; the spec allows 1500 each way):
    offset correction alone keeps the frame inside its slot and within the action-point offset."""
    cl = Cluster(ppm_a=1500, ppm_b=1300, offset_b_ns=0)

    async def on(prog, device, scenario, **setup):
        return await rtl_on(dut, prog, device, scenario, quad=False, **setup)
    words = await on(node_program(), cl, lambda b: node_session(b, cl, 12), **NODE_SETUP)
    first, devs = check_node(cl, words, 12)
    dut._log.info(f"fast cluster: action point deviation {min(devs):.0f} to {max(devs):.0f} ns")


@cocotb_test()
async def test_node_needs_both_coldstart_nodes(dut):
    """With coldstart node B silent, the node never finishes integrating and never transmits (CSP 7.2.1.2.2: a
    non-coldstart node needs startup frames from two nodes)."""
    cl = Cluster(b_silent=True)

    async def on(prog, device, scenario, **setup):
        return await rtl_on(dut, prog, device, scenario, quad=False, **setup)
    await on(node_program(), cl, lambda b: node_session(b, cl, 8), **NODE_SETUP)
    assert not cl.dut_tx_windows, cl.dut_tx_windows


def model_node(cycles, defines=None, **cluster):
    cl = Cluster(**cluster)
    words = run_model(node_session(ModelBench(node_program(**(defines or {})), cl, **NODE_SETUP), cl, cycles))
    return cl, words


if __name__ == "__main__":
    which = sys.argv[1:] or ["basic", "errors", "deviation", "glitch", "asym", "node", "lengths"]
    if "basic" in which:
        check_basic(run_monitor([(f, {}, {}) for f in frame_set_basic()], model_on))
        print("basic ok")
    if "errors" in which:
        model_errors()
        print("errors ok:", len(error_cases()), "cases")
    if "deviation" in which:
        check_deviation(run_monitor(deviation_frames(), model_on))
        print("clock deviation ok")
    if "glitch" in which:
        bad = 0
        for seed in range(4):
            wave, t_end, frames = glitch_wave(seed)
            rows = compare_with_spec(run_wave(wave, t_end, model_on, len(frames)), wave, t_end, frames)
            print("seed", seed, "spec all-phase ok", sum(r[0] for r in rows), "fw ok", sum(r[2] for r in rows),
                  "spec-ok but fw not", sum(1 for r in rows if r[0] and not r[2]))
            check_spec_superset(rows, "glitch")
    if "asym" in which:
        for kind in ("rise", "fall"):
            ds = list(range(-200, 201, 20))
            delays = [(d, 0) if kind == "rise" else (0, d) for d in ds]
            wave, t_end, frames = asym_wave(delays)
            rows = compare_with_spec(run_wave(wave, t_end, model_on, len(frames)), wave, t_end, frames)
            for d, r in zip(ds, rows):
                print(kind, d, "spec all/any", r[0], r[1], "fw", r[2])
            check_spec_superset(rows, "asym")
    if "node" in which:
        for name, kw in (("default", {}), ("fast cluster", dict(ppm_a=1500, ppm_b=1300, offset_b_ns=0)),
                         ("slow cluster", dict(ppm_a=-1500, ppm_b=-1300, offset_b_ns=-500))):
            cl, words = model_node(16, **kw)
            first, devs = check_node(cl, words, 16)
            print(f"node {name}: first frame in cycle {first}, AP deviation {min(devs):.0f} to {max(devs):.0f} ns")
        cl, words = model_node(16, defines=dict(ODDMASK=0), ppm_a=1500, ppm_b=1300, offset_b_ns=0)
        try:
            check_node(cl, words, 16)
            print("node without offset correction: unexpectedly fine")
        except AssertionError as e:
            print("node without offset correction fails, as it should:", str(e)[:120])
        cl, words = model_node(8, b_silent=True)
        assert not cl.dut_tx_windows
        print("node with B silent never transmits")
    if "long" in which:
        cl, words = model_node(70, ppm_a=900, ppm_b=700, offset_b_ns=200)
        first, devs = check_node(cl, words, 70)
        print(f"node 70 cycles: first {first}, AP deviation {min(devs):.0f} to {max(devs):.0f} ns, frames "
              f"{sum(1 for r in cl.a.dut if r.get('seen'))}")
    if "lengths" in which:
        model_lengths(range(0, 255, 2))
        print("all 128 payload lengths ok")
