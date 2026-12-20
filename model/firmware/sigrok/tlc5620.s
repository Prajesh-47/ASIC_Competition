; TLC5620 quad DAC controller. Host: DAC 0-3 << 9 | range << 8 | value. Data is taken on CLK falling, and a low
; pulse on LOAD latches it. LDAC stays low, so outputs follow at once.
.equ HALF, 50
.equ CK, 4
.equ D, 5
.equ LOAD, 6
.equ LDAC, 7
        set     CK, 0
        mode    CK, eng
        mode    D, eng
        set     LOAD, 1
        mode    LOAD, eng
        set     LDAC, 0
        mode    LDAC, eng
        msb     1
        side    CK
        tset    HALF
top:    pullw   16
        tphase  period        ; restart the bit timer, which ran on during the wait
        mov     r0, sr
        shl     r0, 5
        mov     sr, r0
        bci     11
bit:    out.t   D side=1
        nop.t   side=0
        jmp     bcn, bit
        set.t   LOAD, 0
        set.t   LOAD, 1
        jmp     top
