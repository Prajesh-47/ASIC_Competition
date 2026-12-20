# SPLICE verification

How the design is checked, what each check found, and what remains unchecked. The commands are at the end.

## Approach

The RTL and most tests were written with AI assistance ([`ai-use.md`](ai-use.md)), so a test passing is weak evidence on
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

The last full run, on v2.1 (22c6689, 2026-11-28), caught 126 of 128 mutants. The 2 survivors were real test gaps:
`CMPUI` with its constant cut to 8 bits, and `CRC` stepping on the wrong lane. Each now has a directed test
(`test_cmpui_uses_all_nine_constant_bits`, `test_crc_steps_on_the_lane_it_names`) that was rerun and catches it.

| Version | Mutants | Caught first time | Survivors |
|---|---:|---:|---|
| v1 | 43 | 41 | Two test gaps, fixed. All 45 were caught on the rewritten engine |
| v2 (501eb31) | 106 | 104 | Both proved equivalent: no pin can tell them from the original. Removed, with the reason in `mutate.sh` |
| v2.1 (22c6689) | 128 | 126 | Two test gaps, fixed |

A mutant that makes a test run forever counts as caught after 20 minutes. One that produces no results file is
reported separately, because counting those as caught once hid a run in which nothing had been tested.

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
| The I2C bridge gives a false clock when the target stretches SCL, which shifts the bytes. The existing stretching test passed because its controller paused when SCL fell again | Review by a separate AI agent, then RTL tests with strict controllers | Firmware that forwards SCL instead (`i2c_bridge_stretch.s`), with a control showing the hardware bridge fails. The RTL is frozen, so the limit stays documented |
| Setup timing failed at the slow corner while the gds job was green | Reading the post-route STA report. The precheck doesn't flag it | Flow settings, and a CI job that fails on negative slack. A later tool update brought it back: see below |

## Known gaps

- **The current tools don't close the frozen chip yet.** The freeze build (gds 46447638031, LibreLane 3.1.0.dev4)
  passes every job. Tiny Tapeout has since moved its action to newer LibreLane and PDK versions, and the same RTL
  fails there for two reasons: a new short check on the SRAM power stripes, and one slow-corner setup violation.
  [`roadmap.md`](roadmap.md) tracks both.
- **Timing.** At 50 MHz, the freeze build meets setup with 1.68 ns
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
- **Two Icarus versions.** RTL runs need Icarus 12: Icarus 13 rejects `src/` because a few signals are used above
  their declaration. Gate-level runs need Icarus 13: version 12 doesn't drive `$setuphold` delayed nets. CI uses
  each where it fits. The frozen RTL was left alone.

## Running everything

```sh
source .venv/bin/activate      # first: make, cocotb and mutate.sh all expect the venv's python on PATH
cd test && make && python -m cocotb_tools.check_results results.xml    # RTL suite, 3 to 20 minutes
cd formal && ./run.sh                                                  # proofs, about 1 minute
cd model && python3 -m tests.test_asm
cd host && python3 -m tests.test_host
cd test && bash mutate.sh                                              # all mutants, slow. Use a clean copy
```
