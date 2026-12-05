; A UART-to-I2C bridge with no host in the path: every byte received on line 0 becomes an I2C write of
; that byte to the target at ADDR, on lines 4 (SCL) and 5 (SDA). Two contexts (host register 0 = 1):
;   context 0: UART receive on line 0, PUSH to link 0              (register 21 bits 1:0 = 1)
;   context 1: I2C controller, PULLW from link 0                    (register 20 bits 3:2 = 1)
; The link holds 4 words, so a burst of UART bytes waits there while the slower I2C writes go out
; (115200 baud is 87 us a byte; a 100 kHz I2C write of address and data is about 200 us).
; If the target doesn't ACK, context 1 pushes the byte (in its top 8 bits) to the host, which is
; context 1's PUSH route (register 21 bits 3:2 = 0), and ends that write with a STOP.
; SCL and SDA must be open drain: host register 1 bits 4 and 5.
.equ BIT, 434                 ; 115200 baud at 50 MHz
.equ Q, 125                   ; a quarter of a 100 kHz clock
.equ ADDR, 0x20               ; 7-bit target address
.equ RX, 0
.equ SCL, 4
.equ SDA, 5
        tset    BIT
top:    wait    RX, fall
        tphase  threehalf     ; first sample is the middle of data bit 0
        bci     8
rx:     inb.t   RX, rx
        push                  ; to link 0: the byte is in the top 8 bits
        jmp     top

i2c:    set     SCL, 1        ; released: the pull-up holds both lines high
        set     SDA, 1
        mode    SCL, eng
        mode    SDA, eng
        msb     1
        tset    Q
next:   pullw   8             ; a byte from the UART, in the top 8 bits of SR
        mov     r1, sr
        sri     ADDR * 2, 8   ; address and write bit, in the top 8 bits
        set.t   SDA, 0        ; START
        set.t   SCL, 0
        call    byte
        jmp     z, nack       ; SDA high in the ACK clock: nobody answered
        mov     sr, r1
        call    byte
        jmp     z, nack
stop:   set.t   SDA, 0
        set.t   SCL, 1
        set.t   SDA, 1
        jmp     next
nack:   mov     sr, r1
        push                  ; tell the host which byte wasn't taken
        jmp     stop

byte:   bci     8             ; 8 bits from SR, MSB first, then the ACK clock
bit:    out.t   SDA
        set.t   SCL, 1
        nop.t
        set.t   SCL, 0
        jmp     bcn, bit
        set.t   SDA, 1        ; release SDA for the target's ACK
        set.t   SCL, 1
        probe.t SDA           ; Z: the line is high, a NACK
        set.t   SCL, 0
        ret
.ctx1 i2c
