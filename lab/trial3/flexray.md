# Trial 3, primary 3: FlexRay at 2.5 Mbit/s, channel A

*Branch `trial3/flexray`, from main d0c168d (the `v2.1-freeze` chip). Firmware, device models and tests only: no
change to `src/`, the ISA or the assembler. RTL simulation (Icarus) and the golden model; no board, no
commercial FlexRay node.*

**Answer: the required tier works on RTL, with two simplifications in the node that are stated below.** A
passive monitor decodes every frame (all 128 payload lengths, 0 to 254 bytes) and flags header-CRC, frame-CRC,
coding and length errors separately; on glitches and asymmetric delays it decodes every frame the spec's own
8-sample, 5-vote decoder decodes at all sample phases. A non-coldstart node joins a running two-node cluster,
checks two double cycles of startup frames, and sends its static frame in its slot at the action point with
the right header, cycle count and frame CRC, with offset correction, inside the slot with the cluster 1400 ppm
fast or slow against it. **None of the stretch tier was done** (rate correction, 5 Mbit/s, channel B, DTS),
and the reasons are chip limits, ranked at the end. Nothing here has met real FlexRay hardware.

## Files and how to run

| File | What |
|---|---|
| `model/firmware/trial3_flexray_rx.s` | Context 0: the decoder, shared by the monitor and the node. 113 words |
| `model/firmware/trial3_flexray_mon.s` | Context 1 of the monitor: CRCs, length, report. 237 words (generated) |
| `model/firmware/trial3_flexray_node.s` | Context 1 of the node: integration, schedule, clock sync, transmitter. 383 words (generated) |
| `lab/trial3/flexray_gen.py` | Writes the two generated files: the assembler has no macros, and the 24-bit CRC steps are unrolled |
| `test/test_t3_flexray.py` | Encoder, CRCs, the spec's decoder, the two coldstart node models and the cluster, checkers, tests |

```
cd test && make -B COCOTB_TEST_MODULES=test_t3_flexray            # RTL, 9 tests, about 25 minutes
cd test && ../.venv/bin/python test_t3_flexray.py                 # the same scenarios and more on the golden model
FLEXRAY_ALL_LENGTHS=1 make -B COCOTB_TEST_MODULES=test_t3_flexray # all 128 lengths on RTL too (slow)
```

Images: monitor 350 words, node 496 of the 512. Both run two contexts (NCTX = 2), so each context has a slot every
2 cycles and a 400 ns bit is 10 of its slots. Pins: RxD on L0, TxD on L1, TxEN on L2 (active LOW, as on the
TJA1080A). The monitor's RTL tests run the host in quad mode (register 23), which takes AUX_IN0-2 and AUX_OUT0-2:
the monitor sends one word per byte, one every 4 us, and single-lane XFER at this bench's SCK (core/10) needs
3.8 us a word, too close to keep up with a 254-byte frame.

## The standard actually read

picks.md cites the Protocol Specification v3.0.1. That text isn't publicly downloadable (the Consortium kept it
for members; ISO 17458-2 is paid). **The text read for this trial is v2.1 Rev A (15 Dec 2005)**, found as a
public PDF, and every constant in the test file cites its section. As far as I know v3.0.1 didn't change frame
coding, the CRCs, the header layout, the decoder's voting and strobing, or the FTM; it did add things this trial
doesn't touch (TT-E sync, extended parameter ranges). That is from memory and is a risk, stated here rather than
hidden. Where picks.md and v2.1 agree (polynomials, initial values, field widths, sample counts) nothing depends
on it.

## How it works

### Decoder (context 0)

