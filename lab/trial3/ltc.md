# Trial 3, Alternate 1: SMPTE/EBU linear timecode (LTC), reader and generator

*Branch `trial3/ltc`, on `v2.1-freeze`. Firmware and tests only: no change to `src/`, the ISA or the
assembler. Golden model and RTL simulation (Icarus). No board, no real LTC equipment.*

**Answer: every required criterion that simulation can test passes, mostly on the golden model.** The reader
locks with no rate preset at 24, 25, 29.97 DF and 30 frame/s, from 0.1x to 12x (40x as a limit probe),
forward and backward, through varispeed ramps and a scrub that reverses direction. It passes the 64 data bits
of each good frame and a direction flag to the host, and it drops every damaged frame tried. The generator
counts timecode by itself, drop frame included, and sets the polarity bit in every frame. Three stricter
checks of my own fail: after a splice, after a lost cell-edge transition, and after an instantaneous speed
step, the reader also loses one or two good frames after the damage before it relocks. Nothing false was
ever reported.

**Not all of it ran on RTL.** RTL ran the reader at 4x to 10x and the generator at 1x and 10x. The 0.1x-12x
sweep, the 1x jitter cases and most damage cases ran on the golden model only. RTL under cocotb ran at 2,000
to 5,000 cycles a second here, and 0.1x at 24 frame/s takes 39 M cycles for one frame.

## What was built

| Part | File | Contexts | Words |
|---|---|---:|---:|
| Reader, context 0: edges to bits (sample counting, cell estimate) | `model/firmware/trial3_ltc_reader.s` | 1 | 97 |
| Reader, context 1: sync hunt in both directions, 64 bits + closing sync, zero parity | same | 1 | 98 |
| Reader, context 2: only good frames go to the host, in frame order | same | 1 | 45 |
| Generator: biphase-mark through `CODE bmc`, self-counting timecode, drop frame, polarity bit | `model/firmware/trial3_ltc_gen.s` | 1 | 172 |
| Reader and generator in one image (the loopback tests) | both | 4 | 412 of 512 |

**Pins:** RX on L0 (`uio[0]`), TX on L4 (`uio[4]`), push-pull. **Routing:** context 0 → link 0 → context 1 →
link 1 → context 2 → host. The generator uses the host FIFO (registers 20 = 0x24, 21 = 0x09).

**Host interface.** Reader: 5 words for each good frame. Data words 0-3 come first, with bit k of the frame at
bit k%16 of word k/16, so the host reads hours, minutes, seconds, frames, the 8 user-bit groups and the DF,
CF and BGF flags straight from them. A status word follows (0 forward, 2 backward). Generator: the host
pushes the half-cell period in cycles (13021, 12500, 10427 or 10417) and the first frame's 4 words. From
then on it runs without the host.

### How the reader measures long cells (the TCAP limit)

`TCAP` and the period timer saturate at 65,535 cycles (1.31 ms, `docs/roadmap.md`). The line coder's
biphase receive (`CODE bmc` with `sync`) also needs the bit period set in advance. At 0.1x and 24 frame/s a
cell is 5.2 ms (260,417 cycles), and at 10x and 30 frame/s a half cell is 42 us. That is a 125:1 range with
no preset, so the reader uses neither.

- **Sampling.** Context 0 samples RX every 24 of its own slots (P = 72 cycles with 3 contexts, 96 with 4)
  and counts samples between edges in a 16-bit register.
- **Classing each interval.** Each interval is compared with a running cell estimate B. An interval shorter
  than 3B/4 is the first half of a 1, and the second half must follow. Anything longer is a whole cell (a 0).
- **Tracking speed.** B moves 1/8 of the way toward each whole cell measured. It jumps straight to an
  interval longer than 1.5B (the tape slowed) and to a 1 shorter than B/2 (it sped up).
- **Range.** The counter holds up to 8,000 samples, because 8B must fit in 16 bits. That reaches about
  0.045x at 24 frame/s with 3 contexts.
- **Speed limit.** The top speed is set by the sample period against a half cell, and by the edge routine,
  which must finish within 2 sample periods. If it runs over, the missed tick is counted back in through `M`.

