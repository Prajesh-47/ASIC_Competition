# SPDX-FileCopyrightText: © 2026 Prajesh-47
# SPDX-License-Identifier: Apache-2.0
"""Writes demo/gallery/*.svg: firmware from model/firmware run on the golden model, one diagram each.

    python demo/gallery.py              # all of them (about a minute and a half: NEC and DALI are long)
    python demo/gallery.py uart_tx can  # just these
    python demo/gallery.py --list

A scenario may also write a file into demo/: spi_capture writes spi_flash_read.vcd, for PulseView.
Each scenario also checks what its decoders read back against what was sent, and the script exits 1 if
any check fails. Output is deterministic: the same inputs give the same bytes.
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import splicedemo  # noqa: E402

OUT = os.path.join(HERE, "gallery")


def main(argv):
    if "--list" in argv:
        for s in splicedemo.SCENARIOS.values():
            print(f"{s.key:12s} {s.file:24s} {s.title}")
        return 0
    keys = argv or [k for k, s in splicedemo.SCENARIOS.items() if s.gallery]
    os.makedirs(OUT, exist_ok=True)
    failed = 0
    for key in keys:
        start = time.time()
        _, fig = splicedemo.run_scenario(key)
        svg = fig.svg()
        path = os.path.join(OUT, f"{key}.svg")
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(svg)
        for name, text in fig.files.items():  # the capture demo's VCD goes next to this script
            with open(os.path.join(HERE, name), "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
        bad = [c for c in fig.checks if not c[1]]
        failed += len(bad)
        status = "ok" if not bad else "FAILED " + "; ".join(f"{n}: {d}" for n, _, d in bad)
        print(f"{key:12s} {len(svg.encode()):6d} bytes  {time.time() - start:5.1f} s  "
              f"{len(fig.checks)} checks {status}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
