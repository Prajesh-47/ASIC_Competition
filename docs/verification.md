# SPLICE verification

How the design is checked, what each check found, and what remains unchecked. The commands are at the end.

## Approach

The RTL and most tests were written with AI assistance (`docs/ai-log.md`), so a test passing is weak evidence on
its own: the same mistake could be in both. The checks are built so that doesn't decide the result:

- **Expected results come from elsewhere.** Protocol tests judge waveforms with device models written from each
  protocol's rules, not from the RTL. CRCs are computed separately from the firmware.
- **Tests are tested.** Deliberately broken RTL must make the suite fail, and formal cases that should fail must
  produce a counterexample.
- **Anything that might pass vacuously has a control.** For example, CAN receive with its clock recovery removed
  must fail.

## The checks

| Check | What it does | Where |
|---|---|---|
| Golden model | A separately written, cycle-exact Python model of the ISA and line fabric | `model/splice/model.py` |
| Differential | 104 random programs: 40 at one context, 40 at two, 24 at three or four. Every output pin each cycle, and all architectural state every 16 cycles, model against RTL | `test/test.py` |
| Coverage | 93 bins: every jump condition taken and not, every wait outcome, line mode, tick source and `.t` form, every lane width of the shifts and `CRCW`, the line coder's modes in both directions, the three outcomes of each compare and subtract, plus every instruction. A test fails if any is empty | `test/test.py` |
| Protocol tests | Programs loaded over SPI, against device models | `test/test_protocols.py` |
| Interposing | Bit flip inside live UART, forced I2C NACK through the bridge | `test/test.py`, `test/test_protocols.py` |
| Pass-through identity | Random traffic, including one-cycle pulses, through all pairs both ways. Output must equal input at exactly the latency in the spec (3 cycles, or 2 on a fast line) | `test/test.py` |
| Capture | Edges reconstructed to the cycle, ring mode, triggers, gaps across repeat entries | `test/test_capture.py` |
| Host tools | Board agent's SPI replayed onto RTL at SCK = core/8; CLI and serial protocol against stand-ins | `test/test_host.py`, `host/tests/` |
| Assembler | Encoding round trips, label sizing and the opcode prefix code | `model/tests/` |
| Formal | Temporal induction with Yosys. See below | `formal/` |
| Mutation | Each mutant breaks the RTL in one way, and the suite must fail. See below | `test/mutate.sh` |
| Gate level | The same cocotb tests on the post-route netlist in CI, with fewer random runs | `gl_test` job |
| Timing | CI fails on negative setup or hold slack, or any setup or hold violation, at any corner. The gds job alone passed a build 0.57 ns short. Slew and capacitance are not checked by this job; the flow reports them, and one slew violation is open (`cap_sram/A_WEN`, slow corner) | `timing` job, `flow/check_timing.py` |

### Protocols tested

UART (transmit, receive), SPI (controller, target modes 0 to 3), I2C (controller, target), JTAG, SWD, PS/2, WS2812,
1-Wire, CAN (transmit with arbitration, receive with clock recovery, CRC and ACK), low-speed USB (transmit, receive).
All run on the same netlist with only a program change. UART receive and SPI controller also run together.

### Formal results

| Case | Required | What it shows |
|---|---|---|
| `bridge_rise5_hold12`, `rise10_hold20`, `rise15_hold30` | Proved | With any device behaviour and any rise up to the limit, the bridge never drives both sides or drives during holdoff, and always releases within a bound |
| `fifo_safety` | Proved | For any push, pop and clear: the count stays in range, full and empty are exact, and words leave unchanged and in order |
| `holdoff_too_short`, `release_bound_too_tight` | Counterexample | Controls. The proofs above can fail |

The proofs use specific rise and holdoff pairs, not every value. Real buses of up to 50 cycles of rise are covered
by simulation only. The proofs cover logic, not pad thresholds or analog behaviour.

### Mutation results

Run in a clean copy of the repository. In the last full run, 41 of 43 mutants were caught. The 2 survivors were
real test gaps. They were fixed, as listed below, and rerunning them confirmed both are now caught, along with 2
mutants added since. A full rerun of all 45 on the rewritten engine (branch `exp/timing-rtl`) then caught every
one, 2 of them because they made a test run forever, which `mutate.sh` now counts as caught after 20 minutes.

