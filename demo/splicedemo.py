# SPDX-FileCopyrightText: © 2026 Prajesh-47
# SPDX-License-Identifier: Apache-2.0
"""Demo scenarios: firmware from model/firmware, run on the golden model against small device models.

The device models and decoders here are written from each protocol's rules, not from the firmware: a UART
source makes 8N1 frames, an I2C target ACKs its address, a CAN receiver pulls the ACK slot low, a DALI gear
answers a query. Decoders read the lines back and label what is on them, and the gallery fails if what was
decoded isn't what was sent.

Used by gallery.py (writes demo/gallery/*.svg) and by the browser playground, which runs this same file in
Pyodide. Standard library only.

Electricals are ideal: every line is a wired AND with a pull-up (a line nobody pulls low reads 1), edges
are instant, and the host is instant too (it pushes the moment the FIFO has room).
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (os.path.join(HERE, "..", "model"), HERE):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)

from splice.asm import AsmError, assemble  # noqa: E402
from splice.model import Splice  # noqa: E402
import svgwave  # noqa: E402
from svgwave import Highlight, Labels, Panel, Track  # noqa: E402

FIRMWARE = os.path.join(HERE, "..", "model", "firmware")
US = 50  # cycles per microsecond


# ---------------------------------------------------------------------------------------------- the bench

class Result:
    def __init__(self, prog, model, changes, popped, cycles, devices):
        self.prog, self.model, self.changes, self.popped, self.cycles = prog, model, changes, popped, cycles
        self.devices = devices

    def line(self, n):
        """[(cycle, level), ...] for line n: 0-7 the bus as resolved, 8-11 AUX outputs."""
        return self.changes[n]


def simulate(prog, cycles, devices=(), host=(), nctx=None, routes=(), odrain=0, holdoff=None, until=None,
             cap_watch=None):
    """Runs prog against the devices. Each device's low(t, levels) returns a mask of the lines it pulls low
    this cycle, given last cycle's resolved levels. host is the words the host pushes, as soon as there's room.
    routes are (context, PULL source, PUSH destination), as host registers 20 and 21 set them; cap_watch is
    the capture unit's 4 watched lines, a nibble each, as registers 6 and 7 set them."""
    m = Splice()
    m.load(prog.words)
    m.nctx = nctx or 1 + max([k for k, pc in enumerate(prog.ctx, 1) if pc] or [0])
    m.ctx_pc = list(prog.ctx)
    for ctx, pull, push_to in routes:
        m.pull_sel[ctx], m.push_sel[ctx] = pull, push_to
    m.odrain = odrain
    if holdoff is not None:
        m.holdoff = holdoff
    if cap_watch is not None:
        m.cap_watch = cap_watch
    feed = list(host)
    while feed and len(m.h2e) < m.FIFO_DEPTH:
        m.host_push(feed.pop(0))
    m.start()
    out = oe = aux = 0
    levels = [1] * 8
    record, popped, last = [], [], None
    for t in range(cycles):
        low = 0
        for d in devices:
            low |= d.low(t, levels)
        bus = (0xFF & ~(oe & ~out) & ~low) & 0xFF
        levels = [(bus >> i) & 1 for i in range(8)]
        key = bus | aux << 8
        if key != last:
            record.append((t, key))
            last = key
        pins = m.step(ui=0xFF, uio=bus)
        out, oe, aux = pins["out"], pins["oe"], pins["uo"] >> 4
        while feed and len(m.h2e) < m.FIFO_DEPTH:
            m.host_push(feed.pop(0))
        while (word := m.host_pop()) is not None:
            popped.append((t, word))
        if until and until(t, popped):
            cycles = t + 1
            break
    changes = []
    for n in range(12):
        ch, prev = [], None
        for t, key in record:
            v = (key >> n) & 1
            if v != prev:
                ch.append((t, v))
                prev = v
        changes.append(ch)
    return Result(prog, m, changes, popped, cycles, devices)


def level_at(changes, t):
    return svgwave._level_at(changes, t)


def edges(changes, t0=0, t1=None):
    return [(t, v) for t, v in changes[1:] if t >= t0 and (t1 is None or t < t1)]


# --------------------------------------------------------------------------------------------- devices

class Wave:
    """A push-pull source playing [(cycle, level), ...]. It idles high."""
    def __init__(self, line, schedule):
        self.mask, self.schedule, self.i, self.v = 1 << line, schedule, 0, 1

    def low(self, t, levels):
        s = self.schedule
        while self.i < len(s) and s[self.i][0] <= t:
            self.v = s[self.i][1]
            self.i += 1
        return 0 if self.v else self.mask


def uart_schedule(data, bit, start, gap=2):
    """8N1 frames, LSB first, `gap` idle bits between them."""
    out, t = [], start
    for byte in data:
        for b in [0] + [(byte >> k) & 1 for k in range(8)] + [1] * (1 + gap):
            out.append((t, b))
            t += bit
    return out


class SpiTarget:
    """Mode 0 target: MISO's first bit is out when CS falls, the next after each SCK fall; MSB first."""
    def __init__(self, sck, cs, miso, replies):
        self.sck, self.cs, self.miso, self.replies = sck, cs, miso, list(replies)
        self.prev_sck, self.prev_cs, self.bit, self.byte, self.v = 0, 1, 0, 0, 1

    def _load(self):
        if self.byte < len(self.replies):
            self.v = (self.replies[self.byte] >> (7 - self.bit)) & 1

    def low(self, t, lv):
        sck, cs = lv[self.sck], lv[self.cs]
        if self.prev_cs and not cs:
            self.bit, self.byte = 0, 0
            self._load()
        elif not cs and self.prev_sck and not sck:
            self.bit += 1
            if self.bit == 8:
                self.bit, self.byte = 0, self.byte + 1
            self._load()
        self.prev_sck, self.prev_cs = sck, cs
        return 0 if (cs or self.v) else 1 << self.miso


