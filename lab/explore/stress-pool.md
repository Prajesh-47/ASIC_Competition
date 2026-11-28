# Stress trial: the rest of the candidate pool, hardest first

*Branch `explore/stress-pool`, from main 22c6689 (v2.1). 2026-11-28. Firmware and tests only: no change to
`src/`, the ISA, the assembler or any existing test. RTL simulation (Icarus), no board, no gds.*

**Question:** before the freeze, what is hard or impossible for the chip as it stands on protocols it
wasn't designed for? Trial 2 drew 4 of the 12 candidates in `protocol-candidates.md`; this takes the other 8,
ranks them by how hard they look for SPLICE, and does the hardest first.

**Answer: the three hardest work, at their required rates, on RTL.** USB Power Delivery (BMC + 4b5b +
CRC-32, both directions, and both at once in all four contexts), bidirectional DShot (master, with GCR
telemetry; DShot150 to DShot1200 tested, 2400 on the model) and a MIL-STD-1553B remote terminal (both
transfer directions, 4-12 us response, and +-200 ns zero-crossing deviation against the +-150 ns receivers
must take). Nothing needed an RTL or ISA change. The other five candidates were not attempted.

*Follow-up, branch `explore/stress-1553-tol`:* the first version of this report called 1553's edge
tolerance a shortfall (+-100 ns). That was measured with every edge moved from its place on an ideal grid.
Holt's tutorial measures deviation from the *previous* zero crossing; against that, the RT with clock
recovery on holds +-10 cycles (200 ns). Details under the 1553 section.

This is designer-chosen evidence, the weaker kind by `docs/adaptability.md`'s rules: the pool is mine, and
I picked the order. The sealed trial 3 picks were not touched.

## Ranking of the remaining 8

| Rank | # | Protocol | Why it looked hard for SPLICE | Done? |
|---:|---:|---|---|---|
| 1 | 10 | **USB PD on CC (BMC)** | Three codings chained (BMC, 4b5b, CRC-32), a 32-bit CRC on 16-bit registers, ordered sets accepted on 3 of 4 K-codes | **Yes**, both ways |
| 2 | 1 | **Bidirectional DShot** | Pulse-width transmit, turnaround on one wire, reply at 5/4 of the rate in GCR with "1 = toggle" coding, 1.67 us bits | **Yes**, master |
| 3 | 2 | **MIL-STD-1553B** | 1 Mbit/s Manchester (25 cycles a half bit), a sync that is deliberately invalid Manchester, a 4-12 us response window | **Yes**, remote terminal |
| 4 | 9 | Nintendo Joybus | 1 us resolution pulse widths and an immediate reply; easier than DShot | No |
| 5 | 7 | AVR UPDI | Auto-baud on every SYNCH, BREAK, guard times; slow (UART-like) | No |
| 6 | 11 | Quad SPI 0xEB | LANES 4 covers the data; the turnaround is a MODE per line | No |
| 7 | 12 | I2S / TDM | Three lines on one clock, a clock that never pauses; plain LANES/OUTB work | No |
| 8 | 4 | Wiegand | Which of two lines pulses is the data; 20-100 us pulses, very slow | No |

## Results

All on RTL (`test/test_stress_pool.py`, 11 tests, all passing; run with
`cd test && make COCOTB_TEST_MODULES=test_stress_pool`, about 5 minutes). "Words" is program words out of
512, with table words in brackets. Every result was first iterated on the golden model.