## Pass criteria (picks.md, Alternate 1, required tier)

**Where the results come from:**
- **Model** means `python test/test_t3_ltc.py <kind>` on the golden model. The project's differential tests
  check that model cycle-exact against the RTL.
- **RTL** means `cd test && make -B COCOTB_TEST_MODULES=test_t3_ltc`.
- **Speed and jitter counts:** these cases ran twice. The first run used the reader as committed at
  7a9bbe9, without the CF/BGF check. The second run had the CF/BGF check, with a variant of the "short 1"
  rule. Both passed 64/64 speed and 16/16 jitter cases.
- **Why they still hold for the final reader.** The final reader differs from 7a9bbe9 only in its `MAXC`
  constant (4000 → 8000). The comparison instruction is the same, and no interval in those cases reaches
  4,000 samples (the longest is 3,617, at 0.1x and 24 frame/s), so every cycle is the same.
- **Damage, varispeed and generator cases** ran on the final firmware.

| Criterion | Result | Evidence |
|---|---|---|
| Biphase-mark; 80-bit frame ending in 0011 1111 1111 1101 | **Pass** | Generator: a reference decoder checks that every interval is a half or a whole cell within 2%, and finds the sync word between frames (`gen_check`; RTL `test_ltc_generator_*`). Reader: decodes tapes built from the standard's layout (`frame_bits`) |
| 24, 25, 29.97 DF and 30 fps | **Pass** | Model: every rate in the speed, jitter and generator cases. RTL: reader at 30 and 29.97 DF; generator in the 30 family at 10x, and at 25 at 1x |
| Reader locks 0.1x to 10x with no preset, forward and reverse | **Pass on the model, partial on RTL** | Model `speed`: 4 rates × {0.1, 0.2, 0.5, 1, 2, 5, 10, 12}x × both directions, **64/64**. RTL: `test_ltc_reader_10x_forward_and_reverse` (10x forward, 8x backward) and `test_ltc_reader_jitter_and_damage` (4x and 5x). Varispeed on the model: `ramp` 0.5→10x, 10→0.3x and 1→6x backward, and `scrub` (2x, stop, 3x backward, 0.5x forward), **4/4** |
| Reverse identified by the sync word backwards | **Pass** | Status 2 on every backward frame, checked in every reverse case and in the scrub |
| Report HH:MM:SS:FF, user bits, DF, CF, BGF | **Pass** | All 64 data bits go to the host. Every tape frame carries random user bits, CF and BGFs, and `check_reader` compares tc, user bits, DF, CF and all three BGFs for each frame reported |
| Reject corrupted frames | **Pass** | Model `damage`, 6 cases: a data bit flipped (still valid biphase, but the zero count is odd), a lost cell-edge transition, a lost mid-cell transition, a glitch, a 10-cell splice, a 3-cell dropout. The damaged frame was never reported, and every frame that was reported is on the tape with the right fields. RTL: a lost transition at 5x (`test_ltc_reader_jitter_and_damage`) |
| Jitter ±10% of the bit cell at 1x | **Pass on the model** | Model `jitter_worst`: every transition moved 10% of a cell, alternately late and early, so a half cell spans 0.3-0.7 and a whole cell 0.8-1.2. `jitter_rand`: uniform ±10% per transition. All 4 rates, both directions, **16/16**. RTL: the same worst case at 4x |
| Generator: correct drop-frame counting | **Pass** | Model `gen` **8/8**: 00:00:59:27 → 00:01:00:02 (00 and 01 dropped), 00:09:59:28 → 00:10:00:00 (kept), 09:59:59:28 → 10:00:00:00, wraps at 23:59:59 at 30 and 25, 13:59:59 → 14:00:00:00 at 24, plus the 4-context image and a loopback. RTL: `test_ltc_generator_drop_frame_fast` (00 and 01 dropped at minute 1) and `test_ltc_loopback_four_contexts` (00:10:00:00 kept) |
| Generator: polarity bit (27 at 30, 59 at 25) for an even number of zeros | **Pass** | `gen_check` asserts an even zero count in every frame, and checks the BGF bits at their positions for each rate family. RTL at 25 (bit 59) and 29.97 (bit 27) |
| Interop with a commercial reader or DAW; varispeed tape source | **Not testable in simulation** | Needs real equipment and silicon. Varispeed and scrub are only modelled (`ramp`, `scrub`) |

