; Modbus RTU inline: sits on a live serial link between a master and a slave and forces the value of one
; holding register written with function 06, while both ends see a consistent exchange. Stress trial
; (lab/explore/stress-wild.md). Three contexts and both links. Host registers: 0 = 2 (three contexts),
; 4/5 = rq, 16/17 = rsp, 20 = 0x24 (rq pulls link 0, rsp pulls link 1), 21 = 0x09 (src pushes link 0,
; rq pushes link 1). No host traffic at all once started: the rule is assembled in (A, R, V).
;
; Lines: master TX on 0, passed on to the slave on 4; slave TX on 5, passed on to the master on 1.
; Characters are 8E1, LSB first (Modbus over Serial Line V1.02, 2.5.1).
;
; Request path. Context 0 (src) receives from the master. In a request to slave A with function 06 and
; register R it replaces the value, bytes 4 and 5, with V, and keeps d = old value ^ V. It pushes each byte
; to link 0 as soon as it has it (0x02bb for a parity or framing error, so the error goes on), and after
; a silence of T15 (t1.5: the frame is over) a marker 0x8000 and then d.
; Context 1 (rq) sends the bytes to the slave two behind: it holds the last two, because only the silence
; says they were the CRC. At the marker it fixes them. CRC-16/MODBUS is affine, so for the same length
; CRC(m ^ e) = CRC(m) ^ CRC0(e), CRC0 being the CRC from 0: the new CRC is the held one XOR CRC0(d), d
; being the last two data bytes of e. No CRC is computed over the frame, and a frame that arrived with a
; bad CRC leaves with a bad CRC.
;
; Response path. Context 1 then receives the slave's reply. FC 06's normal reply echoes the request, so in
; a reply with function 06 to a changed request it XORs bytes 4 and 5 with d again (V back to the
; master's value), and pushes bytes to link 1, then the marker and CRC0(d) (or 0). Context 2 (rsp) sends
; to the master two behind, as context 1 does to the slave. If a new request comes before any reply (a
; broadcast, or no slave), context 1 goes back to the request path.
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
; r0 the byte's index, plus 0x100 while the frame matches the rule. r1 the byte. r2 parity. r3 d.
src:    ldi     r1, 1
        poly    r1
sfr:    ldi     r0, 0x100
        ldi     r3, 0
        ldi     r1, 0
        mov     to, r1        ; no timeout before a frame's first character
sch:    cmpu    r1, r1        ; F = 0
        wait    RXM, lo       ; a start bit (a level: the line may already be low)
        jmp     f, send0      ; t1.5 of silence: the frame is over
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
s1:     cmpu    r0, 0x100
        jmp     f, spush      ; not a match
        cmpu    r0, 0x104
        jmp     z, s4
        cmpu    r0, 0x105
        jmp     z, s5
        cmpu    r0, 0x103
        jmp     z, s3
        cmpu    r0, 0x102
        jmp     z, s2
        cmpu    r0, 0x101
        jmp     z, sfc
        cmpu    r0, 0x100
        jmp     nz, spush
        cmpi    r1, A
        jmp     z, spush
        jmp     nomatch
sfc:    cmpi    r1, 6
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
s5:     shl     r3            ; d = (old ^ V) for both bytes; there's no shift by 8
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
spush:  cmpi    r2, 0
        jmp     z, sp1
        ldi     r2, 0x200
        addr    r1, r2
sp1:    mov     sr, r1
        push
        add     r0, 1
        ldi     r1, SIL
        mov     to, r1
        jmp     sch
send0:  ldi     r1, 0x8000    ; end of frame, then d
        mov     sr, r1
        push
        mov     sr, r3
        push
        jmp     sfr

; ---------------------------------------------------------------- context 1: to the slave, and back
; Request path: r0 and r1 the two held words, r2 how many are held, r3 the incoming word, then d.
rq:     set     TXS, 1
        mode    TXS, eng
        ldi     r2, 1
        poly    r2
qfr:    ldi     r2, 0
qnext:  pullw   0
qgot:   mov     r3, sr
        cmpu    r3, 0x8000
        jmp     z, qend
        cmpi    r2, 2
        jmp     z, qsend
        cmpi    r2, 1
        jmp     z, qtwo
        mov     r0, r3
        ldi     r2, 1
        jmp     qnext
qtwo:   mov     r1, r3
        ldi     r2, 2
        jmp     qnext
qsend:  mov     sr, r0        ; the oldest goes out; the new one is held
        mov     r0, r1
        mov     r1, r3
        call    txs
        ldi     r2, 2
        jmp     qnext
qend:   pullw   0             ; d
        mov     r3, sr
        cmpi    r2, 2
        jmp     nz, qflush    ; under 2 bytes: no CRC to fix
        ldi     r2, 0xA001
        poly    r2            ; CRC-16/MODBUS, reflected
        ldi     r2, 0
        call    crc0          ; r2 = CRC0(d)
        sri     0xFF
        mov     to, sr        ; a mask: TO is free on this path
        mov     sr, r2
        xor     r1, low       ; CRC high byte, sent second
        and     r2, to
        xor     r0, r2        ; CRC low byte, sent first
        ldi     r2, 1
        poly    r2            ; parity again
        mov     sr, r0
        call    txs
        mov     sr, r1
        call    txs
        jmp     resp
qflush: cmpi    r2, 0
        jmp     z, resp
        mov     sr, r0        ; one byte held
        call    txs
        jmp     resp

; crc0: r2 = CRC from 0 over d's high byte then its low byte (r3 = d), with POLY set. Uses SR.
crc0:   mov     sr, r3
        mov     sr, low
        bci     8
c0a:    out     15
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

; Response path: r0 the index, plus 0x100 once the reply is function 06 to a changed request; r1 the
; byte; r2 parity; r3 d.
resp:   ldi     r0, 0
rwait:  ldi     r1, 64
        mov     to, r1
rpoll:  cmpu    r1, r1
        wait    RXS, lo
        jmp     nf, rch
        pull                  ; a new request before any reply
        jmp     f, rpoll
        jmp     qfrnew
rch:    tset    BIT
        tphase  half
        ldi     r2, 0
        probe.t RXS
        jmp     hi, rpoll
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
r1ok:   cmpi    r3, 0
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
        jmp     nz, rpush
        xor     r1, r3        ; byte 5 ^ d's low byte
        ldi     r0, 0xFF
        and     r1, r0
        ldi     r0, 0x105
        jmp     rpush
r4:     mov     sr, r3
        xor     r1, low       ; byte 4 ^ d's high byte
rpush:  cmpi    r2, 0
        jmp     z, rp1
        ldi     r2, 0x200
        addr    r1, r2
rp1:    mov     sr, r1
        push
        add     r0, 1
        ldi     r1, SIL
        mov     to, r1
        cmpu    r1, r1
        wait    RXS, lo
        jmp     nf, rch
        ldi     r1, 0x8000    ; the reply is over: marker, then the CRC fix
        mov     sr, r1
        push
        ldi     r2, 0
        cmpu    r0, 0x106
        jmp     f, rfix0      ; not a changed 06 reply of at least 6 bytes: nothing to fix
        ldi     r2, 0xA001
        poly    r2
        ldi     r2, 0
        call    crc0
        ldi     r1, 1
        poly    r1
rfix0:  mov     sr, r2
        push
        jmp     qfr
qfrnew: ldi     r2, 0         ; SR holds the new request's first word
        jmp     qgot

; ---------------------------------------------------------------- context 2: to the master
; r0 and r1 the two held words, r2 how many are held, r3 the incoming word, then the CRC fix.
rsp:    set     TXM, 1
        mode    TXM, eng
        ldi     r1, 1
        poly    r1
pfr:    ldi     r2, 0
pnext:  pullw   0
        mov     r3, sr
        cmpu    r3, 0x8000
        jmp     z, pend
        cmpi    r2, 2
        jmp     z, psend
        cmpi    r2, 1
        jmp     z, ptwo
        mov     r0, r3
        ldi     r2, 1
        jmp     pnext
ptwo:   mov     r1, r3
        ldi     r2, 2
        jmp     pnext
psend:  mov     sr, r0
        mov     r0, r1
        mov     r1, r3
        call    txm
        ldi     r2, 2
        jmp     pnext
pend:   pullw   0             ; the CRC fix
        mov     r3, sr
        cmpi    r2, 2
        jmp     nz, pflush
        sri     0xFF
        mov     to, sr
        mov     sr, r3
        xor     r1, low
        and     r3, to
        xor     r0, r3
        mov     sr, r0
        call    txm
        mov     sr, r1
        call    txm
        jmp     pfr
pflush: cmpi    r2, 0
        jmp     z, pfr
        mov     sr, r0
        call    txm
        jmp     pfr

txm:    mov     r2, low
        shr     r2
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
        ret
