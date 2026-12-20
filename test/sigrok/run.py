# SPDX-FileCopyrightText: © 2026 Prajesh-47
# SPDX-License-Identifier: Apache-2.0
"""Protocols judged by sigrok's decoders instead of our own code.

    python test/sigrok/run.py                 every case
    python test/sigrok/run.py morse dmx512    some of them
    python test/sigrok/run.py --sim icarus    without Verilator (slow)
    python test/sigrok/run.py --show rc5      print everything sigrok says

Each case loads one program from model/firmware/sigrok into the RTL over the host SPI port, records the bus
lines, and gives the recording to sigrok-cli. The decoders are sigrok's own files, unmodified, written by other
people years before this chip. What they must report is worked out here from the words the host sent.

The control: one pulse is removed from the recording, on each line in turn, and sigrok's answer has
to change every time. A judge that says the same thing about a damaged recording would prove nothing.

Needs sigrok-cli (Debian and Ubuntu: apt install sigrok-cli) and Verilator with a C++ compiler, or Icarus.
"""
import argparse
import glob
import os
import subprocess
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
BUILD = os.path.join(HERE, "build")
sys.path.insert(0, os.path.join(ROOT, "model"))

from splice.asm import assemble  # noqa: E402

START = 0x30000000
ANY = "*"  # in an expected answer: whatever sigrok says here


def wait(cycles):
    return 0x10000000 | cycles


def reg(number, value):
    return 0x20000000 | number << 8 | value


class Case:
    """host: words for the bench's script. A START goes in front unless the script has its own.
    lines: {line: sigrok channel}. rate: the analyser's sample period in clock cycles: 1, 5, 50 or 500.
    down: lines that idle low. still: lines the protocol holds at one level here.
    symbols: for a stack, the lower decoder, whose answer the control compares: USB packets survive one bad symbol.
    show: sigrok annotation classes. want: the exact list of annotations they must give."""

    def __init__(self, decoder, lines, host, ms, want, show="", options="", rate=1, device=0, pushed=None, down=0,
                 still=(), program=None, stack="", symbols=None):
        self.decoder, self.lines, self.want, self.show = decoder, lines, want, show
        self.host = host if START in host else [START] + host
        self.cycles, self.options, self.rate = int(ms * 50000), options, rate
        self.device, self.pushed, self.down, self.still = device, pushed, down, still
        self.program, self.stack, self.symbols = program, stack, symbols


def even(bits):
    return bin(bits).count("1") & 1


def wiegand(facility, card):
    body = facility << 16 | card
    return f"{even(body >> 12)}{body:024b}{1 - even(body & 0xFFF)}"


def bits(value, count):
    return [value >> k & 1 for k in range(count - 1, -1, -1)]


def spaced(value, count):
    """Bits in groups of four, as sigrok's Miller decoder prints them, LSB first."""
    text = "".join(str(b) for b in reversed(bits(value, count)))
    return " ".join(text[k:k + 4] for k in range(0, count, 4)) + ("" if count % 4 else " ")


def microwire_read(address):
    """What both wires carry after the start bit. SO idles at 1, gives a 0 in the last address bit, then the word."""
    si = [1, 0] + bits(address, 6) + [0] * 16
    so = [1] * 7 + [0] + bits(EEPROM(address), 16)
    return ["Start bit"] + [text for i, o in zip(si, so) for text in (f"SI bit: {i}", f"SO bit: {o}")]


def EEPROM(address):  # what bench.v's device holds
    return 0x1234 * address & 0xFFFF ^ 0xA5C3


def stepper():
    """Every interval between steps gives a speed and the position it started from."""
    text, position = [], 0
    for steps, way in ((20, 1), (5, -1)):
        for k in range(steps):
            position += way
            period = max(20000 - 1000 * k, 5000)
            text += [f"{50e6 / period:.0f} steps/s", f"{position} steps"]
    text[38] = ANY  # the pause between the two moves
    return text[:-2]


