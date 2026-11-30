# Sealed Protocol Picks: Blind Firmware-Reprogrammability Trial

**Date:** 2026-11-15
**Statement:** The examiner chose these protocols without seeing the entrant's design, source code, documentation or repository.

The entrant gets this list only after the chip is frozen. Every protocol below has to be built in firmware alone. Bus transceivers (LVDS, 1553 transformer-coupled transceivers, FlexRay bus drivers, GPIB open-collector drivers, and so on) are assumed to be external. Wherever a figure below conflicts with the referenced standard, the standard wins.

The trial uses five ranked primaries. An alternate replaces a primary only if the examiner agrees that the primary needs hardware the chip cannot have, such as more pins than the package has or an analog function. Each alternate is meant to fill the same gap as the primary it replaces.

---

## Primary 1: MIL-STD-1553B (Digital Time-Division Command/Response Multiplex Data Bus)

**Roles:** Remote Terminal (RT), required. Bus Controller (BC), required. Passive Bus Monitor running at the same time as the RT is a stretch goal. A single bus is required, and dual-redundant buses A and B are a stretch goal.

**Pass criteria:**
- Bit rate 1.000 Mbit/s ±0.1%. Manchester II bi-phase L coding. Each word is 20 bit times: a 3 µs sync, 16 data bits MSB first, then odd parity.
- Sync patterns: a command or status word starts with 1.5 µs high then 1.5 µs low, and a data word uses the inverse. The sync is not valid Manchester, and the receiver must tell the two kinds apart.
- Receiver tolerance: the receiver must decode correctly when zero crossings deviate by up to ±150 ns from ideal. The transmitter must keep zero-crossing deviation within ±25 ns.
- RT response time: the status word must start 4.0 to 12.0 µs after the command or last data word ends, measured from the mid-bit zero crossing of the parity bit to the mid-sync zero crossing. The examiner measures this on a scope across at least 10,000 messages.
- BC behaviour: a no-response timeout of at least 14 µs, and inter-message gaps of at least 4 µs.
- Message formats: BC→RT, RT→BC, RT→RT (as both the receiving and the transmitting RT), and broadcast to address 31. On a broadcast the RT sets the Broadcast Command Received bit and sends no status. A word count field of 0 means 32 words.
- Mode codes on subaddress 0 or 31: Transmit Status Word, Transmit Last Command, Synchronize (with and without a data word), Reset Remote Terminal, and Transmit Vector Word. Transmitter Shutdown and Override are added if dual-bus is attempted.
- Status word: the correct RT address, plus the Message Error, Service Request, Busy, Subsystem Flag and Terminal Flag bits, each settable by test stimulus.
- Error handling the RT must get right:
  - A bad sync, a Manchester violation, a parity error or a wrong bit count makes the word invalid, and the RT sends no status.
  - A word count that is too high or too low, or a gap between words, sets Message Error and the RT suppresses status.
  - A new valid command that arrives mid-message (a superseding command) must be obeyed.
  - The RT must ignore commands addressed to other RTs, including the data words that follow them.
- Interop: the examiner checks against a commercial 1553 tester or analyzer, or a reference BC/RT card, with no protocol errors over at least 10^6 messages.

**Why this is a hard test:**
- The receiver needs Manchester clock recovery plus detection of a non-Manchester sync.
- The response window is a hard real-time deadline counted in microseconds, and a firmware turnaround path can easily miss it.
- The RT has to carry out a lot of validation work, and the RT and BC roles are asymmetric.

**References:**
- MIL-STD-1553B, Notice 4 (public through ASSIST / everyspec.com).
- MIL-HDBK-1553A, the Multiplex Applications Handbook.
- SAE AS4111 / AS4112 RT validation test plans, used as a guide to test cases.
- DDC "MIL-STD-1553 Designer's Guide" (free PDF).

---

## Primary 2: SpaceWire link (ECSS-E-ST-50-12C), at 10 Mbit/s

**Roles:** One complete link interface (transmitter, receiver and exchange-level state machine) that talks to a reference SpaceWire node. A second link running at the same time, routing packets between the two, is a stretch goal.