| Protocol | Works? | Rate | Words | Contexts | Tests | To first working frame |
|---|---|---|---:|---:|---:|---|
| USB PD transmit | **Yes** | 301.2 kbit/s (spec 270-330), every interval exact to the cycle at 2 contexts, 3 cycles of jitter at 4 | 167 (36) | 2 | 1 | ~10 min after receive |
| USB PD receive | **Yes** | 250-357 kbit/s on the model, 270 and 330 kbit/s with +-5-cycle jitter on RTL | 265 (101) | 2 | 3 | ~50 min, including reading the ISA; worked on the first model run |
| USB PD both at once | **Yes** | as above | 433 | 4 | 1 | |
| Bidirectional DShot master | **Yes** | DShot600 at the required rate; DShot300 and 1200 on RTL, 150 and 2400 on the model; reply clock +-10% and 4/3 instead of 5/4 | 147 (32) | 1 | 3 | ~20 min, first model run |
| MIL-STD-1553B remote terminal | **Yes** | 1 Mbit/s; response 7.6-7.8 us (4-12 allowed); zero-crossing deviation +-200 ns from the previous crossing (+-150 required), +-100 ns from an ideal grid (see below) | 143 | 1 | 3 | ~35 min |

### USB Power Delivery (candidate #10): the one that needed a plan

**Receive, two contexts.** Context 0 runs the line coder as biphase-mark with clock recovery (`code bmc,
lvl 0, sync`, period a half bit), counts the 64-bit preamble from its first edge, then sends every 5-bit
symbol through link 0, and 0x8000 when the line stops toggling (F from the coder: no change at a bit's
start). Context 1 does the rest:

- **4b5b** by `LDP` from a 32-word table indexed by the symbol as received.
- **Ordered sets on any 3 of 4 K-codes** with a vote table: each (position, K-code) entry has a 1 in the
  3-bit field of every ordered set that has that K-code there, so `ADD` of four entries leaves each set's
  match count in its field, and a field of 3 or more is a match. One `LDP` and one `ADD` per K-code.
  SOP, SOP', SOP'', Hard Reset and Cable Reset. (3-of-4 is ambiguous: S1 S1 S1 S3 matches both SOP and SOP';
  the firmware takes the first in table order. The spec text read doesn't say what to do.)
- **CRC-32 across two 16-bit registers**, per bit: `out 15` puts the data bit where `CRC` reads it, `crc
  r0, lsb` with POLY = 0x8320 (the low half of 0xEDB88320) does the low half, and because 0x8320 has bit 15
  set while `r0 >> 1` doesn't, bit 15 of the result *is* the feedback bit. `cmpu r0, 0x8000` reads it; the
  high half (`shr r1`, XOR 0xEDB8 if fed back) and the bit crossing from r1 into r0 are done by hand. About
  10 instructions a bit. At EOP the register must hold the residual 0xDEBB20E3.
- **Packing** nibbles into bytes with a marker bit in TO that falls out of `SHR` into F after the second
  nibble.

Why two contexts: per symbol (830 cycles) there's plenty of time, but the bit receive must not stop for
70 cycles of table and CRC work, and one context has nowhere to keep CRC (2 registers), the byte, a table
address and a temporary. Splitting also gave each half its own 4 registers.

**Transmit, two contexts.** Context 1 turns the host's message into symbols (ordered set from a table,
nibbles through the 4b5b table, CRC-32 by the same routine, the inverted CRC, EOP) and pushes them through
link 0; context 0 sends the preamble and each symbol with `code bmc` and `outb.t`, ends low, lets go after
a half bit, and keeps quiet for the inter-frame gap.

**Checked by** an independent model: messages built with `zlib.crc32` and the STM32 RM0440 4b5b table; a
BMC decoder that requires every interval to be half or whole bit time within 5% at 270-330 kbit/s; the
line ending low, let go within 23 us and quiet 25 us before the next message. Receive is tested at both
rate limits with jitter, with a flipped CRC bit, a K-code wrong (accepted), two wrong (rejected), an
invalid 5b code, and a message cut before EOP. The loopback runs transmit (contexts 0-1) and receive
(2-3) together on one chip, CC wired from line 0 to line 4.

**Not done:** GoodCRC replies and retries, collision avoidance (tTransitionWindow), BIST, extended messages.
The receiver must see the preamble from its first edge, and drops a preamble with a damaged bit. The PD
spec facts marked "from memory" in the test (bit rate, 64-bit preamble, CRC-32 as IEEE 802.3, the gap and
drive-end times) weren't re-read.

### Bidirectional DShot (candidate #1)

