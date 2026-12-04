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


if __name__ == "__main__":
    which = sys.argv[1:] or ["basic", "errors", "deviation", "glitch", "asym", "lengths"]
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
    if "lengths" in which:
        model_lengths(range(0, 255, 2))
        print("all 128 payload lengths ok")
