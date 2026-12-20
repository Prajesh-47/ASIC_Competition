; SEGA Maple bus (Dreamcast controller port) transmitter. The two wires take turns: one carries the bit while the
; other falls to clock it. Host: how many bytes follow, then the bytes in wire order: number of 32-bit data words,
; sender, recipient, command, data. The XOR checksum is worked out here.
.equ Q, 12                    ; a quarter of a two-bit cell, 240 ns
.equ A, 4
.equ B, 5
        set     A, 1
        mode    A, eng
        set     B, 1
        mode    B, eng
        msb     1
        tset    Q
top:    pullw   16            ; bytes to send
        tphase  period        ; restart the bit timer, which ran on during the wait
        mov     r0, sr
        ldi     r1, 0         ; checksum
        set.t   A, 0          ; start pattern: four B pulses while A is low
        ldi     r2, 4
st:     set.t   B, 0
        set.t   B, 1
        djnz    r2, st
        set.t   A, 1
byte:   pullw   8
        mov     r2, sr
        xor     r1, r2
        call    send
        djnz    r0, byte
        mov     r2, r1
        call    send
        set.t   A, 1          ; end pattern: two A pulses while B is low
        set.t   B, 1
        set.t   B, 0
        set.t   A, 0
        set.t   A, 1
        set.t   A, 0
        set.t   A, 1
        set.t   B, 1
        delay   200
        jmp     top
send:   shl     r2, 8
        mov     sr, r2
        bci     8
bit:    set.t   A, 1          ; A clocks, B carries
        out     B
        set.t   A, 0
        set.t   B, 1          ; B clocks, A carries
        out     A
        set.t   B, 0
        jmp     bcn, bit
        ret
