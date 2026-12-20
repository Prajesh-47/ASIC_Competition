; I2C bridge for targets that stretch the clock. SDA uses the hardware bridge. SCL is forwarded by this program,
; because the hardware bridge releases side A for the whole holdoff before it sees B still holding SCL low, and
; the controller takes that as a clock pulse.
; Here A's SCL is held low until B's is really high, which the controller sees as ordinary clock stretching.
; Host setup: register 1 = 0x11 (lines 0 and 4 open-drain), register 3 = holdoff for SDA, as for i2c_bridge.s.
.equ LOW, 60                  ; SCL low time given to side B, in cycles: 60 for 400 kHz, 200 for 100 kHz
.equ SCL_A, 0
.equ SDA_A, 1
.equ SCL_B, 4
.equ SDA_B, 5
        set     SCL_A, 1
        set     SCL_B, 1
        mode    SCL_A, eng
        mode    SCL_B, eng
        mode    SDA_A, odb
        mode    SDA_B, odb
top:    wait    SCL_A, lo
        set     SCL_B, 0
        set     SCL_A, 0      ; hold the controller off until B is ready
        delay   LOW
        set     SCL_B, 1
        wait    SCL_B, hi     ; the target may stretch here for as long as it likes
        set     SCL_A, 1
        wait    SCL_A, hi
        jmp     top
