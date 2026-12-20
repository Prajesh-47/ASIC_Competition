# Protocols judged by sigrok

Most of our protocol tests check the chip with decoders we wrote ourselves. If we misread a standard, both sides
could agree and both be wrong. So 34 programs are also judged by [sigrok](https://sigrok.org), the open-source logic
analyser software. Its decoders were written by other people, years before this chip, and we use them unmodified.

```sh
python3 test/sigrok/run.py          # all 34. Needs sigrok-cli, Verilator and a C++ compiler
```

Each case loads a program into the RTL over the host SPI port, records the bus lines, and hands the recording to
`sigrok-cli`. The answer must match, exactly, what the host's words should produce. **The control:** one pulse is removed
from each line in turn, and sigrok's answer has to change. CI runs them all (`sigrok` workflow).

## 22 protocols added this way

| Protocol | Program | Words | sigrok decoder |
|---|---|---:|---|
| DMX512 lighting | [`sigrok/dmx512.s`](../model/firmware/sigrok/dmx512.s) | 18 | `dmx512` |
| I2S audio | [`sigrok/i2s.s`](../model/firmware/sigrok/i2s.s) | 26 | `i2s` |
| TDM audio, 4 slots | [`sigrok/tdm.s`](../model/firmware/sigrok/tdm.s) | 30 | `tdm_audio` |
| RC-5 infrared | [`sigrok/rc5.s`](../model/firmware/sigrok/rc5.s) | 29 | `ir_rc5` |
| RC-6 infrared | [`sigrok/rc6.s`](../model/firmware/sigrok/rc6.s) | 45 | `ir_rc6` |
| ISO 14443-A reader commands (modified Miller) | [`sigrok/miller.s`](../model/firmware/sigrok/miller.s) | 42 | `miller` |
| Morse keyer | [`sigrok/morse.s`](../model/firmware/sigrok/morse.s) | 59 | `morse` |
| EM4100 RFID tag | [`sigrok/em4100.s`](../model/firmware/sigrok/em4100.s) | 60 | `em4100` |
| Qi wireless power, receiver to charger | [`sigrok/qi.s`](../model/firmware/sigrok/qi.s) | 62 | `qi` |
| Microwire, reading a 93C46 EEPROM | [`sigrok/microwire.s`](../model/firmware/sigrok/microwire.s) | 38 | `microwire` |
| Wiegand 26-bit card reader | [`sigrok/wiegand.s`](../model/firmware/sigrok/wiegand.s) | 72 | `wiegand` |
| SDA 2506 EEPROM writes | [`sigrok/sda2506.s`](../model/firmware/sigrok/sda2506.s) | 26 | `sda2506` |
| TLC5620 DAC | [`sigrok/tlc5620.s`](../model/firmware/sigrok/tlc5620.s) | 26 | `tlc5620` |
| ST7735 display | [`sigrok/st7735.s`](../model/firmware/sigrok/st7735.s) | 27 | `st7735` |
| Seven-segment display | [`sigrok/seven_segment.s`](../model/firmware/sigrok/seven_segment.s) | 31 | `seven_segment` |
| 4-bit parallel bus with a clock | [`sigrok/parallel.s`](../model/firmware/sigrok/parallel.s) | 14 | `parallel` |
| Stepper motor, with a speed ramp | [`sigrok/stepper.s`](../model/firmware/sigrok/stepper.s) | 28 | `stepper_motor` |
| Quadrature encoder output | [`sigrok/quadrature.s`](../model/firmware/sigrok/quadrature.s) | 30 | `graycode` |
| PWM, glitch-free updates | [`sigrok/pwm.s`](../model/firmware/sigrok/pwm.s) | 17 | `pwm` |
| DHT22 sensor, answering a host | [`sigrok/dht22.s`](../model/firmware/sigrok/dht22.s) | 62 | `am230x` |
| SEGA Maple bus | [`sigrok/maple.s`](../model/firmware/sigrok/maple.s) | 51 | `maple_bus` |
| PT2262 remote control | [`sigrok/pt2262.s`](../model/firmware/sigrok/pt2262.s) | 28 | `rc_encode` |

## 12 programs we already had

| Protocol | Program | Words | sigrok decoder |
|---|---|---:|---|
| UART | [`uart_tx.s`](../model/firmware/uart_tx.s) | 9 | `uart` |
| WS2812 | [`ws2812.s`](../model/firmware/ws2812.s) | 22 | `rgb_led_ws281x` |
| CAN | [`can_tx.s`](../model/firmware/can_tx.s) | 60 | `can` |
| DALI | [`dali_controller_code.s`](../model/firmware/dali_controller_code.s) | 85 | `dali` |
| NEC infrared | [`trial2_nec_tx.s`](../model/firmware/trial2_nec_tx.s) | 96 | `ir_nec` |
| SPI | [`spi_master.s`](../model/firmware/spi_master.s) | 15 | `spi` |
| USB low speed, packets and CRC-16 | [`usb_ls_tx_code.s`](../model/firmware/usb_ls_tx_code.s) | 30 | `usb_signalling` |
| I2C | [`i2c_master.s`](../model/firmware/i2c_master.s) | 23 | `i2c` |
| JTAG IDCODE | [`jtag_idcode.s`](../model/firmware/jtag_idcode.s) | 23 | `jtag` |
| MDIO | [`trial/mdio.s`](../model/firmware/trial/mdio.s) | 61 | `mdio` |
| 1-Wire | [`onewire.s`](../model/firmware/onewire.s) | 41 | `onewire_link` |
| USB Power Delivery, with CRC-32 | [`stress_pd_tx.s`](../model/firmware/stress_pd_tx.s) | 167 | `usb_power_delivery` |

## What it found

Every fault was in our firmware or tests, and none in the chip.

| Found | Why our own tests missed it |
|---|---|
| **UART, WS2812, CAN and USB sent a short first bit** after waiting for the host, and SPI's first data bit could change right before the clock edge. The bit timer runs on while `PULLW` waits. A UART start bit came out 270 cycles long instead of 434, and sigrok read CAN ID 0x246 as 0x48D. USB's could be as short as 2 cycles of 33 (seen on the golden model). One added instruction, `tphase period`, fixes it | They filled the FIFO before starting, so the program never waited. A test now sends a word at 12 phases of the timer. The blind-trial programs already did this; nobody carried it back to the older ones |
| 1-Wire began its first slot 480 us after the reset pulse, with none of the 1 us of recovery | The margin wasn't checked |
| In the new programs, before they were finished: I2S started without the WS edge a receiver needs, TDM's frame pulse was a clock late, Miller left out the end-of-frame bit, Qi never closed its last bit, the ST7735's D/C line had no hold time, and the quadrature output repeated every 8 steps instead of 4 | These had no other test |

## What it doesn't show

- **Mostly one direction.** sigrok watches a bus; it doesn't answer. These cases show the chip sending, except DHT22,
  Microwire, I2C, JTAG and 1-Wire, where the bench also plays the other device. The two-way tests are in `test/`.
- **These aren't blind picks.** We chose protocols that fit 8 lines and have a decoder. The fair measure of
  flexibility is the three blind trials in [`adaptability.md`](adaptability.md).
- **Some are close relatives.** ST7735, TLC5620 and SDA 2506 are clocked serial ports with different framing.
- **sigrok isn't always strict.** Its CAN decoder prints the CRC without checking it, so the expected CRC is worked
  out in `run.py`.
- **Left out:** LPC, whose decoder expects the read layout for every cycle, and DSI, whose decoder disagrees with
  itself about the idle level. A judge we can't trust isn't evidence. S/PDIF needs words faster than the bench's
  simple host sends them; it has its own test in `test/test_trial.py`.
