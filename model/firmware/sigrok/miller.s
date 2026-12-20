; ISO 14443-A reader to card: modified Miller at 106 kbit/s, as carrier-on (1) with 2.5 us pauses (0).
; Host: one frame a word. Bit 15 set: a 7-bit short frame, as REQA is (0x8026); otherwise bits
; 0-7 are a byte and bit 8 its odd parity. Sent LSB first between a start 0 and an end 0.
.equ ETU, 472                 ; 128 / 13.56 MHz
.equ PAUSE, 125
.equ L, 4
        set     L, 1
        mode    L, eng
        tset    ETU
top:    pullw   16
        mov     r1, sr
        tphase  period        ; whole first symbol, however long the wait was
        bci     9
        shl     r1            ; F = bit 15
        jmp     nf, go
        bci     7
go:     ldi     r0, 0         ; the previous bit
        set.t   L, 0          ; start of communication
        delay   PAUSE
        set     L, 1
bit:    tstb
        out     15            ; shift only: line 15 doesn't exist
        jmp     z, one
        cmpi    r0, 1
        ldi     r0, 0
        waitt
        jmp     z, next       ; a 0 after a 1 has no pause
        set     L, 0
        delay   PAUSE
        set     L, 1
        jmp     next
one:    ldi     r0, 1
        waitt
        delay   ETU/2
        set     L, 0
        delay   PAUSE
        set     L, 1
next:   jmp     bcn, bit
        cmpi    r0, 1         ; the end 0 follows the same rule, then quiet
        waitt
        jmp     z, quiet
        set     L, 0
        delay   PAUSE
        set     L, 1
quiet:  ldi     r2, 8
gap:    nop.t
        djnz    r2, gap
        jmp     top
