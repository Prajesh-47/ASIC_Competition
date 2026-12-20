; Morse keyer. Host: one ASCII capital a word, or 32 for a word space. The code table is data in the program:
; each entry is the letter's elements from the low bit up (1 = dash), then a final 1.
.equ UNIT, 50000              ; one dot in clock cycles: 1 ms, far faster than a person, to keep simulation short
.equ KEY, 4
        set     KEY, 0
        mode    KEY, eng
        ldi     r3, UNIT
        tset    r3
top:    pullw   16
        tphase  period        ; whole first symbol, however long the wait was
        mov     r0, sr
        cmpi    r0, 32
        jmp     z, space
        ldi     r1, table
        add     r0, r1
        ldi     r1, 65
        sub     r0, r1
        ldp     r0, r0
elem:   ldi     r2, 1
        shr     r0            ; F = dash
        jmp     nf, mark
        ldi     r2, 3
mark:   set.t   KEY, 1
        jmp     hold2
hold:   nop.t
hold2:  djnz    r2, hold
        set.t   KEY, 0
        cmpi    r0, 1
        jmp     nz, elem
        nop.t                 ; a letter gap is 3 units, and the next mark's own tick is the third
        nop.t
        jmp     top
space:  ldi     r2, 4         ; 4 more make 7
sp:     nop.t
        djnz    r2, sp
        jmp     top
table:  .word   6, 17, 21, 9, 2, 20, 11, 16, 4, 30, 13, 18, 7, 5, 15, 22, 27, 10, 8, 3, 12, 24, 14, 25, 29, 19