def can_crc(identifier, byte):
    """ISO 11898-1: polynomial 0x4599 over SOF to the end of the data."""
    crc = 0
    for bit in [0] + bits(identifier, 11) + [0, 0, 0, 0, 0, 0, 1] + bits(byte, 8):
        crc = crc << 1 ^ (0x4599 if bit ^ crc >> 14 else 0)
        crc &= 0x7FFF
    return crc


def can_words(identifier, byte):
    frame = int("".join(map(str, [0] + bits(identifier, 11) + [0, 0, 0, 0, 0, 0, 1] + bits(byte, 8))), 2)
    return [frame >> 11, (frame & 0x7FF) << 5]


def usb_crc(data):
    """USB 2.0 section 8.3.5: CRC-16, reflected, sent inverted."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = crc >> 1 ^ (0xA001 if crc & 1 else 0)
    return crc ^ 0xFFFF


MORSE = "SPLICE CHIP"

CASES = {
    "dmx512": Case(
        "dmx512", {4: "dmx"}, [4, 0x00, 0x55, 0xA3, 0x10], 0.45,
        ["0 / 0x0", "85 / 0x55", "163 / 0xa3", "16 / 0x10"], "data:error"),
    "i2s": Case("i2s", {4: "sck", 5: "ws", 6: "sd"}, [0x9234, 0xFEDC, 0x8001, 0x7FFE, 0, START], 0.06,
                ["Left channel: 00009234", "Right channel: 0000fedc", "Left channel: 00008001",
                 "Right channel: 00007ffe"], down=0x50),
    "tdm": Case("tdm_audio", {4: "clock", 5: "frame", 6: "data"},
                [0x1111, 0x2222, 0xABCD, 0x8001, 0x7FFE, 0x0F0F, 0x5A5A, 0xFFFF, START], 0.1,
                ["Channel 1: 1111", "Channel 2: 2222", "Channel 3: abcd", "Channel 4: 8001",
                 "Channel 1: 7ffe", "Channel 2: 0f0f", "Channel 3: 5a5a", "Channel 4: ffff"], "",
                "channels=4:bps=16", down=0x70),
    "rc5": Case("ir_rc5", {4: "ir"}, [5 << 6 | 35, 20 << 6 | 1], 100,
                ["Togglebit: 0", "Address: 5 (Video cassette recorder 1)", "Command: 35 (Unknown)", "Togglebit: 1",
                 "Address: 20 (Compact disc player)", "Command: 1 (1)"],
                "togglebit-0:togglebit-1:address:command", "polarity=active-high", 50, down=0x10),
    "rc6": Case("ir_rc6", {4: "ir"}, [0x0C21, 0x8055], 100, ["Address: 0C", "Data: 21", "Address: 80", "Data: 55"],
                "address:command", "polarity=active-high", 50, down=0x10),
    "miller": Case("miller", {4: "data"}, [0x8026, 0x193], 0.4,  # REQA, then the first byte of an anticollision
                   [spaced(0x26 << 1, 9), spaced(0x193 << 1, 11)], "bitstring"),
    "morse": Case("morse", {4: "data"}, [ord(c) for c in MORSE], 130, MORSE.lower().split(), "word",
                  "timeunit=0.001", 50, down=0x10),
    "em4100": Case("em4100", {4: "data"}, [0x1234, 0x5678, 0x9A00, START, 0x1234, 0x5678, 0x9A00, 0x1234, 0x5678, 0x9A00],
                   24, ["Tag: 123456789A"] * 2, "tag:rowparity-err:colparity-err", "datarate=16:polarity=active-low", 50, down=0x10),
    "qi": Case("qi", {4: "qi"}, [1, 0x01, 0x80, 1, 0x03, 0x05], 80,
               ["Signal Strength: 128", "Checksum OK", "Control Error: 5", "Checksum OK"],
               "bytes-errors:packets-data:packets-checksum-ok:packets-checksum-err", "", 50, down=0x10),
    "microwire": Case("microwire", {4: "sk", 5: "cs", 6: "si", 7: "so"}, [0x2A, 0x07], 0.2,
                      microwire_read(0x2A) + microwire_read(0x07), "", device=2,
                      pushed=[EEPROM(0x2A), EEPROM(0x07)], down=0x70),
    "wiegand": Case("wiegand", {4: "d0", 5: "d1"}, [0xB7 << 8, 0x5A3C, 0x01 << 8, 0x8001], 70,
                    [f"26 bits {wiegand(0xB7, 0x5A3C)}", f"26 bits {wiegand(1, 0x8001)}"], "state", "", 500),
    "sda2506": Case("sda2506", {4: "clk", 5: "d", 6: "ce"}, [0x2A5C, 0x7F82], 1.5,
                    ["Write to 2A: 5C", "Write to 7F: 82"], "cmd", down=0x30),
    "tlc5620": Case("tlc5620", {4: "clk", 5: "data", 6: "load", 7: "ldac"},
                    [0 << 9 | 128, 1 << 9 | 1 << 8 | 64, 3 << 9 | 255], 0.1,
                    ["Setting DACA voltage to 1.65V", "Setting DACB voltage to 1.65V", "Setting DACD voltage to 3.29V"],
                    "voltage-update:invalid-cmd", down=0x30, still=(7,)),
    "st7735": Case("st7735", {4: "cs", 5: "clk", 6: "mosi", 7: "dc"},
                   [0x2A, 0x100, 0x102, 0x100, 0x181, 0x2C, 0x1F8, 0x00], 0.1,
                   ["2A", "00", "02", "00", "81", "2C", "F8"], "command:data", down=0xE0, still=(4,)),
    "seven_segment": Case("seven_segment", dict(enumerate("abcdefg")), [1, 2, 3, 4, 5, 6, 7, 8, 9, 0, 1], 1.2,
                          list(" 1234567890"), down=0xFF),
    "parallel": Case("parallel", {4: "clk", 0: "d0", 1: "d1", 2: "d2", 3: "d3"},
                     [0x1234, 0xFEDC, 0x0F0F, 0x8421, 0x0000], 0.1, ["1234", "fedc", "0f0f", "8421"], "words",
                     "wordsize=4", down=0x1F),
    "stepper": Case("stepper_motor", {4: "step", 5: "dir"}, [0x8000 | 20, 5], 8, stepper(), "", "", 5, down=0x30),
    "quadrature": Case("graycode", {4: "d0", 5: "d1"}, [10, 0x8000 | 6], 1, [str(n) for n in [*range(11), *range(9, 4, -1)]], "count", "",
                       down=0x30),
    "pwm": Case("pwm", {4: "data"}, [1250, START, wait(13000), 3750], 0.6,
                ["25.000000%", "100.0 μs"] * 3 + ["75.000000%", "100.0 μs"] * 2, down=0x10),
    "dht22": Case("am230x", {4: "sda"}, [reg(1, 0x10), START, 652, 351, 400, 0x8000 | 101], 24,
                  ["Humidity: 65.2 %", "Temperature: 35.1 °C", "Checksum: OK", "Humidity: 40.0 %",
                   "Temperature: -10.1 °C", "Checksum: OK"], "humidity:temperature:checksum", "", 50, device=1),
    "maple": Case("maple_bus", {4: "sdcka", 5: "sdckb"}, [8, 0x01, 0x00, 0x20, 0x09, 0x00, 0x00, 0x00, 0x01], 0.2,
                  ["Start pattern", "Size: 01", "SrcAP: 00", "DstAP: 20", "Cmd: 09", "Data: 00", "Data: 00", "Data: 00",
                   "Data: 01", "Cksum: 29", "End pattern"],
                  "start:end:size:source:dest:command:data:checksum:frame-error:checksum-error:size-error"),
    "pt2262": Case("rc_encode", {4: "data"}, [0b1000111000111000, 0b00111000], 22,
                   list("0f10f10f0f10") + ["Sync"], "bit-0:bit-1:bit-f:bit-U:bit-sync", "", 5, down=0x10),
    # Programs that were here before, judged until now by decoders of our own
    "uart": Case("uart", {4: "tx"}, [0x55, 0xA3, 0x00, 0xFF], 0.5, ["55", "A3", "00", "FF"], "tx-data:tx-warnings",
                 program="uart_tx.s"),
    "ws2812": Case("rgb_led_ws281x", {4: "din"}, [0x1234, 0x5600, 0xABCD, 0xEF01, 0x0203, 0x0000, START], 0.25,
                   ["#341256", "#ab00cd", "#01ef02", "#000300"], "rgb", down=0x10, program="ws2812.s"),  # sent green first
    "can": Case("can", {4: "can_rx"}, can_words(0x246, 0x35), 0.4,
                ["Identifier: 582 (0x246)", "Data length code: 1", "Data byte 0: 0x35",
                 f"CRC-15 sequence: 0x{can_crc(0x246, 0x35):04x}", "End of frame"],
                "id:dlc:data:crc-sequence:warnings:eof", "nominal_bitrate=500000", program="can_tx.s"),
    "dali": Case("dali", {4: "dali"}, [reg(1, 0x10), START, 0xFF05, 0x0180], 60,
                 ["Startbit: 1", "Raw data: FF", "Raw data: 05", "Startbit: 1", "Raw data: 01", "Raw data: 80"], "raw", "", 50,
                 pushed=[0x200, 0x200], program="dali_controller_code.s"),
    "nec": Case("ir_nec", {0: "ir"}, [0, 0xFB04, 0xF708], 110,
                ["Leader code", "Address: 0x04", "Address#: 0xFB", "Command: 0x08", "Command#: 0xF7"],
                "leader-code:addr:addr-inv:cmd:cmd-inv:warnings", "polarity=active-high:cd_freq=38000", 5, down=1,
                program="trial2_nec_tx.s"),
    "spi": Case("spi", {4: "clk", 5: "mosi", 6: "cs"}, [0xA500, 0x3C00, 0x8100], 0.1, ["A5", "3C", "81"],
                "mosi-data:warnings", down=0x10, still=(6,), program="spi_master.s"),
    "usb": Case("usb_signalling", {4: "dp", 5: "dm"}, [0xC380, 0x1234, START], 0.1,
                ["SYNC: 00000001", "PID: DATA0", "Databyte: 34", "Databyte: 12", f"CRC16: 0x{usb_crc([0x34, 0x12]):04X}"],
                "usb_packet=sync-ok:sync-err:pid:data:crc16-ok:crc16-err", "signalling=low-speed", down=0x10,
                stack=",usb_packet:signalling=low-speed", symbols="usb_signalling", program="usb_ls_tx_code.s"),
    "i2c": Case("i2c", {4: "scl", 5: "sda"}, [reg(1, 0x30), START, 0xA000, 0x5500], 0.5,
                ["Start", "Write", "Address write: 50", "ACK", "Data write: 55", "ACK", "Stop"],
                "start:address-write:data-write:ack:nack:stop:warnings", device=5, program="i2c_master.s"),
    "jtag": Case("jtag", {4: "tck", 5: "tms", 6: "tdi", 7: "tdo"}, [], 0.1,
                 [str(0x4BA00477 >> k & 1) for k in range(31)], "bit-tdo", device=4, pushed=[0x0477, 0x4BA0],
                 still=(6,), program="jtag_idcode.s"),  # sigrok shows a bit when the next clock ends it
    "mdio": Case("mdio", {4: "mdc", 5: "mdio"}, [0x5000 | 3 << 7 | 4 << 2 | 2, 0xBEEF], 0.1,
                 ["WRITE: BEEF PHYAD: 03 REGAD: 04"], "decode:frame-error", pushed=[0xA000], program="trial/mdio.s"),
    "onewire": Case("onewire_link", {4: "owr"}, [reg(1, 0x10), START], 3,
                    ["Reset", "Presence: true"] + [f"Bit: {0xCC >> k & 1}" for k in range(8)] + ["Bit: 1"] * 8,
                    device=3, pushed=[0xFF00], program="onewire.s"),
    "pd": Case("usb_power_delivery", {0: "cc1"}, [reg(21, 4), reg(20, 1), START, 0, 1, 0x0041], 4,
               ["SOP", "(r2) SNK[0]: GOOD CRC", f"CRC:{zlib.crc32(bytes([0x41, 0x00])):08x}", "EOP"],
               "sop:src:snk:crc:eop:warnings", down=1,
               program="stress_pd_tx.s"),
}


def build(sim):
    os.makedirs(BUILD, exist_ok=True)
    sources = sorted(glob.glob(f"{ROOT}/src/*.v") + glob.glob(f"{ROOT}/test/models/*.v")) + [f"{HERE}/bench.v"]
    defines = ["-DFUNCTIONAL", "-DSPLICE_SRAM_MODELS"]
    binary = f"{BUILD}/bench.vvp" if sim == "icarus" else f"{BUILD}/verilated/Vbench"
    if os.path.exists(binary) and all(os.path.getmtime(s) < os.path.getmtime(binary) for s in sources):
        return ["vvp", binary] if sim == "icarus" else [binary]
    print(f"building the RTL with {sim}...", flush=True)
    if sim == "icarus":
        subprocess.run(["iverilog", "-g2012", "-s", "bench", "-o", binary, *defines, *sources], check=True)
        return ["vvp", binary]
    command = ["verilator", "--binary", "--timing", "-O3", "-j", "0", "-Wno-fatal", "-Wno-lint", "-Wno-style",
               "-CFLAGS", "-std=c++20 -O2", "--top-module", "bench", "--Mdir", f"{BUILD}/verilated", *defines, *sources]
    # The frozen RTL reads two wires above their declaration. New versions of Verilator need telling that's fine,
    # and old ones don't know the flag
    for extra in (["-Wno-USEBEFOREDECL"], []):
        done = subprocess.run(command + extra, capture_output=True, text=True)
        if not done.returncode:
            break
    else:
        sys.exit(done.stdout[-3000:] + done.stderr[-3000:])
    return [binary]


def simulate(bench, name, case):
    """Returns the recording, a list of (cycle, levels), and the words the program pushed to the host."""
    with open(f"{ROOT}/model/firmware/{case.program or f'sigrok/{name}.s'}", encoding="utf-8") as text:
        prog = assemble(text.read())
    host = list(case.host)
    if prog.nctx > 1:
        host = [reg(0, prog.nctx - 1)] + [
            reg(first + half, pc >> 8 * (1 - half) & 0xFF)
            for first, pc in zip((4, 16, 18), prog.ctx) for half in (0, 1)] + host
    for path, words in ((f"{BUILD}/{name}.hex", prog.words), (f"{BUILD}/{name}.host", host)):
        with open(path, "w", encoding="utf-8") as out:
            out.write("".join(f"{w:x}\n" for w in words))
    done = subprocess.run(
        [*bench, f"+prog={BUILD}/{name}.hex", f"+words={len(prog.words)}", f"+host={BUILD}/{name}.host",
         f"+host_words={len(host)}", f"+cycles={case.cycles}", f"+device={case.device}", f"+down={case.down:x}",
         f"+trace={BUILD}/{name}.txt"], capture_output=True, text=True, check=True, timeout=1800)
    with open(f"{BUILD}/{name}.txt", encoding="utf-8") as text:
        trace = [(int(t), int(v, 16)) for t, v in (line.split() for line in text)]
    return trace, [int(line[5:], 16) for line in done.stdout.splitlines() if line.startswith("host ")]


def decode(name, case, trace, show=None):
    """Writes the recording as an analyser sampling every `rate` cycles would, and returns sigrok's lines."""
    scale, down = {1: ("1 ns", 20), 5: ("100 ns", 1), 50: ("1 us", 1), 500: ("10 us", 1)}[case.rate]
    path = f"{BUILD}/{name}.vcd"
    with open(path, "w", encoding="utf-8") as out:
        out.write(f"$timescale {scale} $end\n")
        for line in case.lines:
            out.write(f"$var wire 1 {chr(65 + line)} line{line} $end\n")
        out.write("$enddefinitions $end\n")
        before = {}
        for t, levels in trace:
            changed = [f"{levels >> n & 1}{chr(65 + n)}" for n in case.lines if before.get(n) != levels >> n & 1]
            before = {n: levels >> n & 1 for n in case.lines}
            if changed or t == trace[-1][0]:
                out.write(f"#{t // case.rate * down}\n" + "".join(c + "\n" for c in changed))
    channels = ":".join(f"{channel}=line{n}" for n, channel in case.lines.items())
    command = ["sigrok-cli", "-I", f"vcd:downsample={down}", "-i", path,
               "-P", f"{case.decoder}:{channels}" + (f":{case.options}" if case.options else "") + case.stack]
    show = case.show if show is None else show
    if show:
        command += ["-A", show if "=" in show or show == case.symbols else f"{case.decoder}={show}"]
    done = subprocess.run(command, capture_output=True, text=True, check=True)
    if done.stderr.strip():  # an exception inside the decoder, which a damaged recording can cause
        return ["the decoder stopped: " + done.stderr.strip().splitlines()[0]]
    return [line.split(": ", 1)[1] for line in done.stdout.splitlines()]


