; Seven-segment display driver: shows each hex digit the host sends. Segments a-g on L0-L6, dot on L7, all set on
; one clock edge by an 8-lane OUT. The font is data in the program.
.equ SHOW, 5000               ; how long each digit stays
        lanes   8
        ldi     r0, 0
        mov     sr, r0
        out     0
        mode    0, eng
        mode    1, eng
        mode    2, eng
        mode    3, eng
        mode    4, eng
        mode    5, eng
        mode    6, eng
        mode    7, eng
        tset    SHOW
top:    pullw   16
        mov     r0, sr
        ldi     r1, font
        add     r0, r1
        ldp     r0, r0
        mov     sr, r0
        out.t   0
        jmp     top
font:   .word   0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x07, 0x7F, 0x6F
