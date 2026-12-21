# Programming SPLICE: a firmware writer's page

Everything you need to write a protocol for the v2.1 chip, on one page. The full reference is
[`architecture.md`](architecture.md) section 5, and the golden model (`model/splice/model.py`) is the final word on
what an instruction does.

## Build and run

```sh
cd model
python3 -m splice.asm firmware/uart_tx.s -l -o uart_tx.hex -D BIT=434   # assemble, with a listing
python3 -m splice.run firmware/uart_tx.s --push 0x41 --cycles 50000     # run on the golden model: prints each line change
```

The host loads the words over SPI (`python3 -m splice_host load ...`, from `host/`), sets the context count in register 0, and
sends `START`. Example programs are in `model/firmware/`.

## The machine

- **Clock:** 50 MHz, one instruction a cycle, plus its delay. Only `WAIT`, `WAITT`, `PULLW` and instructions with
  `.t` can stall. Taken jumps are free.
- **Contexts:** 1 to 4, set at `START`, taking turns one cycle each. With `n` running, each context gets every
  `n`th cycle (a *slot*), so every instruction and every `DLY` count takes `n` cycles. `.ctx1 label` .. `.ctx3 label`
  say where contexts 1-3 start; context 0 starts at 0. The assembler's `NCTX` is the context count.
- **Per context:** `R0`-`R3` (16 bits), `SR` (16-bit shift register), `BC` (5-bit bit counter), `TO` (`WAIT`
  timeout), flags `Z`, `F`, `M`, a one-level link register for `CALL`, a period timer, a tick source, a side-set line,
  a bit order (`MSB`), a lane width, a line coder and a CRC polynomial.
- **Program memory:** 512 words, shared by all contexts.
- **Lines:** `L0`-`L7` are bidirectional (`uio`), in pairs `Lx` and `Lx^4`. `L8`-`L11` are two pins each: reading them
  (`IN`, `PROBE`, `WAIT`) gives `AUX_IN0-3`, and driving them (`SET`, `OUT`) sets `AUX_OUT0-3`, push-pull outputs.
  `OUT`/`IN` on 12-15 shift without touching a pin, so `out 15` drops a bit. Each line `L0`-`L7` has a source set by `MODE`: `eng` (the engine drives it), `pass` /
  `inv` (copy or invert the partner line), `f0` / `f1` (force), `hiz`, or `odb` (open-drain bridge with the partner).
- **Pin timing:** an output changes at the end of the instruction's first cycle. Inputs pass a 2-flop
  synchronizer, so `IN`, `WAIT` and `PROBE` see a pin 2 cycles late. Pass-through is 3 cycles (2 on a `FAST` line).

## Syntax

```
label:  op[.t]  operands  [side=0|1] [dly=n]   ; comment
        .equ    NAME, expression               ; + - * / // << >> & | ^ and parentheses
        .ctx1   label                          ; context 1 starts here
        .word   0x1234, 7                      ; data in the program, for LDP tables
```

`.t` waits for the next tick, then executes. `side=v` also drives the `SIDE` line on the same edge. `dly=n` adds `n`
slots after the instruction (where the instruction has a delay field).

## Instructions

Operand `s` below can be `r0`-`r3`, `sr`, `bc`, `to`, or `low` (`SR >> 8`). `k` is a constant.

