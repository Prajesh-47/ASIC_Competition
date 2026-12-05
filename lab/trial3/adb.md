# Trial 3, primary 4: Apple Desktop Bus

*Branch `trial3/adb`, on `v2.1-freeze`. Firmware, device models and tests only: no change to `src/`, the ISA or
the assembler. Golden model and RTL (Icarus) simulation. There is no board.*

**Result: the required tier passes in simulation, for both roles. The one exception is interop with real Apple
hardware, which simulation can't test.** The host and the two-device emulation (keyboard and mouse at the
same time on one wire) each run on one open-drain line. They were checked against reference ADB agents
written from the sources below and from the picks' criteria, not from the firmware. Those checks cover
timing (host to ±3%, device answers to ±3% and Tlt 160-240 µs), every command, SRQ with the enable bit,
bit-by-bit collision with abort and the conditional `$FE` move, and full address resolution with two mice at
address 3. That last check was run with the chip as the host, and again with the chip's mouse sharing the
address with a reference mouse, where the chip both wins and loses. Host and device don't run on the same
chip at once: see gap 2.

## What was built

| File | What it is |
|---|---|
| `model/firmware/trial3_adb_host.s` | Host, 1 context, **412 words**. Host words: `01cc` (one transaction; a Listen takes its data from the next word), `0200` (global reset), `0300` (address resolution, TN HW01's walk), `04aa` (autopoll with SRQ search). Replies: `01bb` per byte received, then a status word `A000 \| code<<10 \| 80 SRQ \| 40 bad frame \| byte count` |
| `model/firmware/trial3_adb_dev.s` | Keyboard (address 2, handler 1) and mouse (address 3, handler 1), **254 words** shared by 2 contexts. Context 0 is the keyboard and context 1 the mouse. The keyboard pulls the host FIFO and passes mouse words to the mouse over link 0. Edges are timed with `TSRC both` + `TCAP.t`, and each cell is decoded as "low shorter than high", so any cell length decodes |
| `test/test_t3_adb.py` | A wired-AND bus of event-driven agents (`AdbBus`), a reference host (`RefHost`), reference keyboard and mouse (`RefDevice`) that check every timing rule, a `Jammer`, the address-resolution walk in Python, and the host- and device-role scenarios. They run on the golden model (`python test_t3_adb.py dev srq dreset tol coll hbasic hsrq hres htol herr models`) and as 8 cocotb tests on RTL |

Pins: one bus line, L0 (`uio[0]`), open-drain (host register 1 = 1), with an external pull-up, in either role.
Nothing else. Contexts: host 1. Device 2, one for each emulated device, running the same code.

## Criteria

**RTL: 8 tests, 8 pass, 0 fail** (Icarus 12, cocotb 2.0.1, each run with its own `SIM_BUILD` in parallel, 2026-12-04
18:17-~20:20Z). Simulated time per test: dev_basic 92 ms, dev_srq_and_reset 82 ms, dev_tolerance 70 ms,
dev_collision_and_resolution 301 ms (7,301 s wall), host_basic 69 ms, host_srq_and_autopoll 116 ms,
host_address_resolution 223 ms, host_device_tolerance_and_errors 18 ms. **Golden model: 11 runs, 11 pass, 0 fail**
(`models dev srq dreset tol coll hbasic hsrq hres htol herr`, rerun on the final files). After the RTL runs, the only
test change was deleting an unused, mis-scoped "chip cells" log metric from `test_adb_host_basic`. No assertion
changed, and the model run of that scenario on the final file passes.

| Criterion (picks.md) | Result | Test(s) | Measured |
|---|---|---|---|
| One open-collector wire, 100 µs cells, 0 = 65/35, 1 = 35/65 | **Pass** | `test_adb_host_basic`, `test_adb_dev_basic` | Host cells 99.98-100.0 µs, lows 35.2 / 65.2 µs. Device answer cells 100.00-100.04 µs |
| Host: attention ~800 µs, sync ~65 µs | **Pass** | `test_adb_host_basic` (the reference devices check ±3%) | 800.2 µs, 64.8 µs |
| Command byte 4+2+2 bits, stop bit | **Pass** | `test_adb_host_basic` | Stop bit 65.2 µs |
| Global reset ≥ 3 ms | **Pass** | `test_adb_host_basic`, `test_adb_dev_srq_and_reset` | 3200.2 µs low, then 3 ms idle |
| Host cells within ±3% | **Pass** | `test_adb_host_basic` | Worst error 0.3% (0.2 µs of it is the bench's 10-cycle pull-up rise) |
| Device Tlt 160-240 µs before the start bit | **Pass** | `test_adb_dev_basic`, `_tolerance` | 200.06-200.08 µs in every answer |
| 2-8 data bytes | **Pass** | Host reads 2 and 8 bytes (`test_adb_host_basic`, Talk R1). The device sends 2, all its registers need | |
| Device accepts host cells ±30% off | **Pass** | `test_adb_dev_tolerance` (×0.7 and ×1.3, every host time scaled) | Model scan: works from ×0.5 to ×1.5, fails at ×0.4 and ×1.7 (gap 4) |
| SendReset, Flush, Listen R0-R3, Talk R0-R3 | **Pass** | `test_adb_dev_basic`, `test_adb_host_basic` | Talk R0 with no data gets no answer, as TN HW01 says |
| SRQ: ~300 µs stop-bit hold, host detects and polls, R3 enable honoured | **Pass** | `test_adb_dev_srq_and_reset` (device holds, enable cleared and set by Listen R3 `$00`, both devices asking at once). `test_adb_host_srq_and_autopoll` (status bit, enable off, autopoll finds keyboard → mouse → keyboard) | Device's hold 300.14-300.16 µs from the stop bit's fall (RTL) |
| Collision: low while driving high → abort, mark moved/collided | **Pass** | `test_adb_dev_collision_and_resolution` (a jammer inside the keyboard's answer: it lets go and doesn't drive again for 2 ms, keeps its data, refuses the next Listen R3 `$FE`, accepts it after one whole packet). `test_adb_host_device_tolerance_and_errors` (the host flags the cut frame 0x40, then gets the key whole on the retry) | |
| Full address resolution, two devices at 3, handler changes incl. `$FE`, conditional move | **Pass** | `test_adb_host_address_resolution` (chip host, a reference keyboard and two reference mice. Two rounds with seeds chosen so that each mouse wins once. Then handlers 2, 4, `$FF`, `$FD`, 1 and a `$FE` move). `test_adb_dev_collision_and_resolution` (reference host, the chip's mouse and a reference mouse at 3. Two rounds, the chip wins one and loses one. Then the chip's handler changes) | Walk: Talk R3 1-15, then moves 3→14, 3→13, back 13→3. Both mice answer Talk R0 at their new addresses |
| Interop: a real Mac / IIgs, a real keyboard and mouse, 10 minutes | **Not testable in simulation** | | No board or silicon. 10 minutes is 3·10¹⁰ cycles, about 70 days at the RTL's ~5,000 cycles/s |

Host decoding range of a device's answers (model scan, `host_tolerance`): cells from 40 to 200 µs and Tlt from
100 to 300 µs all decode. The required range is 70-130 µs cells and a Tlt of 160 and 240 µs, and those run on RTL.

## Timing record

- Picks opened 2026-11-30 15:13:38Z. The first session wrote the firmware and test and stopped at about
  15:42Z without running them. Work resumed 2026-12-04 at about 18:00Z.
- **First working frame on RTL: 2026-12-04T18:03:56Z**: `test_adb_dev_basic`'s first Talk R0 round trip
  (the device answered `0C FF` to the reference host). It was the first session's firmware, unchanged.
- Time to first frame: **wall clock 4 d 2 h 50 min. Active about 32 min** (28 min on 11-30, 15:13:38-15:42,
  plus about 4 min after the resume). The host role's first RTL frame was at 18:19:50Z.

## Bugs found on the way

1. The host's move-back report built `C1an` by adding the address field onto `C100`, so the last address landed
   on the `1`. Found by reading the code before the first run. Fixed.
2. The host started the next attention right after a Listen's stop bit. The reference devices were still
   inside their end-of-frame wait and read the attention as a stuck-low cell. The host now leaves the bus idle
   for a Tlt (200 µs) after a Listen.
3. The device-role SRQ test expected both devices to ask at once after one host write of a key and a mouse
   move. The firmware delivers host words in order, and the keyboard holds the key, so the mouse word waits
   behind it. This is a test-scenario fix (the mouse word goes first), and the cause is gap 1.
4. The host firmware was 485 words, because `delay` of 40,000+ cycles unrolls into 4,096-cycle `DLY` words.
   Long waits now use `ldi` + `dlyr`, and the reset uses a 4× loop.

The first RTL run of `test_adb_dev_basic` reported FAIL ("task was cancelled"). That was my own `pkill` stopping
the make at 53 ms of simulated time, not a test failure. The rerun passed.

## Gaps the chip showed, ranked

1. **One host FIFO feeds one context, in order.** Two emulated devices need two input streams. The mouse's
   words go through the keyboard's context over a link, so an unread key blocks mouse movement (head-of-line
   blocking) until the host polls the keyboard. Real ADB devices are independent. *Silicon fix:* let a
   context pull a host-FIFO word only if it matches a tag (or give each context its own host FIFO), or add a
   `PEEK`, so that a context can leave a word for another one.
2. **512 program words, and `shl r, n` writes n words.** The host (412) and the device (254) don't fit in one
   image, so the chip can't be an ADB host and its own keyboard and mouse at the same time. With NCTX = 3 the
   host's half-cell shift (÷6) isn't a power of two either. Byte moves (`shl r1, 8`, `shl r1, 4`) are about
   60 of the host's words. *Silicon fix:* a barrel shift by n in one word (or a nibble/byte swap), and more
   program memory.
3. **Collision detection is sampled, not continuous.** The device probes the line twice in each high part
   (about 15 and 47 µs after release). A low that comes and goes between probes is missed. Real ADB
   transceivers compare at every instant. *Silicon fix:* a sticky per-line "drove high, read low" flag for
   open-drain lines, which the bridge's arbitration flag nearly is, that firmware tests and clears with `JMP`.
4. **`TCAP` saturates at 0xFFFF cycles = 1.31 ms at 50 MHz.** The device can't tell a 1.5 ms low from a 3 ms
   reset, so it treats any low ≥ 1.31 ms as a reset. This is also why acceptance ends at ×1.5: a ×1.7
   attention (1.36 ms) looks like a reset. ADB says a reset is ≥ 3 ms. *Silicon fix:* a prescaler on the
   timer, or a carry flag on `TCAP`.
5. **`CALL` is one level.** The host's transaction routine has to be a leaf, so every walk step repeats
   `setcmd` + `xact`. That costs words, not function.

## What simulation can't show

- A real Macintosh or IIgs host, or real Apple peripherals. The picks ask for both, and 10 minutes of keystrokes
  and mouse deltas.
- The real wire: the bench's pull-up rises in a fixed 10 cycles (200 ns). Real ADB edges are slower and have
  ringing and threshold differences. The ±3% host timing has 2.7% of margin left for that.
- Real devices' Tlt and cell spread beyond the scans above, and how real devices behave on handler changes
  that TN HW01 doesn't describe.
- Electrical: SPLICE's pads aren't 5 V tolerant, and ADB is a 5 V bus, so a board needs a level-shifting
  open-drain buffer.

## How to run

```
cd test
make -B COCOTB_TEST_MODULES=test_t3_adb           # all 8, serially: about 5 hours on Icarus (the collision test alone is 2 h)
make SIM_BUILD=sim_build/adb_X COCOTB_TEST_MODULES=test_t3_adb COCOTB_TEST_FILTER='test_adb_host_basic$'   # one
../.venv/bin/python test_t3_adb.py models dev srq dreset tol coll hbasic hsrq hres htol herr   # golden model
```
