# SPDX-FileCopyrightText: © 2026 Prajesh-47
# SPDX-License-Identifier: Apache-2.0
"""The submission demos, one command each, on the golden model. Standard library only.

    python demo/run_demos.py               # all six, about 15 s
    python demo/run_demos.py uart_mitm     # one of them
    python demo/run_demos.py --list

Each demo runs its firmware from model/firmware against device models, decodes the lines, and prints every
check it makes; the script exits 1 if any fails. It also writes the demo's diagram to demo/gallery/ (and the
capture demo's VCD to demo/), the same files gallery.py writes.
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import splicedemo  # noqa: E402

DEMOS = {
    "uart_mitm": "UART man-in-the-middle: every sensor reading from chip A reaches chip B as 85 C, "
                 "with its check byte repaired so B accepts it",
    "spi_mitm": "SPI man-in-the-middle: the controller reads register 3 and gets 0x55; the target answered 0x19, "
                "and everything else passes untouched",
    "can_mitm": "CAN man-in-the-middle: a node's frames reach the bus 32 bits later, with ID 0x123's first byte "
                "rewritten and its CRC and stuffing made again",
    "i2c_nack": "I2C fault injection: the controller sees a NACK on the 3rd byte, though the target ACKed it",
    "uart_i2c": "Protocol bridge: UART bytes in context 0 become I2C writes in context 1, through a link "
                "FIFO, with no host",
    "spi_capture": "Capture to PulseView: an SPI flash read recorded by the capture unit and written as a VCD",
}


def main(argv):
    if "--list" in argv:
        for key, what in DEMOS.items():
            print(f"{key:12s} {splicedemo.SCENARIOS[key].file:22s} {what}")
        return 0
    keys = argv or list(DEMOS)
    unknown = [k for k in keys if k not in DEMOS]
    if unknown:
        print(f"unknown demo {', '.join(unknown)}; try --list")
        return 2
    os.makedirs(os.path.join(HERE, "gallery"), exist_ok=True)
    failed = 0
    for key in keys:
        start = time.time()
        _, fig = splicedemo.run_scenario(key)
        print(f"== {key}: {DEMOS[key]}")
        print(f"   firmware model/firmware/{splicedemo.SCENARIOS[key].file}, {time.time() - start:.1f} s")
        for name, ok, detail in fig.checks:
            failed += not ok
            print(f"   {'pass' if ok else 'FAIL'}  {name}" + (f": {detail}" if detail and not ok else ""))
        outputs = {os.path.join("gallery", f"{key}.svg"): fig.svg(), **fig.files}
        for name, text in outputs.items():
            with open(os.path.join(HERE, name), "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            print(f"   wrote demo/{name}")
    print("all demos passed" if not failed else f"{failed} check(s) FAILED")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
