; RC-6 mode 0 infrared transmitter, envelope output. Host: address << 8 | command.
.equ T, 22222                 ; 444.4 us
.equ IR, 4
        set     IR, 0
        mode    IR, eng
        msb     1
        ldi     r1, 0         ; toggle, in bit 15
        ldi     r3, T
        tset    r3
top:    pullw   16
        tphase  period        ; whole first symbol, however long the wait was
        mov     r0, sr
        set.t   IR, 1         ; leader: 6T mark, 2T space
        ldi     r2, 5
m:      nop.t
        djnz    r2, m
        set.t   IR, 0
        nop.t
        sri     0x80, 8       ; start bit 1, then mode 000
        bci     4
        code    man thomas   ; a 1 is mark, then space
h:      outb.t  IR, h
        mov     sr, r1        ; the toggle bit is twice as long, so each half is sent as a level
        code    off
        tstb
        jmp     z, t1
        set.t   IR, 0
        nop.t
        set.t   IR, 1
        jmp     t2
t1:     set.t   IR, 1
        nop.t
        set.t   IR, 0
t2:     nop.t
        mov     sr, r0
        bci     16
        code    man thomas
d:      outb.t  IR, d
        code    off
        set.t   IR, 0
        ldi     r2, 0x8000
        xor     r1, r2
        ldi     r2, 40
gap:    nop.t
        djnz    r2, gap
        jmp     top