### My stricter checks that fail (not picks.md criteria)

These cases check that the reader recovers quickly. They don't check whether it rejects damage.

| Case | Expectation | Result |
|---|---|---|
| `damage cut` (10 cells spliced out of frame 3) | frames 4 and 5 reported | **Fail**: frame 3 rejected, frame 4 lost, frame 5 reported. Frame 4's leading sync word was read as part of the cut frame. The reader looks for sync only between frames, never inside the 80 bits it has already taken |
| `damage drop_edge` (a lost cell-edge transition) | frames 4 and 5 reported | **Fail** on the final tape data: frame 4 lost as well. The interval spans 1.5 or 2 cells, so B jumps to it and needs most of a frame to settle. On the earlier tape data (other user bits) the same case passed, so the outcome depends on the data |
| `step` 1x → 10x and 10x → 0.25x, instantaneous | consecutive frames | **Fail**: 2 frames lost (1→10x) and 1 lost (10→0.25x) while relocking. A sudden 10:1 step isn't physical. The ramps, which are, pass |

A variant that forgets B on a short 1, rather than jumping to it, relocked the 1→10x step one frame sooner. It
also passed the drop_edge case on the earlier tape data, but on the final tape data it lost the frame after
a lost edge as well. I kept the original rule.

## Measured margins

- **Jitter, worst case** (alternating displacement): ±10% passes at every rate in both directions. At 30
  frame/s and 1x, ±12% fails. No fixed-threshold biphase decoder can pass ±12.5% of this kind, because a half
  cell then grows to 0.75 of a cell and a whole cell shrinks to 0.75. **Uniform random jitter:** ±12% passes
  and ±14% fails. All these limit runs used the 7a9bbe9 reader, whose decoding is the same as the final one
  at these intervals.
- **Speed:** 0.1x to 12x at every rate in both directions (required: 0.1x to 10x). As limit probes, 30 frame/s
  passed at 15, 20, 25, 30 and 40x (40x in both directions) and failed at 50x and above. At 50x a half cell is
  208 cycles, about 3 samples. The low end is set by the counter: about 0.045x at 24 frame/s with 3 contexts.
  A 0.05x probe was started but didn't finish before the end of the session.
- **Generator rate error:**

  | Frame rate | Error | Why |
  |---|---:|---|
  | 25 | 0 ppm | |
  | 29.97 | +8 ppm | 10427 cycles against 10427.08 |
  | 30 | -32 ppm | 10417 cycles against 10416.67 |
  | 24 | -13 ppm | |

  The half cell is a whole number of cycles, which causes these errors. Edges land on the exact cycle, with
  RTL and model in agreement.
- **Startup:** the first good frame is reported once a full sync word has been read, which takes 1 to 2
  frames.

## Gaps this exposed (ranked)

1. **The timer and `TCAP` stop at 65,535 cycles (1.31 ms).**
   - *What it blocks:* the natural design, either `TSRC` on both edges with `TCAP` for each interval, or
     `CODE bmc` with `sync`, only works down to about 0.25x at 24 frame/s.
   - *What it costs:* the reader times cells by polling instead, which takes a whole context and limits
     resolution to the sample period.
   - *Silicon fix:* a 2-4 bit prescaler on the period timer and `TCAP`, or a 24-bit `TCAP` read in two halves.
     This is the roadmap's known item ("2 of 4"), and LTC is the first protocol here that needs it.
2. **The biphase receiver needs its rate set in advance.** `CODE bmc` with `sync` can't follow a 125:1
   speed range. *Silicon fix:* an auto-ranging mode that classes intervals against a running estimate in
   hardware, doing what context 0 does in 97 words.
3. **The receiver takes three contexts.** The split into edges, framing and filtering keeps each context's
   worst path short. It leaves exactly one context for the generator and none for anything else. *Silicon
   fix:* fixing gap 1 or 2 would remove context 0.
