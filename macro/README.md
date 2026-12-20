# macro/

IHP SRAM macro views used by SPLICE.

| Macro | Use | Size (µm) |
|---|---|---|
| `RM_IHPSG13_1P_256x16_c2_bm_bist` | v1's program memory, unused now | 236.8 × 118.78 |
| `RM_IHPSG13_1P_512x16_c2_bm_bist` | Program memory and capture memory, one each | 236.8 × 191.34 |

## Where the files come from

Unmodified copies from [IHP-Open-PDK](https://github.com/IHP-GmbH/IHP-Open-PDK) (Apache-2.0) at
`2bbec755dc67ca3db0261c3d6163e15735d66710`, the revision `tt-gds-action@ihp-cmos5l` pins, under
`ihp-sg13g2/libs.ref/sg13g2_sram/`. `ihp-sg13cmos5l/libs.ref/sg13cmos5l_sram` is a symlink to that
directory. `test/models/` holds the matching simulation models.

## How they are integrated

- **Power:** the project's only vertical power layer is Metal4, the same layer as the macro's power
  pins, so `flow/splice_power_columns.py` turns every supply column in the macro's LEF into a
  stripe. It runs as the `Splice.PowerColumns` step from `librelane_plugin_splice.py`.
- **Tie-offs:** `A_DLY` is tied high (the model halts simulation otherwise), `A_BM` is all ones, and
  the BIST inputs are tied low.

- **Floorplan rule:** rows stop 10 µm short of a macro, so the rows in the channel between the two
  macros must still reach a stripe of each supply. With the program macro at x=377.76, the capture
  macro at x=678.24 makes those rows end at x=668.24, past the VGND stripe at 666.98. Moving it left
  of this makes the PDN generator add a partial strap, and `flow/splice_power_columns.py` then stops
  with an error.

- **Design rule for the real engine:** give each macro its own registers placed close to it, and don't
  run a shared bus between the macros. This cut slew violations at the macro pins from 46 to 9 and
  capacitance violations from 10 to 6 (CI runs 42073457768 and 42076994258). On the full v2.1
  design (mirrored macros, gds 46278459989) one remained: slew at `cap_sram/A_WEN`, slow corner,
  -0.039 ns. Four attempts to clear it moved setup by 1-2 ns (branches `exp/slew-*`). On the December
  tools it's gone by itself, with no capacitance violations either (gds run 50635352806).

## What was learned from other designs

This code is our own, but other public entries showed what was needed, and those ideas are credited
here:

- [urish/ttihp-sram-test](https://github.com/urish/ttihp-sram-test) showed the macro entries in
  `src/config.json`, the `PDN_MACRO_CONNECTIONS` format, and the tie-offs.
- [MarcosAsh/protocol-emulator](https://github.com/MarcosAsh/protocol-emulator) and
  [kdp1965/ihp-um-janestreet-prism](https://github.com/kdp1965/ihp-um-janestreet-prism) showed that
  Metal4 stripes must be redrawn on the macro's columns, which odb calls do that, and the Netgen JSON
  bug that `librelane_plugin_splice.py` works around. An earlier experiment reused their script
  directly (branch `exp/two-sram-harden`, used as the baseline).

## Checks turned off

A green run doesn't show these checks passed, so each one is justified here. Evidence is from CI runs
42045714767 (baseline) and 42050382525 (`exp/own-power-strict`, with Magic DRC and the overlap error
back on).

| Setting | Why it's off | Evidence |
|---|---|---|
| `ERROR_ON_PDN_VIOLATIONS` = 0 | The flow's power check runs inside `GeneratePDN`, before the macro columns exist | The later IR-drop step reports all shapes connected on VPWR and VGND. Read that report: the final `design__power_grid_violation__count` metric is stale |
| `ERROR_ON_ILLEGAL_OVERLAPS` = 0 | Magic reports stripes crossing M4 obstructions in the macro's LEF | All are in one band on the VDD columns (macro y ≈ 39–45 µm). `flow/check_macro_columns.py` shows the real GDS has no conflicting Metal4 on any of the 40 columns of either macro |
| `RUN_MAGIC_DRC` = 0, KLayout DRC on | Magic flags the foundry macro's internals. The cause wasn't investigated further | All 87,223 errors are inside the macro footprints, 0 outside. KLayout DRC, which precheck also runs, reports 0 |

## The opened LEF

IHP's LEF puts a Metal4 obstruction across the 6 µm between `VDD!` and `VDDARRAY!` on 16 columns of the 512x16
macro. From LibreLane 3.1.0.dev8, OpenROAD counts our stripes crossing it as shorts and stops (gds 47509780142).
Splitting the stripes there isn't an option: precheck rejects a power port that ends more than 10 µm from
either die edge.

The flow therefore reads `RM_IHPSG13_1P_512x16_c2_bm_bist_open_columns.lef`, which `flow/open_macro_columns.py`
derives from IHP's file by dropping those 16 rectangles and nothing else. The script refuses to write it unless
the GDS has no Metal4 and no Via3 in any of the 16 gaps, and the remaining obstructions still cover everything
outside the columns. IHP's own LEF is unchanged beside it. To check the derived file:

```sh
cd macro/RM_IHPSG13_1P_512x16_c2_bm_bist && M=RM_IHPSG13_1P_512x16_c2_bm_bist
python3 ../../flow/open_macro_columns.py --check $M.lef $M.gds ${M}_open_columns.lef    # needs gdstk
```

It passes gds, LVS, DRC and precheck (gds run 50635352806).

The competition FAQ asks entrants not to edit only the LEF to get past precheck, because the power pins must match
the GDS. That isn't what this does: the freeze build passed precheck with IHP's own LEF, the edit answers a
check in the router instead, no pin is moved or added, and the file describes the GDS more accurately than before. [MarcosAsh/protocol-emulator](https://github.com/MarcosAsh/protocol-emulator)
makes the same edit.

## Open question

Bridging `VDD!` and `VDDARRAY!` with one stripe ties them to the same supply. Every design found so
far does this, but no IHP document confirming it was found. **Open:** LVS treats the macro as a black
box, so only the GDS check above covers shorts inside the macro's footprint.
