; Qi wireless power, receiver to transmitter: 2 kbit/s biphase mark, 11-bit characters (start 0, LSB first, odd
; parity, stop 1), a preamble of 1s and an XOR checksum. Host: message length, header, then the message bytes.
.equ HALF, 12500              ; 250 us
.equ L, 4
        set     L, 0
        mode    L, eng
        ldi     r3, HALF
        tset    r3
top:    pullw   16
        tphase  period        ; whole first symbol, however long the wait was
        mov     r0, sr
        add     r0, 1         ; the header too
        ldi     r1, 0xFFFF
        mov     sr, r1
        bci     15            ; preamble, 11 to 25 bits
        code    bmc
pre:    outb.t  L, pre
        ldi     r1, 0         ; checksum
byte:   pullw   8
        mov     r2, sr
        xor     r1, r2
        call    send
        djnz    r0, byte
        mov     r2, r1
        call    send
        ldi     r2, 0         ; one more bit, for the edge that ends the stop bit
        mov     sr, r2
        bci     1
end:    outb.t  L, end
        code    off
        ldi     r2, 20
gap:    nop.t
        djnz    r2, gap
        jmp     top
; Send R2 as one character. R3 = the parity, folded from the byte
send:   mov     r3, r2
        shr     r3, 4
        xor     r3, r2
        mov     sr, r3
        shr     r3, 2
        xor     r3, sr
        mov     sr, r3
        shr     r3
        xor     r3, sr
        mov     sr, r3
        ldi     r3, 1
        and     r3, sr
        jmp     nz, odd
        ldi     r3, 0x200     ; even number of 1s: the odd parity bit is 1
        add     r2, r2
        add     r2, r3
        jmp     go
odd:    add     r2, r2
go:     ldi     r3, 0x400     ; stop bit
        add     r2, r3
        mov     sr, r2
        bci     11
ch:     outb.t  L, ch
        ret