**Pass criteria:**
- Data-Strobe (DS) encoding on two lines each way (Din/Sin, Dout/Sout). The strobe toggles whenever data does not, and the receiver recovers the clock as D XOR S.
- Link start and initialisation run at 10 Mbit/s ±1 Mbit/s. All tests are run at 10 Mbit/s in both directions.
- Characters:
  - Data character: a parity bit, a flag bit of 0, and 8 data bits LSB first.
  - Control characters: FCT, EOP, EEP and ESC.
  - NULL is ESC followed by FCT.
  - A time-code is ESC followed by a data character carrying a 6-bit time value and 2 control-flag bits.
  - Odd parity covers the data or control bits of the previous character, plus the parity and flag bits of the current character.
- Exchange-level state machine:
  - States: ErrorReset (6.4 µs), ErrorWait (12.8 µs), Ready, Started (12.8 µs timeout waiting for the first NULL), Connecting (12.8 µs timeout waiting for the first FCT), and Run.
  - Timer accuracy follows the spec.
  - Behaviour on the "first bit received" and "gotNULL" conditions follows the spec.
- Disconnect detection: no transition for more than 850 ns must be detected, inside the spec's 727 to 1000 ns window.
- Error detection, each forcing ErrorReset followed by a correct restart: disconnect, parity error, escape error (ESC followed by anything except FCT or a data character), credit error, and character sequence error.
- Flow control: each FCT grants credit for 8 N-chars, outstanding credit is capped at 56, and credit is never overrun. When a link fails in the middle of a packet, the link must end that packet with EEP.
- Interop:
  - With a reference unit (for example a STAR-Dundee brick or a known-good FPGA core), send 10^6 packets of random length from 1 to 1024 bytes each way without error.
  - Time-codes must pass in both directions.
  - When the examiner unplugs the cable or injects a parity error, the link must recover on its own.

**Why this is a hard test:**
- It is a self-clocked two-wire code running near the chip's practical sampling limit: about 5 system clocks per bit at 10 Mbit/s.
- It has a variable-length character stream with parity that runs across character boundaries.
- It needs a timer-driven link state machine and credit-based flow control.

**References:**
- ECSS-E-ST-50-12C Rev.1, "SpaceWire – Links, nodes, routers and networks" (free from ecss.nl).
- ESA SpaceWire user's guides at spacewire.esa.int.

---

## Primary 3: FlexRay (Communications System Protocol Specification v3.0.1 / ISO 17458), at 2.5 Mbit/s

**Roles:** Both of the following are required:
- (a) A passive monitor that decodes every frame on a running cluster.
- (b) A non-coldstart node that joins a running two-node cluster and transmits in a static slot it is given.

The node uses one channel (A). 5 Mbit/s and channel B are stretch goals.

**Pass criteria:**
- Coding (bit time 400 ns at 2.5 Mbit/s):
  - TSS: low for the configured gdTSSTransmitter, which ranges from 3 to 15 bits.
  - FSS: one high bit.
  - Each byte is a BSS (high then low) followed by 8 bits MSB first.
  - FES: low then high.
  - DTS on dynamic frames is a stretch goal.
  - The receiver uses 8 samples per bit with 5-sample majority voting and bit strobing as the spec defines. An equivalent decoder is acceptable if it gives the same results on the spec's glitch and edge cases.
- Header (5 bytes):
  - The flag bits: reserved, payload preamble, null frame, sync and startup.
  - An 11-bit Frame ID, a 7-bit payload length counted in 2-byte words, an 11-bit header CRC and a 6-bit cycle count.
