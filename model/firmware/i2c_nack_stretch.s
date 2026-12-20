; i2c_nack.s for targets that stretch the clock: context 0 hides the third ACK, and context 1 forwards SCL as
; i2c_bridge_stretch.s does. Host setup is the same as there.
.equ ACK3, 27                 ; falling SCL edges from START to the third ACK clock
.equ LOW, 60                  ; SCL low time given to side B, in cycles: 60 for 400 kHz, 200 for 100 kHz
.equ SCL_A, 0
.equ SDA_A, 1
.equ SCL_B, 4
.equ SDA_B, 5
.ctx1   clock
        mode    SDA_A, odb
        mode    SDA_B, odb
        ldi     r0, ACK3
        tsrc    SCL_A, fall
cnt:    nop.t
        djnz    r0, cnt
        mode    SDA_A, f1     ; stop copying SDA to the controller for one clock
        nop.t
        mode    SDA_A, odb
        halt
clock:  set     SCL_A, 1
        set     SCL_B, 1
        mode    SCL_A, eng
        mode    SCL_B, eng
top:    wait    SCL_A, lo
        set     SCL_B, 0
        set     SCL_A, 0      ; hold the controller off until B is ready
        delay   LOW cycles
        set     SCL_B, 1
        wait    SCL_B, hi     ; the target may stretch here for as long as it likes
        set     SCL_A, 1
        wait    SCL_A, hi
        jmp     top