**One context.** Each command bit is `set.t L,0` on the bit timer, `tstb`, then a `delay` of T0 or T1 and
`set L,1`: exact widths (31 and 62 cycles at DShot600). The check nibble is the complemented XOR of the
three nibbles. At the end of the last bit the line goes to `hiz`; `WAIT L, fall` with a TO timeout catches
the reply's start bit, `tphase threehalf` puts the first sample mid-way through the first data bit, and
**`code nrzi, sync` decodes the reply in hardware**: GCR's "toggle for a 1" is NRZI with the bit
inverted, and the inversion is folded into the 32-entry GCR table, so no XOR is needed. Clock recovery
on every edge (GCR allows at most two zeros in a row) makes it indifferent to the ESC's clock: 0.9x to 1.1x
and a reply rate of 4/3 or 1.4 instead of 5/4 all decode.

**Checked by** an ESC model that reads the chip's frames from pad changes (bit period, low widths to 8% of
a bit, check nibble) and answers 30 us after each frame at 5/4 of the rate, with a bad check, a non-GCR
group or no answer when asked. It flags any moment when both sides drive.

**Limit:** none found up to DShot1200 on RTL (2400 on the model). The per-group work between 5-bit reads
is 14 cycles, so the reply bit can go down to about 15 cycles.

### MIL-STD-1553B remote terminal (candidate #2)

**One context.** The sync is found by run length, not by shape: with `TSRC RXA, both` every edge is a
tick and `TCAP.t` reads how long the line held. No valid bit holds a level longer than a bit time (50
cycles); a sync half holds 75 (100 when it joins a half bit of the same level). The edge that ends such a
run is the middle of a sync, and its direction tells command/status (falling) from data (rising). From
there the timer is set to a half bit, phased 75+12 cycles on, and `code man thomas, sync` decodes
Manchester with F on any invalid bit, re-phasing the timer at every edge; parity is a one-bit CRC as in trial 2's ARINC. The answer (status, then data
words pulled from the host for a transmit command) is sent with `code man thomas, diff` driving TXA and
TXB as a pair; the invalid-Manchester syncs are six `set.t ... side=` instructions.

**Checked by** a bus controller model that sends commands and data words back to back, and a decoder of
the RT's TXA/TXB pins that requires every half bit stable from 3 cycles in to 3 before its end, valid
syncs and parity, words with no gap, and the response 4-12 us after the controller's last parity bit
(measured 7.6-7.8 us). Tested: receive with 3 and with 32 words (count 0), transmit with 2, another RT's
message ignored, a parity error and a cut-short message (no answer, the host told why).

**Zero-crossing deviation (follow-up on `explore/stress-1553-tol`).** Holt's MIL-STD-1553 tutorial
(chapter 3) and US patent 6212224 give +-150 ns as what a receiver must decode. Holt measures a crossing's
deviation from the previous zero crossing, at the 500, 1000, 1500 or 2000 ns intervals; neither source
quotes the standard's clause, and I couldn't read the standard. There are two ways to model it, and
they give very different answers:

| Each crossing moved, uniformly and independently, up to J cycles... | Clock recovery (`sync`) | Clean up to | Fails |
|---|---|---|---|
| **from where it belongs after the previous crossing** (Holt's definition; the timing walks) | on (the firmware now) | **+-10 cycles, 200 ns**: 0 of 120 messages failed at 8, 9 and 10 on the model; RTL test at 8 (4 seeds and a 32-word message) and 10 | +-11: 13 of 60; +-12: all |
| same | off | nothing: the walk leaves the sampler behind | |
| **from its place on an ideal grid** (what the first report tested) | on | +-5 cycles, 100 ns: 0 of 60 | +-6: 33 of 60 |
| same | off, anchored on the average of the sync's two edges | +-6 cycles, 120 ns | +-7: 10 of 30, +-8: 28 of 30 |

So against the requirement as Holt defines it, **the RT meets +-150 ns with a margin of 50 ns**, and the
change from the first report is only turning clock recovery back on (`code man thomas, sync`) in the
same 143 words. Under Holt's definition, `sync` re-phasing at every edge is exactly right: the next
crossing is within +-J of 25 or 50 cycles after the last one, and the sample sits 12 cycles after it.

The grid model is harsher, and firmware doesn't reach +-8 there. Every causal scheme I tried fails, the
reason being acquisition: the first samples of a word can only be placed from the sync's middle edge
(and its start edge, when there is one), each up to +-8 off, and with edges also up to +-8 into a 25-cycle
half bit a sample needs its phase right to +-4.5. I simulated a firmware PLL that probes 7-9 times around
each mid-bit edge and averages the phase with a falling gain: 0.3-2% of words still failed at +-8. I
also simulated four silicon clock-recovery options (snap, move half or a quarter of the way, move 1 or 2
cycles toward each edge), and none got below 14% at +-8. The approach that would work is a non-causal
decoder that intersects every edge's +-8 window to find the grid before deciding any bits. That needs
about 15 instructions per edge at edges as close as 9 cycles, which is out of reach for one context and
for a 2-context split, since the 4-word link can't absorb a 32-word burst. **No small silicon change
fixes the grid model either.** I don't think the requirement means it, given Holt's wording.

**Not done:** mode codes, broadcast, the status word's message-error bit, RT-to-RT, two buses. A new
command arriving in the middle of a receive message is reported as a short message, and is itself lost.
Only the RT; no bus controller firmware.

## Bugs I made, and what caught them

None needed an RTL change.

| # | Bug | Kind | Caught by |
|---:|---|---|---|
| 1 | PD receive sent 16-bit payload words to the host, which can equal a status word | Firmware design | Reading the host parser before running; changed to one byte per word, status words having a high byte |
| 2 | PD transmit checker counted "starts driving low" on an idle-low line as an edge | Test | First model run |
| 3 | PD transmit started the next message 3.6 us after the last, no inter-frame gap | Firmware | The checker's message split (an interval of 182 cycles mid-stream) |
| 4 | BMC decoder couldn't finish a message whose last bit leaves the line low (no closing edge) | Test | The Hard Reset message |
| 5 | PD receive found the symbol boundary where the preamble's alternation broke, which is wrong when the first K-code is the corrupted one of four | Firmware design | The 3-of-4 test (SOP' with its first K-code wrong was rejected); now counts the 64 preamble bits |
| 6 | PD receive `add r3, T2`: 8-bit immediate, and the table moved above 255 in the 4-context image | Firmware | The assembler (`v=264 doesn't fit 8 bits`) |
| 7 | DShot pulses one cycle short (`delay T0-4` for T0-3) | Firmware | Model trace of the pad |
| 8 | DShot ESC model read `uio_out` and `uio_oe` while they were changing in the same step and saw a phantom fall when the chip let go | Test | RTL only ("frame of 1 bits"); fixed by sampling 1 ns after a change |
| 9 | DShot test used `host.got` after `collect()`, which had already taken the words | Test | RTL run (empty result) |
| 10 | 1553 `status` called `sword`: two levels of CALL | Firmware | Reading before the first run (the assembler warns too) |
| 11 | 1553 error path had three meaningless instructions left from a rewrite | Firmware | Reading before the first run |
| 12 | 1553 left the period timer running after a word, so TCAP's next interval was measured from a stray tick and the following data sync was missed | Firmware | Model jitter sweep at +-3 cycles; fixed by switching to edge ticks right after the parity sample |

## Gaps, ranked by how much they hurt

"Hurts" counts this trial's three protocols. Instances are places in the firmware.