- Header CRC: polynomial 0x385 (x^11+x^9+x^8+x^7+x^2+1), initial value 0x01A, computed over the sync bit, startup bit, Frame ID and payload length.
- Frame CRC: 24-bit, polynomial 0x5D6DCB. The initial value is 0xFEDCBA for channel A and 0xABCDEF for channel B.
- Payload: 0 to 254 bytes. All lengths are tested.
- What the monitor must report: Frame ID, cycle count, flags, payload, and valid/invalid status. Header-CRC errors, frame-CRC errors, coding errors (bad BSS or FES) and length mismatches must each be detected and flagged separately. The examiner injects each kind.
- Node behaviour:
  - Join a cluster driven by two commercial coldstart nodes (for example two FlexRay controllers on evaluation boards, or a Vector interface), with a configuration the examiner supplies.
  - Transmit a frame in its assigned static slot within the action-point offset, using a correct CRC and cycle count, for at least 10^5 consecutive cycles with no slot-boundary violation.
  - Offset correction is required. Rate correction using the fault-tolerant midpoint algorithm is a stretch goal.
  - The commercial nodes must log zero syntax or content errors from the entrant's frames.

**Why this is a hard test:**
- It has an unusual byte-framed line code and two different CRCs with odd initial values.
- Receive sampling is strictly specified.
- The node has to keep time-triggered, slot-accurate transmission locked to a global schedule that it works out from other nodes' frames.

**References:**
- FlexRay Communications System Protocol Specification v3.0.1, and the Electrical Physical Layer Specification v3.0.1. Both are publicly released by the FlexRay Consortium and are mirrored widely. They are also standardised as ISO 17458-2 and -4.
- NXP TJA1080A / TJA1082 transceiver datasheets, for the digital side (TxD, TxEN, RxD).

---

## Primary 4: Apple Desktop Bus (ADB)

**Roles:**
- Host, required.
- Device, required: emulate two devices at the same time on one wire, a keyboard (default address 2, handler 1) and a mouse (default address 3, handler 1). A third device sharing address 3 with a real or emulated mouse is used for the collision test.

**Pass criteria:**
- Single open-collector wire. Bit cell 100 µs: a "0" is about 65 µs low then 35 µs high, and a "1" is about 35 µs low then 65 µs high.
- Host timing:
  - Attention is about 800 µs low, followed by a sync of about 65 µs high.
  - Command byte: 4-bit address, 2-bit command, 2-bit register.
  - The command ends with a stop bit.
  - Global reset is at least 3 ms low.
  - Host bit cells must be accurate to within ±3%.
- Device timing: the stop-to-start time Tlt (160 to 240 µs nominal, about 200 µs) is honoured before the start bit, 2 to 8 data bytes, and the stop bit. The device must accept host bit cells that are ±30% off nominal.
- Commands: SendReset, Flush, Listen (registers 0 to 3) and Talk (registers 0 to 3).
- Service Request: a device holds the stop bit of another device's command low for about 300 µs. The host must detect it and poll to find which device asked. SRQ enable in register 3 must be honoured.
- Collision detection and address resolution:
  - A device whose line reads low while it is driving high must abort and mark itself moved.
  - The host must carry out the full address-resolution sequence with two devices sharing default address 3: repeated Talk R3 and Listen R3 with new addresses, then handler-ID changes (0xFE and so on), with correct conditional-move behaviour.
- Interop: work with a real Macintosh or Apple IIgs host (device role) and with a real Apple keyboard and mouse (host role). Keystrokes and mouse deltas must decode correctly over at least 10 minutes.

**Why this is a hard test:**
- Data is pulse-width coded on a single bidirectional wire.
- Collision detection runs bit by bit while transmitting, which makes it an arbitration test.
- The device must turn around within a set window, and the SRQ means one device has to stretch another device's frame.
- Two roles have to run on the same wire at once.

**References:**
- Apple, "Guide to the Macintosh Family Hardware", 2nd ed., chapter on ADB.
- Apple Technical Note HW01, "ADB – The Untold Story: Space Aliens Ate My Mouse".
- Microchip Application Note AN591, "Apple Desktop Bus (ADB)".
- Apple ADB Manager documentation in "Inside Macintosh: Devices".

---

## Primary 5: IEEE 488 / GPIB (IEEE 488.1 interface functions, IEEE 488.2 message conventions)

**Roles:**
- Device (talker/listener), required. The interface subsets are SH1, AH1, T6, L4, SR1, RL1, PP1, DC1 and DT1.
- Controller-in-Charge (C1, C2, C4 and C28 subset), a stretch goal.

