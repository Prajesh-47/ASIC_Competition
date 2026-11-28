# Stress trial with protocols from outside the project's lists

*Branch `explore/stress-wild`, from main 22c6689. 2026-11-28. Firmware and tests only: no change to `src/`, the
ISA, the assembler or the golden model, and no existing test touched. RTL simulation (Icarus), no board.*

**Question:** can today's chip, unchanged, be reprogrammed for protocols chosen to be awkward for it, which
nobody on the project has tried or listed?

**Answer: yes for all three, at their required rates, on RTL.** An ISO 7816-3 smart-card reader (T=0, both
conventions, PPS up to the fastest Fi/Di, error signalling both ways), an inline Modbus RTU interposer that
rewrites a register write in flight with a CRC fix and a consistent echo back to the master, and an ONFI
NAND flash host on an 8-bit turnaround bus. Nothing was blocked. What hurt was registers, masks, a silent
FIFO drop, and one real hardware trap: **AUX_OUT is 0 at reset and while stopped, so an active-low strobe
on it is asserted whenever the engine isn't running** (found by the NAND target model).

## How the protocols were chosen

Excluded first: every protocol in `docs/adaptability.md`, every program in `model/firmware/`, and every
entry in `lab/explore/protocol-candidates.md`. That pool already holds four of the brief's suggestions
(USB PD BMC, I2S/TDM, DShot, Wiegand), so they were out. What was left had to hit the brief's axes:

| Protocol | Why it's awkward for SPLICE | Axes |
|---|---|---|
| **ISO/IEC 7816-3 reader, T=0** | Shares one open-drain wire with a card that can veto any character mid-frame: the receiver pulls I/O low at 10.5 etu, the sender must look at 11 etu and repeat. The card's TS byte picks the convention, and inverse is both inverted *and* MSB first, with odd parity on the wire. The reader also has to make the card's clock, without stopping, and switch etu after PPS | Tight turnaround, odd encoding, two contexts |
| **Modbus RTU, inline** | Frames are delimited only by silence (t1.5 inside a frame, t3.5 between), and the CRC is the last two bytes, so an interposer can't know what it's changing until it's gone. Rewriting a value means fixing the CRC in flight, and the slave's echo has to be changed back so the master doesn't notice | Inline alteration of a new protocol, silence-based framing, contexts cooperating |
| **ONFI NAND, asynchronous mode 0** | An 8-bit bus that turns around between host-driven and target-driven, with CLE, ALE, WE# and RE# strobes and a dozen setup, hold and turnaround times | Multi-line synchronous bus, turnaround |

A fourth wasn't done: the three took the time. All three are logic-level: the card's I/O is open drain with
a pull-up, Modbus is RS-485 transceivers' logic side, and NAND is CMOS pins.

## Rules kept

- Files: `model/firmware/stress_w_iso7816.s`, `stress_w_modbus_inline.s`, `stress_w_onfi_nand.s`; tests in
  `test/test_stress_wild.py`. Run: `cd test && make COCOTB_TEST_MODULES=test_stress_wild`.
- Every device model, checker and host procedure was written from the protocol's source, cited at the top of
  its section in the test file, not from the firmware:
  - **ISO 7816-3:** ETSI TS 102 221 V16.4.0, read for this trial (it restates ISO 7816-3 for the UICC):
    clauses 5.1.4 (CLK 1 to 5 MHz, 40 to 60% duty), 7.2.1 (character frame, sampling at (n + 0.5 ±0.2) etu,
    edges at n ±0.2 etu, guard time), 7.2.2.1 (12 etu between leading edges), 7.2.2.3 (procedure bytes),
    7.2.2.4 (error signal at 10.5 ±0.2 etu for 1 to 2 etu, checked at 11 ±0.2, repeat after at least 2
    etu). The inverse TS pattern came from search results that quote the standard. **Not read, from ISO
    7816-3 as commonly quoted, and marked in the test:** RST low at least 400 CLK, the ATR window, initial
    etu 372/f, the Fi and Di tables, PPS structure, and 16 etu between characters in opposite directions.
  - **Modbus:** MODBUS over Serial Line V1.02, read for this trial: 2.5.1 (8E1, LSB first), 2.5.1.1 (t1.5,
    t3.5, and 750 µs / 1.75 ms above 19,200 baud), the CRC procedure, 2.1 (broadcast). Function 06, 03
    and exception replies are from the application protocol spec, from memory, not re-read. The test's CRC
    reproduces CRC-16/MODBUS's check value 4B37 and the widely quoted frame `01 06 00 01 00 03 98 0B`.
  - **ONFI:** ONFI 2.2, read for this trial: table 22 (mode 0 timings), 5.1 (command set), 5.6 (Read ID,
    the ONFI signature), 5.7.1 (parameter page layout and its CRC: 8005h from 4F4Eh, MSB first), 5.13
    (status). Busy times, IDs and names in the model are stand-ins.
