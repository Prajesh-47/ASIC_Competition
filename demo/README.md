# demo/

There's no board yet, so these are how to see SPLICE at work: real firmware from
[`model/firmware/`](../model/firmware/), run on the golden model (the Python model the RTL is compared with
on every pin, every cycle), against small device models written from each protocol's rules.

| Path | Contents |
|---|---|
| `run_demos.py` | The six submission demos below, one command, every check printed |
| `gallery.py` | Writes the timing diagrams below into `gallery/` |
| `spi_flash_read.vcd` | Capture memory from the capture demo, as VCD: open it in PulseView or GTKWave |
| `splicedemo.py` | The scenarios: device models, decoders and checks. Imports the model; changes nothing in it |
| `svgwave.py` | The SVG renderer, standard library only |
| `playground/` | The browser playground: assemble and run programs in the page |

## Submission demos

```sh
python demo/run_demos.py            # all six, about 15 s; exits 1 if any check fails
python demo/run_demos.py uart_mitm  # one of them
python demo/run_demos.py --list
```

| Demo | Firmware | What it shows |
|---|---|---|
| `uart_mitm` | `uart_mitm.s` | **Man in the middle.** A sensor on A sends 4-byte frames (header, sequence number, reading, XOR check). SPLICE receives each byte in context 0, and context 1 sends it on to B through link 0, replacing every reading with 85 C and XORing the check byte with the difference, so B's check still passes |
| `spi_mitm` | `spi_mitm.s` | **Forged SPI register.** A controller on A reads registers from a target on B. SPLICE reads each command as it passes; for a read of register 3 it takes over MISO for one byte and sends 0x55, changing it on SCK falls as the target would. The target answers 0x19 and saw every command as sent. Other reads, writes and the bytes after the forged one pass through, 3 cycles late |
| `can_mitm` | `can_mitm.s` | **CAN rewritten in flight.** The wire from a node to the bus is cut and SPLICE joins the ends. Context 0 receives from the node and ACKs it; context 1 starts sending on the bus 32 bits later, before the node's frame has ended. In ID 0x123 the first data byte becomes 0x55, and the CRC and stuff bits are made again, so the bus gets a valid frame. A frame that arrives broken leaves as an error flag, never as a valid frame |
| `i2c_nack` | `i2c_nack.s` | **Fault injection.** The controller on A writes three bytes to a target on B; SPLICE hides the 3rd ACK, so the controller sees a NACK while the target saw nothing odd |
| `uart_i2c` | `uart_i2c_bridge.s` | **Protocol bridge, no host.** UART bytes received in context 0 cross link 0 to an I2C controller in context 1, which writes each to the target at 0x20. The UART is faster, so bytes wait in the link. A NACK sends the byte to the host instead |
| `spi_capture` | `spi_flash_capture.s` | **Capture to PulseView.** An SPI flash READ with `CAPON` and `CAPOFF` around it. Capture memory is read from the model and written as `spi_flash_read.vcd` by `host/splice_host/capture.py`, the converter the host CLI uses; the scenario reads the VCD back, and the capture alone decodes to the command, the address and "SPLICE" |

Each also writes its diagram below, and `test/test_demos.py` runs the same firmware on the RTL:
`cd test && make -B COCOTB_TEST_MODULES=test_demos` (not in the default run).

On a board, the capture demo's VCD comes from `python3 -m splice_host capture` instead. PulseView opens VCD with
its VCD import; set its SPI decoder's channels to SCK, MOSI, CS and MISO.

## Waveform gallery

Every diagram is generated. Each scenario also decodes the lines back and checks the result against what was
sent (the bytes, the CRC, the ACKs); `gallery.py` exits 1 if any check fails.

```sh
python demo/gallery.py              # all 19, a minute or more: NEC and DALI are long frames
python demo/gallery.py can i2c_nack # some of them
python demo/gallery.py --list
```

It needs only Python 3 (developed on 3.12) and nothing outside the standard library. The output is
deterministic: two runs give the same bytes.

### Inline alteration

SPLICE sits between chip A (lines 0-3) and chip B (lines 4-7). Shading marks where the two sides differ for
longer than the copy delay.

![uart_flip](gallery/uart_flip.svg)

![i2c_nack](gallery/i2c_nack.svg)

![i2c_bridge](gallery/i2c_bridge.svg)

In both I2C diagrams, A's SDA shows a short high pulse just before ACKs 1 and 2. That's the bridge, not the
drawing: the controller lets go of SDA a quarter-clock after the target has already pulled B low, and the
bridge's holdoff (register 3, 64 cycles here) delays copying B back to A. SCL is low throughout, so I2C
ignores it.

Store and forward instead: B gets each byte a frame after A sent it, rewritten where the program says.

![uart_mitm](gallery/uart_mitm.svg)

Inside a byte: SPI is forged bit by bit as the controller clocks it, so the forged byte arrives when the real one
would have.

![spi_mitm](gallery/spi_mitm.svg)

Cut-through: CAN can't be altered in place, because the CRC covers the byte that changed, so SPLICE receives and
sends at once, 32 bits apart, working out the new CRC as it goes.

![can_mitm](gallery/can_mitm.svg)

### Protocols

![uart_tx](gallery/uart_tx.svg)

![spi](gallery/spi.svg)

![i2c](gallery/i2c.svg)

![can](gallery/can.svg)

![usb](gallery/usb.svg)

![dali](gallery/dali.svg)

![nec](gallery/nec.svg)

![dcc](gallery/dcc.svg)

![arinc](gallery/arinc.svg)