| Rank | Gap | Hurts | Where, and what it cost | Cheapest fix |
|---:|---|---:|---|---|
| 1 | **Four registers** (again; trial 2's #2) | 3 | PD needed a second context on each side mainly for registers. TO held a packing accumulator (PD RX), a word counter (PD TX), a GCR error flag (DShot). **BC is used as a constant** for masks (`bci 15 / and r, bc`, `bci 7`, `bci 31`; 7 places) because AND/XOR take no immediate, which only works where nothing shifts in between | Silicon, not cheap: an AND-immediate (or 2 more registers). Not for this freeze |
| 2 | **No shift by n** (trial 2's #6) | 3 | `shr`/`shl` repeated 4 times for every nibble: PD RX packing, PD TX's CRC nibbles, the ordered-set vote fields (3 at a time); DShot's check fold is 12 SHRs and its GCR accumulate 4 SHLs per group. About 40 shift words in all | Assembler-only: `shr r0, 4` expanding to 4 words, for readability. Silicon: a count field |
| 3 | **CRC is 16 bits** | 1 | CRC-32 (PD) is about 10 instructions a bit and relies on the coincidence that 0x8320 has bit 15 set, so the feedback shows up in r0's top bit. Ethernet, PD, SATA, many file formats use CRC-32 | Silicon: a "chain" form of `CRC` that steps a second register with the feedback of the last step would make it 2 instructions a bit. Worth a look for a later chip, not the freeze |
| 4 | **Clock recovery snaps to each edge** | 0 (was 1) | First read as a 1553 shortfall. With deviation measured from the previous crossing (Holt), snapping is the right behaviour and the RT holds +-200 ns. Only against an ideal grid does it fall short (+-100 ns), and no simulated silicon variant (partial or stepped re-phase) fixes that | None needed |
| 5 | **The host FIFO has no frame tag** | 2 | PD RX sends one payload byte per 16-bit word so status words can be told apart; the 1553 RT pads failed messages with zeros so the host can count by the command's word count | Firmware convention (documented in each file). A tag bit is silicon |
| 6 | **PUSH to a full link doesn't block, and doesn't clear F** | 1 | PD TX's retry loop is `cmpu r2, 0` (to clear F) / `push` / `jmp f` in two places | Silicon: a blocking PUSHW, the counterpart of PULLW. Small, but new |
| 7 | **No local labels or scopes** (trial 2's #12) | 1 | The 4-context PD image needed a test-side `namespaced()` that renames every label and `.equ` of the second file. The assembler's new duplicate checks made the failures clear, at least | Assembler-only: a per-file or `.scope` prefix |
| 8 | **ADD's immediate is 8 bits** | 1 | Table bases above 255 need `ldi r2, T / add r3, r2`; caught only when an image was combined | Assembler-only: say "use a register for addresses above 255" in the error |
| 9 | **One level of CALL** (trial 2's #3) | 2 | 1553's `status` jumps into `sword` instead of calling it; PD TX's `co4` routine can't call `lpush`, so it carries its own copy of the push loop | The assembler's warning now catches it, which it did |

**Did any of this block a protocol?** No. Ranks 1-3 cost words and contexts. None of them costs a
requirement; rank 4 looked as if it did until the tolerance was measured the way Holt defines it.

**What v2/v2.1 features carried this trial:** `CODE bmc` with `sync` (PD both ways), `CODE nrzi, sync`
(DShot's GCR reply, at any ESC clock), `CODE man thomas` and `diff` (1553), `TCAP` with `TSRC both` (1553
sync detection), `LDP` tables (4b5b, GCR, ordered-set votes, K-codes), link FIFOs and four contexts (PD),
`CMPK`/`CMPUI` (every range and constant check), and `CRC` with a per-context POLY (CRC-32's low half,
1553 parity).

## Recommendation for the freeze

No ISA change is needed for these three. If one cheap change were still possible, rank 3 (chained CRC) has
the best payoff outside this trial, but it is new datapath, so I'd leave it for a later chip and record the
CRC-32 firmware routine as the answer for now. Ranks 2, 7 and 8 are assembler-only and can be done any
time.

## Not done

- Joybus, UPDI, Quad SPI 0xEB, I2S/TDM and Wiegand (ranked 4-8) were not attempted.
- No board, no gate-level run, no gds.
- Several spec facts were from memory, marked in each test section: PD's bit rate, preamble, CRC-32
  definition and gap times; 1553's sync polarity, odd parity, 0 = 32 words, response-time reference
  points and receiver distortion figure; DShot's reply nibble order.