**Pin note:** the device role fits in about 20 pins using split-direction open-collector drivers and receivers:
- DIO1 to DIO8 on bidirectional pins.
- About 7 receive lines: ATN, IFC, REN, DAV, NRFD, NDAC and EOI.
- About 5 drive lines: DAV, NRFD, NDAC, EOI and SRQ.

If the entrant shows the chip cannot spare that many pins, Alternate 1 is used in its place.

**Pass criteria:**
- Three-wire interlocked handshake (DAV/NRFD/NDAC) with correct wired-OR behaviour, tested with at least two other listeners on the bus, including one slow listener. Source settling time T1 must be at least 2 µs (the open-collector value) before DAV is asserted.
- ATN response: the device must assert NRFD or NDAC within 200 ns of ATN going true, whatever it is doing at that moment.
- Addressing and commands:
  - MLA (0x20 + address), MTA (0x40 + address), UNL (0x3F), UNT (0x5F).
  - Secondary addresses are not required.
  - Universal commands: DCL, LLO, SPE/SPD.
  - Addressed commands: SDC, GET, GTL.
  - IFC returns the device to its idle state.
- Serial poll: return a status byte, with RQS bit 6 set while SRQ is asserted. Poll must clear SRQ.
- Parallel poll: when ATN and EOI are both true, drive the configured DIO line within the spec's parallel-poll response time, as configured through PPC/PPE/PPD (PP1) or locally (PP2).
- Data: EOI marks the end of a message, and the device must accept a terminator on EOI alone, on LF alone, or on both. Sustained throughput must be at least 200 kbyte/s talking and at least 200 kbyte/s listening against a modern controller such as an NI GPIB-USB-HS or a Keysight 82357B.
- Interop: `*IDN?` gets a correct reply through NI-VISA, and 10^5 query/response round trips run with no handshake hang or timeout.

**Why this is a hard test:**
- It is a wide parallel multi-drop bus where every byte depends on a wired-OR handshake.
- The 200 ns ATN interrupt deadline has to be met even in the middle of a transfer.
- Several overlapping interface state machines run at once: SH, AH, T, L, SR and PP.

**References:**
- IEEE 488.1-2003 / IEC 60625-1, and IEEE 488.2-1992.
- Public companions:
  - Hewlett-Packard, "Tutorial Description of the Hewlett-Packard Interface Bus" (free PDF).
  - National Instruments GPIB tutorials and the NI-488.2 user manual.
  - TI SN75160B / SN75161B / SN75162B GPIB transceiver datasheets, which cover timing and wiring.

---

## Alternate 1: SMPTE/EBU Linear Timecode (LTC)

**Roles:** Reader (receive), required. Generator (transmit), required.

**Pass criteria:**
- Biphase-mark coding. The 80-bit frame ends in the sync word 0011 1111 1111 1101.
- Frame rates: 24, 25, 29.97 drop-frame and 30 fps. At 25 fps the bit rate is 2000 bit/s.
- Reader:
  - Lock and decode from 0.1× to 10× play speed, with no rate preset, in both forward and reverse play. Reverse play is identified by the sync word appearing backwards.
  - Report hours, minutes, seconds, frames, user bits, and the drop-frame, colour-frame and BGF flags.
  - Reject frames that are corrupted.
  - Jitter tolerance: at least ±10% of the bit cell at 1× speed.
- Generator: correct drop-frame counting, and the polarity-correction bit (bit 27 at 30 fps, bit 59 at 25 fps) set so that each frame has an even number of zeros. An external RC is allowed to shape the rise time.
- Interop: a commercial LTC reader or DAW must lock to the generator, and the reader must decode a tape or DAW source that is varispeed and scrubbed.

**Why this is a hard test:**
- The decoder must measure timing rather than generate it, adapting as the rate keeps changing.
- It has to handle reverse direction.
- The line code is self-clocking.

**References:**
- EBU Tech 3097-E, "Time and Control Code for Video Tape Recorders" (free).
- SMPTE ST 12-1.