def drop_pulse(trace, line):
    """The recording without one pulse on one line, two fifths of the way through, or None if the line has none."""
    edges = [t for (_, a), (t, b) in zip(trace, trace[1:]) if (a ^ b) >> line & 1]
    if len(edges) < 2:
        return None
    k = len(edges) * 2 // 5
    return [(t, v ^ (1 << line) if edges[k] <= t < edges[k + 1] else v) for t, v in trace]


def check(bench, name, case):
    trace, pushed = simulate(bench, name, case)
    got = decode(name, case, trace)
    if len(got) != len(case.want) or any(w not in (g, ANY) for g, w in zip(got, case.want)):
        return f"sigrok says {got}\n    expected    {case.want}"
    if case.pushed is not None and pushed != case.pushed:
        return f"the host got {[hex(w) for w in pushed]}, expected {[hex(w) for w in case.pushed]}"
    for line, channel in case.lines.items():
        if line in case.still:
            continue
        damaged = drop_pulse(trace, line)
        if damaged is None:
            return f"line {line} ({channel}) never moved, so the case doesn't test it"
        if decode(name, case, damaged, case.symbols) == (decode(name, case, trace, case.symbols) if case.symbols else got):
            return f"the control failed: sigrok gives the same answer with a pulse missing on {channel}"
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("cases", nargs="*", metavar="case")
    parser.add_argument("--sim", choices=("verilator", "icarus"), default="verilator")
    parser.add_argument("--show", action="store_true", help="print sigrok's whole output, without checking")
    opts = parser.parse_args()
    unknown = [c for c in opts.cases if c not in CASES]
    if unknown:
        sys.exit(f"no such case: {', '.join(unknown)}. There are: {', '.join(CASES)}")
    bench, failed = build(opts.sim), []
    for name in opts.cases or CASES:
        case = CASES[name]
        if opts.show:
            trace, pushed = simulate(bench, name, case)
            print(f"== {name}", *decode(name, case, trace, ""), f"host: {[hex(w) for w in pushed]}", sep="\n")
            continue
        error = check(bench, name, case)
        print(f"{'FAIL' if error else 'ok  '} {name} ({case.decoder})" + (f"\n    {error}" if error else ""), flush=True)
        failed += [name] if error else []
    if not opts.show:
        count = len(opts.cases or CASES)
        print(f"{count - len(failed)} of {count} pass")
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
