; Modbus RTU inline: sits on a live serial link between a master and a slave and forces the value of one
; holding register written with function 06, while both ends see a consistent exchange. Stress trial
; (lab/explore/stress-wild.md). Three contexts and both links. Host registers: 0 = 2 (three contexts),
; 4/5 = rq, 16/17 = rsp, 20 = 0x24 (rq pulls link 0, rsp pulls link 1), 21 = 0x09 (src pushes link 0,
; rq pushes link 1). No host traffic at all once started: the rule is assembled in (A, R, V).
;
; Lines: master TX on 0, passed on to the slave on 4; slave TX on 5, passed on to the master on 1.
; Characters are 8E1, LSB first (Modbus over Serial Line V1.02, 2.5.1).
;
; Every character goes on one character late, the same for all of them, so every silence between
; characters and frames is kept: the slave and the master judge t1.5 and t3.5 on SPLICE's output as they
; would on the original. (The first version held two characters back until t1.5 of silence showed they
; were the CRC. That shortened silences by up to t1.5, and joined a broken frame, which the slave must
; discard, into a good one. The 19,200-baud gap test caught it.) The CRC of a changed frame is fixed as its
; last two bytes pass, which works because function 06 requests are always 8 bytes.
;
; CRC-16/MODBUS is affine: for the same length, CRC(m ^ e) = CRC(m) ^ CRC0(e), CRC0 being the CRC from 0.
; With only bytes 4 and 5 changed, by d, the new CRC is the old one XOR c = CRC0(d's two bytes). No CRC is
; computed over the frame, so a frame that arrives with a bad CRC leaves with a bad CRC.
;
; Context 0 (src) receives from the master. A silence of T15 (t1.5) starts a new frame. In a request to
; slave A, function 06, register R, it replaces bytes 4 and 5 with V, and after byte 5 pushes a marker
; 0x8000 and d = old ^ new. Words to link 0: the byte, + 0x200 for a parity or framing error (sent on as
; a parity error), + 0x1000 on a frame's first byte, + 0x400 / 0x800 on a changed frame's CRC bytes.
; Context 1 (rq) sends them to the slave, applying c to the tagged bytes, and receives the slave's reply:
; in a function 06 reply to a changed request it XORs bytes 4-7 with d and c again, so the master gets
; its own request back as the echo. Context 2 (rsp) sends the reply on to the master.
.equ BIT, 434               ; cycles a bit: 115,200 baud
.equ T15, 37500             ; t1.5: 750 us above 19,200 baud, else 1.5 characters (V1.02, 2.5.1.1)
.equ NCTX, 3
.equ A, 0x11                ; the rule: slave address, register and the forced value
.equ R, 0x0001
.equ V, 0x00FF
.equ RXM, 0                 ; from the master
.equ TXS, 4                 ; to the slave
.equ RXS, 5                 ; from the slave
.equ TXM, 1                 ; to the master
.equ SIL, (T15 + BIT/2) / NCTX   ; slots from the stop bit's middle to the end of t1.5
.ctx1 rq
.ctx2 rsp

; ---------------------------------------------------------------- context 0: from the master
; r0 the byte's index, plus 0x100 while the frame matches the rule. r1 the byte. r2 parity, then the
; tags. r3 d.
src:    ldi     r1, 1
        poly    r1
sfr:    ldi     r0, 0x100
        ldi     r3, 0
        ldi     r1, 0
        mov     to, r1        ; no timeout before a frame's first character
sch:    cmpu    r1, r1        ; F = 0
        wait    RXM, lo       ; a start bit (a level: the line may already be low)
        jmp     f, sfr        ; t1.5 of silence: the next character starts a frame
        tset    BIT
        tphase  half
        ldi     r2, 0
        probe.t RXM
        jmp     hi, sch       ; a glitch, not a start bit
        bci     8
sbits:  in.t    RXM
        crc     r2, lsb
        jmp     bcn, sbits
        mov     r1, low       ; the byte
        in.t    RXM           ; parity
        crc     r2, lsb
        probe.t RXM           ; stop
        jmp     hi, s1
        ldi     r2, 1         ; a framing error goes on as a parity error
s1:     cmpi    r2, 0
        jmp     z, s1a
        ldi     r2, 0x200
s1a:    cmpu    r0, 0x100
        jmp     f, spush      ; not a match
        jmp     nz, s1b
        sri     0x10, 8       ; a frame's first byte
        addr    r2, sr
        cmpi    r1, A
        jmp     z, spush
        jmp     nomatch
s1b:    cmpu    r0, 0x104
        jmp     z, s4
        cmpu    r0, 0x105
        jmp     z, s5
        cmpu    r0, 0x106
        jmp     z, s6
        cmpu    r0, 0x107
        jmp     z, s7
        cmpu    r0, 0x103
        jmp     z, s3
        cmpu    r0, 0x102
        jmp     z, s2
        cmpu    r0, 0x101
        jmp     nz, spush
        cmpi    r1, 6
        jmp     z, spush
        jmp     nomatch
s2:     cmpi    r1, R >> 8
        jmp     z, spush
        jmp     nomatch
s3:     cmpi    r1, R & 0xFF
        jmp     z, spush
nomatch: ldi    r3, 0x100
        sub     r0, r3
        ldi     r3, 0
        jmp     spush
s4:     ldi     r3, V >> 8    ; d's high byte, and the new byte
        xor     r3, r1
        ldi     r1, V >> 8
        jmp     spush
s5:     shl     r3            ; d = old ^ V, both bytes; there's no shift by 8
        shl     r3
        shl     r3
        shl     r3
        shl     r3
        shl     r3
        shl     r3
        shl     r3
        xor     r3, r1
        ldi     r1, V & 0xFF
        xor     r3, r1
        addr    r1, r2
        mov     sr, r1
        push
        ldi     r1, 0x8000    ; then the marker and d, for context 1
        mov     sr, r1
        push
        mov     sr, r3
        push
        jmp     snext
s6:     sri     0x04, 8       ; the CRC's low byte: context 1 applies c
        addr    r2, sr
        jmp     spush
s7:     sri     0x08, 8       ; and its high byte
        addr    r2, sr
spush:  addr    r1, r2
        mov     sr, r1
        push
snext:  add     r0, 1
        ldi     r1, SIL
        mov     to, r1
        jmp     sch

; ---------------------------------------------------------------- context 1: to the slave, and back
; r0 the reply's byte index, plus 0x100 once it is a function 06 reply to a changed request.
; r1 the byte. r2 parity and scratch. r3 d. TO c = CRC0(d). BC keeps a reply byte's parity status.
; Both directions in one context, since Modbus is half duplex: a request byte to send, or a reply
; starting, whichever comes. Polling the reply's start bit costs up to 5 slots (15 cycles) of jitter.
rq:     set     TXS, 1
        mode    TXS, eng
        ldi     r2, 1
        poly    r2
        ldi     r3, 0
        mov     to, r3
        ldi     r0, 0
loop:   pull                  ; a request byte to send
        jmp     nf, qword
        probe   RXS           ; or a reply starting
        jmp     lo, rch
        jmp     loop
qword:  mov     r1, sr
        cmpu    r1, 0x8000
        jmp     z, qmark
        cmpu    r1, 0x1000
        jmp     f, q8
        ldi     r0, 0x1000    ; a new request: forget the last change
        sub     r1, r0
        ldi     r3, 0
        mov     to, r3
q8:     cmpu    r1, 0x800
        jmp     f, q4
        mov     sr, to
        xor     r1, low       ; CRC high byte ^ c's high byte
        ldi     r0, 0x800
        sub     r1, r0
        jmp     qtx
q4:     cmpu    r1, 0x400
        jmp     f, qtx
        ldi     r0, 0xFF
        mov     r2, to
        and     r2, r0
        xor     r1, r2        ; CRC low byte ^ c's low byte
        ldi     r0, 0x400
        sub     r1, r0
qtx:    ldi     r0, 0         ; the reply counts from here
        mov     sr, r1
        call    txs
        jmp     loop
qmark:  pullw   0             ; d
        mov     r3, sr
        ldi     r2, 0xA001
        poly    r2            ; CRC-16/MODBUS, reflected
        ldi     r2, 0
        call    crc0
        mov     to, r2
        ldi     r2, 1
        poly    r2            ; parity again
        jmp     loop

rch:    tset    BIT
        tphase  half
        ldi     r2, 0
        probe.t RXS
        jmp     hi, loop
        bci     8
rbits:  in.t    RXS
        crc     r2, lsb
        jmp     bcn, rbits
        mov     r1, low
        in.t    RXS
        crc     r2, lsb
        probe.t RXS
        jmp     hi, r1ok
        ldi     r2, 1
r1ok:   mov     bc, r2        ; a fifth register for the parity status, until the push
        cmpi    r3, 0
        jmp     z, rpush      ; nothing was changed
        cmpu    r0, 1
        jmp     nz, rnot1
        cmpi    r1, 6
        jmp     nz, rpush
        ldi     r0, 0x101     ; a reply to function 06: undo the change
        jmp     rpush
rnot1:  cmpu    r0, 0x104
        jmp     z, r4
        cmpu    r0, 0x105
        jmp     z, r5
        cmpu    r0, 0x106
        jmp     z, r6
        cmpu    r0, 0x107
        jmp     nz, rpush
        mov     sr, to
        xor     r1, low       ; byte 7 ^ c's high byte
        jmp     rpush
r4:     mov     sr, r3
        xor     r1, low       ; byte 4 ^ d's high byte
        jmp     rpush
r5:     ldi     r2, 0xFF
        xor     r1, r3        ; byte 5 ^ d's low byte
        and     r1, r2
        jmp     rpush
r6:     ldi     r2, 0xFF
        xor     r1, to        ; byte 6 ^ c's low byte
        and     r1, r2
rpush:  mov     r2, bc
        cmpi    r2, 0
        jmp     z, rp1
        ldi     r2, 0x200
        addr    r1, r2
rp1:    mov     sr, r1
        push
        add     r0, 1
        jmp     loop

; crc0: r2 = CRC from 0 over d's high byte then its low byte (r3 = d), with POLY set. Uses SR.
crc0:   mov     sr, r3
        mov     sr, low
        bci     8
c0a:    out     15            ; line 15 is no pin: this only shifts SR, so CRC sees each bit
        crc     r2, lsb
        jmp     bcn, c0a
        mov     sr, r3
        bci     8
c0b:    out     15
        crc     r2, lsb
        jmp     bcn, c0b
        ret

; txs: SR's low byte to the slave, 8E1, parity inverted when bit 9 is set. Ends after the stop bit.
txs:    mov     r2, low
        shr     r2            ; 1 when bit 9 was set
        set     TXS, 0        ; start bit now, and the timer from it
        tset    BIT
        bci     8
txsb:   out.t   TXS
        crc     r2, lsb
        jmp     bcn, txsb
        cmpi    r2, 0
        jmp     z, txs0
        set.t   TXS, 1
        jmp     txs1
txs0:   set.t   TXS, 0
txs1:   set.t   TXS, 1        ; stop
        nop.t
        ret

; ---------------------------------------------------------------- context 2: to the master
rsp:    set     TXM, 1
        mode    TXM, eng
        ldi     r1, 1
        poly    r1
pnext:  pullw   0
        mov     r2, low
        shr     r2            ; 1 when bit 9 was set: send bad parity
        set     TXM, 0
        tset    BIT
        bci     8
txmb:   out.t   TXM
        crc     r2, lsb
        jmp     bcn, txmb
        cmpi    r2, 0
        jmp     z, txm0
        set.t   TXM, 1
        jmp     txm1
txm0:   set.t   TXM, 0
txm1:   set.t   TXM, 1
        nop.t
        jmp     pnext
