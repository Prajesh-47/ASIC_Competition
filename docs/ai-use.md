# How AI was used

Claude wrote nearly all of SPLICE's RTL, tests, firmware and documentation. The author chose the project, wrote
the original stub and pinout by hand, set its priorities and approved its instruction set. This page explains how
that was kept honest. The row-by-row record, with run numbers, is [`ai-log.md`](ai-log.md).

## Who did what

| Part | Who |
|---|---|
| The idea, the original top-level stub and the pinout | The author, by hand |
| ISA v1, `ADDR`/`TSETR`, the CRC design, v2's four contexts, `SUB`/`CMPK` | Proposed and built by Claude, approved or chosen by the author |
| `CMPUI`, the line coder, the quad host link | Chosen and built by Claude, within the author's go-ahead to extend the chip |
| RTL, golden model, assembler, host tools, firmware, tests, proofs, flow scripts | Claude (Opus 5.5, with some review and integration by Fable 5.2) |
| Protocols for blind trials 1 and 3 | Separate AI sessions that had not seen the design |
| Ideas for powering the SRAM macros | Other public entries, credited in [`macro/README.md`](../macro/README.md) |

## The problem, and the rule that follows from it

If one author writes the design and its tests, a single misunderstanding can sit in both and every test still
passes. So a passing AI-written test doesn't count as a check of AI-written RTL unless its expected values come
from somewhere else. In practice they came from:

- **Published values:** CRC check values, RFC 1662, the AES3 and 4B/5B tables.
- **Foundry and tool output:** the PDK's own SRAM model, the macro's GDS, Yosys, OpenROAD and KLayout.
- **Device models written from each protocol's rules,** which see only the pins.
- **Tests of the tests:** 128 deliberately broken versions of the RTL, proofs that must fail, and firmware
  with its clock recovery removed, which must stop working.
- **Protocols the design couldn't have been tuned to.** Trial 3's picks were written by a separate session on
  2026-11-15 and sealed by a SHA-256 in [`roadmap.md`](roadmap.md) until the chip was frozen.

## What AI got wrong

These are the cases that show whether the checks work.

| Mistake | How it came to light |
|---|---|
| The capture unit's post-trigger count was wrong in the RTL *and* the golden model, so comparing them showed nothing | Review, then a directed test against the driven waveform |
| Reading N words from the host FIFO consumed N+1. Earlier tests read until empty, which hid it | Writing the CAN receiver |
| The golden model cut `LDP` addresses to 8 bits where the chip uses 9. Random tests never put a table that high | Blind trial 2 |
| A FIFO pointer stuck at X at gate level. The first fix was a guess and didn't help | Tracing the netlist flop by flop |
| It blamed a flow setting for a timing loss | The tool's own logs, which contradicted it. The log keeps the correction |
| A mutation run from an incomplete copy counted 96 mutants as caught when nothing had run | Noticing missing results files. The script now reports them separately |
| The 1553 receiver tolerated ±100 ns where the standard asks ±150 ns | A checker written from the standard |
| Four of the first protocols, UART among them, sent a short first bit after an idle wait. Our tests never let them wait | sigrok's decoders, which nobody here wrote (2026-12-20) |
| The I2C bridge corrupts data if the target stretches the clock, and its stretching test used a controller too forgiving to notice | A review agent asked to attack the design, then RTL tests with strict controllers (2026-12-20) |
| A fix for the SRAM power stripes satisfied the new tools but would have failed Tiny Tapeout's precheck | Reading the precheck's source before relying on it (2026-12-20) |

## What this doesn't rule out

- **A shared misreading of a protocol.** Claude wrote both the firmware and the device models. Citing the
  standard beside each limit helps, but only real equipment settles it, and there is none yet.
- **The model and the RTL share an author.** They were written separately and compared on every pin, every
  cycle, but the capture bug shows that both can be wrong together.
- **Trial 2's pool was written by the designer's side,** so it is weaker evidence than trials 1 and 3.
- **Trial 3's firmware, checkers and report are all Claude's.** A lead session reran every test itself instead of
  relying on the agents' reports.