4. **There is no sliding sync search.** Searching for sync at every bit position while also framing needs
   5 registers of history, and a context has 4 plus SR and TO. As a result, a splice also costs the next
   frame. *Silicon fix:* a hardware 16-bit pattern match on the received bit stream (the reserved `MATCH`),
   or more registers.
5. **The generator's rate is a whole number of cycles.** 29.97 and 30 frame/s come out within 32 ppm, which
   LTC readers accept. *Silicon fix:* a fractional period (a phase accumulator) would make them exact.

## Time to first frame

| Event | Time (UTC) |
|---|---|
| Picks opened | 2026-11-30 15:13:38Z |
| First session stopped | about 15:42Z (28 min 22 s active) |
| Work resumed | 2026-12-04, about 18:00Z |
| **First working frame on RTL** | **2026-12-04T18:11:02Z** |

The first frame was the reader at 30 frame/s and 10x, 4 frames, running the 11-30 firmware unchanged.

- **Active time:** about 39 min (28 min 22 s + 11 min 02 s).
- **Wall clock:** 4 days 2 h 57 min.

## Bugs found on the way

| # | What | Where | Found by |
|---:|---|---|---|
| 1 | The reader check required consecutive frames, while the damage cases require the damaged frame to be missing, so every damage case failed by construction. Damage checks now allow a gap but still forbid reordering or inventing frames. The RTL damage test had the same contradiction | Test | Model `damage`; RTL `test_ltc_reader_jitter_and_damage` |
| 2 | The reader check didn't compare the CF and BGF flags, and the tapes had them all zero | Test | Review, before the first sweep |
| 3 | The counter range was 4,000 samples, leaving 10% margin at 0.1x and 24 frame/s. Raised to 8,000, the 16-bit limit for 8B | Firmware | Review |
| 4 | The splice case bypassed the reader check (it only collected tc values). It now uses the full check | Test | Review |

## What simulation can't show

- **Interop:** a commercial LTC reader or DAW locking to the generator, and the reader on real varispeed and
  scrubbed tape.
- **The analog signal.** LTC off tape is a slow, rounded, noisy analog signal. The reader needs a comparator
  or Schmitt input in front of the pad, and the generator needs an RC to meet the rise-time spec (picks.md
  allows it). Neither was modelled: the testbench edges are clean, with jitter only in time.
- **Real tape faults:** wow and flutter, and level dropouts that produce runt pulses rather than missing
  transitions.
- **Pad behaviour on CMOS5L** (the limits in `docs/architecture.md` are provisional), and the silicon itself.
- **Most of the speed range on RTL:** the slow cases and the 1x jitter cases ran only on the golden model,
  because RTL was too slow to run them.

## Running it

```
cd test && make -B COCOTB_TEST_MODULES=test_t3_ltc          # RTL, 5 tests
.venv/bin/python test/test_t3_ltc.py sweep                  # golden model, 100 cases (1-2 h on 13 cores)
.venv/bin/python test/test_t3_ltc.py speed|jitter|damage|vari|gen   # one group
.venv/bin/python test/test_t3_ltc.py limits                 # beyond picks.md: jitter and speed limits
```

On RTL each test ran in its own build (`SIM_BUILD=sim_build/ltcN COCOTB_RESULTS_FILE=res_ltcN.xml
COCOTB_TEST_FILTER=...`) so that all 5 could run in parallel. **All 5 RTL tests pass on the final firmware** (TESTS=1 PASS=1 FAIL=0 for
each run): reader at 10x forward and 8x backward; the generator's drop frame at 10x; the generator at 25
frame/s and 1x across midnight; the 4-context loopback; and the reader with ±10% worst-case jitter at 4x
plus a lost transition at 5x. In the last test the damaged frame (01:59:58:23) is dropped, and :22, :24 and
01:59:59:00 are reported.

Golden model, final firmware and checks: damage 4/6, varispeed 4/6 (ramps and scrub pass; both steps
fail), generator 8/8. The three failures are the stricter recovery checks in the table above. Speed 64/64
and jitter 16/16, as explained under the pass criteria.
