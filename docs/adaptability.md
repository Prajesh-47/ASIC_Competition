# Adaptability trial

The competition's main question is whether the chip can be reprogrammed for protocols it wasn't designed for.
This trial tests that directly, with protocols chosen by someone other than the designer.

*Run 2026-11-06 to 2026-11-07, in RTL simulation. No board or silicon.*

## Rules

Fixed before any results came in:

1. **Someone else picks.** The user asked a different AI model for 5 protocols, with a prompt that left out the
   chip's design, and the list was used as given, unedited. I added 4 of my own, marked below as weaker evidence.
2. **No changes to the chip.** No RTL changes and no ISA changes. Only firmware and tests.
3. **Everything is reported,** including failures and the bugs I made along the way.
4. **Expected results come from outside the firmware.** Device models and decoders are written from each
   protocol's rules. Test vectors are checked against published sources where possible, and marked where they
   couldn't be.

Firmware is in [`model/firmware/trial/`](../model/firmware/trial/), and tests are in
[`test/test_trial.py`](../test/test_trial.py). To run them: `cd test && make COCOTB_TEST_MODULES=test_trial`.
They take about 30 minutes, since DALI and CEC frames last milliseconds.

## Results

All 35 tests pass on the final firmware. A passing test doesn't always mean the protocol works at its required
rate, so the table shows that separately.

| Protocol | Chosen by | Works? | At the required rate? | Program size | Tests |
|---|---|---|---|---:|---:|
| HDLC, RFC 1662 framing, full duplex | Outside | Yes | Yes, 1 Mbit/s each way, with the host at the fastest SPI allowed | 159 words | 7 |
| DALI controller and gear | Outside | Yes | Yes, 1200 bit/s, and ±10% | 108 + 90 | 6 |
| S/PDIF transmit and receive, 48 kHz | Outside | Yes | Yes. Transmit 47.97 kHz (0.065% off), receive tolerates −2% to +1% | 98 + 143 | 6 |
| SD host, native 4-bit mode | Outside | Yes | **No.** Peaks at 6.25 MHz read and 8.33 MHz write against 25 MHz. CRC-16 is done by the host | 223 | 5 |
| 100BASE-TX | Outside, as the expected limit | Logic only | **No, and it can't.** The chain works up to at least 1.25 MBd against 125. A pin moves at most every 20 ns, so 50 MBd is a hard ceiling | 159 + 122 | 4 |
| MDIO, clause 22 | Me | Yes | Yes, 2.5 MHz | 61 | 1 |
| LIN responder, with auto-baud | Me | Yes | Yes, 19200 baud, and ±10% | 155 | 2 |
| SENT transmitter | Me | Yes | Yes, 3 µs ticks | 107 | 1 |
| HDMI-CEC initiator and follower | Me | Yes | Yes | 80 + 71 | 3 |

Program memory holds 256 words. Every program fits on its own, but the largest, SD, uses 223.

### What was checked

- **HDLC:** the plan's vector (FCS of `123456789` is 0x906E, sent as 6E 90), at least 20 ones in a row, flag
  patterns inside the payload, a wrong FCS, a frame under 4 octets, a frame that isn't whole bytes, an abort,
  shared flags, and 64-byte frames both ways at once.
- **DALI:** exact Manchester waveform and 38 Te frame length, YES and NO replies, the shortest and latest
  allowed reply times, the bit-rate limits, frames with too few or too many bits, collision detection with an
  intact retry, and gear addressing by short address, group and broadcast.
- **S/PDIF:** a whole 192-frame block read back by a separate edge-only decoder, the plan's preamble codes,
  inverted polarity, a parity error, a damaged preamble, and clock error from −3% to +3%.
- **SD:** the plan's vector (CMD0 is `40 00 00 00 00 95` on the wire), CMD0, CMD8, CMD55, ACMD41, CMD2 and
  CMD3, with R1, R2, R3, R6 and R7, then full 512-byte reads and writes on 4 lines. Also a bad response CRC, a
  missing response with recovery, a flipped data bit, and DAT2 stuck low in each direction.
- **100BASE-TX:** 4B/5B, J/K and T/R, idle, the scrambler over a long run, MLT-3 steps, invalid code groups, the
  fastest working rate, and a real 125 MBd stream to show how much a 50 MHz sampler misses: at least 60%.

### Sources

