; USB Power Delivery transmitter, BMC on CC. Stress trial (lab/explore/stress-pool.md). Two contexts.
; Context 1 takes a message from the host, and turns it into 5-bit symbols: the ordered set, the payload
; 4b5b-coded a nibble at a time with CRC-32 in firmware, the CRC, EOP. Context 0 sends each one with the
; line coder (code bmc), after a 64-bit preamble.
;
; Routes: context 1 pulls from the host and pushes to link 0 (reg 21 = 4); context 0 pulls from link 0
; (reg 20 = 1).
; Host: a kind (0 SOP, 1 SOP', 2 SOP'', 3 Hard Reset, 4 Cable Reset); for kinds 0-2 then a count n >= 1 and
; n 16-bit words (the header first). Context 1 to context 0: 0x8000 start (preamble), a symbol (0-31, sent
; bit 0 first), 0x4000 end (drive low for a half bit, then let go).
.equ HB, 83                 ; half a bit: 301.2 kbit/s
.equ CC, 0
.equ IFG, 16                ; half bits of quiet after a message: 26.6 us, over tInterFrameGap's 25 us
        jmp     e_start

ENC:    .word 0x1E, 0x09, 0x14, 0x15, 0x0A, 0x0B, 0x0E, 0x0F, 0x12, 0x13, 0x16, 0x17, 0x1A, 0x1B, 0x1C, 0x1D
; K-codes of each ordered set, in sending order: SOP, SOP', SOP'', Hard Reset, Cable Reset
OST:    .word 0x18, 0x18, 0x18, 0x11, 0x18, 0x18, 0x06, 0x06, 0x18, 0x06, 0x18, 0x06
        .word 0x07, 0x07, 0x07, 0x19, 0x07, 0x18, 0x07, 0x06
.equ EOP, 0x0D

; ---------------------------------------------------------------- context 0: symbols to the line
e_start: set    CC, 0
        tset    HB
        code    bmc
ei:     pullw   5
        cmpu    sr, 0x8000
        jmp     z, epre
        cmpu    sr, 0x4000
        jmp     z, eend
es:     outb.t  CC, es
        jmp     ei
epre:   set     CC, 0
        mode    CC, eng
        tset    HB            ; a fresh phase: a tick left from the wait would cut the first half short
        ldi     r0, 4
        ldi     r1, 0xAAAA    ; 0, 1, 0, 1 ... from bit 0
ep:     mov     sr, r1
        bci     16
ep2:    outb.t  CC, ep2
        djnz    r0, ep
        jmp     ei
eend:   set.t   CC, 0         ; end low (an edge if the last half was high)
        mode.t  CC, hiz       ; after a half bit
        ldi     r0, IFG
gap:    nop.t                 ; the inter-frame gap, before another message may start
        djnz    r0, gap
        jmp     ei

; ---------------------------------------------------------------- context 1: message to symbols
.ctx1   m_start
m_start: ldi    r2, 0x8320
        poly    r2
tw:     pullw   0             ; kind
        mov     r3, sr
        sri     0x80, 8
        call    lpush         ; start: context 0 sends the preamble meanwhile
        shl     r3
        shl     r3
        add     r3, OST
        ldi     r1, 4
os:     ldp     r2, r3
        mov     sr, r2
        call    lpush
        add     r3, 1
        djnz    r1, os
        cmpu    r3, OST+13
        jmp     nf, tend      ; Hard Reset or Cable Reset: nothing more
        pullw   0             ; n
        mov     r2, sr
        shl     r2
        shl     r2
        mov     to, r2        ; nibbles left
        ldi     r0, 0xFFFF
        ldi     r1, 0xFFFF
        pullw   0
        mov     r3, sr
nl:     mov     r2, r3        ; r3: what's left of the word
        bci     15
        and     r2, bc
        add     r2, ENC
        ldp     r2, r2
        mov     sr, r2
        call    lpush
        mov     sr, r3
        bci     4
        call    crc4
        mov     r3, sr        ; the word >> 4
        mov     r2, to
        djnz    r2, nm
        jmp     crco
nm:     mov     to, r2
        bci     3
        and     r2, bc
        jmp     nz, nl        ; more of this word
        pullw   0
        mov     r3, sr
        jmp     nl
crco:   ldi     r2, 0xFFFF
        xor     r0, r2
        xor     r1, r2
        mov     r3, r0
        call    co4
        mov     r3, r1
        call    co4
        ldi     r2, EOP
        mov     sr, r2
        call    lpush
tend:   sri     0x40, 8
        call    lpush
        jmp     tw

; Push SR to context 0, retrying while the link is full
lpush:  cmpu    r2, 0         ; F = 0
        push
        jmp     f, lpush
        ret

; The four nibbles of r3, low first, as symbols. Uses r0
co4:    ldi     r0, 4
co:     mov     r2, r3
        bci     15
        and     r2, bc
        add     r2, ENC
        ldp     r2, r2
        mov     sr, r2
cp:     cmpu    r2, 0
        push
        jmp     f, cp
        shr     r3
        shr     r3
        shr     r3
        shr     r3
        djnz    r0, co
        ret

; CRC-32 over SR's low 4 bits (BC = 4), as in stress_pd_rx.s
crc4:   out     15
        crc     r0, lsb
        cmpu    r0, 0x8000
        jmp     f, c_n
        shr     r1
        ldi     r2, 0xEDB8
        xor     r1, r2
        jmp     c_h
c_n:    shr     r1
c_h:    jmp     nf, c_d
        ldi     r2, 0x8000
        xor     r0, r2
c_d:    jmp     bcn, crc4
        ret
