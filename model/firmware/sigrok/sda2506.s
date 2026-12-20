; Siemens SDA 2506 EEPROM controller, write. Host: address << 8 | data. Sixteen bits LSB first (data, address,
; control bit 1) while CE is high, then CE low with data low starts the write.
.equ HALF, 500                ; 50 kHz
.equ CK, 4
.equ D, 5
.equ CE, 6
        set     CK, 0
        mode    CK, eng
        set     D, 0
        mode    D, eng
        set     CE, 1
        mode    CE, eng
        side    CK
        tset    HALF
top:    pullw   16
        tphase  period        ; restart the bit timer, which ran on during the wait
        mov     r0, sr
        ldi     r1, 0x8000
        add     r0, r1
        mov     sr, r0
        bci     16
bit:    out.t   D side=0
        nop.t   side=1
        jmp     bcn, bit
        set.t   D, 0 side=0
        set.t   CE, 0
        ldi     r0, 20
hold:   nop.t
        djnz    r0, hold
        set.t   CE, 1
        jmp     top