- **Checked against a source:**
  - HDLC flag, stuffing, FCS and length rules, from RFC 1662.
  - DALI timing, from Microchip AN1465.
  - S/PDIF preambles and slot layout, from the AES3 article.
  - 4B/5B codes.
  - CEC bit timing, MDIO frame fields, the LIN sync byte, and SENT's 56-tick sync and 12 + n nibble times.
- **Calculated independently:** the plan's CMD0 CRC-7 and HDLC FCS vectors both match.
- **Not confirmed by any source read here, and marked in the firmware:**
  - The 100BASE-TX scrambler polynomial.
  - SENT's CRC-4 and its seed.
  - LIN's parity and checksum formulas.
  - CEC's ACK length.

  Wikipedia also gives LIN's minimum break as 11 bits, not 13. The firmware accepts 11.

## What the trial found

These limit how well the chip adapts. They matter more than any single result above.

| Gap | Where it showed | Effect |
|---|---|---|
| **The host link is narrow** | HDLC, S/PDIF, SD, Ethernet | The FIFO holds 4 words, and reading one word over SPI takes about 4 µs at the fastest rate allowed. Sustained traffic needs a host on a precise timer at the fastest SPI. Full-duplex HDLC failed at core/10 and only passed at core/8. The bit-banged board agent would be far too slow |
| **4 registers per context** | SD | Four per-line CRC-16s plus a counter don't fit, so the host does them |
| **No register-to-register ADD** | LIN | The checksum adds a byte by counting up to it, about 1,000 cycles a byte. Fine at LIN rates, but not much faster |
| **TSET takes only a constant** | LIN, DALI | A measured baud rate has to be applied with TPHASE before every bit. DALI's 20,833-cycle half bit is over the timer's 8,191, so it counts 3 ticks |
| **A tick nobody consumes sets F** | SD, DALI | F also signals a full FIFO and a timeout, so a running timer corrupts both. Firmware has to stop the timer first |
| **PROBE sets Z when the line is high** | S/PDIF, CEC, earlier firmware | It caused 3 of my bugs. Z usually means zero, and here it means one |
| **No table lookup or indirect jump** | 100BASE-TX, SD | 4B/5B is a tree of tests, and decoding is a chain of compares. Slow, and big in program memory |
| **Contexts can't pass data** | HDLC, S/PDIF | Two contexts share the FIFOs by direction only, so one can't feed the other, for example to translate between protocols |
| **One instruction per line change** | SD, 100BASE-TX | Four data lines take four instructions, which is what limits SD's clock |

## Bugs I made, and what caught them

All were in firmware or tests. None needed an RTL change.

- **Wrong branch on PROBE**, three times: S/PDIF receive, CEC follower, and once more during S/PDIF tuning.
  Caught by device-model tests.
- **Off-by-cycle loops:** LIN's baud counter ran at 9 cycles a count, not 8, and S/PDIF sampled preamble states
  too early, then too late. Caught by clock-error sweeps.
- **Protocol timing:** the SD read missed the card's start bit by clocking idle cycles first, and the
  100BASE-TX code-group path stacked up ticks. Caught by the card model and an MLT-3 checker.
- **Test models:** the MDIO turnaround came a clock late, the SD card ignored its own stuck line, and the hosts
  for S/PDIF and Ethernet were too slow. Each was found by tracing, and fixed before trusting the result.

## Since the trial

The tables above record the trial as it ran, and the trial firmware is kept unchanged. Fixes since then are
measured against it.