class SpiFlash:
    """Mode 0 serial flash that answers READ (0x03): the command and a 24-bit address on MOSI, MSB first,
    sampled on SCK rises, then the bytes from that address on MISO, each bit put out on the SCK fall before
    the rise that samples it. MISO floats (reads 1) while CS is high or before the data."""
    def __init__(self, sck, cs, mosi, miso, memory):
        self.sck, self.cs, self.mosi, self.miso, self.memory = sck, cs, mosi, miso, memory
        self.ps, self.pcs, self.n, self.shift, self.v, self.cmd, self.addr = 0, 1, 0, 0, 1, None, 0

    def low(self, t, lv):
        sck, cs = lv[self.sck], lv[self.cs]
        if self.pcs and not cs:
            self.n, self.shift, self.v, self.cmd = 0, 0, 1, None
        elif not cs and sck and not self.ps:
            self.shift = ((self.shift << 1) | lv[self.mosi]) & 0xFFFFFFFF
            self.n += 1
            if self.n == 32:
                self.cmd, self.addr = self.shift >> 24, self.shift & 0xFFFFFF
        elif not cs and self.ps and not sck and self.n >= 32 and self.cmd == 0x03:
            k = self.n - 32
            self.v = (self.memory.get(self.addr + k // 8, 0xFF) >> (7 - k % 8)) & 1
        self.ps, self.pcs = sck, cs
        return 0 if (cs or self.v) else 1 << self.miso


class I2cTarget:
    """Open-drain target: ACKs its address and every data byte written to it. Never stretches SCL."""
    def __init__(self, scl, sda, addr):
        self.scl, self.sda, self.addr = scl, sda, addr
        self.ps, self.pd = 1, 1
        self.state, self.n, self.byte, self.acking, self.got = "idle", 0, 0, False, []

    def low(self, t, lv):
        scl, sda = lv[self.scl], lv[self.sda]
        if scl and self.ps and self.pd and not sda and not self.acking:
            self.state, self.n, self.byte = "addr", 0, 0         # START
        elif scl and self.ps and not self.pd and sda:
            self.state = "idle"                                  # STOP
        elif scl and not self.ps and self.state in ("addr", "data") and not self.acking:
            self.byte, self.n = (self.byte << 1) | sda, self.n + 1
        elif not scl and self.ps:                                # SCL fell
            if self.acking:
                self.acking, self.n, self.byte = False, 0, 0
            elif self.n == 8:
                if self.state == "addr":
                    self.state = "data" if self.byte >> 1 == self.addr and not self.byte & 1 else "idle"
                    self.acking = self.state == "data"
                else:
                    self.got.append(self.byte)
                    self.acking = True
                self.n, self.byte = 0, 0
        self.ps, self.pd = scl, sda
        return 1 << self.sda if self.acking else 0


class I2cController:
    """Open-drain controller writing bytes at four quarters of q cycles per clock: START, each byte with its
    ACK clock, STOP. It records what it read in each ACK clock: 0 ACK, 1 NACK."""
    def __init__(self, scl, sda, data, q, start):
        self.scl, self.sda = scl, sda
        steps, t = [], start   # (cycle, scl, sda): the levels it lets the lines have
        self.samples, self.acks = [], []
        steps.append((t, 1, 0))
        t += q
        steps.append((t, 0, 0))
        for byte in data:
            for k in range(8):
                b = (byte >> (7 - k)) & 1
                steps += [(t + q, 0, b), (t + 2 * q, 1, b), (t + 4 * q, 0, b)]
                t += 4 * q
            steps += [(t + q, 0, 1), (t + 2 * q, 1, 1), (t + 4 * q, 0, 1)]
            self.samples.append(t + 3 * q)
            t += 4 * q
        steps += [(t + q, 0, 0), (t + 2 * q, 1, 0), (t + 3 * q, 1, 1)]
        self.steps, self.i, self.state, self.end = steps, 0, (1, 1), t + 3 * q

    def low(self, t, lv):
        while self.i < len(self.steps) and self.steps[self.i][0] <= t:
            self.state = self.steps[self.i][1:]
            self.i += 1
        if self.samples and t == self.samples[0]:
            self.acks.append(lv[self.sda])
            self.samples.pop(0)
        return (0 if self.state[0] else 1 << self.scl) | (0 if self.state[1] else 1 << self.sda)


class CanAck:
    """A CAN receiver that pulls the ACK slot dominant: bit `index` counted from SOF's falling edge."""
    def __init__(self, line, bit, index):
        self.line, self.bit, self.index, self.sof, self.prev = line, bit, index, None, 1

    def low(self, t, lv):
        v = lv[self.line]
        if self.sof is None and self.prev and not v:
            self.sof = t
        self.prev = v
        if self.sof is not None and 0 <= t - self.sof - self.index * self.bit < self.bit:
            return 1 << self.line
        return 0


class CanReceiver:
    """A CAN node that ACKs every frame it hears: it samples mid-bit from each SOF, drops stuff bits, reads the
    DLC, and pulls the bit after the CRC delimiter dominant. A new SOF needs 7 recessive bits first."""
    def __init__(self, line, bit):
        self.line, self.bit = line, bit
        self.sof, self.quiet, self.bits, self.run, self.last, self.ack_at = None, 0, [], 0, None, None

    def low(self, t, lv):
        v = lv[self.line]
        if self.sof is None:
            if not v and self.quiet >= 7 * self.bit:
                self.sof, self.bits, self.run, self.last, self.ack_at = t, [], 0, None, None
            self.quiet = self.quiet + 1 if v else 0
        elif self.ack_at is None and (t - self.sof) % self.bit == self.bit // 2:
            if self.run == 5:
                self.run, self.last = 1, v
            else:
                self.run, self.last = (self.run + 1 if v == self.last else 1), v
                self.bits.append(v)
                n = len(self.bits)
                need = 19 + 8 * min(int("".join(map(str, self.bits[15:19])), 2), 8) + 15 if n >= 19 else 999
                if n == need:
                    self.ack_at = t - self.bit // 2 + 2 * self.bit  # after the delimiter
        if self.ack_at is not None:
            if self.ack_at <= t < self.ack_at + self.bit:
                return 1 << self.line
            if t >= self.ack_at + self.bit:
                self.sof, self.quiet = None, 0
        return 0


class DaliGear:
    """Answers a forward frame (start bit and 16 bits, Manchester at 2 Te a bit) with a backward frame: start
    bit and 8 bits, MSB first, a 1 low then high. The reply starts `delay` cycles after the last forward bit."""
    def __init__(self, line, te, reply, delay):
        self.line, self.te, self.reply, self.delay = line, te, reply, delay
        self.prev, self.start, self.lows = 1, None, []

    def low(self, t, lv):
        v = lv[self.line]
        if self.start is None and self.prev and not v:
            self.start = t
            t0 = t + 34 * self.te + self.delay
            for k, b in enumerate([1] + [(self.reply >> (7 - j)) & 1 for j in range(8)]):
                a = t0 + 2 * k * self.te + (0 if b else self.te)
                self.lows.append((a, a + self.te))
        self.prev = v
        return 1 << self.line if any(a <= t < b for a, b in self.lows) else 0


# -------------------------------------------------------------------------------------------- decoders

def uart_decode(changes, bit, t0=0):
    """[(t_start, t_end, byte), ...] for 8N1 frames."""
    out, t = [], t0
    for te, v in changes:
        if te < t or v:
            continue
        if level_at(changes, te - 1) == 0 and te > 0:
            continue
        byte = sum(level_at(changes, te + bit * 3 // 2 + k * bit) << k for k in range(8))
        out.append((te, te + 10 * bit, byte))
        t = te + 19 * bit // 2
    return out


def spi_decode(sck, cs, mosi, miso):
    out, bits_o, bits_i, t_first = [], [], [], None
    for t, v in sck:
        if not v or level_at(cs, t):
            continue
        if not bits_o:
            t_first = t
        bits_o.append(level_at(mosi, t))
        bits_i.append(level_at(miso, t))
        if len(bits_o) == 8:
            fall = next((tf for tf, vf in sck if tf > t and not vf), t + 1)
            out.append((t_first, fall, sum(b << (7 - k) for k, b in enumerate(bits_o)),
                        sum(b << (7 - k) for k, b in enumerate(bits_i))))
            bits_o, bits_i = [], []
    return out


def i2c_decode(scl, sda):
    """[(t0, t1, text), ...]: S, each byte, A or N, P."""
    times = sorted({t for t, _ in scl} | {t for t, _ in sda})
    out, ps, pd, n, byte, t_byte, ack_from, last_fall, started = [], 1, 1, 0, 0, 0, None, 0, False
    for t in times:
        c, d = level_at(scl, t), level_at(sda, t)
        if c and ps and pd and not d:
            out.append((t, next((tf for tf, vf in scl if tf > t and not vf), t + 40), "S"))
            started, n, byte, ack_from, t_byte = True, 0, 0, None, t
        elif c and ps and not pd and d and started:
            out.append((max(tf for tf, vf in scl if tf <= t), t, "P"))
            started = False
        elif c and not ps and started:
            if ack_from is not None:
                out.append((ack_from, None, "A" if not d else "N"))
            else:
                if n == 0:
                    t_byte = last_fall
                byte, n = (byte << 1) | d, n + 1
        elif not c and ps and started:
            last_fall = t
            if ack_from is not None and out and out[-1][1] is None:
                out[-1] = (out[-1][0], t, out[-1][2])
                ack_from, n, byte = None, 0, 0
            elif n == 8:
                out.append((t_byte, t, f"0x{byte:02X}"))
                ack_from = t
        ps, pd = c, d
    return [x for x in out if x[1] is not None]


def crc15(bits):
    r = 0
    for b in bits:
        fb = ((r >> 14) & 1) ^ b
        r = (r << 1) & 0x7FFF
        if fb:
            r ^= 0x4599
    return r


def stuff(bits, n=5, kind="can"):
    """Bit stuffing: CAN inserts the complement after 5 equal bits, USB a 0 after 6 ones.
    Returns (stuffed bits, indices of the inserted bits in it)."""
    out, where, run, last = [], [], 0, None
    for b in bits:
        out.append(b)
        if kind == "can":
            run = run + 1 if b == last else 1
            last = b
            if run == n:
                where.append(len(out))
                out.append(1 - b)
                run, last = 1, 1 - b
        else:
            run = run + 1 if b else 0
            if run == n:
                where.append(len(out))
                out.append(0)
                run = 0
    return out, where


def can_frame(ident, data):
    bits = [0] + [(ident >> (10 - k)) & 1 for k in range(11)] + [0, 0, 0]
    bits += [(len(data) >> (3 - k)) & 1 for k in range(4)]
    for byte in data:
        bits += [(byte >> (7 - k)) & 1 for k in range(8)]
    return bits


def can_decode(changes, bit):
    """Samples from SOF, destuffs, and returns (fields [(t0, t1, text)], stuff bit spans, crc_ok, data)."""
    sof = next((t for t, v in changes if not v), None)
    if sof is None:
        return [], [], False, []
    raw, i = [], 0
    while sof + i * bit < changes[-1][0] + 12 * bit and i < 200:
        raw.append((sof + i * bit, level_at(changes, sof + i * bit + bit // 2)))
        i += 1
    data, stuffs, run, last, k = [], [], 0, None, 0
    while k < len(raw):
        t, b = raw[k]
        data.append((t, b))
        run = run + 1 if b == last else 1
        last = b
        k += 1
        if run == 5 and k < len(raw):
            stuffs.append((raw[k][0], raw[k][0] + bit))
            run, last = 1, raw[k][1]
            k += 1
        n = len(data)
        if n >= 19:
            dlc = sum(b << (3 - j) for j, (_, b) in enumerate(data[15:19]))
            if n == 19 + 8 * dlc + 15:
                break
    if len(data) < 19:
        return [], stuffs, False, []
    dlc = sum(b << (3 - j) for j, (_, b) in enumerate(data[15:19]))
    end = 19 + 8 * dlc
    if len(data) < end + 15:
        return [], stuffs, False, []
    bits = [b for _, b in data]
    ident = sum(b << (10 - j) for j, b in enumerate(bits[1:12]))
    payload = [sum(b << (7 - j) for j, b in enumerate(bits[19 + 8 * q:27 + 8 * q])) for q in range(dlc)]
    crc = sum(b << (14 - j) for j, b in enumerate(bits[end:end + 15]))
    crc_ok = crc == crc15(bits[:end])

    def span(a, b):
        return data[a][0], (data[b][0] if b < len(data) else data[-1][0] + bit)

    t_crc_end = data[end + 14][0] + bit
    fields = [(*span(0, 1), "SOF"), (*span(1, 12), f"ID 0x{ident:03X}"), (*span(12, 19), f"DLC {dlc}")]
    fields += [(*span(19 + 8 * q, 27 + 8 * q), f"0x{v:02X}") for q, v in enumerate(payload)]
    fields += [(data[end][0], t_crc_end, f"CRC 0x{crc:04X}"), (t_crc_end, t_crc_end + bit, "del"),
               (t_crc_end + bit, t_crc_end + 2 * bit,
                "ACK" if not level_at(changes, t_crc_end + bit + bit // 2) else "no ACK"),
               (t_crc_end + 3 * bit, t_crc_end + 10 * bit, "EOF")]
    return fields, stuffs, crc_ok, payload


def crc16_usb(data):
    r = 0xFFFF
    for byte in data:
        for k in range(8):
            fb = (r ^ (byte >> k)) & 1
            r >>= 1
            if fb:
                r ^= 0xA001
    return r ^ 0xFFFF


def usb_decode(dp, dm, bit):
    """Low speed: J is D- high. NRZI (a 0 is a change), a stuffed 0 after six 1s, EOP is both low."""
    start = next((t for t, v in dm[1:] if not v), None)  # idle J to the first K of SYNC
    if start is None:
        return [], [], []
    bits, stuffs, t, prev, ones = [], [], start, 1, 0
    while True:
        c = t + bit // 2
        p, m_ = level_at(dp, c), level_at(dm, c)
        if not p and not m_:
            break
        lvl = m_  # 1 = J
        d = int(lvl == prev)
        prev = lvl
        if ones == 6:
            stuffs.append((t, t + bit))
            ones = 0
        else:
            bits.append((t, d))
            ones = ones + 1 if d else 0
        t += bit
        if t > start + 400 * bit:
            break
    eop = t
    nbytes = len(bits) // 8
    vals = [sum(bits[8 * q + k][1] << k for k in range(8)) for q in range(nbytes)]
    fields = []
    for q, v in enumerate(vals):
        a = bits[8 * q][0]
        b = bits[8 * q + 8][0] if 8 * q + 8 < len(bits) else eop
        name = "SYNC" if q == 0 else f"PID 0x{v:02X}" if q == 1 else f"0x{v:02X}"
        fields.append((a, b, name))
    if len(vals) >= 4:
        crc = vals[-2] | vals[-1] << 8
        fields[-2] = (fields[-2][0], fields[-1][1], f"CRC16 0x{crc:04X}")
        fields.pop()
    fields.append((eop, eop + 2 * bit, "EOP"))
    return fields, stuffs, vals


def half_bits(changes, t0, t1):
    ts = [t for t, _ in changes[1:] if t0 <= t < t1]
    return list(zip(ts, ts[1:]))


def dcc_decode(changes, start=0):
    """Halves of 58 us are a 1, of 100 us a 0; a bit is two halves. Fields: preamble, then each byte."""
    halves = half_bits(changes, start, changes[-1][0] + 1)
    while halves and not 52 * US <= halves[0][1] - halves[0][0] <= 64 * US:  # before the first 1: set-up
        halves.pop(0)
    bits = []
    k = 0
    while k + 1 < len(halves):
        a, b = halves[k]
        w = b - a
        bits.append((a, halves[k + 1][1], 1 if w < 80 * US else 0))
        k += 2
    # the packet: at least 10 ones, a 0, then bytes each followed by a 0, the last by a 1
    fields, i = [], 0
    while i < len(bits) and bits[i][2] == 1:
        i += 1
    if i < 10:
        return [], []
    fields.append((bits[0][0], bits[i - 1][1], f"preamble ({i} ones)"))
    vals = []
    while i + 9 <= len(bits):
        fields.append((bits[i][0], bits[i][1], "0"))
        v = sum(bits[i + 1 + k][2] << (7 - k) for k in range(8))
        fields.append((bits[i + 1][0], bits[i + 8][1], f"0x{v:02X}"))
        vals.append(v)
        i += 9
        if i < len(bits) and bits[i][2] == 1:
            fields.append((bits[i][0], bits[i][1], "end"))
            break
    return fields, vals


def nec_decode(changes):
    """Bursts are runs of carrier edges with gaps under 100 us; a 1 has 1.69 ms of space, a 0 0.56 ms."""
    rises = [t for t, v in changes[1:] if v]
    bursts, a = [], None
    for k, t in enumerate(rises):
        if a is None:
            a = t
        nxt = rises[k + 1] if k + 1 < len(rises) else None
        if nxt is None or nxt - t > 100 * US:
            fall = next((tf for tf, vf in changes if tf > t and not vf), t)
            bursts.append((a, fall))
            a = None
    if len(bursts) < 2:
        return [], []
    fields = [(bursts[0][0], bursts[0][1], "9 ms leader"), (bursts[0][1], bursts[1][0], "space")]
    bits = []
    for (a0, a1), (b0, _) in zip(bursts[1:], bursts[2:]):
        bits.append((a0, b0, 1 if b0 - a1 > 1100 * US else 0))
    vals = []
    for q in range(len(bits) // 8):
        group = bits[8 * q:8 * q + 8]
        v = sum(b << k for k, (_, _, b) in enumerate(group))
        vals.append(v)
        fields.append((group[0][0], group[-1][1], ["address", "~address", "command", "~command"][q % 4]
                       + f" 0x{v:02X}"))
    return fields, vals


def arinc_decode(a, b, half):
    """A bit starts with a rise on A (HI, a 1) or B (LO, a 0). Bit 1 is the label's MSB."""
    starts = sorted([(t, 1) for t, v in a[1:] if v] + [(t, 0) for t, v in b[1:] if v])
    words, cur = [], []
    for t, v in starts:
        if cur and t - cur[-1][0] > 3 * half:
            words.append(cur)
            cur = []
        cur.append((t, v))
    if cur:
        words.append(cur)
    fields, decoded = [], []
    for w in words:
        if len(w) != 32:
            continue
        bits = [v for _, v in w]
        label = sum(bits[k] << (7 - k) for k in range(8))
        sdi = bits[8] | bits[9] << 1
        data = sum(bits[10 + k] << k for k in range(19))
        ssm = bits[29] | bits[30] << 1
        par = "odd parity ok" if sum(bits) % 2 == 1 else "parity bad"
        end = w[-1][0] + 2 * half

        def at(k):
            return w[k][0] if k < 32 else end
        fields += [(at(0), at(8), f"label {label:03o}"), (at(8), at(10), "SDI"),
                   (at(10), at(29), f"data 0x{data:05X}"), (at(29), at(31), f"SSM {ssm}"), (at(31), end, "P")]
        decoded.append((label, sdi, data, ssm, par))
    return fields, decoded


def spdif_decode(changes, ui=8.14):
    """Biphase mark: pulses of 1, 2 or 3 UI. A preamble starts with 3 UI; B 3113, M 3311, W 3212 (in UI)."""
    ts = [t for t, _ in changes[1:]]
    widths = [(ts[k], max(1, round((ts[k + 1] - ts[k]) / ui))) for k in range(len(ts) - 1)]
    fields, samples, k = [], [], 0
    names = {(3, 1, 1, 3): "B", (3, 3, 1, 1): "M", (3, 2, 1, 2): "W"}
    while k + 4 <= len(widths):
        if widths[k][1] != 3:
            k += 1
            continue
        pat = tuple(w for _, w in widths[k:k + 4])
        name = names.get(pat)
        if not name:
            k += 1
            continue
        t_pre = widths[k][0]
        j, bits = k + 4, []
        while j < len(widths) and len(bits) < 28:
            if widths[j][1] == 2:
                bits.append(0)
                j += 1
            elif widths[j][1] == 1 and j + 1 < len(widths) and widths[j + 1][1] == 1:
                bits.append(1)
                j += 2
            else:
                break
        if len(bits) < 28:
            break
        t_data = widths[k + 4][0]
        t_end = widths[j][0] if j < len(widths) else ts[-1]
        audio = sum(b << q for q, b in enumerate(bits[:24]))
        par_ok = sum(bits) % 2 == 0
        fields.append((t_pre, t_data, name))
        fields.append((t_data, t_end, f"{'L' if name != 'W' else 'R'} 0x{audio:06X}" + ("" if par_ok else " !P")))
        samples.append((name, audio, par_ok))
        k = j
    return fields, samples


def dali_decode(changes, te):
    """Frames are Manchester at 2 Te a bit, separated by idle; the value is each bit's second half."""
    falls = [t for t, v in changes[1:] if not v]
    frames, t_end = [], -1
    for f in falls:
        if f < t_end:
            continue
        n = 0
        while level_at(changes, f + (2 * n + 1) * te + te // 2) != level_at(changes, f + 2 * n * te + te // 2):
            n += 1
        bits = [level_at(changes, f + (2 * k + 1) * te + te // 2) for k in range(n)]
        frames.append((f, f + 2 * n * te, bits))
        t_end = f + 2 * n * te + te
    return frames


def diff_spans(a, b, min_len):
    """Where two lines differ for at least min_len cycles."""
    times = sorted({t for t, _ in a} | {t for t, _ in b})
    out, since = [], None
    for k, t in enumerate(times):
        differ = level_at(a, t) != level_at(b, t)
        if differ and since is None:
            since = t
        elif not differ and since is not None:
            if t - since >= min_len:
                out.append((since, t))
            since = None
    return out


# ------------------------------------------------------------------------------------------- scenarios

class Scenario:
    def __init__(self, key, title, file, cycles, build, defines=None, gallery=True, playground_cycles=None,
                 inline=False, playground=True):
        self.key, self.title, self.file, self.cycles, self.build = key, title, file, cycles, build
        self.defines, self.gallery, self.inline, self.playground = defines or {}, gallery, inline, playground
        self.playground_cycles = playground_cycles or cycles


SCENARIOS = {}


def scenario(key, title, file, cycles, **kw):
    def wrap(fn):
        SCENARIOS[key] = Scenario(key, title, file, cycles, fn, **kw)
        return fn
    return wrap


class Figure:
    """What a scenario returns: a caption, panels, and checks (name, passed, detail) for the gallery.
    files maps a name to text that gallery.py writes into demo/ (the capture demo's VCD)."""
    def __init__(self, caption, panels, checks=(), notes=(), files=None):
        self.caption, self.panels, self.checks, self.notes = caption, panels, list(checks), list(notes)
        self.files = dict(files or {})

    def svg(self):
        return svgwave.render(self.caption, self.panels)


def _win(r, lines, pad=None, t_min=0):
    """A window around the activity on some lines."""
    ts = [t for n in lines for t, _ in r.line(n)[1:] if t >= t_min]
    if not ts:
        return 0, r.cycles
    a, b = min(ts), max(ts)
    pad = pad if pad is not None else max((b - a) // 25, 20)
    return max(0, a - pad), min(r.cycles, b + pad)


def _check(name, ok, detail=""):
    return (name, bool(ok), detail)


@scenario("uart_tx", "UART transmit", "uart_tx.s", 26000, playground_cycles=26000)
def _uart_tx(prog, cycles, text=b"SPLICE"):
    bit = 434
    r = simulate(prog, cycles, host=list(text))
    frames = uart_decode(r.line(4), bit)
    got = bytes(b for _, _, b in frames)
    t0, t1 = _win(r, [4])
    panel = Panel(t0, t1, [Track("TX", r.line(4), note="line 4"),
                           Labels("decoded", [(a, b, f"0x{v:02X} '{chr(v)}'" if 32 <= v < 127 else f"0x{v:02X}")
                                              for a, b, v in frames])])
    cap = f"UART 8N1 at 115200 baud: uart_tx.s sends {got.decode('latin-1')!r} pushed by the host"
    return Figure(cap, [panel], [_check("uart bytes", got == text, f"decoded {got!r}")])


@scenario("spi", "SPI controller", "spi_master.s", 2000)
def _spi(prog, cycles):
    sck, mosi, cs, miso = 4, 5, 6, 7
    send, reply = [0xA5, 0x3C], [0x5A, 0xC3]
    r = simulate(prog, cycles, devices=[SpiTarget(sck, cs, miso, reply)], host=[b << 8 for b in send])
    dec = spi_decode(r.line(sck), r.line(cs), r.line(mosi), r.line(miso))
    t0, t1 = _win(r, [sck, cs])
    t0 = max(0, t0 - 50)
    rows = [Track("CS", r.line(cs), note="line 6"), Track("SCK", r.line(sck), note="line 4"),
            Track("MOSI", r.line(mosi), note="line 5"), Labels("MOSI", [(a, b, f"0x{o:02X}") for a, b, o, _ in dec]),
            Track("MISO", r.line(miso), color="b", note="line 7, target"),
            Labels("MISO", [(a, b, f"0x{i:02X}") for a, b, _, i in dec])]
    popped = [w & 0xFF for _, w in r.popped]
    cap = "SPI mode 0 at 1 MHz: spi_master.s, full duplex, with a target model answering on MISO"
    return Figure(cap, [Panel(t0, min(t1, r.cycles), rows)],
                  [_check("spi mosi", [o for _, _, o, _ in dec] == send, str(dec)),
                   _check("spi reply to host", popped == reply, str(popped))])


@scenario("i2c", "I2C controller", "i2c_master.s", 10000)
def _i2c(prog, cycles):
    scl, sda = 4, 5
    tgt = I2cTarget(scl, sda, 0x50)
    r = simulate(prog, cycles, devices=[tgt], host=[0xA000, 0x4200], odrain=(1 << scl) | (1 << sda))
    dec = i2c_decode(r.line(scl), r.line(sda))
    t0, t1 = _win(r, [scl, sda], pad=300)
    rows = [Track("SCL", r.line(scl), note="line 4"), Track("SDA", r.line(sda), note="line 5"),
            Labels("decoded", dec)]
    hls = [Highlight(a, b, "", rows=(1,)) for a, b, txt in dec if txt == "A"]
    cap = "I2C at 100 kHz: i2c_master.s writes 0x42 to address 0x50; the target model ACKs (shaded)"
    return Figure(cap, [Panel(t0, t1, rows, hls)],
                  [_check("i2c target got", tgt.got == [0x42], str(tgt.got)),
                   _check("i2c acks", [t for _, _, t in dec if t in "AN"] == ["A", "A"], str(dec))])


@scenario("can", "CAN transmit", "can_tx.s", 9000)
def _can(prog, cycles):
    bit, line = 100, 4
    ident, payload = 0x123, [0xA5]
    bits = can_frame(ident, payload)
    crc = crc15(bits)
    full = bits + [(crc >> (14 - k)) & 1 for k in range(15)]
    stuffed, _ = stuff(full)
    words = [sum(b << (15 - k) for k, b in enumerate(bits[:16])), sum(b << (15 - k) for k, b in enumerate(bits[16:27]))]
    ack = CanAck(line, bit, len(stuffed) + 1)
    r = simulate(prog, cycles, devices=[ack], host=words)
    fields, stuffs, crc_ok, data = can_decode(r.line(line), bit)
    t0, t1 = _win(r, [line], pad=300)
    hls = [Highlight(a, b, "stuff bits" if k == 0 else "", rows=(0,)) for k, (a, b) in enumerate(stuffs)]
    hls += [Highlight(a, b, "ACK from the receiver", rows=(0,)) for a, b, txt in fields if txt == "ACK"]
    rows = [Track("CAN", r.line(line), note="line 4, bus level"), Labels("decoded", fields)]
    cap = (f"CAN 2.0A at 500 kbit/s: can_tx.s sends ID 0x{ident:03X}, 1 byte, its own CRC-15 and stuffing; "
           f"a receiver model ACKs")
    return Figure(cap, [Panel(t0, t1, rows, hls)],
                  [_check("can crc", crc_ok, ""), _check("can data", data == payload, str(data)),
                   _check("can ack", any(f[2] == "ACK" for f in fields), "")])


@scenario("usb", "USB low speed transmit", "usb_ls_tx_code.s", 2500)
def _usb(prog, cycles):
    bit, dp, dm = 33, 4, 5
    data = [0xFF, 0x3F]
    r = simulate(prog, cycles, host=[0x80 | 0xC3 << 8, data[0] | data[1] << 8])
    fields, stuffs, vals = usb_decode(r.line(dp), r.line(dm), bit)
    t0, t1 = _win(r, [dp, dm], pad=100)
    rows = [Track("D+", r.line(dp), note="line 4"), Track("D-", r.line(dm), note="line 5"), Labels("decoded", fields)]
    hls = [Highlight(a, b, "stuffed 0" if k == 0 else "", rows=(0, 1)) for k, (a, b) in enumerate(stuffs)]
    cap = "USB low speed (1.5 Mbit/s) DATA0 packet: usb_ls_tx_code.s, NRZI and bit stuffing in the line coder"
    want_crc = crc16_usb(data)
    return Figure(cap, [Panel(t0, t1, rows, hls)],
                  [_check("usb bytes", vals[:4] == [0x80, 0xC3] + data, str([hex(v) for v in vals])),
                   _check("usb crc", vals[4:6] == [want_crc & 0xFF, want_crc >> 8], hex(want_crc)),
                   _check("usb stuffing", len(stuffs) >= 1, f"{len(stuffs)} stuffed")])


@scenario("dali", "DALI controller", "dali_controller_code.s", 1700000, playground_cycles=1700000)
def _dali(prog, cycles):
    te, line = 20833, 4
    gear = DaliGear(line, te, 0xA5, 7000 * US)
    r = simulate(prog, cycles, devices=[gear], host=[0xFF90], odrain=1 << line,
                 until=lambda t, p: bool(p) and t > p[0][0] + 2000)
    frames = dali_decode(r.line(line), te)
    labels = []
    for k, (a, b, bits) in enumerate(frames):
        v = sum(x << (len(bits) - 2 - j) for j, x in enumerate(bits[1:]))
        who = "forward" if k == 0 else "backward (gear)"
        labels.append((a, b, f"{who} 0x{v:0{(len(bits) - 1) // 4}X}"))
    t0, t1 = _win(r, [line], pad=40000)
    popped = [w for _, w in r.popped]
    rows = [Track("DALI", r.line(line), note="line 4, open drain"), Labels("decoded", labels)]
    cap = ("DALI at 1200 bit/s: dali_controller_code.s sends QUERY (0xFF90), the gear model answers 0xA5, "
           "read by the line coder's Manchester receive")
    return Figure(cap, [Panel(t0, t1, rows)],
                  [_check("dali reply to host", popped == [0x01A5], str([hex(w) for w in popped])),
                   _check("dali frames", len(frames) == 2, str(len(frames)))])


@scenario("nec", "NEC infrared", "trial2_nec_tx.s", 3500000, gallery=True, playground_cycles=3500000)
def _nec(prog, cycles):
    addr, cmd = 0x04, 0x08
    host = [0x0000, addr | (~addr & 0xFF) << 8, cmd | (~cmd & 0xFF) << 8]
    r = simulate(prog, cycles, host=host)
    fields, vals = nec_decode(r.line(0))
    t0, t1 = _win(r, [0], pad=1500 * US)
    first = r.line(0)[1][0] if len(r.line(0)) > 1 else 0
    p1 = Panel(t0, t1, [Track("IR LED", r.line(0), note="line 0"), Labels("decoded", fields)],
               title="the whole frame (carrier bursts drawn filled)")
    p2 = Panel(first - 5 * US, first + 120 * US, [Track("IR LED", r.line(0), note="line 0")],
               title="start of the leader: the 38 kHz carrier, made in firmware")
    cap = f"NEC infrared: trial2_nec_tx.s sends address 0x{addr:02X}, command 0x{cmd:02X} (blind trial 2)"
    return Figure(cap, [p1, p2], [_check("nec bytes", vals == [addr, ~addr & 0xFF, cmd, ~cmd & 0xFF],
                                         str([hex(v) for v in vals]))])


@scenario("dcc", "NMRA DCC", "trial2_dcc_tx.s", 340000)
def _dcc(prog, cycles):
    packet = [0x03, 0x74]
    r = simulate(prog, cycles, host=[len(packet)] + packet)
    fields, vals = dcc_decode(r.line(0))
    t1 = fields[-1][1] + 300 * US if fields else r.cycles
    rows = [Track("DCC", r.line(0), note="line 0"), Track("DCC n", r.line(1), color="b", note="line 1"),
            Labels("decoded", fields)]
    cap = "NMRA DCC: trial2_dcc_tx.s sends loco 3 speed 0x74, adding the preamble and the XOR check byte"
    check = packet[0] ^ packet[1]
    return Figure(cap, [Panel(0, min(t1, r.cycles), rows)],
                  [_check("dcc bytes", vals == packet + [check], str([hex(v) for v in vals]))])


@scenario("arinc", "ARINC 429", "trial2_arinc_tx.s", 18000)
def _arinc(prog, cycles):
    half = 250
    label, sdi, data, ssm = 0o206, 0, 0x2A5C3, 3
    word = sdi | data << 2 | ssm << 21  # ARINC bits 9..31, bit 9 first
    w0 = (word & 0xFF) << 8 | label
    w1 = (word >> 8) & 0x7FFF
    r = simulate(prog, cycles, host=[w0, w1])
    fields, dec = arinc_decode(r.line(0), r.line(1), half)
    a, b = r.line(0), r.line(1)
    times = sorted({t for t, _ in a} | {t for t, _ in b})
    bus = [(t, level_at(a, t) - level_at(b, t)) for t in times]
    t0, t1 = _win(r, [0, 1], pad=400)
    rows = [Track("HI in", a, note="line 0"), Track("LO in", b, color="b", note="line 1"),
            Track("bus", bus, color="plain", lo=-1, hi=1, note="HI / NULL / LO"), Labels("decoded", fields)]
    cap = f"ARINC 429 at 100 kbit/s: trial2_arinc_tx.s sends label {label:03o} with odd parity (blind trial 2)"
    ok = dec and dec[0][:4] == (label, sdi, data, ssm) and dec[0][4] == "odd parity ok"
    return Figure(cap, [Panel(t0, t1, rows)], [_check("arinc word", ok, str(dec))])


def _spdif_words(samples):
    out = []
    for s in samples:
        bits = [(s >> k) & 1 for k in range(24)] + [0, 0, 0]
        bits.append(sum(bits) & 1)
        out += [sum(b << k for k, b in enumerate(bits[:12])), sum(b << k for k, b in enumerate(bits[12:]))]
    return out


@scenario("spdif", "S/PDIF transmit", "spdif_tx_code.s", 3300)
def _spdif(prog, cycles):
    samples = [0x123456, 0xFEDCBA, 0x0F0F0F, 0x800001, 0x000000, 0x7FFFFF]
    r = simulate(prog, cycles, host=_spdif_words(samples))
    fields, dec = spdif_decode(r.line(4))
    t0 = r.line(4)[1][0] - 20 if len(r.line(4)) > 1 else 0
    rows = [Track("S/PDIF", r.line(4), note="line 4"), Labels("decoded", fields)]
    p1 = Panel(t0, min(t0 + 6 * 521 + 40, r.cycles), rows, title="six subframes: one stereo frame is two")
    p2 = Panel(t0, t0 + 160, [Track("S/PDIF", r.line(4), note="line 4"), Labels("decoded", fields)],
               title="zoom: the B preamble breaks the biphase rule on purpose, then data bits (8 cycles a UI)")
    cap = "S/PDIF at 48 kHz: spdif_tx_code.s, biphase mark from the line coder, preambles in firmware"
    got = [a for _, a, _ in dec]
    return Figure(cap, [p1, p2], [_check("spdif samples", got[:len(samples)] == samples, str([hex(x) for x in got])),
                                  _check("spdif parity", all(p for _, _, p in dec), "")])


@scenario("four", "Four protocols at once", "four_protocols.s", 1400)
def _four(prog, cycles):
    bit = 40
    devices = [Wave(0, uart_schedule([0x5A], bit, 40)), Wave(2, uart_schedule([0xC3], bit, 300))]
    r = simulate(prog, cycles, devices=devices, host=[0x0053], nctx=4, routes=[(0, 0, 1), (1, 1, 0)])
    rows = [Track("UART in A", r.line(0), color="b", note="line 0, ctx 0"),
            Labels("", [(a, b, f"0x{v:02X}") for a, b, v in uart_decode(r.line(0), bit)]),
            Track("SCK", r.line(4), note="line 4, ctx 1"), Track("MOSI", r.line(5), note="line 5, ctx 1"),
            Labels("", [(a, b, f"0x{o:02X}") for a, b, o, _ in spi_decode(r.line(4), r.line(6), r.line(5), r.line(5))]),
            Track("UART out", r.line(1), note="line 1, ctx 2"),
            Labels("", [(a, b, f"0x{v:02X}") for a, b, v in uart_decode(r.line(1), bit)]),
            Track("UART in B", r.line(2), color="b", note="line 2, ctx 3"),
            Labels("", [(a, b, f"0x{v:02X}") for a, b, v in uart_decode(r.line(2), bit)])]
    spi = spi_decode(r.line(4), r.line(6), r.line(5), r.line(5))
    popped = [w >> 8 for _, w in r.popped]
    cap = ("Four contexts, four programs: UART in -> link -> SPI out with no host, a UART transmit, and a "
           "UART receive (1.25 Mbaud)")
    return Figure(cap, [Panel(0, cycles, rows)],
                  [_check("four uart->spi", [o for _, _, o, _ in spi] == [0x5A], str(spi)),
                   _check("four uart tx", [v for _, _, v in uart_decode(r.line(1), bit)] == [0x53], ""),
                   _check("four uart rx to host", popped == [0xC3], str(popped))])


# ------------------------------------------------------------------------------------- inline scenarios

@scenario("uart_flip", "Inline: flip a UART bit", "uart_flip.s", 9500, inline=True)
def _uart_flip(prog, cycles):
    bit = 434
    sent = [0x48, 0x69]
    r = simulate(prog, cycles, devices=[Wave(0, uart_schedule(sent, bit, 200, gap=1))])
    a_frames, b_frames = uart_decode(r.line(0), bit), uart_decode(r.line(4), bit)
    spans = diff_spans(r.line(0), r.line(4), 20)
    got = [v for _, _, v in b_frames]
    flips = {a ^ b for a, b in zip(sent, got)}  # which bits the program changed, read from the lines
    k = flips.pop().bit_length() - 1 if len(flips) == 1 and len(got) == len(sent) else None
    what = f"data bit {k} inverted" if k is not None and k >= 0 else "A and B differ"

    def lab(frames):
        return [(a, b, f"0x{v:02X} '{chr(v)}'" if 32 <= v < 127 else f"0x{v:02X}") for a, b, v in frames]
    rows = [Track("A: RX", r.line(0), color="a", note="line 0, from chip A"), Labels("A sees", lab(a_frames)),
            Track("B: TX", r.line(4), color="b", note="line 4, to chip B"), Labels("B sees", lab(b_frames))]
    hls = [Highlight(a, b, what if n == 0 else "", rows=(0, 2)) for n, (a, b) in enumerate(spans)]
    cap = (f"Inline UART: uart_flip.s passes A to B at 115200 baud and inverts data bit {k} of each frame "
           f"as it goes past" if k is not None and k >= 0 else "Inline UART: uart_flip.s, A passed to B")
    return Figure(cap, [Panel(0, r.cycles, rows, hls)],
                  [_check("flip one bit a frame", k is not None and k >= 0, str([hex(v) for v in got])),
                   _check("flip spans", len(spans) == len(sent), str(spans))])


def _i2c_inline(prog, cycles, nack):
    q = 125
    scl_a, sda_a, scl_b, sda_b = 0, 1, 4, 5
    ctl = I2cController(scl_a, sda_a, [0xA0, 0x10, 0xA5], q, 200)
    tgt = I2cTarget(scl_b, sda_b, 0x50)
    r = simulate(prog, cycles, devices=[ctl, tgt])
    da, db = i2c_decode(r.line(scl_a), r.line(sda_a)), i2c_decode(r.line(scl_b), r.line(sda_b))
    # When SDA turns round, the bridge's holdoff (64 cycles here) delays the copy a little: ignore that
    spans = diff_spans(r.line(sda_a), r.line(sda_b), 100)
    rows = [Track("A: SCL", r.line(scl_a), note="line 0, controller"), Track("A: SDA", r.line(sda_a), note="line 1"),
            Labels("A sees", da),
            Track("B: SCL", r.line(scl_b), color="b", note="line 4, target"),
            Track("B: SDA", r.line(sda_b), color="b", note="line 5"), Labels("B sees", db)]
    hls = [Highlight(a, b, "ACK hidden from the controller" if n == 0 else "", rows=(1, 4))
           for n, (a, b) in enumerate(spans)]
    t1 = ctl.end + 400
    return r, ctl, tgt, da, db, spans, Panel(0, min(t1, r.cycles), rows, hls)


@scenario("i2c_bridge", "Inline: I2C bridge", "i2c_bridge.s", 15000, inline=True)
def _i2c_bridge(prog, cycles):
    r, ctl, tgt, da, db, spans, panel = _i2c_inline(prog, cycles, False)
    cap = ("Inline I2C: i2c_bridge.s bridges both open-drain lines; the controller on A writes 0x10, 0xA5 "
           "to a target on B")
    return Figure(cap, [panel], [_check("bridge acks", ctl.acks == [0, 0, 0], str(ctl.acks)),
                                 _check("bridge target", tgt.got == [0x10, 0xA5], str(tgt.got)),
                                 _check("bridge no diff", not spans, str(spans))])


@scenario("i2c_nack", "Inline: force an I2C NACK", "i2c_nack.s", 15000, inline=True)
def _i2c_nack(prog, cycles):
    r, ctl, tgt, da, db, spans, panel = _i2c_inline(prog, cycles, True)
    cap = ("Inline I2C fault: i2c_nack.s hides the target's 3rd ACK; the controller on A sees a NACK, "
           "the target on B saw nothing odd")
    return Figure(cap, [panel], [_check("nack acks", ctl.acks == [0, 0, 1], str(ctl.acks)),
                                 _check("nack target", tgt.got == [0x10, 0xA5], str(tgt.got)),
                                 _check("nack one span", len(spans) == 1, str(spans))])


@scenario("uart_mitm", "Inline: rewrite a UART reading", "uart_mitm.s", 70000, inline=True)
def _uart_mitm(prog, cycles):
    bit, forged = 434, 0x55
    readings = [25, 26, 27]  # degrees C, from the sensor on A
    sent = sensor_frames(readings)
    r = simulate(prog, cycles, devices=[Wave(0, uart_schedule(sent, bit, 200))], routes=[(0, 0, 1), (1, 1, 0)])
    a_frames, b_frames = uart_decode(r.line(0), bit), uart_decode(r.line(4), bit)
    a_got, b_got = sensor_parse([v for _, _, v in a_frames]), sensor_parse([v for _, _, v in b_frames])
    rows = [Track("A: TX", r.line(0), color="a", note="line 0, the sensor"), Labels("A sent", sensor_labels(a_frames)),
            Track("B: RX", r.line(4), color="b", note="line 4, to chip B"), Labels("B got", sensor_labels(b_frames))]
    hls = [Highlight(a, b, "rewritten" if k == 2 else "", rows=(2,))
           for k, (a, b, _) in enumerate(b_frames[:4]) if k in (2, 3)]
    hls += [Highlight(a, b, "", rows=(2,)) for k, (a, b, _) in enumerate(b_frames[4:], 4) if k % 4 in (2, 3)]
    cap = (f"UART man-in-the-middle: uart_mitm.s passes the sensor's frames from A to B, but every reading "
           f"becomes {forged} C and the check byte is repaired to match")
    return Figure(cap, [Panel(0, r.cycles, rows, hls)],
                  [_check("mitm A sent", a_got == [(k + 1, v, True) for k, v in enumerate(readings)], str(a_got)),
                   _check("mitm B readings forged", [v for _, v, _ in b_got] == [forged] * len(readings), str(b_got)),
                   _check("mitm B checksums pass", len(b_got) == len(readings) and all(ok for _, _, ok in b_got),
                          str(b_got)),
                   _check("mitm sequence kept", [s for s, _, _ in b_got] == [s for s, _, _ in a_got], str(b_got)),
                   _check("mitm no host", not r.popped, str(r.popped))])


class SpiRegisters:
    """Mode 0 target with registers: the first byte is the command (top bit 1 = read, low 7 bits the register),
    then MISO gives that register and the ones after it, each bit out on the SCK fall before the rise that
    samples it. Writes store the next byte. It records every transfer as it saw it."""
    def __init__(self, sck, cs, mosi, miso, regs):
        self.sck, self.cs, self.mosi, self.miso, self.regs = sck, cs, mosi, miso, dict(regs)
        self.ps, self.pcs, self.bits, self.v, self.seen = 0, 1, [], 1, []

    def low(self, t, lv):
        sck, cs = lv[self.sck], lv[self.cs]
        if self.pcs and not cs:
            self.bits, self.v = [], 1
        elif not self.pcs and cs and self.bits:
            got = [int("".join(map(str, self.bits[i:i + 8])), 2) for i in range(0, len(self.bits) - 7, 8)]
            self.seen.append(got)
            if len(got) > 1 and not got[0] & 0x80:
                self.regs[got[0]] = got[1]
        elif not cs and sck and not self.ps:
            self.bits.append(lv[self.mosi])
        elif not cs and self.ps and not sck and len(self.bits) >= 8:
            n = len(self.bits)
            cmd = int("".join(map(str, self.bits[:8])), 2)
            value = self.regs.get((cmd & 0x7F) + n // 8 - 1, 0xEE) if cmd & 0x80 else 0xFF
            self.v = (value >> (7 - n % 8)) & 1
        self.ps, self.pcs = sck, cs
        return 0 if (cs or self.v) else 1 << self.miso


def spi_controller(sck, cs, mosi, transfers, half, start):
    """Waves for a mode 0 controller: each transfer is a list of bytes, MSB first, with CS low around it."""
    w_sck, w_cs, w_mosi, t = [], [], [], start
    for data in transfers:
        w_cs.append((t, 0))
        t += 2 * half
        for byte in data:
            for k in range(7, -1, -1):
                w_mosi.append((t - half, (byte >> k) & 1))
                w_sck += [(t, 1), (t + half, 0)]
                t += 2 * half
        w_cs.append((t + half, 1))
        t += 6 * half
    w_sck.insert(0, (0, 0))
    return [Wave(sck, w_sck), Wave(cs, w_cs), Wave(mosi, w_mosi)], t


@scenario("spi_mitm", "Inline: forge an SPI register", "spi_mitm.s", 2600, inline=True)
def _spi_mitm(prog, cycles):
    half, forged = 25, 0x55
    regs = {3: 0x19, 4: 0xC6}  # register 3: 25 C
    transfers = [[0x84, 0], [0x83, 0], [0x03, 0x30], [0x83, 0]]
    wires, end = spi_controller(0, 1, 2, transfers, half, 100)
    tgt = SpiRegisters(4, 5, 6, 7, regs)
    r = simulate(prog, max(cycles, end + 100), devices=wires + [tgt])
    a = spi_decode(r.line(0), r.line(1), r.line(2), r.line(3))
    b = spi_decode(r.line(4), r.line(5), r.line(6), r.line(7))

    def lab(dec, which):
        return [(t0, t1, f"0x{v[which]:02X}") for t0, t1, *v in dec]
    rows = [Track("A: SCK", r.line(0), note="line 0, from the controller"), Track("A: MOSI", r.line(2), note="line 2"),
            Labels("A sends", lab(a, 0)), Track("A: MISO", r.line(3), note="line 3, what the controller reads"),
            Labels("A reads", lab(a, 1)),
            Track("B: MISO", r.line(7), color="b", note="line 7, from the target"), Labels("B answers", lab(b, 1))]
    hls = [Highlight(t0, t1, "forged" if k == 3 else "", rows=(3, 4))
           for k, (t0, t1, o, i) in enumerate(a) if k in (3, 7)]
    a_read = [i for _, _, o, i in a][1::2]
    b_read = [i for _, _, o, i in b][1::2]
    cap = (f"SPI man-in-the-middle: spi_mitm.s passes everything between a controller on A and a target on B, but "
           f"a read of register 3 gets 0x{forged:02X}; the target answered 0x19 and saw nothing odd")
    return Figure(cap, [Panel(0, end + 100, rows, hls)],
                  [_check("spi mitm target saw every command", tgt.seen == transfers, str(tgt.seen)),
                   _check("spi mitm controller reads", a_read == [0xC6, forged, 0xFF, forged], str(a_read)),
                   _check("spi mitm target answered", b_read == [0xC6, 0x19, 0xFF, 0x30], str(b_read))])


def _from(changes, t0):
    """The changes from t0 on, starting at the level there."""
    return [(t0, level_at(changes, t0))] + [(t, v) for t, v in changes if t > t0]


@scenario("can_mitm", "Inline: rewrite a CAN frame", "can_mitm.s", 52000, inline=True)
def _can_mitm(prog, cycles):
    bit, forged = 200, 0x55
    frames = [(0x123, [25, 1, 2]), (0x124, [25, 1, 2])]
    sched, t, starts = [], 15 * bit, []
    for ident, data in frames:
        bits = can_frame(ident, data)
        crc = crc15(bits)
        wire, _ = stuff(bits + [(crc >> (14 - k)) & 1 for k in range(15)])
        starts.append(t)
        for b in wire + [1, 1, 1]:  # the ACK slot is left recessive: SPLICE ACKs the node
            sched.append((t, b))
            t += bit
        t += 30 * bit
    r = simulate(prog, cycles, devices=[Wave(0, sched), CanReceiver(4, bit)],
                 routes=[(0, 0, 1), (1, 1, 0)], odrain=1)
    b_line = r.line(4)
    sofs = [t for k, (t, v) in enumerate(b_line) if not v and k and t - b_line[k - 1][0] >= 7 * bit]  # after idle
    panels, got = [], []
    for k, s in enumerate(starts):
        b0 = next(x for x in sofs if x > s)
        fa, sa, ok_a, da = can_decode(_from(r.line(0), s - bit), bit)
        fb, sb, ok_b, db = can_decode(_from(r.line(4), b0 - bit), bit)
        got.append((da, ok_a, db, ok_b))
        end = max(f[1] for f in fb) if fb else b0
        rows = [Track("A: CAN", r.line(0), note="line 0, the node"), Labels("A sent", fa),
                Track("B: CAN", r.line(4), color="b", note="line 4, the bus"), Labels("B got", fb)]
        hls = [Highlight(f[0], f[1], "rewritten" if f is fb[3] else "", rows=(2, 3))
               for f in fb[3:4] + [x for x in fb if x[2].startswith("CRC")] if frames[k][0] == 0x123]
        title = f"ID 0x{frames[k][0]:03X}: " + ("its first byte is rewritten and the CRC made again"
                                               if frames[k][0] == 0x123 else "passed unchanged")
        panels.append(Panel(s - 4 * bit, end + 2 * bit, rows, hls, title=title))
    want = [([forged, 1, 2], True), ([25, 1, 2], True)]
    cap = (f"CAN man-in-the-middle: can_mitm.s forwards a node's frames from A to the bus on B as they arrive, "
           f"32 bits behind; in ID 0x123 the first byte becomes 0x{forged:02X}, with a CRC and stuffing that hold")
    return Figure(cap, panels,
                  [_check("can mitm A frames good", all(ok and d == frames[k][1] for k, (d, ok, _, _) in
                                                       enumerate(got)), str(got)),
                   _check("can mitm B frames", [(db, ok) for _, _, db, ok in got] == want, str(got)),
                   _check("can mitm node ACKed", all(any(f[2] == "ACK" for f in can_decode(_from(r.line(0), s - bit),
                                                                                         bit)[0]) for s in starts),
                          "")])


def sensor_frames(readings, hdr=0xAA):
    """The sensor's frames: header, sequence number from 1, reading, and the XOR of those three."""
    out = []
    for k, v in enumerate(readings, 1):
        out += [hdr, k, v, hdr ^ k ^ v]
    return out


def sensor_parse(data, hdr=0xAA):
    """[(sequence, reading, check byte ok), ...] from a byte stream, frames found by their header."""
    out, k = [], 0
    while k + 4 <= len(data):
        if data[k] != hdr:
            k += 1
            continue
        h, seq, v, chk = data[k:k + 4]
        out.append((seq, v, chk == h ^ seq ^ v))
        k += 4
    return out


def sensor_labels(frames, hdr=0xAA):
    data = [v for _, _, v in frames]
    labels, pos = [], None
    for k, (a, b, v) in enumerate(frames):
        pos = 0 if v == hdr and (pos is None or pos == 3) else (pos + 1 if pos is not None else None)
        if pos == 0:
            text = "hdr"
        elif pos == 1:
            text = f"seq {v}"
        elif pos == 2:
            text = f"{v} C"
        elif pos == 3:
            ok = data[k] == data[k - 3] ^ data[k - 2] ^ data[k - 1]
            text = "chk ok" if ok else "chk BAD"
        else:
            text = f"0x{v:02X}"
        labels.append((a, b, text))
    return labels


@scenario("uart_i2c", "UART to I2C bridge, no host", "uart_i2c_bridge.s", 40000)
def _uart_i2c(prog, cycles):
    bit, scl, sda = 434, 4, 5
    data = list(b"Hi!")
    tgt = I2cTarget(scl, sda, 0x20)
    r = simulate(prog, cycles, devices=[Wave(0, uart_schedule(data, bit, 200, gap=1)), tgt],
                 routes=[(0, 0, 1), (1, 1, 0)], odrain=(1 << scl) | (1 << sda))
    uart = uart_decode(r.line(0), bit)
    dec = i2c_decode(r.line(scl), r.line(sda))
    rows = [Track("UART in", r.line(0), color="b", note="line 0, ctx 0"),
            Labels("", [(a, b, f"0x{v:02X} '{chr(v)}'") for a, b, v in uart]),
            Track("SCL", r.line(scl), note="line 4, ctx 1"), Track("SDA", r.line(sda), note="line 5, ctx 1"),
            Labels("I2C", dec)]
    writes, cur = [], []
    for _, _, txt in dec:
        if txt == "S":
            cur = []
        elif txt == "P":
            writes.append(cur)
        else:
            cur.append(txt)
    want = [["0x40", "A", f"0x{v:02X}", "A"] for v in data]
    cap = ("UART to I2C with no host: uart_i2c_bridge.s receives at 115200 baud in context 0, and context 1 "
           "writes each byte to the I2C target at 0x20 (100 kHz), through link 0")
    t1 = max([b for _, b, _ in dec] or [r.cycles]) + 1500
    return Figure(cap, [Panel(0, min(t1, r.cycles), rows)],
                  [_check("bridge uart in", [v for _, _, v in uart] == data, str(uart)),
                   _check("bridge i2c writes", writes == want, str(writes)),
                   _check("bridge target got", tgt.got == data, str(tgt.got)),
                   _check("bridge host untouched", not r.popped, str(r.popped))])


def _capture_lib():
    """host/splice_host/capture.py, the converter the host CLI uses. Imported, not copied."""
    path = os.path.join(HERE, "..", "host")
    if os.path.isdir(path) and path not in sys.path:
        sys.path.insert(0, path)
    from splice_host import capture
    return capture


def vcd_changes(text):
    """A small VCD reader, to check the file the converter wrote: {name: [(time, level), ...]}."""
    names, out, now = {}, {}, 0
    for line in text.splitlines():
        parts = line.split()
        if parts[:1] == ["$var"]:
            names[parts[3]] = parts[4]
            out[parts[4]] = []
        elif line.startswith("#"):
            now = int(line[1:])
        elif line[:1] in "01" and line[1:] in names:
            out[names[line[1:]]].append((now, int(line[0])))
    return out


@scenario("spi_capture", "SPI flash read, captured for PulseView", "spi_flash_capture.s", 5000, playground=False)
def _spi_capture(prog, cycles):
    capture = _capture_lib()
    sck, mosi, cs, miso = 4, 5, 6, 7
    names = ("SCK", "MOSI", "CS", "MISO")
    addr, text = 0x000100, b"SPLICE"
    flash = SpiFlash(sck, cs, mosi, miso, {addr + k: v for k, v in enumerate(b"..." + text + b"...", -3)})
    command = [0x03, addr >> 16, (addr >> 8) & 0xFF, addr & 0xFF]
    r = simulate(prog, cycles, devices=[flash], host=[b << 8 for b in command + [0] * len(text)],
                 cap_watch=sck | mosi << 4 | cs << 8 | miso << 12)
    m = r.model
    entries = capture.in_order(m.cap, m.cap_ptr, m.cap_wrapped)
    edges, _ = capture.decode(entries)
    vcd = capture.to_vcd(entries, 20, names=names)
    # The capture's time 0 is CAPON; line it up with the pins by CS's fall, seen through the 2-flop sync
    cap = [[(t, (s >> i) & 1) for k, (t, s) in enumerate(edges) if k == 0 or ((edges[k - 1][1] >> i) & 1) != ((s >> i) & 1)]
           for i in range(4)]
    cs_fall_pin = next((t for t, v in r.line(cs)[1:] if not v), 0)
    cs_fall_cap = next((t for t, v in cap[2][1:] if not v), 0)
    offset = cs_fall_pin - cs_fall_cap
    shifted = [[(t + offset, v) for t, v in ch] for ch in cap]
    t_end = edges[-1][0] + offset if edges else 0
    same = all(edges_in(r.line(n), shifted[i][0][0], t_end) == shifted[i][1:]
               for i, n in enumerate((sck, mosi, cs, miso)))
    from_vcd = vcd_changes(vcd)
    vcd_ok = all(from_vcd[name] == [(t * 20, v) for t, v in cap[i]] for i, name in enumerate(names))
    pins = spi_decode(r.line(sck), r.line(cs), r.line(mosi), r.line(miso))
    dec = spi_decode(shifted[0], shifted[2], shifted[1], shifted[3])
    replies = bytes(w & 0xFF for _, w in r.popped)[len(command):]

    def lab(rows, k, what):
        return [(a, b, f"0x{x[k]:02X}" + (f" '{chr(x[k])}'" if what and 32 <= x[k] < 127 and n >= 4 else ""))
                for n, (a, b, *x) in enumerate(rows)]
    t0, t1 = max(0, cs_fall_pin - 300), min(r.cycles, t_end + 100)
    p1 = Panel(t0, t1, [Track("CS", r.line(cs), note="line 6"), Track("SCK", r.line(sck), note="line 4"),
                        Track("MOSI", r.line(mosi), note="line 5"), Labels("MOSI", lab(pins, 0, False)),
                        Track("MISO", r.line(miso), color="b", note="line 7, flash"),
                        Labels("MISO", lab(pins, 1, True))],
               title="the pins, as the bus saw them")
    p2 = Panel(t0, t1, [Track(names[i], shifted[i], color="aux", note=f"capture channel {i}") for i in (2, 0, 1, 3)]
               + [Labels("MISO", lab(dec, 1, True))],
               title=f"rebuilt from capture memory: {len(entries)} words, written as spi_flash_read.vcd")
    capt = ("SPI flash read captured on chip: spi_flash_capture.s reads 6 bytes at 0x000100 with CAPON around it; "
            "capture.py turns capture memory into a VCD for PulseView")
    return Figure(capt, [p1, p2],
                  [_check("capture flash data to host", replies == text, repr(replies)),
                   _check("capture decodes", [o for _, _, o, _ in dec] == command + [0] * len(text)
                          and bytes(i for _, _, _, i in dec[len(command):]) == text, str(dec)),
                   _check("capture matches pins", same and len(entries) > 2, f"{len(entries)} entries"),
                   _check("capture vcd reads back", vcd_ok, "")],
                  files={"spi_flash_read.vcd": vcd})


def edges_in(changes, t0, t1):
    return [(t, v) for t, v in changes[1:] if t0 < t <= t1]


# --------------------------------------------------------------------------------------------- running

def read_firmware(name):
    with open(os.path.join(FIRMWARE, name), encoding="utf-8") as f:
        return f.read()


def run_scenario(key, source=None, cycles=None, defines=None):
    sc = SCENARIOS[key]
    prog = assemble(source if source is not None else read_firmware(sc.file), {**sc.defines, **(defines or {})})
    return prog, sc.build(prog, cycles or sc.cycles)


def custom_figure(prog, cycles, host=(), nctx=None, title="your program"):
    """No devices: every line idles high unless the chip drives it. Shows each line that changes."""
    r = simulate(prog, cycles, host=host, nctx=nctx)
    rows = []
    for n in range(12):
        if len(r.line(n)) > 1 or (n < 8 and r.line(n)[0][1] == 0):
            name = f"line {n}" if n < 8 else f"aux {n - 8}"
            rows.append(Track(name, r.line(n), color="aux" if n >= 8 else "a"))
    if not rows:
        rows = [Track("line 0", r.line(0))]
    return r, Figure(f"{title}: {cycles} cycles, no devices attached", [Panel(0, cycles, rows)])


def playground_run(request):
    """The playground's one entry point. request is a dict (from JSON):
        {"preset": key or "", "source": text, "cycles": int, "host": [words], "contexts": int or 0}
    With a preset, its device models and decoders are used with the given source. Returns a dict."""
    out = {"ok": False, "error": "", "warnings": [], "svg": "", "log": [], "checks": []}
    try:
        source, cycles = request.get("source", ""), int(request.get("cycles") or 0)
        key = request.get("preset") or ""
        if cycles <= 0 or cycles > 5_000_000:
            raise ValueError("cycles must be between 1 and 5000000")
        try:
            prog = assemble(source, SCENARIOS[key].defines if key in SCENARIOS else None)
        except AsmError as err:
            out["error"] = f"assembler: {err}"
            return out
        out["warnings"] = list(prog.warnings)
        out["log"].append(f"{len(prog.words)} words")
        if key in SCENARIOS:
            fig = SCENARIOS[key].build(prog, cycles)
        else:
            host = [int(str(w), 0) & 0xFFFF for w in request.get("host", [])]
            r, fig = custom_figure(prog, cycles, host=host, nctx=int(request.get("contexts") or 0) or None)
            out["log"].append("pushed to the host: " + (" ".join(f"{w:04x}@{t}" for t, w in r.popped) or "nothing"))
        out["svg"] = fig.svg()
        out["caption"] = fig.caption
        out["checks"] = [{"name": n, "ok": ok, "detail": d} for n, ok, d in fig.checks]
        out["ok"] = True
    except Exception as err:  # the page shows it; a decoder may not follow a program someone has changed
        out["error"] = f"{type(err).__name__}: {err}"
    return out


def playground_assemble(request):
    """Assemble only: errors, warnings and the listing, for the playground's Assemble button."""
    key = request.get("preset") or ""
    try:
        prog = assemble(request.get("source", ""), SCENARIOS[key].defines if key in SCENARIOS else None)
    except AsmError as err:
        return {"ok": False, "error": f"assembler: {err}", "warnings": [], "listing": ""}
    listing = "\n".join(f"{pc:03x}  {word:04x}  {text}" for pc, word, text, _ in prog.listing)
    starts = ", ".join(f"ctx{k} at {pc:03x}" for k, pc in enumerate(prog.ctx, 1) if pc)
    return {"ok": True, "error": "", "warnings": list(prog.warnings), "listing": listing,
            "summary": f"{len(prog.words)} words" + (f"; {starts}" if starts else "")}


def presets():
    """The playground's presets. The capture demo isn't one: it imports host/splice_host, which the page
    doesn't load."""
    return [{"key": s.key, "title": s.title, "file": s.file, "cycles": s.playground_cycles, "inline": s.inline}
            for s in SCENARIOS.values() if s.playground]
