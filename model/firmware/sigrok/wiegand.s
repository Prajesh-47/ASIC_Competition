; Wiegand 26-bit reader output: 50 us low pulses on D0 or D1. Host: facility code in the top byte, then the card
; number. The even parity of the first 12 bits and the odd parity of the last 12 are worked out here.
.equ GAP, 50000               ; 1 ms between pulses
.equ PW, 2500
.equ D0, 4
.equ D1, 5
        set     D0, 1
        mode    D0, eng
        set     D1, 1
        mode    D1, eng
        msb     1
        ldi     r3, GAP
        tset    r3
top:    pullw   16
        tphase  period        ; whole first symbol, however long the wait was
        mov     r0, sr
        pullw   16
        mov     r1, sr        ; parity of facility and the card's top 4 bits
        mov     r2, r1
        ldi     r3, 0xF000
        and     r2, r3
        xor     r2, r0
        call    parity
        mov     r3, r2
        call    pulse
        mov     sr, r0
        bci     8
        call    bits
        mov     sr, r1
        bci     16
        call    bits
        mov     r2, r1
        ldi     r3, 0x0FFF
        and     r2, r3
        call    parity
        ldi     r3, 1
        xor     r3, r2
        call    pulse
        ldi     r2, 8
gap:    nop.t
        djnz    r2, gap
        jmp     top
; R2 = parity of R2. Uses R3 and SR
parity: mov     sr, r2
        bci     16
        ldi     r2, 0
pb:     tstb
        out     15
        jmp     nz, p0
        ldi     r3, 1
        xor     r2, r3
p0:     jmp     bcn, pb
        ret
bits:   tstb
        out     15
        jmp     z, b1
        set.t   D0, 0
        delay   PW
        set     D0, 1
        jmp     bcn, bits
        ret
b1:     set.t   D1, 0
        delay   PW
        set     D1, 1
        jmp     bcn, bits
        ret
pulse:  cmpi    r3, 1
        jmp     z, b2
        set.t   D0, 0
        delay   PW
        set     D0, 1
        ret
b2:     set.t   D1, 0
        delay   PW
        set     D1, 1
        ret
