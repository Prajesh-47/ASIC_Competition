; Microwire controller reading a 93C46 (16-bit words). Host: the 6-bit address. Pushes the word read.
.equ HALF, 50                 ; 500 kHz
.equ SK, 4
.equ CS, 5
.equ SI, 6
.equ SO, 7
        set     SK, 0
        mode    SK, eng
        set     CS, 0
        mode    CS, eng
        set     SI, 0
        mode    SI, eng
        msb     1
        side    SK
        tset    HALF
top:    pullw   16
        tphase  period        ; restart the bit timer, which ran on during the wait
        mov     r0, sr
        ldi     r1, 0x180     ; start bit 1, opcode 10 (read)
        add     r0, r1
        shl     r0, 7
        mov     sr, r0
        bci     9
        set.t   CS, 1
bit:    out.t   SI side=0
        nop.t   side=1
        jmp     bcn, bit
        set.t   SI, 0 side=0  ; the device puts a dummy 0 on SO here
        bci     16
rd:     nop.t   side=1
        nop.t   side=0        ; the device changes SO on SK rising, so read before the next one
        in      SO
        jmp     bcn, rd
        set.t   CS, 0
        push
        nop.t
        jmp     top