- Hosts only use XFER, as in trial 2.

## Results

| Protocol | Works? | Rate | Words | Contexts | RTL tests |
|---|---|---|---:|---:|---:|
| ISO 7816-3 reader, T=0 | **Yes**, both conventions | CLK 4.17 MHz (5 MHz max), etu 372 CLK at reset, PPS to Fi 512 / Di 32 (16 CLK) on RTL; **Di 64 (8 CLK, 96 cycles), the fastest in the tables, on the model** | 233 | 2 | 3 |
| Modbus RTU inline, forces a register | **Yes** | 115,200 and 19,200 baud on RTL, the spec's two timing regimes; **up to about 287 kbaud** back to back on the model (fails at 347k) | 265 | 3 | 3 |
| ONFI NAND host, async mode 0 | **Yes**, every mode 0 timing met | Reads 11 cycles a byte at the bus (4.5 MB/s against mode 0's 10 MB/s); writes are paced by the host, one SPI word a byte | 69 | 1 | 1 |

RTL status is in the table at the end of this file.

### ISO 7816-3 reader

**Context 0** makes the card's clock: `set.t CLK,1 / set.t CLK,0 / jmp` on a 6-cycle timer, 4.17 MHz, 50%
duty to the cycle (with two contexts, edges land on context 0's even slots, so 5 MHz would be 60/40).

**Context 1** moves characters. The etu is in `r2`, so PPS is one `TSETR` away. A receive waits for the
start bit, checks it at 0.5 etu, samples 8 bits and parity at the bit centres, with parity as a 1-bit
CRC (`POLY 1`). The convention is applied to data: direct reads LSB first and takes SR's top half;
inverse runs in MSB mode, takes SR's bottom half and inverts it, and starts the parity at 1 so 0 means
right for both. TS is read raw: `3B` is direct, `03` (inverse TS seen as direct) is inverse. On a bad
character the reader pulls I/O low at its 10.5-etu tick and lets go at 12 (1.5 etu), then takes the
repetition. A send drives the 10 bits, releases at 10 etu, and probes at 11: low means rejected, and it
sends again, up to 5 times.

**Why the T=0 state machine is in firmware:** after PPS to Fi 512 / Di 32 a character comes every 12 etu =
2,304 cycles, and the gap between one ending and the next starting is 2.5 etu = 480 cycles. A host can't
see a procedure byte and queue the next receive in that time; the first version tried and lost the first
data byte of READ BINARY. So the reader takes whole procedures itself (`0x06xx`, `0x07nn`): NULLs are
waited past, SW1 brings SW2, and for a command that reads, an ACK brings `nn` data bytes then the next
procedure. The host only decides what to send.

**Checked** by a card model clocked only by the reader's CLK (it counts rising edges; all its timing is in
CLK), with direct and inverse conventions: CLK rate and duty, RST low time, every edge of every reader
character within ±0.2 etu of a whole etu, I/O released in the guard time, at least 12 etu between leading
edges (16 when the direction changes), the reader's error signal starting at 10.3 to 10.7 etu and lasting 1
to 2 (measured: 10.56 etu, 1.5 etu), and that it never rejects a good character or accepts a bad one.
Scenarios: ATR, PPS, UPDATE BINARY, READ BINARY, an unknown INS (6D 00); NULL procedure bytes and one-byte
ACKs (INS ^ FF); the card sending a byte with bad parity twice and rejecting another twice; no card; a bad
TS; an ATR parity error (reported, not signalled, since the terminal needn't during the ATR); and a card
rejecting a byte more often than the reader's 5 tries (0xE401).

**Limits:** the T=0 case-2 path handles an ACK for all data, not one-byte ACKs while reading (the host would
be too slow there after PPS). The waiting time is a fixed 9,690 etu at reset, in units of 0xFF00 slots, not
recomputed after PPS (it gets longer in etu, which is safe but not the spec's WT). No T=1. Clock stop,
warm reset and the class (voltage) are board matters, not done.

### Modbus RTU inline

Three contexts and both links, and no host at all once started; the rule (slave 0x11, register 1, force
0x00FF) is assembled in.

- **Context 0** receives from the master and pushes each byte to link 0 the moment it has it. A silence of
  t1.5 starts a new frame (`WAIT` with a timeout). It matches address, function 06 and register as the
  bytes go by, replaces bytes 4 and 5, and pushes `d = old ^ new` behind byte 5.
- **Context 1** sends bytes on to the slave, and receives the slave's reply in the same loop (Modbus is half
  duplex): it polls the link and the reply line alternately.
- **Context 2** sends the reply on to the master.

**The CRC fix needs no CRC over the frame.** CRC-16/MODBUS is affine: for frames of the same length,
CRC(m ^ e) = CRC(m) ^ CRC0(e), with CRC0 started from 0. Only bytes 4 and 5 change, so the new CRC is the
received one XOR `c = CRC0(d)`, two bytes' worth of `CRC` steps. Context 1 computes `c` when `d` arrives and
XORs it into the two CRC bytes as they pass, tagged by context 0. A frame that came in with a bad CRC goes
out with a bad CRC, so the interposer can't launder an error. On the way back, a function 06 reply to a
changed request (the echo) gets bytes 4-7 XORed with `d` and `c` again, and the master sees exactly its own
request echoed, while the slave's register holds 0x00FF. A read (function 03) of the register shows the
forced value: only the echo is rewritten, which is the honest limit of this rule.

**Bug that a spec test caught: the first design broke Modbus's framing.** Version 1 held two characters
back, because only t1.5 of silence says the last two bytes are the CRC. It passed the basic tests. The
19,200-baud gap test sends a request with a 2-character silence inside it, which the spec says the slave
must discard: version 1 delivered it to the slave **as one good frame with the original value**, bypassing
the rule, because holding the tail until t1.5 and then flushing shortened the silence below t1.5. Any
inter-frame gap shrank the same way. Version 2 gives every character the same one-character delay, so every
silence is kept, and fixes the CRC by position, which function 06's fixed 8-byte request allows. It is also
smaller (265 words against 310) and has a third of the latency.

**Checked** by a master and a slave written from V1.02, whose receivers sample mid-bit and frame by t3.5
and t1.5: the forced write, the echo, a read and another write passing unchanged, latency under 1.2
characters; a bad CRC on a matching write (stays bad; the slave ignores it), a parity error (sent on as a
parity error), a broadcast (no reply), an exception reply, the rule working again after all that; and at
19,200 baud a 1.2-character silence (allowed, survives) and a 2-character one (breaks the frame, which must
not come out good). Every frame SPLICE puts out is checked whole: parity, stop bit, no silence over t1.5.

**Limits:** the rule is function 06 only; a rewrite of function 16 (multiple registers) would need the
frame's length from its byte count. One rule, fixed at assembly; the host could load another by rewriting
program memory while stopped. Back-to-back characters work to about 287 kbaud, where context 0's per-byte
work no longer fits in the half bit before the next start bit.

### ONFI NAND host

One context. IO0-7 are uio 0-7 with `LANES 8`, so one `OUT` or `IN` moves the whole bus; CLE, ALE, WE# and
RE# are AUX 0-3. The firmware is a bus-cycle engine: the host sends command, address and data-in cycles and
read bursts as words, and the firmware does every timing and the turnaround (eight `MODE` instructions each
way). R/B# isn't wired (the AUX inputs share pins with the quad host link), so the host polls Read Status,
as ONFI allows. 69 words.

**Checked** by an ONFI target that checks every mode 0 timing on every cycle (tWP, tWH, tWC, tCLS, tCLH,
tALS, tALH, tDS, tDH, tRP, tREH, tRC, tWHR, tRHW, tADL, tCLR, tAR), that the host never drives IO while RE#
is low, and that nothing but Read Status or Reset arrives while busy. Its data is valid exactly tREA after
RE# falls and inverted before then and after RE# rises, so an early or late sample reads wrong. Scenario:
Reset, Read ID (the ONFI signature and the JEDEC IDs), the parameter page with its CRC checked and its page
geometry used, Block Erase, Page Program, a partial program at the end of the page, reads at two columns,
and FAIL from a bad block.

**Rate:** a read is 11 cycles a byte at the bus, 4.5 MB/s against mode 0's 10 MB/s. RE# has to stay low
for tREA plus the 2-cycle input synchronizer before the sample, and the data may go as RE# rises, so the
sample can't overlap the next cycle. Mode 1 and up would need a shorter synchronizer. Writes are one host
word per byte.

## Bugs, and what caught them

| # | Bug | Kind | Caught by |
|---:|---|---|---|
| 1 | ISO: after PPS the reader's first send started 7 *new* etu after the card's echo, while the card was still in its guard time at the old etu; the card missed the first header byte | Firmware | Card model's log (a 4-byte header) |
| 2 | ISO: the host queued one receive per character; after PPS it couldn't keep up (2.5 etu = 480 cycles) and SW2 went missing | Design | Terminal's "no word from the reader" |
| 3 | ISO: then the same for READ BINARY's first data byte after the ACK. Moved the T=0 procedure handling into firmware | Design | Terminal's procedure-byte check |
| 4 | ISO: nested `CALL` (a routine calling the receive routine); restructured before running | Firmware | Reading it, knowing trial 2's gap 3 |
| 5 | ISO: card model counted its own last parity bit (L in inverse) as the reader's error signal | Test | A "signal at 10.00 etu for 0.06 etu" error, inverse only |
| 6 | ISO: a card put in with RST already high, and a CLK period measured across the swap, flagged errors | Test | The failure-cases test |
| 7 | ISO: expected 0xE400 for the given-up byte; the reader rightly reported 0xE401 (P3) | Test | Assertion |
| 8 | Modbus: link routing register 20 written 0x14, so context 2 pulled link 0 | Test setup | Garbage on the master's line |
| 9 | **Modbus v1: holding two bytes until t1.5 shortened silences, and joined a frame the slave must discard into a good frame with the rule bypassed** | Firmware design | The 19,200-baud gap test, from V1.02's t1.5 rule |
| 10 | NAND: the read burst pushed into a full FIFO and lost words; `PUSH` drops silently and sets F. Fixed by stalling with RE# high until it goes in | Firmware | Host got 12 of 128 words |
| 11 | NAND: the target model took Page Program's column from the wrong place | Test | Readback at column 2040 |
| 12 | NAND: **AUX_OUT is 0 at reset and while stopped, so WE# and RE# are asserted until the first instruction**: the target sees one stray WE# pulse at START | Hardware behaviour | The target's "WE# rose with IO not driven" |
| 13 | Bench: a per-clock Python callback ran at 94 cycles a second on the loaded host (the first ISO test took 3.3 hours). Rewrote the device models and the RTL bench to be event-driven: 5,000 cycles a second | Test infrastructure | Wall clock |
| 14 | Bench: `get_sim_time` is a float on cocotb 2, so cycle numbers indexed lists as floats | Test infrastructure | First event-driven RTL run |
| 15 | NAND test: the filter for bug 12's stray pulse assumed it came in the first 8 cycles; on RTL it comes at START, after the SPI setup | Test | First NAND run on RTL |

The event-driven models are exact, not approximate: the golden-model bench can call them the same sparse way
(`ModelBench(..., sparse=True)`) and every scenario gives the same results as calling them every cycle.

## Time to first working frame

From the branch's commit times (it was created at 15:27):

- **ISO 7816-3:** about 25 minutes to a full session on the golden model (ATR, PPS, UPDATE and READ
  BINARY), spec reading included. First RTL pass the same afternoon, after a 3.3-hour run.
- **Modbus inline:** v1 worked on its second model run (the routing register was wrong in the first). The
  wall clock for it isn't meaningful: the session stopped for a rate limit partway through. v2, after the
  gap test found the framing bug, worked on its first run, about 15 minutes after the redesign started.
- **ONFI NAND:** about 15 minutes from the first line to a full session, two bugs (10, 11) included.

## Gaps, ranked

Ranked by how much they cost or how badly they can bite, with the cheapest fix. The freeze is 2026-11-29,
so anything marked silicon is for the record.

| Rank | Gap | Hurt | Cheapest fix | Silicon? |
|---:|---|---|---|---|
| 1 | **AUX_OUT is 0 at reset and while stopped.** An active-low strobe (WE#, RE#, a chip select) on AUX is asserted whenever the engine isn't running, and glitches at START | NAND | Board: inverters on those pins, and swap the levels in firmware. Docs: say it in the pin map. Silicon: a reset-level register for AUX, or AUX hi-Z when stopped | Docs/board now; silicon for a real fix |
| 2 | **`PUSH` to a full FIFO drops the word**, setting F, which also means timeout and "empty" elsewhere. Any burst faster than the host has to check every push | NAND (and every streaming program) | Assembler: a `pushw` pseudo-op, `cmpu r, r / push / jmp f, back`, 3 words, no register used. Silicon: a stalling push | No (assembler) |
| 3 | **Four registers.** ISO keeps the convention on a spare pin (`CONV`, read back with `PROBE`) as a fifth register; Modbus parks the parity status in `BC` and `c` in `TO`, and both borrow `TO` as a mask | ISO, Modbus | None cheap. Firmware pins and `BC` work, but cost a pin and clarity | Yes |
| 4 | **No mask or immediate AND/XOR.** Taking SR's low byte, or masking to 0xFF, is `ldi r, 0xFF / and` each time, and needs a free register (see 3). There's `LOW` for SR >> 8 but nothing for SR & 0xFF | ISO, Modbus | Silicon: `ANDI`/`XORI` in the free space, or an `SR & 0xFF` operand | Yes |
| 5 | **No shift by n.** Modbus builds `d` with 8 `SHL`s; ISO's inverse send moves the byte to SR's top with 8 dummy `OUTB 15` shifts (trial 2's gap 6, again) | ISO, Modbus | Assembler: `shl r, n` and `srup` macros, for clarity (no saving). Silicon: a byte swap | Partly (assembler) |
| 6 | **Line numbers are immediates.** Two UART transmitters on different lines are two copies of the code (Modbus's `txs` and context 2's) | Modbus | Assembler: a `.macro` with a line parameter. Silicon: a line-from-register form | No (assembler) |
| 7 | **A `WAIT` that's met leaves F alone**, so every `WAIT` with a timeout needs `cmpu r, r` first to clear F, or a stale F reads as a timeout | ISO, Modbus (4 places) | Assembler: warn on `jmp f`/`nf` after a `WAIT` with no F clear before it. Silicon: clear F when met | No (assembler warning) |
| 8 | **Host turnaround is too slow for fast half-duplex exchanges**, so the protocol's state machine has to live in firmware (ISO's T=0 procedures) | ISO | None needed: it fitted (233 words). Worth saying in the docs as the rule of thumb | No |
| 9 | **The input synchronizer costs 2 cycles on every read of a pin**, which sets NAND's read cycle (tREA plus 2 cycles) and keeps it to mode 0. `FAST` only applies to PASS and INV | NAND | Silicon: a FAST option for engine inputs | Yes |
| 10 | **Timeouts count slots, 16 bits**: ISO's 9,600-etu waiting time needs an outer loop, and its constant changes with the number of contexts (trial 2's gaps 4 and 5, again) | ISO | Firmware loop, as done | Yes, for a prescaler |
| 11 | **`CALL` is one level** (trial 2's gap 3): ISO's receive with error signalling couldn't call the receive routine | ISO | Assembler already warns; the code was restructured | No |

**What worked better than expected:** the line coder wasn't needed anywhere; `CRC` with a per-context
polynomial did parity (ISO and Modbus) and CRC-16/MODBUS in the same context by switching `POLY`; `LANES 8` made NAND's bus one instruction a cycle; open drain on one register made the smart card's
shared wire trivial; and the links made a three-context interposer that needs no host at all.

## RTL status

`cd test && make COCOTB_TEST_MODULES=test_stress_wild`, 7 tests:

Run 2026-11-28 on this branch (two runs: the first six together, then the NAND test, which was written
during the first run). Simulated time and wall time on a host shared with about ten other simulations:

| Test | Result | Simulated | Wall |
|---|---|---:|---:|
| `test_iso7816_direct_session` | PASS | 22.5 ms | 281 s |
| `test_iso7816_inverse_with_errors` | PASS | 22.6 ms | 299 s |
| `test_iso7816_failures` | PASS | 34.9 ms | 471 s |
| `test_modbus_inline_forces_a_register` | PASS | 24.9 ms | 237 s |
| `test_modbus_inline_keeps_errors` | PASS | 57.7 ms | 542 s |
| `test_modbus_inline_19200_gaps` | PASS | 75.3 ms | 677 s |
| `test_onfi_nand_mode0` | PASS | 3.1 ms | 15 s |

**7 of 7 pass.** The NAND test failed once first: its filter for the stray WE# pulse at START assumed the
pulse came in the first few cycles, as on the golden model, but on RTL AUX_OUT sits at 0 through the whole
SPI setup before START, so the rise came at cycle 86. The filter now drops exactly the first WE# rise of
the run and the test asserts that it happened, so the hardware behaviour stays visible. Every scenario
also passes on the golden model, both calling the devices every cycle and sparsely.

## Not done

- No board, no gate level, no gds.
- The fastest ISO etu (8 CLK) and the Modbus baud limit were measured on the golden model only; the RTL tests
  run PPS to 16 CLK and 115,200 / 19,200 baud.
- ISO: T=1, warm reset, clock stop, one-byte ACKs while reading. Modbus: rules other than function 06's
  single register. NAND: modes above 0, cache and multi-plane commands, ECC (the host's job).
- A fourth protocol.
