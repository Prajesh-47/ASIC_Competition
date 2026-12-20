; Synchronous parallel bus: 4-bit data on L0-L3, taken on the rising edge of the clock on L4. Host: 16-bit words,
; sent as four nibbles, low first.
.equ HALF, 5                  ; 5 MHz, 20 Mbit/s
.equ CK, 4
        set     CK, 0
        mode    CK, eng
        mode    0, eng
        mode    1, eng
        mode    2, eng
        mode    3, eng
        lanes   4
        side    CK
        tset    HALF
top:    pullw   4
bit:    out.t   0 side=0
        nop.t   side=1
        jmp     bcn, bit
        jmp     top