---

## Alternate 2: Smart card contact interface, interface-device (reader) role (ISO/IEC 7816-3 as profiled by EMV)

**Roles:** Reader / interface device. Both T=0 and T=1 are required.

**Pass criteria:**
- Generate CLK at 1 to 5 MHz.
- Activation sequence: VCC (through an external switch), CLK, then RST, with reset held low for 40,000 to 45,000 clock cycles. Detect the ATR within the 400 to 40,000 clock window.
- Parse the full ATR: TS for direct or inverse convention, T0, TA/TB/TC/TD chains, historical bytes, and TCK.
- PPS negotiation to a higher Fi/Di rate, with the elementary time unit (etu) derived from F/D.
- T=0:
  - Character-level parity error signalling: the receiver pulls I/O low at 10.5 etu, and the transmitter repeats the character.
  - Procedure bytes (INS/ACK, NULL 0x60, SW1/SW2).
  - Guard time from TC1.
- T=1:
  - Block framing: NAD, PCB, LEN, information field, and LRC epilogue (CRC if the ATR selects it).
  - I, R and S blocks, chaining, IFS negotiation, BWT/CWT timeouts, and resynchronisation.
- Interop: talk to at least three different real cards, and pass the error-injection cases from the EMVCo Level 1 test approach.

**Why this is a hard test:**
- The receiver drives the line during the sender's character to signal errors, which is a reversal within a single character.
- The line rate is set by negotiation.
- It has two very different transport protocols.

**References:**
- EMVCo "EMV Integrated Circuit Card Specifications for Payment Systems, Book 1" (free).
- ISO/IEC 7816-3.

---

## Alternate 3: Nintendo Joybus (N64 / GameCube controller protocol)

**Roles:** Console (host), required. Controller (device), required.

**Pass criteria:**
- Single open-drain wire. Each bit takes about 4 µs:
  - "0" is about 3 µs low then 1 µs high.
  - "1" is about 1 µs low then 3 µs high.
  - The console stop bit and the controller stop bit differ (about 1 µs low versus about 2 µs low).
- Commands:
  - N64: 0x00/0xFF info, 0x01 poll, 0x02/0x03 accessory read/write, including the address CRC and the data CRC on the 32-byte block.
  - GameCube: 0x00 identify, 0x40 poll with rumble or mode, 0x41 origin.
- The controller must start its reply within about 2 to 4 µs of the console's stop bit.
- The decoder must tolerate the bit-timing variation of real hardware (±15%).
- Interop: work with a real console (device role) and a real controller (host role).

**Why this is a hard test:**
- The wire is bidirectional with a very short turnaround.
- It uses pulse-width coding, two stop-bit forms, and a CRC on accessory transfers.

**References:**
- Public community documentation, for example the N64brew wiki "Joybus Protocol" and the libdragon source documentation.
- The GameCube controller protocol write-ups that the N64brew wiki links to.
- This is a de facto protocol with no formal standard, which is why it is the lowest alternate.

---

## Why this set is a fair test

- The five primaries are real, public, documented protocols that can be driven from plain logic pins with standard external transceivers. Every symbol rate is at or below 10 Mbit/s, and none needs analog or RF hardware.
- The set is deliberately varied so that no single feature of the design can carry the whole trial:
  - **Line codes:** Manchester with a non-Manchester sync, two-wire Data-Strobe, a byte-framed time-triggered code with two odd CRCs, single-wire pulse-width coding with collision arbitration, and a wide parallel wired-OR handshake.
  - **Timing:** a microsecond turnaround deadline, a 200 ns interrupt deadline, link timers, slot-accurate global scheduling, and receiver tolerance to jitter or skew.
  - **Roles:** controller and target on the same chip, two emulated devices on one wire, and a passive monitor.
- Each primary has a required tier and a separate stretch tier, so the scoring can tell apart "the architecture can express this" and "it does so fully at speed".
- The alternates fill the same gaps, so swapping one in does not make the trial easier. The fairness test that matters is that the entrant had no say in the choice and never saw it before the chip was frozen.
