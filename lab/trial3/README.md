# Third blind adaptability trial, on the frozen v2.1 chip

*Opened 2026-11-30, after the `v2.1-freeze` tag (bf134be, every CI job green: test 46374744013, gds
46374743799, docs 46374743868).*

## The picks

`picks.md` is the examiner's file, added unchanged. It was written on 2026-11-15 by a different model (Claude
Opus), given only the competition's public description and the list of protocols already done, and kept
outside the repository until the freeze tag existed. Its SHA-256 was recorded in `docs/roadmap.md` on the day
it was written:

```
$ sha256sum lab/trial3/picks.md
25aac0e1b4306804c6071d3123f2878f1ef48e2163ac6ee1cfd35837f0a9f201  lab/trial3/picks.md
```

## Rules

- The chip is `v2.1-freeze`. No change to `src/`, the ISA or the assembler. Firmware, device models and tests only.
- Device models are written from the standard and from `picks.md`'s pass criteria, not from the firmware.
- Each protocol records the time from opening the picks to its first working frame.
- Results are reported against each pick's required tier and its stretch tier separately, and say plainly what
  simulation can't show. Every pick asks for interop with real equipment (a 1553 tester, a STAR-Dundee brick,
  commercial FlexRay nodes, a real Macintosh, a commercial LTC reader), and there is no silicon or board yet.

## Substitutions and disclosures

**Primary 5, IEEE 488 (GPIB), is replaced by Alternate 1 (LTC), under the picks' own pin rule.** The device role
needs 8 bidirectional DIO lines, about 7 receive lines (ATN, IFC, REN, DAV, NRFD, NDAC, EOI) and about 5 drive
lines (DAV, NRFD, NDAC, EOI, SRQ). SPLICE's engine has 8 bidirectional lines (L0-L7, all taken by DIO), 4
inputs (AUX_IN, L8-L11) plus TRIG_IN, and 4 outputs (AUX_OUT): two inputs and one output short. Tiny Tapeout
fixes the pin count, so no firmware can close the gap. Moving the control lines to bidirectional transceivers
(SN75161B) would need 8 more bidirectional pins, which don't exist. The 200 ns ATN deadline (10 cycles at 50
MHz) is also a problem for a firmware poll, but the pin count decides it first.

**Primary 1, MIL-STD-1553B, overlaps the designer's stress trial.** A 1553 remote terminal was built on
2026-11-28 (`model/firmware/stress_1553_rt.s`, `lab/explore/stress-pool.md`), before this file was opened, from
a pool the designer chose. Trial 3's 1553 is written fresh and covers more (the bus controller, every mode code,
the error cases), but the earlier experience is disclosed, and its time-to-first-frame isn't comparable with
the others.

## Protocols

| # | Protocol | Required | Branch |
|---:|---|---|---|
| 1 | MIL-STD-1553B | RT and BC, one bus | `trial3/1553` |
| 2 | SpaceWire, 10 Mbit/s | One link: DS coding, exchange-level state machine, flow control | `trial3/spacewire` |
| 3 | FlexRay, 2.5 Mbit/s | Passive monitor, and a non-coldstart node on channel A | `trial3/flexray` |
| 4 | Apple Desktop Bus | Host, and a two-device (keyboard and mouse) emulation | `trial3/adb` |
| A1 | SMPTE/EBU LTC (for GPIB) | Reader and generator | `trial3/ltc` |

Results go in `results.md` here, and then in `docs/adaptability.md`.
