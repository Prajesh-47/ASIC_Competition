; Stepper motor driver: step and direction with a linear speed ramp. Host: direction << 15 | steps.
.equ STEP, 4
.equ DIR, 5
.equ SLOW, 20000              ; first step period, in cycles. TSET restarts the period one cycle after the step
.equ RAMP, 1000               ; how much shorter each next one is
.equ FAST, 5000
        set     STEP, 0
        mode    STEP, eng
        set     DIR, 0
        mode    DIR, eng
        msb     1
top:    pullw   16
        mov     r0, sr
        ldi     r1, 0x7FFF
        and     r0, r1
        out     DIR
        delay   500           ; direction setup
        ldi     r1, SLOW-1
        tset    r1
step:   set.t   STEP, 1
        tset    r1
        delay   250
        set     STEP, 0
        ldi     r2, FAST
        cmpu    r1, r2
        jmp     f, full
        ldi     r2, RAMP
        sub     r1, r2
full:   djnz    r0, step
        jmp     top
