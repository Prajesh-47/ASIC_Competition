; ISO/IEC 7816-3 smart card interface device (the reader), character level, for T=0.
; Stress trial (lab/explore/stress-wild.md). Two contexts. Host registers: 0 = 1, 4/5 = io,
; 1 = 0x01 (line 0 open drain: the card and the reader share I/O through a pull-up).
;
; Lines: I/O on 0 (open drain), CLK on 1, RST on 2, all to the card.
; Context 0 runs the card's clock forever: CLKH cycles high, CLKH low (6: 4.17 MHz, 50% duty).
; Context 1 moves characters: a start bit, 8 data bits and even parity, in the convention the card's TS
; chose. Direct: H is 1, LSB first. Inverse: L is 1, MSB first. One etu is r2 cycles, 372 CLK at reset.
;
; Host words in. Receives chain in firmware, because after PPS a character can come every 12 etu (2,304
; cycles at Fi 512 / Di 32), too soon for a host to queue the next receive:
;   0x01xx  cold reset: RST low for 3 etu, then high, then receive TS within TSU timeout units.
;           Pushes 0x003B (direct) or 0x003F (inverse), or 0xE1rr: no valid TS, rr the raw byte
;   0x02nn  receive nn characters, no error signal (for the ATR). Pushes 0x00bb, or 0x01bb for bad parity
;   0x03nn  receive nn characters, signalling a parity error and taking the repetition. Pushes 0x00bb,
;           and 0x02bb for each signalled (rejected) copy
;   0x06xx  receive a T=0 procedure: NULLs (60) are pushed and waited past; SW1 (6X, 9X) brings SW2 with
;           it; anything else (an ACK) ends it. Errors signalled as for 0x03
;   0x07nn  the same for a command that reads nn bytes (T=0 case 2): an ACK brings nn data characters,
;           then the procedure again
;   0x04bb  send bb, 7 etu after the last character, repeating it when the card signals an error, up to
;           5 times. Pushes nothing, or 0xE4bb if every attempt was rejected
;   0x0500  then a word: the new etu in cycles, taken 7 old etu later (after PPS)
; A receive with no start bit within WTU units of 0xFF00 slots pushes 0xE200 and drops the rest.
.equ CLKH, 6
.equ ETU0, 372*2*CLKH       ; 4464 cycles, Fi = 372 and Di = 1 at 4.17 MHz
.equ IO, 0
.equ CLK, 1
.equ RST, 2
.equ WTU, 330               ; ~9690 etu at reset: WT = 960 x 10 x 372 / f, ISO 7816-3 default WI = 10
.equ TSU, 4                 ; ~117 etu: ATR must start within 40,000 CLK (107.5 etu) of RST rising
.ctx1 io

; ---------------------------------------------------------------- context 0: the card's clock
        set     CLK, 0
        mode    CLK, eng
        tset    CLKH
clk:    set.t   CLK, 1
        set.t   CLK, 0
        jmp     clk

.equ CONV, 3              ; the convention, as a pin: high for inverse
; ---------------------------------------------------------------- context 1: characters
; r0 characters left to receive. r1 scratch and parity. r2 one etu in cycles. r3 the character.
; The convention is held on the CONV pin (high for inverse, with MSB set), read back with PROBE: a fifth
; register, since four are taken.
io:     set     IO, 1         ; released: open drain, so the card can pull it low
        mode    IO, eng
        set     RST, 0
        mode    RST, eng
        set     CONV, 0
        mode    CONV, eng
        ldi     r1, 1
        poly    r1            ; a 1-bit CRC is parity
        ldi     r2, ETU0
cmd:    pullw   0
        mov     r1, low       ; the command
        mov     r3, sr
        ldi     r0, 0xFF
        and     r0, r3        ; the count, for receives
        cmpi    r1, 4
        jmp     z, send
        cmpi    r1, 3
        jmp     z, recvs
        cmpi    r1, 6
        jmp     z, proc
        cmpi    r1, 7
        jmp     z, procn
        cmpi    r1, 2
        jmp     z, recv
        cmpi    r1, 1
        jmp     z, reset
        cmpi    r1, 5
        jmp     nz, cmd
        pullw   0             ; set etu, after 7 more of the old ones: the PPS echo's guard time is over
        tset    r2            ; and 16 etu have passed since its last leading edge
        ldi     r1, 7
eg:     nop.t
        djnz    r1, eg
        mov     r2, sr
        jmp     cmd

; ---------------------------------------------------------------- cold reset and TS
reset:  set     RST, 0
        set     CONV, 0       ; direct until TS says otherwise
        msb     0
        ldi     r2, ETU0
        tset    r2
        nop.t
        nop.t
        nop.t                 ; RST low for over 2 etu = 744 CLK, with the clock running
        set     RST, 1
        ldi     r3, TSU
        call    rxc           ; read with direct rules: r3 the byte LSB first, r1 its parity status
        cmpi    r1, 2
        jmp     z, tmo
        cmpi    r3, 0x3B
        jmp     z, tsdir
        cmpi    r3, 0x03      ; inverse TS, LHHLLLLLLH, read as if direct
        jmp     nz, tsbad
        cmpi    r1, 1         ; 3 high bits of 9 on the line: odd, which is right for inverse
        jmp     nz, tsbad
        set     CONV, 1
        msb     1
        sri     0x3F
        push
        jmp     cmd
tsdir:  cmpi    r1, 0
        jmp     nz, tsbad
        sri     0x3B
        push
        jmp     cmd
tsbad:  ldi     r1, 0xE100
        addr    r1, r3
        mov     sr, r1
        push
        jmp     cmd
