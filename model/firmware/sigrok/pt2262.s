; PT2262 remote control encoder (garage doors, sockets): 12 trits and a sync, as pulses on a 433 MHz keying line.
; Host: the code as two bits a trit, first trit in bits 1:0 of the first word (00 = 0, 11 = 1, 10 = floating),
; eight trits in the first word and four in the second.
.equ ALPHA, 1000              ; one time unit, 20 us
.equ L, 4
        set     L, 0
        mode    L, eng
        tset    ALPHA*4
top:    ldi     r0, 2
        pullw   16
        tphase  period        ; whole first symbol, however long the wait was
word:   tstb
        out     15
        jmp     z, wide
        set.t   L, 1          ; narrow: 4 high, 12 low
        set.t   L, 0
        nop.t
        nop.t
        jmp     next
wide:   set.t   L, 1          ; wide: 12 high, 4 low
        nop.t
        nop.t
        set.t   L, 0
next:   jmp     bcn, word
        djnz    r0, more
        set.t   L, 1          ; sync: 4 high, 124 low
        set.t   L, 0
        ldi     r1, 30
sy:     nop.t
        djnz    r1, sy
        jmp     top
more:   pullw   8
        jmp     word