| Change | Gaps it closes | Measured |
|---|---|---|
| **`ADDR d, s`**: add a register operand. **`TSETR s`**: timer period from a register, with the timer widened from 13 to 16 bits (branch `exp/isa-addr-tsetr`) | Register-to-register ADD; TSET takes only a constant; the 8,191-cycle limit | **LIN** (`model/firmware/lin.s`): the checksum takes 8 instructions a byte instead of about 1,000 cycles, and each byte sets the bit time once instead of before every bit. On the golden model, with the node set up for each rate, it receives worst-case frames down to 56 cycles a bit (about 890 kbaud), against 1,666 (30 kbaud) for the trial version. 145 words, against 155. On RTL, both versions pass the trial's LIN tests, and the new one also passes at 480 kbaud. **Timer:** a 20,833-cycle period, DALI's half bit, ticks exactly on RTL. **Cost** (gds run 42494287966 against main's 42483107251): standard-cell area +2.1% (147,386 to 150,410 µm²). Setup slack at the slow corner +2.41 ns, from +3.16. Slew violations 63, from 30; capacitance 23, from 15; fanout 84, from 75 |
| **DALI on the 16-bit timer** (`model/firmware/dali_controller.s`, `dali_gear.s`) | 8,191-cycle timer limit | One tick per half bit instead of 3 ticks of Te/3. Every edge of a forward frame now lands exactly on a whole Te on RTL, where 3 × 6,944 drifted a cycle per half bit. The controller's collision check, a third into each released half, became a delay. 107 and 80 words, against 108 and 90. All six DALI trial tests pass for both versions |
| **`POLY s`** and **`CRC r, msb/lsb`** (branch `exp/isa-crc`): a per-context polynomial register, and one CRC step on the bit last shifted | 4 registers per context, for SD's CRCs | Every CRC in firmware took about 3 instructions a bit and held its polynomial in a register. **Model:** the step matches the published check values of CRC-16/XMODEM, IBM-3740, ARC, X-25 and CRC-15/CAN, so both directions and the alignment are right. **SD** (`model/firmware/sd_host.s`): the firmware now checks all four lines' CRC-16 itself and names a bad line (`0xC10m`), where the trial version left it to the host. The word counter lives in TO. CRC-7 uses the step too, which made room: 245 words, in a 256-word program memory. The read clock drops from 6.25 to 4.17 MHz, but the whole block takes the same 95,273 cycles, because the host FIFO sets the pace. All five SD trial tests pass for both versions. **Finding:** a data line stuck low reads as zeros with a CRC of zeros, which SD's CRC-16 from 0 accepts. No CRC catches it, and the trial test caught it only by knowing the data. **Cost** (gds run 42510220120 against 42494287966): standard-cell area +3.5% (150,410 to 155,705 µm²), and setup slack at the slow corner 0.52 ns, from 2.41. With the slew-repair settings from `exp/slew-margin-wire` (branch `exp/isa-crc-final`, gds run 42515083991): setup slack 2.38 ns, no slew or capacitance violations, fanout 76, standard-cell area 167,224 µm² (+11.2% on main, which has no slew fix) |
| **FIFO levels in `STATUS`, full-duplex `XFER`, and 8-word FIFOs** (branch `exp/host-fifo`): the host sees how many words wait and how much room there is, and moves both directions in the same SPI bytes | The host link is narrow | **HDLC full duplex at 1 Mbit/s each way** (`test/test_hostlink.py`, same firmware, same sustained frames): the trial's STATUS, write, read loop needs SCK = core/8 at every depth from 4 to 32 words, so depth alone does nothing. An XFER host keeps up down to core/16 with 4 words and **core/20 with 8**, 2.5 times slower SPI. 16 and 32 words gain nothing: at core/24 the SPI runs out of bandwidth. A stored 0 is now data, since XFER pops only words the level reported. The board agent's bit-bang code runs XFER on RTL. **Cost** (gds run 42602231910 against 42515083991): standard-cell area +13.2% (167,224 to 189,275 µm²), setup slack 3.12 ns from 2.38, hold 0.080 ns, fanout violations 87 from 76, no slew or capacitance violations |
| **Missed-tick flag `M`, and `jmp hi` / `jmp lo` after `PROBE`** (branch `exp/isa-f-probe`) | A tick nobody consumed set `F`; PROBE's Z-means-high polarity | A missed tick used to set `F`, which also means a full FIFO and a WAIT timeout, so firmware stopped the timer before using `F`. `M` has its own condition code and clears when read. SD 245 to 244 words, DALI controller 107 to 105, gear 80 to 79. PROBE caused 3 of the trial's bugs: the assembler now takes `jmp hi` and `jmp lo`, and warns on `z` or `nz` straight after a `PROBE`. Same machine words, so no area cost |
| **`TCAP` and `CMPU`** (branch `exp/isa-tcap`, from the scout's model prototype): the cycles between a context's last two ticks, latched at every tick, and an unsigned compare | Rate detection; S/PDIF receive worked only near 48 kHz | **S/PDIF receive** (scout firmware, on RTL with the trial's SPI host): one binary decodes 32, 44.1 and 48 kHz, and 48 kHz with the clock −20% to +10%. The trial firmware decodes 48 kHz only, from −2% to +1%, and fails at 44.1. On the model the range is 8-60 kHz, −30% to +20%, and it relocks after a rate step, in 116 words against 143. **RTL bug the model prototype hid:** `TCAP.t` needs the interval ending at its own tick, so the latch has a same-cycle bypass. Synthesis sketch 4.0K µm² |
| **v2 for 8x4 tiles: four contexts and two links, `LANES`, `CRCW`, `LDP`, `JMPR`, and a 512-word program memory** (branch `exp/v2`, approved 2026-11-10) | Contexts can't pass data; one line per instruction; no tables or indirect jumps; a 256-word program was full with SD | **Contexts:** any context can feed another through the links, so a protocol translator is two contexts and a link (`test_protocols.py` runs a three-stage pipeline through both links). **Lanes:** SD 4-bit and Ethernet receive move 4 lines per instruction, and `CRCW` steps one SD line's CRC-16 over 4 bits in a cycle; SD's read clock reached 25 MHz and Ethernet RX 3.57 MBd on the explorer's branch (`lab/explore/isa.md`). **Tables:** `LDP` and `JMPR` give 4B/5B code tables and jump tables for state machines. Every older program behaves as before. **Cost** (gds 42880460714, wire limit 200 µm): standard-cell area 336,731 µm² (+51% on the 8x4 integrate-1 build), 35% of the die, setup +0.34 ns and hold +0.039 ns at the slow corner, no slew or capacitance violations |
| **Quad host mode** (register 23 bit 0, branch `exp/v2`): 4 bits each way per SCK edge, on the AUX pins | The host link is narrow | **SD at SCK = core/8** (`test_sd_xfer.py`): a block read takes 14,784 cycles against 45,168 single-lane, 3.06x, and a write 16,896 against 51,408, 3.04x. With the link out of the way LANES pays end to end on reads, 40.7 cycles a word against 65.1. Every command is unchanged, and the mode is off at reset. **Cost** (gds 43008405553): all jobs green, setup 1.15 ns at the slow corner, standard-cell area 333,841 µm², but one max-slew violation at the slow and typical corners, gone again in the next build |
| **`CODE`, the line coder** (branch `exp/v2`): NRZI, bit stuffing (`ones n` or `equal n`), Manchester, a differential pair, and clock recovery that re-phases the period timer on an edge | USB and CAN spent most of their instructions on coding; software USB couldn't share the engine | **USB low speed** (`test_protocols.py`, against the same wire checkers as the software versions): transmit 29 words against 59, down to 6 cycles a bit against 14; receive 27 words against 57, 12 cycles a bit against 33, at ±1.5% clock error. **Both run at USB's rate in one of four contexts**, where the software versions can't keep up. Stuff and Manchester half-bits repeat the instruction, so `BC`, loops and `CRC` see data bits only. **Cost** (gds 43057575382 against the quad build 43008405553): standard-cell area +5.3% (333,841 to 351,547 µm²), 36.6% of the die; setup slack at the slow corner 0.27 ns, from 1.15, since a repeat holds the PC on the fetch path; hold 0.080 ns; no slew, capacitance or fanout violations (the quad build had one slew violation at the slow and typical corners). All jobs green |

## Second trial, on v2

*Run 2026-11-11, in RTL simulation, on `exp/v2` with no change to the RTL, the ISA or the assembler. The full
report, with the firmware's design, every bug and the complete gap list, is
[`lab/explore/trial2.md`](../lab/explore/trial2.md).*

Four protocols were drawn with a fixed random seed from a list of 12 candidates. **The list was written by the
designer's side, so by rule 1 above this is weaker evidence than the first trial's picks**, even though the
draw from it was random. Each device model and checker was written from the protocol's own sources, not from
the firmware, and every host is a real one that only uses `XFER` over SPI.

| Protocol | Works? | Rate reached | Words | Contexts |
|---|---|---|---:|---:|
| BiSS-C master, with line-delay compensation, CDM/CDS and CRC-6 | **Yes** | MA at 4.17 MHz, cable delay tested to 2 µs (over 8 bit times) | 100 | 2 |
| NEC infrared transmit, the 38 kHz carrier made in firmware | **Yes** | Full rate; bursts on the 562.5 µs grid to the cycle | 96 | 1 |
| NEC infrared receive | **Yes** | Full rate; ±10% sender clock, ±120 µs burst distortion | 158 | 1 |
| NMRA DCC command station | **Yes** | Exact 58/100 µs halves, idle packets when the host has none | 59 | 1 |
| NMRA DCC decoder | **Yes** | The full S-9.1 receive window, either polarity, stretched zeros | 81 | 1 |
| ARINC 429 transmit | **Yes** | 100 and 12.5 kbit/s | 44 | 1 |
| ARINC 429 receive, self-clocked | **Yes** | 100 kbit/s ±1% with jitter; 12 to 14.5 kbit/s | 88 | 1 |

NEC, DCC and ARINC also each run as transmitter and receiver at once, as two contexts of one chip.

**Nothing was blocked, and nothing ran slower than its protocol asks**, which the first trial couldn't say (SD
ran at a quarter of its rate there). BiSS-C is the one that needed v2: its master measures the cable's round
trip with `TCAP` in one context while another keeps the clock running, then samples every bit that much late.
On v1 that would have been two chips.

**What still got in the way** made firmware longer, not impossible. The top of the list, by how many of the
four protocols each hurt:

1. No compare or subtract against a 16-bit constant: every range check is 6 to 8 words (3 of 4). *v2.1 adds
   `CMPUI`, `CMPK` and `SUB`; see below.*
2. Four registers: `TO` gets borrowed as a fifth (2 of 4).
3. `CALL` is one level, and the assembler didn't say so (2 of 4). *The assembler now warns.*
4. Timing constants depend on how many contexts run (2 of 4). *v2.1's assembler has `NCTX` and `delay n cycles`;
   see below.*
5. `TCAP` saturates at 1.31 ms (2 of 4).
6. Two programs in one image clash on names (2 of 4). *The assembler now reports it.*

It also found a bug in the golden model, not the chip: `LDP`'s address was 8 bits there and 9 in the RTL. Fixed,
with a test.

### Since the second trial

Measured on copies of the trial's firmware in `model/firmware/v21/` (the trial's own files are unchanged), run
through the same trial tests on RTL with `SPLICE_FW=v21`.

| Change | Gap it closes | Measured |
|---|---|---|
| **`SUB d, s`**, **`CMPUI r, k9`** and **`CMPK a, k16`** (branch `exp/v21-cmpk-sub`): a subtract that sets `F` on a borrow, and unsigned compares against a constant in the instruction (one word) or in the next word (two) | No compare or subtract against a constant (gap 1) | **NEC receive** 158 to 139 words, every range check one word and one slot shorter; **DCC receive** 81 to 77; **NEC transmit** and **BiSS-C** one word each, from `SUB`. 410 words against 435 over the four. Trial 2 suite 17/17 on RTL, as on the original firmware. **Finding:** `CMPK` alone, the first design, saved only 6 words: most constants are under 256, where `ldi` already takes one word, so `ldi / cmpu` and `cmpk` were the same size and speed. The one-word `CMPUI` is what pays. **Cost** (gds 44918283875 against main's 43792479139): standard-cell area +4.0% (381,786 to 397,172 µm²); setup slack at the slow corner 1.68 ns, from 1.59; hold 0.295 ns, from 0.297; no fanout violations, from 4; DRC, LVS and antenna clean; **one max-slew violation** at the slow corner on the capture SRAM's `A_WEN` (0.634 against a 0.595 limit), the pin that failed slew in the 8x4 move, from a placement change rather than the new logic |
| **`NCTX` and `delay n cycles`** (branch `explore/v21-nctx`, assembler only): `NCTX` is the number of contexts running, from the `.ctx` lines unless given; `delay n cycles` is n / `NCTX` slots, refused unless whole | Timing constants change with the number of contexts (gap 4) | **NEC transmit** (copy in `model/firmware/v21nctx/`) drops its own `.equ NCTX, 1`, and its pulse delays become `delay HI-2*NCTX cycles` and `delay HI-NCTX cycles`: the same words alone and beside the receiver, with no `-D NCTX=2` needed. No words saved; what it buys is errors where trial 2 had silent timing faults. The original file put beside the receiver without `-D NCTX=2` is now refused (`NCTX is 1, but .ctx1 starts context 1`), and the copy at full rate beside the receiver is refused because a 439-cycle pulse isn't a whole number of 2-cycle slots, where the original silently made 438. No silicon |

## Stress trials before the freeze (designer-chosen)

*2026-11-28/29, on main 22c6689 and later. Firmware and tests only: no change to `src/`, the ISA or the
assembler. Weaker evidence than the blind trials, since the designer's side picked the protocols, but they
were picked to be hard for this chip.* One set is the eight candidates trial 2 didn't draw, hardest first
(`lab/explore/stress-pool.md`); the other is protocols from outside every list (`lab/explore/stress-wild.md`).
Every device model and checker is written from the protocol's own specification, as in the trials.

| Protocol | Works? | Rate reached | Words | Contexts | RTL tests |
|---|---|---|---:|---:|---:|
| USB Power Delivery, BMC transmit and receive, 4b5b, CRC-32 in firmware | **Yes** | 270-330 kbit/s with jitter; both directions at once on 4 contexts | 167 + 265 | 2 + 2 | 5 |
| Bidirectional DShot master, GCR telemetry decoded by the line coder | **Yes** | DShot300, 600 and 1200 on RTL; ESC clock ±10% | 147 | 1 | 3 |
| MIL-STD-1553B remote terminal | **Yes** | 1 Mbit/s, response in 7.6-7.8 µs (4-12 allowed), ±200 ns zero-crossing deviation measured from the previous crossing (±150 ns required) | 143 | 1 | 3 |
| ISO 7816-3 smart-card reader, T=0, both conventions, error signal and retry | **Yes** | 372 clocks an etu at reset, 16 after PPS, on RTL | 233 | 2 | 3 |
| Modbus RTU inline: forces one register in flight, CRC fixed by XOR | **Yes** | 19,200 and 115,200 baud on RTL, with no host involved | 265 | 3 | 3 |
| ONFI NAND host, asynchronous mode 0 | **Yes** | Every mode 0 timing met; reads 4.5 MB/s against the mode's 10 | 69 | 1 | 1 |

Nothing was blocked. Two findings mattered beyond firmware length: the AUX outputs sit at 0 while the engine
is stopped, so an active-low strobe on one is asserted then (found by the NAND host), and a `PUSH` into a
full FIFO drops the word, which cost the NAND read burst words until the firmware stalled on `F`. The 1553
terminal first missed the ±150 ns figure; it met it once its clock recovery was switched back on, measured as
the source defines deviation. Against an ideal bit grid, a harsher reading, it holds ±100 ns, and the
reports explain why no small change reaches more.

## Third trial, on the frozen chip

*Opened 2026-11-30 after the `v2.1-freeze` tag; finished 2026-12-05. Full results:
[`../lab/trial3/results.md`](../lab/trial3/results.md), one report per protocol beside it.*

The picks were written on 2026-11-15 by a model that saw only the competition's public description and the list of
protocols already done, and were sealed (SHA-256 in `roadmap.md`) until the freeze tag existed. GPIB was replaced by
the picks' first alternate, LTC, under the picks' own pin rule: GPIB needs two more inputs and one more output than
the chip has. No change to `src/`, the ISA or the assembler was allowed.

| Protocol | Required tier | RTL tests | Words |
|---|---|---:|---|
| MIL-STD-1553B, RT and BC | **Yes**: every format and required mode code, all error cases, response 7.64-7.72 µs over 10,000 messages | 14 | RT 509, BC 368 |
| SpaceWire | **No, at rate**: the full link works at 2.08 Mbit/s against 10 required | 11 | 511 |
| FlexRay 2.5 Mbit/s, monitor and non-coldstart node | **Yes**, against bench models of the coldstart nodes | 9 | 350 / 496 |
| Apple Desktop Bus, host and keyboard plus mouse | **Yes**, including SRQ, collisions and address resolution | 8 | 412 / 254 |
| SMPTE/EBU LTC reader and generator | **Yes**: 0.1-10x both directions, ±10% jitter | 5 | 412 together |

**What it found.** The one failure is a missing primitive, not a slow program: SpaceWire's clock is the XOR of two
lines, and the engine can only tick on one, so every bit is decoded in software. A line-coder mode for
data-strobe, or a tick on either line of a pair, would make it one instruction a bit. The gap that came up most
is program memory: four of five used most or all of the 512 words, and a host and its devices, or a 1553 RT and
BC, can't share one image. After that: four registers, and `TCAP`'s 1.31 ms ceiling (ADB's 3 ms reset; LTC
measures time in firmware instead). Every first frame came within an hour of active work except SpaceWire's.

**Caveats.** Every pick asks for interop with real equipment, which needs silicon. FlexRay's bench follows
v2.1 of the spec, as v3.0.1 isn't freely available. 1553 overlapped the designer's stress trial, disclosed
before the picks were opened.

## Next

The chip is frozen, so trial 3's gaps are recorded for a later revision, not fixed here: a data-strobe mode or
two-line tick, more program memory, more registers, and a longer `TCAP`. The plan is in [`roadmap.md`](roadmap.md).