The spec (3.2.2-3.2.3) samples every 50 ns, majority-votes the last 5 samples, resets its sample counter on a
voted falling edge (only on the TSS edge and between the two BSS bits inside a frame), and strobes at sample 5.
Worked through, the strobed value is the majority of raw samples 2 to 6 of the bit: a 200 ns window centred on
the middle of the bit. This decoder takes the majority of 3 raw samples 6, 10 and 14 cycles (120, 200, 280 ns)
into each bit, with the bit start re-aligned on every BSS falling edge and on the TSS edge, the same edges the
spec uses. The vote is three PROBEs and branches, timed by `.t` ticks of a 20-cycle period timer that `TPHASE`
re-phases at each edge; a 1 shifts into SR with `in 15` (line 15 reads 1) and a 0 with `out 15` (line 15 drives
nothing). An edge is taken as a glitch, and waited for again, if the line is HIGH both 6 and 10 cycles after it:
a glitch of up to one sample period (3.2.7's tolerance) can't change two samples 4 cycles apart.

What it pushes to context 1 over link 0: `0300` at the secondary time reference point (a fixed delay after the
first BSS edge, which the node times the clock sync from), `02bb` for each byte, and an end word: FES right, BSS
error, FES error, or a TSS/FSS error (TSS longer than gdTSSTransmitter + 1, or more than 3 HIGH bits before the
first BSS edge, both from 3.2.6).

### Monitor checker (context 1)

The 24-bit frame CRC doesn't fit a 16-bit register, so it is split: H = crc[23:8] in r0, L = crc[7:0] << 8 in
r1. Each byte is XORed into the top of H; each of its 8 steps shifts L left (its top bit, crc bit 7, belongs in
H's bit 0), takes a `CRC` step on H with polynomial 0x5D6D and input 0, fixes H's bit 0, and XORs 0xCB into L if
the feedback bit (H's top bit before the step, from `CMPK r0, 0x8000`) was set. About 7 slots a bit, 80 a
byte with the overhead, against 100 available. The 11-bit header CRC runs left-aligned in r3 with the polynomial
in TO; byte 0's 3 unprotected bits are shifted out of SR first, and byte 4's cycle-count bits are cancelled
by XORing SR back in after the last two steps. Both CRCs are checked as residues: a frame with its CRC appended
leaves the register at 0 (4.5.1: MSB first, no final XOR). Length: byte 2 gives 2 x length + 3 bytes still to
come; any byte after that is still CRCed (so a pure length error shows only as a length error) and counted.

To the host per frame: `0300`, `02bb` for every byte, and `01ss` with ss = coding (bits 7:6: 0 right, 1 BSS,
2 FES, 3 TSS/FSS), frame CRC wrong (bit 5), header CRC wrong (bit 4), header incomplete (bit 3), length
mismatch (bit 2). The host side (`parse_monitor`, `describe`) turns that into frame ID, cycle count, the five
flags, payload and status.

### Node (context 1)

The period timer ticks at every static-slot boundary of the node's own schedule. **Integration** (7.2.4.3):
listen for a frame start, assume it is slot 1's, set the timer phase from it, and check it is a valid startup
frame from coldstart node A; that sets the cycle counter. Then every cycle needs valid startup frames from both
coldstart nodes in slots 1 and 2 with the right cycle count, until 3 odd cycles have ended (so at least two
whole double cycles); any miss and it starts over. Then it sends in slot 3 every cycle, and stops and
re-integrates if a cycle carries no sync frame at all.

**Clock sync** (8.5, 8.6.1-8.6.2): at each slot 1 and 2 tick a poll loop (`pull / jmp nf / djnz`, 6 cycles a
turn) counts until that frame's start word arrives. The two arrivals are the deviation measurements, in 120 ns
units. In odd cycles the offset correction is their fault-tolerant midpoint (2 values, k = 0: the average,
truncated toward zero; one value: itself), applied by the NIT's `TPHASE`, which moves the next cycle start.

**Transmit** (3.2.1.1): at slot 3's tick, a fixed delay to the action point, then TSS (TxD and TxEN LOW on the
same edge, by side-set), FSS, each byte as BSS and 8 bits (a 10-slot bit: `out dly=7`, `nop`, `jmp bcn`),
FES, and TxEN HIGH at the end of the FES (3.2.1.1.4). Every edge is a whole number of 20-cycle bits from the
first: no jitter. The header is configuration (4.2.8: the transmitter doesn't compute its own header CRC),
byte 4 carries the cycle count, and the frame CRC is computed in firmware in slot 4 for the next cycle's count
(a loop version of the split CRC: the node is short of program words).

**Calibration.** Four timing constants depend on the firmware's own instruction timing, not on the cluster, and
were measured on the golden model in an ideal cluster: the integration phase, the poll count of an on-time frame,
the delay to the action point, and the NIT's phase. With them, the node's frame lands within 3 ns of where the
coldstart nodes expect it (ideal clocks).

### The cluster (bench side)

The examiner supplies a configuration; this one (in the test file and as `.equ` values the test passes) is
within v2.1's Appendix B ranges:

| Parameter | Value |
|---|---|
| Bit rate, gdBit | 2.5 Mbit/s, 400 ns |
| gdMacrotick | 1 us |
| gdStaticSlot, gNumberOfStaticSlots | 64 MT, 4 |
| gdActionPointOffset | 3 MT |
| Dynamic segment, symbol window | none |
| gdNIT | 64 MT |
| gMacroPerCycle | 320 MT (320 us) |
| gPayloadLengthStatic | 2 words (4 bytes) |
| gdTSSTransmitter | 5 bits |
| Slot 1, 2 | coldstart nodes A, B (sync + startup frames) |
| Slot 3 | the node under test, frame ID 3, payload 12 34 56 78 |
| pOffsetCorrectionOut, pRateCorrectionOut (coldstart nodes) | 3 us, 600 ns |

The two coldstart nodes (`Coldstart`) are written from chapters 3, 4, 7 and 8, not from the firmware: each has
its own oscillator error, sends its sync+startup frame at its action point with its own bit time, decodes the
bus with the spec's decoder (`SpecDecoder`: 50 ns samples, 5-sample vote, strobe at 5, edge rules of Figure
3-35, the CODEC macros of Figures 3-24 to 3-34), measures the other's sync frame against its own action point
(8.5.3, primary TRP = secondary TRP minus pDecodingCorrection), and runs offset correction (odd cycles, NIT) and
rate correction (per double cycle, accumulated) with the FTM, its own deviation counting as 0. Each also checks
the DUT's slot-3 frame: decoded right (coding, header, payload, both CRCs), the right cycle count, and entirely
inside slot 3 (CE start after the slot start, channel idle reached before its end). It logs any error, and
the tests require none. The bus is the AND of every transmitter's TxD while its TxEN is LOW.

## Criteria

RTL and model results are both listed; every RTL test also runs on the model with the same models and checkers.

| Pass criterion | Result | Test |
|---|---|---|
| TSS LOW for gdTSSTransmitter (3-15 bits) | **Pass**: TSS of 3, 15 and 16 (= 15 + 1) accepted, 17 rejected; the node sends 5 | `test_monitor_error_injection` |
| FSS one HIGH bit; BSS HIGH then LOW; 8 bits MSB first; FES LOW then HIGH | **Pass** (decode and transmit) | every monitor and node test |
| DTS on dynamic frames | Stretch, **not done** (static segment only) | |
| 8 samples/bit, 5-sample voting, bit strobing, or an equivalent | **Pass, as an equivalent**: on random glitches of 10-50 ns (one in a quarter of the bit cells) and on asymmetric delays from -200 to +200 ns in 20 ns steps, the firmware decodes every frame that the spec's decoder decodes at all 7 sample phases tried. It isn't identical: the firmware decodes some frames the spec decoder fails at some phases | `test_monitor_glitches_like_the_spec_decoder`, `test_monitor_asymmetric_delay_like_the_spec_decoder` |
| Header: flag bits, 11-bit frame ID, 7-bit length, 11-bit header CRC, 6-bit cycle count | **Pass**: every flag varied across the length test, frame IDs 1 to 0x7FF, cycle 0 to 63 | `test_monitor_payload_lengths`, `test_monitor_first_frames` |
| Header CRC 0x385, init 0x01A, over sync, startup, ID, length | **Pass** | `test_monitor_error_injection` (and every clean frame) |
| Frame CRC 0x5D6DCB, init 0xFEDCBA on channel A | **Pass** (0xABCDEF for B: not done, channel B is a stretch goal) | as above; node frames checked by both coldstart nodes |
| Payload 0-254 bytes, all lengths | **Pass on the model, all 128; RTL 15 of them by default** (0, 2, 4, 6, 8, 16, 32, 62, 64, 126, 128, 200, 250, 252, 254), all 128 with `FLEXRAY_ALL_LENGTHS=1` | `test_monitor_payload_lengths`; model `python test_t3_flexray.py lengths` |
| Monitor reports ID, cycle, flags, payload, valid/invalid | **Pass** (the status word plus the host's parse) | all monitor tests |
| Header-CRC, frame-CRC, coding (BSS, FES) and length errors each flagged separately, each injected | **Pass**: 14 cases, each with its exact expected flags: header CRC, frame CRC, length long and short, BSS second bit HIGH, BSS first bit LOW, FES first bit HIGH, FES second bit LOW, a BSS error inside the header, TSS cases | `test_monitor_error_injection` |
| Node joins a cluster of two coldstart nodes with the examiner's configuration | **Pass** with **bench models**, not commercial nodes: joins in cycle 6 (A +120 ppm, B -90 ppm, 350 ns apart, cycle counter through 63 -> 0); never joins with B silent | `test_node_joins_and_transmits`, `test_node_needs_both_coldstart_nodes` |
| Frame in its static slot within the action-point offset, correct CRC and cycle count, no slot-boundary violation | **Pass** over 12 RTL cycles and 70 model cycles; 10^5 cycles **not testable in simulation** (1.6 x 10^9 engine cycles; RTL runs about 2,000-5,000 cycles a second) | `test_node_joins_and_transmits`, `test_node_offset_correction_fast_cluster`, model `long` |
| Offset correction required | **Pass**: with the cluster 1400 ppm fast, the frame stays 0.55-1.13 us late of the action point (within the 3 us offset); with the correction switched off (`ODDMASK=0`) the coldstart nodes log slot-boundary violations from cycle 12 | `test_node_offset_correction_fast_cluster`; model `node` |
| Rate correction (FTM) | Stretch, **not done** | |
| Commercial nodes log zero syntax or content errors | **Not testable in simulation.** The stand-in: both coldstart models decode every DUT frame with the spec decoder and check coding, header, payload, both CRCs, cycle count and slot boundaries, and log zero errors | node tests |
| 5 Mbit/s, channel B | Stretch, **not done** (see gaps 1 and 4) | |

## Measured margins

| What | Model | RTL |
|---|---|---|
| Asymmetric delay, rising edges moved, decoded (the model and RTL start the line at a different cycle parity, which moves the edges by one cycle against the context's slots) | -180 to +200 ns | -160 to +200 ns |
| Asymmetric delay, falling edges moved, decoded | -200 to +160 ns | -200 to +180 ns |
| The spec decoder at all 7 phases, same sweep | rising -140 to +200, falling -200 to +140 ns | |
| Sender clock off, 254-byte frames | +-0.15% and +-0.3% (twice cClockDeviationMax) decoded | same |
| Glitches 10-50 ns, one per bit cell at 25% of cells | 48 of 48 frames (4 seeds) | 12 of 12 (seed 0) |
| Checker lag, 254-byte frame | link 0 never holds more than 1 word; the status word 192 cycles (3.8 us) after the FES, before the 11-bit idle ends | |
| Node action point, ideal clocks | -1 to +3 ns from the coldstart nodes' | |
| Node action point, A +120 / B -90 ppm | -43 to +35 ns | -13 to +35 ns (12 cycles) |
| Node action point, cluster 1400 ppm fast / slow | +588 to +1130 ns / -1138 to -578 ns | +545 to +1105 ns (fast, 12 cycles) |
| Clock-sync resolution | the poll loop's 6 cycles = 120 ns per count | |
| Node action point, 70 cycles, A +900 / B +700 ppm | +312 to +709 ns, 65 frames, no error | |
| Node joins | first frame in cycle 6 of the run (integration in cycle 0, then two double cycles) | same: cycle 6 |
| TX bit timing | every edge on the 20-cycle grid from the TSS: no jitter; TxEN and TxD switch on the same edge | |

## What simulation can't show

- Interop with commercial FlexRay controllers or a Vector interface, or 10^5 cycles of it. The coldstart nodes
  here are models written from the v2.1 text; a real controller's integration rules, slot-boundary checks and
  error counters may be stricter than these models, and v3.0.1 may differ where I couldn't read it.
- Real transceivers: TJA1080A asymmetry, the bus's ringing, truncation of the TSS by an active star (the
  decoder accepts 1 to gdTSSTransmitter + 1 TSS bits, as the spec says, but only clean truncations were tried).
- The pad's input path: the decoder assumes RxD reaches the 2-flop synchronizer cleanly at 50 MHz.
- EMC: glitches longer than one sample period, or several per bit, weren't required and weren't measured.

## Simplifications in the node (stated, not hidden)

1. **Received frames' frame CRC isn't checked by the node.** It accepts a sync frame on coding (every BSS and
   the FES right), all 5 header bytes equal to that slot's configured header (sync, startup, frame ID,
   length, header CRC: so the header CRC is checked by comparison), the cycle count, and the byte count. A
   sync frame with a corrupted payload would still be used for timing. The monitor checks frame CRCs; the
   node has no registers left to (gap 1) and 16 words of program to spare.
2. **Integration takes its schedule from slot 1's startup frame only**, not from either coldstart node's, and
   counts the consistency check in odd cycles (3 of them: at least the spec's two double cycles).
3. No normal passive state and no correction limit (pOffsetCorrectionOut) in the node; a missing sync frame's
   deviation is replaced by the other's (the FTM of one value).

## Gaps the trial exposed, ranked

1. **Registers.** Four general registers, plus SR, TO and BC used as constants, decided most of the design:
   the 24-bit CRC needs two of them, the node's frame-CRC check and rate correction had nowhere to keep state,
   and the cycle counter, the consistency countdown and a CRC byte share r3 by bit field. *Silicon fix:* 8
   registers per context, or a small per-context scratch RAM with load/store.
2. **The CRC unit is 16 bits.** FlexRay's frame CRC is 24, so it runs in firmware at about 7 slots a bit
   (the monitor's checker uses most of its context for it). *Fix:* a CRC width field (up to 32 bits on a
   register pair), or a byte-at-a-time CRC from SR.
3. **No sampling filter.** The 3-sample vote takes a whole context at 10 slots a bit, so the decoder needs
   NCTX = 2 at 2.5 Mbit/s. At 5 Mbit/s (10 cycles a bit) it would need one context to itself, leaving nothing
   for the checker, and channel B would need a second decoder context, which four contexts at 5 slots a bit
   can't give. *Fix:* a `CODE` option that majority-votes (or debounces) the input line in hardware, with
   the bit strobe on the timer tick; then the decoder is an `INB` loop.
4. **No readable time.** The node measures arrival times with a 6-cycle poll loop (120 ns), because nothing
   reads the period timer's count or stamps a FIFO word's arrival. *Fix:* a `TCAP` variant that reads the
   cycles since the last tick, or a time stamp on link FIFO words.
5. **One timer per context.** The node's timer keeps the slot schedule, so its transmit bits are timed by
   counting instructions; that works, but any change to the transmit loop shifts every bit. *Fix:* a second
   period timer, or a tick divider.
6. **Program memory.** The node image is 496 of 512 words, mostly the unrolled CRC and transmitter; any
   more (frame-CRC check, rate correction) needs words back.
7. **Host bandwidth.** The monitor's one word per byte needs quad host mode on this bench. Packing two bytes a
   word would halve it but needs a register to hold the first byte (gap 1).

## Time to first frame

The picks were opened 2026-11-30 15:13:38Z; the first session stopped about 15:42Z without starting this pick,
and work resumed 2026-12-04 at about 18:00Z (this session's first command ran at 18:08:36Z). **The first frame
decoded on RTL at 18:24:01Z** (`test_monitor_first_frames`: three frames, every byte and both CRCs right).

- Wall clock from opening: 4 days 3 h 10 min.
- Active: 28 min on 11-30 plus 24 min since the resume = **52 min** (or 44 min counting from this session's
  first command instead of the nominal 18:00Z resume).

## Results

Run on the final code (commit after 5315318, firmware unchanged since 4bd8a3b):

**RTL, `make -B COCOTB_TEST_MODULES=test_t3_flexray`: TESTS=9 PASS=9 FAIL=0.**

| RTL test | Result | Sim time |
|---|---|---:|
| `test_monitor_first_frames` | PASS | 1.43 ms |
| `test_monitor_error_injection` | PASS | 2.11 ms |
| `test_monitor_payload_lengths` (15 lengths) | PASS | 7.47 ms |
| `test_monitor_clock_deviation` | PASS | 5.45 ms |
| `test_monitor_glitches_like_the_spec_decoder` | PASS | 2.27 ms |
| `test_monitor_asymmetric_delay_like_the_spec_decoder` | PASS | 4.27 ms |
| `test_node_joins_and_transmits` (12 cycles; AP deviation -13 to +35 ns) | PASS | 5.56 ms |
| `test_node_offset_correction_fast_cluster` (12 cycles; +545 to +1105 ns) | PASS | 5.56 ms |
| `test_node_needs_both_coldstart_nodes` | PASS | 4.23 ms |

Wall time is about 25 minutes on an idle machine. The recorded run took longer because the host was shared
and paused partway through (one test logged 7 hours of wall time for 5.5 ms of sim time); that is load, not the test.

**Golden model, `python test_t3_flexray.py`: every scenario passes** (9.5 minutes): basic, 14 error cases, clock
deviation, 4 glitch seeds (48/48 frames the spec decodes, the firmware decodes), the asymmetry sweep, the node in a
default, a 1400 ppm fast and a 1400 ppm slow cluster, the node failing without offset correction (slot-boundary
violations from cycle 12), the node never transmitting with B silent, and all 128 payload lengths. `python
test_t3_flexray.py long`: 70 cycles, 65 frames, no error.
