; ST7735 display controller, 4-wire serial. Host: one word a byte, with bit 8 as the D/C line (1 = data).
.equ HALF, 10                 ; 2.5 MHz
.equ CS, 4
.equ CK, 5
.equ DA, 6
.equ DC, 7
        set     CS, 1
        mode    CS, eng
        set     CK, 0
        mode    CK, eng
        mode    DA, eng
        mode    DC, eng
        msb     1
        side    CK
        tset    HALF
        set     CS, 0
top:    pullw   16
        mov     r0, sr
        shl     r0, 7
        mov     sr, r0
        bci     9
        nop.t   side=0        ; SCK falls, and D/C holds for half a clock more
        out.t   DC side=0
bit:    out.t   DA side=0
        nop.t   side=1
        jmp     bcn, bit
        jmp     top