![spdif](gallery/spdif.svg)

### Four contexts at once

![four](gallery/four.svg)

### A bridge between contexts, with no host

![uart_i2c](gallery/uart_i2c.svg)

### Capture to VCD

![spi_capture](gallery/spi_capture.svg)

### What drives what

| Diagram | Firmware | Stimulus and checks |
|---|---|---|
| `uart_tx` | `uart_tx.s` | Host pushes "SPLICE"; a UART decoder reads it back |
| `spi` | `spi_master.s` | A mode 0 target model answers 0x5A, 0xC3; the host must get those back |
| `i2c` | `i2c_master.s` | An open-drain target at 0x50 ACKs and must receive 0x42 |
| `can` | `can_tx.s` | Host pushes ID and data bits; a receiver pulls the ACK slot; the decoder destuffs and checks CRC-15 |
| `usb` | `usb_ls_tx_code.s` | DATA0 with 0xFF, 0x3F, to force a stuffed bit; the decoder undoes NRZI and stuffing and checks CRC-16 |
| `dali` | `dali_controller_code.s` | A gear model answers QUERY with 0xA5, 7 ms after the forward frame; the host must get 0x01A5 |
| `nec` | `trial2_nec_tx.s` | One frame; the decoder reads the burst/space timing |
| `dcc` | `trial2_dcc_tx.s` | A two-byte packet; the decoder reads the half-bit widths, and the check byte must be the XOR |
| `arinc` | `trial2_arinc_tx.s` | One word; the decoder checks label, SDI, data, SSM and odd parity |
| `spdif` | `spdif_tx_code.s` | Six 24-bit samples with even parity; the decoder reads preambles and biphase mark |
| `four` | `four_protocols.s` | 4 contexts, links routed as the file says; UART in on lines 0 and 2 |
| `uart_flip` | `uart_flip.s` | Chip A sends "Hi"; B must get each byte with one bit inverted |
| `i2c_bridge` | `i2c_bridge.s` | Controller on A writes 0x10, 0xA5 to a target on B; every ACK must reach A |
| `i2c_nack` | `i2c_nack.s` | The same, and A must see ACK, ACK, NACK while B's target ACKed all three |
| `uart_mitm` | `uart_mitm.s` | A sensor sends 3 frames (25, 26, 27 C); B must get every reading as 85 C with a passing check byte, sequence numbers kept, and nothing at the host |
| `spi_mitm` | `spi_mitm.s` | Four transfers: reads of registers 4 and 3, a write, a read of 3. A must read 0xC6, 0x55, -, 0x55; the target must have seen all four commands and answered 0xC6, 0x19, -, 0x30 |
| `can_mitm` | `can_mitm.s` | Frames with IDs 0x123 and 0x124, data 25, 1, 2. On B, a separate decoder must find a good CRC in both, 0x55 in place of 25 only in 0x123's, and the node on A must be ACKed |
| `uart_i2c` | `uart_i2c_bridge.s` | "Hi!" at 115200 baud on line 0; an I2C target at 0x20 must get each byte in its own ACKed write, and the host nothing |
| `spi_capture` | `spi_flash_capture.s` | A flash model holds "SPLICE" at 0x000100; the host must get it, the capture's edges must match the pins, and the VCD must read back to the same edges |

**What's idealised:** every line is a wired AND with a pull-up and instant edges; device models react on
the next 20 ns cycle; the host pushes the moment the FIFO has room (a real host over SPI is slower). Pad
delays and rise times aren't modelled. The RTL tests in `test/` are the stronger evidence; these are
pictures of the same model.

## Browser playground

`playground/index.html` runs the same `splicedemo.py`, `svgwave.py` and `model/splice/` files in the browser
through [Pyodide](https://pyodide.org). Pick a preset (each protocol and inline demo above, with its device
models and decoders still attached; all but `spi_capture`, which imports `host/splice_host/`, which the page
doesn't load) or a blank program, edit the assembly, **Assemble** to see errors,
warnings and the listing, then **Run** for N cycles to get the waveform and the decoder checks. Ctrl+Enter
runs. `?preset=can&run=1` in the URL opens and runs a preset.

Serve the repository root, since the page fetches `../../model/splice/*.py` relative to itself, then open it:

```sh
python -m http.server 8000          # from the repository root
# http://localhost:8000/demo/playground/
```

Opening the file directly (`file://`) won't work: browsers block the fetches and the worker.

There's no build step and no npm. Everything is in the repository except Pyodide itself, which loads from its
official CDN, pinned to an exact version: **Pyodide 0.26.4** (Python 3.12), from
`https://cdn.jsdelivr.net/pyodide/v0.26.4/full/`. To change it, edit `PYODIDE_VERSION` in
`playground/worker.js`. The first visit downloads about 10 MB; the model then runs in a Web Worker, so the
page stays responsive.

Speed: the model manages about 30,000 cycles a second in the browser (75,000 in CPython). Most presets take
under a second; DCC about 12 s; DALI (1.7 M cycles) and NEC (3.5 M) a minute or two.

### Hosting it on GitHub Pages

It is live at <https://prajesh-47.github.io/ASIC_Competition/demo/playground/>. The site's root is Tiny
Tapeout's chip viewer, which the `viewer` job in `.github/workflows/gds.yaml` deploys after every gds run.
That job first copies `demo/`, `model/splice/` and `model/firmware/` into the folder the viewer action
publishes, so the playground goes up with it, at the same paths as in the repository. Every path in the
page is relative, so it also runs from a local checkout as above.