| Instruction | What it does |
|---|---|
| **Pins** | |
| `set line, v` | Drive `line` to `v` (when its source is `eng`) |
| `mode line, src` | Change the line's source on this exact cycle: the injection primitive |
| `out line [ns]` | Drive the next bit (or lane group) of `SR`, then shift. `ns`: don't shift (let `IN` shift, for full duplex) |
| `in line` | Shift the line (or lane group) into `SR` |
| `outb line, label` / `inb line, label` | `out` / `in`, then branch back to `label` (up to 15 words) while `BC` ≠ 0: one word per bit |
| `probe line` | `Z` = line is high. `jmp hi` / `jmp lo` then read naturally |
| `wait line, lo\|hi\|rise\|fall [stamp]` | Stall until the condition. If `TO` ≠ 0, give up after `TO` slots and set `F` |
| **Timing** | |
| `tset k` / `tset r` | Period timer: tick every `k` cycles (13-bit constant, or 16-bit register) |
| `tphase period\|half\|threehalf\|r1` | Restart the timer's phase: next tick after 1, ½ or 1½ periods, or `R1` cycles |
| `tsrc line, rise\|fall\|both\|off` | Tick on a line edge instead of the timer (follow an external clock) |
| `waitt` | Wait for the next tick |
| `tcap r` | `r` = cycles between the last two ticks (saturates at 65,535, 1.31 ms). With `tsrc line, both`, the length of each line interval |
| `dly n` / `dlyr r` | Spend `n` (or `R[r]`) extra slots |
| `delay n` / `delay n cycles` | Pseudo: exactly `n` slots, or exactly `n` clock cycles (an error unless `n / NCTX` is whole) |
| **FIFO and links** | |
| `pullw n` | Wait for a word, load it into `SR`, and set `BC = n` |
| `pull` | Load a word into `SR` if there is one, else set `F` |
| `push` | Push `SR`. Full: the word is dropped and `F` set. `pushw` (pseudo) waits instead |
| **Setup** | |
| `bci n` / `sri v, sh` | `BC = n`; `SR = v << sh` |
| `msb 0\|1` | Bit order: LSB first (default) or MSB first. LSB-first `IN` fills `SR` from the top, so 8 bits land in `SR[15:8]` |
| `side line` | Choose the side-set line |
| `lanes 1\|2\|4\|8` | `OUT`/`IN`/`OUTB`/`INB` move that many lines at once (the aligned group containing the named line); `BC` counts groups |
| `code ...` | Line coder: `nrzi`, `ones n` / `equal n` (bit stuffing), `man [thomas]`, `bmc [space]`, `diff`, `lvl`, `sync` (clock recovery), `off`. Coded `OUT`/`IN` encode, decode and destuff; stuff bits and first half-bits don't count in `BC` or `CRC` |
| **Data** | |
| `ldi r, k` | `R = k` (pseudo: one word up to 255, two above) |
| `mov d, s` | Copy. Destinations: `r0`-`r3`, `sr`, `bc`, `to`, `seed` (the LFSR) |
| `add r, k` / `add d, s` | Add an 8-bit constant or a register operand. Sets `Z` |
| `sub d, s` | Subtract. `Z` on zero, `F` on borrow (d < s unsigned) |
| `and d, s` / `xor d, s` | Bitwise. Sets `Z` |
| `shr r [, n]` / `shl r [, n]` | Shift by 1 (`F` = bit out). With `n`: pseudo, n one-bit shifts |
| `cmp a, b` / `cmpi r, k8` | `Z` = equal |
| `cmpu a, b` / `cmpu r, k` | Unsigned: `Z` = equal, `F` = a < b. With a constant, one word (`CMPUI`) up to 511, else two (`CMPK`) |
| `poly s` / `crc r, msb\|lsb [, lane]` | Set the polynomial; one CRC step on `R[r]` with the bit last shifted. `crcw` steps a lane's 4 bits at once |
| `rand r` | One LFSR step into `r` (seed with `mov seed, s`) |
| `ldp rd, rs` | `rd` = program word at address `rs` (2 slots). With `.word`: code tables |
| **Control** | |
| `jmp [cond,] label` | `cond`: `z`, `nz`, `f`, `nf`, `bc0`, `bcn`, `m` (missed tick; reads and clears), `hi`, `lo` |
| `djnz r, label` | Decrement `r`, jump if not zero |
| `jmpr s` | Jump to the address in `s` (jump tables) |
| `call label` / `ret` | One level only |
| `tstb` | `Z` = the next bit `OUT` would send |
| `nop`, `halt` | |
| **Chip** | |
| `irq`, `trig` | Pulse the IRQ or TRIG_OUT pin |
| `capon`, `capoff`, `capmark` | Start or stop the capture unit, or write a mark into it |

## Idioms

UART transmit, 8N1, the whole program (`model/firmware/uart_tx.s`):

```
.equ BIT, 434                 ; 50 MHz / 115200
.equ TX, 4
        set     TX, 1         ; set the level before MODE takes the line, or it glitches
        mode    TX, eng
        tset    BIT
top:    pullw   8             ; byte from the host, BC = 8
        tphase  period        ; restart the bit timer, which ran on during the wait
        set.t   TX, 0         ; start bit
bit:    outb.t  TX, bit       ; one word per data bit
        set.t   TX, 1         ; stop bit
        jmp     top
```

- **After a wait, restart the timer:** the period timer keeps running while `pullw` or `wait` holds the program, and
  one tick stays pending. Without `tphase period` the next `.t` goes through at once, and the first bit is short by
  a random amount. Where a gap between words matters too, try `pull` first and restart only if it set `F` (`ws2812.s`).
- **Receive at mid-bit:** `wait RX, fall` then `tphase threehalf`, so the first `.t` lands in the middle of bit 0.
- **Measure, don't wait:** `tsrc line, both` and `tcap.t r` give each interval's length after it ends: pulse-width
  codes, auto-baud, Manchester by run lengths.
- **Cut-through bit flip:** line in `pass`; wait for the start, `delay` to bit k, `mode line, inv` for one bit
  time, back to `pass`.
- **Two protocols, no host:** run them in two contexts and route one's `PUSH` into the other's `PULL` (host
  registers 20 and 21). The programs don't change.
- **Timing that survives a context-count change:** write `delay n cycles`, and compute `tset` constants in cycles;
  the timer counts cycles, not slots.
- **Missed deadlines are visible:** `jmp m, late` catches a tick that fired before the program was ready for it.

## Limits worth knowing first

- Four registers. `TO` and `BC` can be borrowed as scratch when no `WAIT` timeout or bit loop is running.
- `TCAP` saturates at 1.31 ms: time longer intervals with an outer loop.
- `CALL` is one level.
- `odb` on SCL gives the controller a false clock if the target stretches it. Use `i2c_bridge_stretch.s` then.
- `AUX_OUT` reads 0 while the engine is stopped. An active-low strobe on it needs an inverter or pull-up on the board.
- Inputs are seen 2 cycles late, and with `n` contexts a context reacts only on its own slots.
