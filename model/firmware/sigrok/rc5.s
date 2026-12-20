; RC-5 infrared transmitter, envelope output (mark = 1). Host: address << 6 | command. The toggle bit flips
; on every press.
.equ HALF, 44444              ; 888.9 us
.equ IR, 4
        set     IR, 0
        mode    IR, eng
        msb     1
        ldi     r1, 0         ; toggle
        ldi     r3, HALF
        tset    r3
top:    pullw   16
        tphase  period        ; whole first symbol, however long the wait was
        mov     r0, sr
        ldi     r2, 0x3000    ; two start bits
        add     r0, r2
        add     r0, r1
        shl     r0, 2
        mov     sr, r0
        bci     14
        code    man           ; a 1 is space, then mark
bit:    outb.t  IR, bit
        code    off
        set.t   IR, 0
        ldi     r2, 0x800
        xor     r1, r2
        ldi     r2, 20
gap:    nop.t
        djnz    r2, gap
        jmp     top