On v2 (branch `exp/v2` at 501eb31, 2026-11-11) the full list ran again, in four shards from four clean copies:
106 mutants, 104 caught. The 2 survivors were both in the line coder and both proved equivalent, meaning no pin
can tell the mutant from the original, so they were removed from the list with a note in `mutate.sh` saying why.
`mutate.sh` used to count a mutant whose run produced no results file as caught; it now reports it separately,
after that hid one fully invalid run (which nothing in these docs relied on).

On v2.1 (`main` at 22c6689, 2026-11-28) the full list ran again, in four shards: 128 mutants, 126 caught. The 2
survivors were real test gaps: `CMPUI` with its constant cut to 8 bits, and `CRC` stepping on the wrong lane.
Two directed tests were added (`test_cmpui_uses_all_nine_constant_bits`, `test_crc_steps_on_the_lane_it_names`),
and rerunning both mutants against them confirmed they are now caught.

## What the checks found

Real problems, and which check found them. This is the best evidence that the checks work.

| Problem | Found by | Fix |
|---|---|---|
| Reading N FIFO words consumed N+1. Earlier tests read until empty, and empty reads as 0, which hid it | Writing CAN receive, whose host reads word by word | A word now leaves when the host starts clocking it, with a directed test and a mutant |
| FIFO pointer stuck at X in gate-level simulation. Synthesis had produced `!(x \| !x)`, which is 0 on silicon | Gate-level tests, traced flop by flop | Asynchronous reset on the pointers |
| Stale simulation values from a function reading state behind its arguments | Directed RAND test | Explicit arguments, and the differential now compares internal state |
| Missed-tick `F` timing differed between RTL and model, because the spec didn't define it | Differential, seed 2010 | Spec defines it, and both follow |
| Capture post-trigger count wrong in both RTL and model. A differential can't see an error both share | Directed capture test | Fixed in both |
| Assembler moved labels when `ldi` needed two words, so jumps went wrong | Firmware tests | Fixed, with a guard that raises if labels move |
| Mutants survived for return addresses shared between contexts, and for capture repeat timing | Mutation testing | Directed test, and an exact gap check in place of a tolerance |
| **Setup timing fails at the slow corner** | Reading the post-route STA report. The precheck doesn't flag it | **Open.** See below |

## Known gaps

- **Timing.** At 50 MHz, `main` (v2.1 with `SUB`, `CMPUI` and `CMPK`, gds 44918283875) meets setup with 1.68 ns
  of slack at the slow corner (1.08 V, 125 °C) and hold with 0.295 ns. The worst setup path runs from the
  program SRAM's read data, through decode, to the next fetch address.
- **Slew, cap and fanout.** That build has 0 cap and 0 fanout violations, and 1 slew violation at the slow
  corner: the capture SRAM's write enable `cap_sram/A_WEN`, 0.634 ns against the pin's 0.595 ns limit. Four fixes were
  tried (`ai-log.md`, 2026-11-23); each one-cell change moved setup by 1-2 ns, so it is left for signoff on the
  frozen RTL.
- **No silicon or pad data.** CMOS5L has neither yet, so pad delays and thresholds are unknowns in everything above.
- **No board run.** The host CLI and RP2350 agent have only run against RTL replay and stand-ins.
- **Protocol firmware isn't compared cycle by cycle.** The model runs any program (`python -m splice.run`), but
  the every-pin, every-cycle comparison with the RTL uses random programs. Protocol programs are judged on the
  RTL by decoders on the pins.
- **Not formally proved:** instruction cycle counts and pass-through identity. Both have simulation evidence only.
- **Local gate-level runs need patched cell models**, because Icarus 12 doesn't drive `$setuphold` delayed nets. CI
  uses Icarus 13 with the standard models, and CI's result is the one that counts.

## Running everything

```sh
source .venv/bin/activate      # first: make, cocotb and mutate.sh all expect the venv's python on PATH
cd test && make && python -m cocotb_tools.check_results results.xml    # RTL suite, about 3 minutes
cd formal && ./run.sh                                                  # proofs, about 1 minute
cd model && python3 -m tests.test_asm
cd host && python3 -m tests.test_host
cd test && bash mutate.sh                                              # all mutants, slow. Use a clean copy
```