tmo:    ldi     r1, 0xE200
        mov     sr, r1
        push
        jmp     cmd

; ---------------------------------------------------------------- receive
recv:   ldi     r3, WTU
        call    rxc
        cmpi    r1, 2
        jmp     z, tmo
        cmpi    r1, 0
        jmp     z, rgood
        ldi     r1, 0x0100    ; bad parity, not signalled
        addr    r3, r1
rgood:  mov     sr, r3
        push
        djnz    r0, recv
        jmp     cmd

recvs:  call    rxc
        cmpi    r1, 2
        jmp     z, tmo
        cmpi    r1, 0
        jmp     nz, rsbad
        mov     sr, r3
        push
        cmpu    r0, 256
        jmp     nf, rproc     ; r0 >= 0x100: a T=0 procedure, or data after an ACK
        djnz    r0, recvs
        jmp     cmd
rproc:  cmpu    r0, 0x400
        jmp     nf, rdata
        cmpi    r3, 0x60      ; NULL: more waiting time
        jmp     z, recvs
        ldi     r1, 0xF0
        and     r1, r3
        cmpi    r1, 0x60
        jmp     z, rsw
        cmpi    r1, 0x90
        jmp     z, rsw
        cmpu    r0, 0x201     ; an ACK: data to read (0x2nn), or the host's turn to send
        jmp     f, cmd
        ldi     r1, 0x200
        addr    r0, r1        ; 0x4nn: nn data characters, then a procedure again
        jmp     recvs
rdata:  ldi     r1, 1
        sub     r0, r1
        cmpu    r0, 0x400
        jmp     nz, recvs
        ldi     r0, 0x200     ; all read: SW1 SW2 next
        jmp     recvs
rsw:    ldi     r0, 1         ; SW1: SW2 follows
        jmp     recvs
rsbad:  set.t   IO, 0         ; 10.5 etu: the error signal
        nop.t                 ; 11.5
        tphase  half
        set.t   IO, 1         ; 12: low for 1.5 etu, inside 1 to 2
        ldi     r1, 0x0200
        addr    r1, r3
        mov     sr, r1
        push
        jmp     recvs         ; the card sends it again
proc:   ldi     r0, 0x100
        jmp     recvs
procn:  ldi     r1, 0x200
        addr    r0, r1
        jmp     recvs

; rxc: one character. In: r3 timeout in units of 0xFF00 slots; CONV and MSB the convention.
; Out: r3 the byte, decoded; r1 0 for good parity, 1 for bad, 2 for no start bit. The timer is left
; ticking on the bit centres, so the caller's next tick is at 10.5 etu.
rxc:    sri     0xFF, 8
        mov     to, sr
        cmpu    r1, r1        ; F = 0: a WAIT that's met leaves F alone
        wait    IO, fall
        jmp     nf, rxs
        djnz    r3, rxc
        ldi     r1, 2
        ret
rxs:    tset    r2
        tphase  half
        sri     0xFF
        mov     to, sr        ; TO is free now: a mask for below
        ldi     r1, 0         ; parity starts at 0 for direct, 1 for inverse: then 0 is right for both
        probe   CONV
        jmp     lo, rxs1
        ldi     r1, 1
rxs1:   probe.t IO            ; 0.5 etu: a start bit is still low
        jmp     hi, rxc
        bci     8
rxb:    in.t    IO
        crc     r1, lsb
        jmp     bcn, rxb
        probe   CONV
        jmp     hi, rxinv
        mov     r3, low       ; direct: LSB first, so the byte is SR's top half
        jmp     rxp
rxinv:  ldi     r3, 0xFF      ; inverse: MSB first into SR's bottom half, and L is 1
        xor     r3, sr
        and     r3, to
rxp:    in.t    IO            ; 9.5 etu: parity
        crc     r1, lsb
        ret

; ---------------------------------------------------------------- send
; r3 = attempts << 8 | byte. Each attempt waits 7 etu first: 12 etu between leading edges at least, and
; 16 after a character from the card, counted from the end of the last one this context handled.
send:   ldi     r1, 0xFF
        and     r3, r1
satt:   ldi     r1, 0x0100
        addr    r3, r1
        mov     r1, r3
        cmpu    r1, 0x0600
        jmp     nf, sfail     ; 5 attempts rejected
        tset    r2
        ldi     r1, 7
sgap:   nop.t
        djnz    r1, sgap
        mov     sr, r3
        ldi     r1, 0         ; parity on the line: even for direct
        probe   CONV
        jmp     lo, sgo
        ldi     r1, 0xFF      ; inverse: L is 1
        xor     r1, r3
        mov     sr, r1
        bci     8
sup:    outb    15, sup       ; and MSB first: move the byte to SR's top (line 15 is no pin)
        ldi     r1, 1         ; odd on the line
sgo:    set.t   IO, 0         ; start bit
        bci     8
sbit:   out.t   IO
        crc     r1, lsb
        jmp     bcn, sbit
        cmpi    r1, 0
        jmp     z, sp0
        set.t   IO, 1
        jmp     sp1
sp0:    set.t   IO, 0
sp1:    set.t   IO, 1         ; 10 etu: released for the guard time
        probe.t IO            ; 11 etu: the card holds it low to reject the character
        jmp     lo, serr
        nop.t                 ; 12 etu
        jmp     cmd
serr:   wait    IO, hi        ; TO still bounds it
        jmp     satt
sfail:  ldi     r1, 0xFF
        and     r3, r1
        ldi     r1, 0xE400
        addr    r1, r3
        mov     sr, r1
        push
        jmp     cmd
