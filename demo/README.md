# demo/

There's no board yet, so these are how to see SPLICE at work: real firmware from
[`model/firmware/`](../model/firmware/), run on the golden model (the Python model the RTL is compared with
on every pin, every cycle), against small device models written from each protocol's rules.

| Path | Contents |
|---|---|
| `gallery.py` | Writes the timing diagrams below into `gallery/` |
| `splicedemo.py` | The scenarios: device models, decoders and checks. Imports the model; changes nothing in it |
| `svgwave.py` | The SVG renderer, standard library only |
| `playground/` | The browser playground: assemble and run programs in the page |

## Waveform gallery

Every diagram is generated. Each scenario also decodes the lines back and checks the result against what was
sent (the bytes, the CRC, the ACKs); `gallery.py` exits 1 if any check fails.

```sh
python demo/gallery.py              # all 14, about 70 s: NEC and DALI are long frames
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

**What's idealised:** every line is a wired AND with a pull-up and instant edges; device models react on
the next 20 ns cycle; the host pushes the moment the FIFO has room (a real host over SPI is slower). Pad
delays and rise times aren't modelled. The RTL tests in `test/` are the stronger evidence; these are
pictures of the same model.

## Browser playground

`playground/index.html` runs the same `splicedemo.py`, `svgwave.py` and `model/splice/` files in the browser
through [Pyodide](https://pyodide.org). Pick a preset (each protocol and inline demo above, with its device
models and decoders still attached) or a blank program, edit the assembly, **Assemble** to see errors,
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
