; PWM generator with a glitch-free update: the host's new high time, in cycles, starts at the next period.
.equ PERIOD, 5000             ; 10 kHz
.equ L, 4
        set     L, 0
        mode    L, eng
        tset    PERIOD
        pullw   16
        mov     r0, sr
top:    mov     r1, r0
        add     r1, 254       ; DLYR spends R1 + 1 cycles, and SET one
        add     r1, 0
        ldi     r2, 256
        sub     r1, r2
        set.t   L, 1
        dlyr    r1
        set     L, 0
        pull                  ; leaves SR alone when there's nothing
        mov     r0, sr
        jmp     top
