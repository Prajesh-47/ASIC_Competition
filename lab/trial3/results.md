# Blind trial 3: results

*On the frozen chip (`v2.1-freeze`, bf134be). Firmware, device models and tests only: no change to `src/`, the
ISA or the assembler on any branch. Per-protocol reports: [`1553.md`](1553.md), [`spacewire.md`](spacewire.md),
[`flexray.md`](flexray.md), [`adb.md`](adb.md), [`ltc.md`](ltc.md).*

## Summary

**Four of five picks meet their required tier in simulation. SpaceWire works as a complete link, but at 2.08
Mbit/s, not the required 10.** No pick's interop criterion (real testers, cables, Macs, controllers) can be
tested without silicon, and every report says so.

| # | Protocol | Required tier | Stretch tier | RTL tests (rerun by the lead) | Program words | Contexts |
|---:|---|---|---|---|---|---|
| 1 | MIL-STD-1553B | **Pass**: RT and BC, every format, required mode codes, all error cases, response 7.64-7.72 µs | Monitor beside the RT: partial. Dual bus: not attempted (3 words left) | 14/14 | RT 509, BC 368 (separate loads) | 1 |
| 2 | SpaceWire | **Partial**: full link (DS coding, exchange-level state machine, all five error kinds, FCT credit, EEP, time-codes) at **2.08 Mbit/s; 10 Mbit/s fails**. Disconnect detection 800-1100 ns, 13 of 15 phases inside 727-1000 ns | Second link: not attempted | 11/11 | 511 | 3 |
| 3 | FlexRay 2.5 Mbit/s | **Pass**: monitor (all 128 payload lengths on the model, 14 error cases flagged separately); non-coldstart node joins, sends in its slot at the action point, offset correction | Not attempted (rate correction, 5 Mbit/s, channel B, DTS) | 9/9 | Monitor 350, node 496 | 2 |
| 4 | Apple Desktop Bus | **Pass**: host, and keyboard plus mouse on one wire; SRQ, collision, full address resolution with two devices at 3 | (none in the picks beyond interop) | 8/8, model 11/11 | Host 412, devices 254 | 1 / 2 |
| A1 | LTC (for GPIB) | **Pass**: reader 0.1-10x forward and reverse with no preset (model; 4-10x on RTL), all four rates, every field and flag, corrupted frames rejected, ±10% jitter; generator drop-frame and polarity bit. 4 stricter recovery checks of the agent's own fail (below) | (none in the picks beyond interop) | 5/5, model 96/100 | Reader 240, generator 172 (412 together) | 3 + 1 |

Every RTL count above is from the lead's own rerun of each branch's final commit, not from the agent's report.

## How each pick was judged

- Device models, bus models and checkers were written from each standard and from `picks.md`'s pass criteria,
  not from the firmware, with the standard's sections cited next to each limit.
- Every required criterion has a test, or a line in its report saying why simulation can't test it.
- Where a stricter check than the picks' failed, it was left failing and reported. LTC: a splice loses the frame
  after the cut too, a lost cell edge can lose the next frame, and instant 1→10x and 10→0.25x steps lose 1-2
  frames while relocking. The picks ask none of these; ramps and scrubbing pass.
- LTC's slow speeds ran on the golden model only: 0.1x is about 39 M cycles a frame, too slow for RTL here.

## Time to first working frame

The picks were opened 2026-11-30 15:13:38Z. The first session stopped at about 15:42Z; work resumed
2026-12-04 18:00Z, and was cut again by a usage limit from about 22:00Z to 23:34Z.

| Protocol | First frame on RTL | Active time |
|---|---|---|
| 1553 RT | 2026-11-30 15:41:13Z | 27 min 35 s (BC: about 1 h 33 min) |
| ADB | 2026-12-04 18:03:56Z (device); host 18:19:50Z | about 32 min |
| LTC | 2026-12-04 18:11:02Z | about 39 min |
| FlexRay | 2026-12-04 18:24:01Z | about 52 min |
| SpaceWire | 2026-12-05 07:29Z | at most 13 h 29 min, less the usage-limit gap |

1553's RT time is not comparable with the others: a 1553 RT had been built in the designer's stress trial
before the picks were opened (disclosed in `README.md`).

## Gaps the chip showed, across the five

| Gap | Hit | Silicon fix |
|---|---|---|
| **Program memory.** 512 words is full: 1553 RT 509, SpaceWire 511, FlexRay node 496; ADB host and devices, and 1553 RT and BC, can't share one image | 4 of 5 | More words, or a second macro; denser encodings (a one-word shift by n) |
| **No tick from two lines.** SpaceWire's clock is D xor S; software DS decoding is what caps it at 2 Mbit/s | 1 (the one failure) | A tick on any edge of a line pair, or a `CODE ds` mode in the line coder |
| **Four registers** | 3 (FlexRay, 1553, LTC: no sliding sync search) | More registers per context |
| **`TCAP` and the timer saturate at 65,535 cycles (1.31 ms)** | 2 (ADB reset ≥ 3 ms; LTC counts samples in firmware instead, which takes 3 contexts) | A prescaler, or a 24-bit `TCAP` |
| **The biphase receiver needs its rate preset** | 1 (LTC varispeed) | An auto-ranging `CODE` receive |
| **Contexts share the instruction rate**: a fast receiver can't share the chip | 2 (1553, SpaceWire) | A word-level receiver, or more than one instruction a cycle |
| **One host FIFO, in order**: ADB's mouse words wait behind unread keys | 1 | Tagged pull or `PEEK` |
| **16-bit CRC unit**: FlexRay's 24-bit CRC costs about 7 slots a bit | 1 | A 24/32-bit CRC mode |
| **One `CALL` level** | 2 (ADB, 1553), words only | A small return stack |

## What simulation can't show

Interop with real equipment (a 1553 tester, a STAR-Dundee brick, commercial FlexRay controllers, a Macintosh,
an LTC reader), the long soak counts (10^6 messages, 10^5 cycles, 10 minutes), pad and transceiver skew, and
real edges. There is no board and no silicon yet.

## Disclosures

- **Who did the work.** Each protocol was built by a separate Claude Opus 5.5 agent, briefed only with the
  picks, the repository and the rules above. The lead (also Claude) reran every test and wrote this page.
- **FlexRay's spec version.** v3.0.1 isn't freely available; the bench was written from v2.1 Rev A, whose coding,
  CRCs and sync algorithm the agent believes v3.0.1 kept. The cluster configuration is the agent's own, standing in
  for the examiner's.
- **1553 section numbers** are cited from memory and marked so in the bench.
- **One fix after the agents finished:** FlexRay's node firmware needed the bench's `-D` values to assemble, which
  failed the repository's "every firmware file assembles" test. Defaults equal to the bench's configuration were
  added (304c50b); the words are identical, so the RTL results stand.
