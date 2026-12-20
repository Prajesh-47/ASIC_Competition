; Quadrature encoder emulator. Host: direction << 15 | edges. A and B step through the two-bit Gray code.
.equ A, 4
.equ B, 5
.equ PERIOD, 2000
        set     A, 0
        mode    A, eng
        set     B, 0
        mode    B, eng
        tset    PERIOD
        ldi     r1, 0         ; position
top:    pullw   16
        mov     r0, sr
        ldi     r2, 0x8000
        and     r2, r0
        ldi     r3, 0x7FFF
        and     r0, r3
        ldi     r3, 1
        cmpi    r2, 0
        jmp     z, step
        ldi     r3, 0xFFFF    ; backwards
step:   add     r1, r3
        ldi     r2, 3         ; modulo 4 first: the wider Gray code doesn't wrap after four
        and     r1, r2
        mov     r2, r1        ; Gray code: n ^ (n >> 1)
        shr     r2
        xor     r2, r1
        mov     sr, r2
        out.t   A             ; the two pins change one cycle apart, but only one of them changes at a step
        out     B
        djnz    r0, step
        jmp     top
