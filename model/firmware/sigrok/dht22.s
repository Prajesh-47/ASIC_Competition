; DHT22 / AM2302 temperature sensor emulator: waits for a host's start pulse, then answers with humidity,
; temperature and a checksum worked out here. Host: humidity x 10, temperature x 10. The line is open-drain.
.equ D, 4                     ; host setup: register 1 = 0x10 (line 4 open-drain)
.equ US, 50
        set     D, 1
        mode    D, eng
        msb     1
top:    pullw   16
        mov     r0, sr
        pullw   16
        mov     r1, sr
        mov     r2, r0        ; checksum: the four bytes added
        add     r2, low       ; temperature's high byte (SR >> 8)
        add     r2, r1
        mov     sr, r0
        add     r2, low
        shl     r2, 8
        wait    D, fall
        delay   800*US        ; a start pulse is at least 0.8 ms
        wait    D, hi
        delay   30*US
        set     D, 0
        delay   80*US
        set     D, 1
        delay   80*US
        mov     sr, r0
        bci     16
        call    bits
        mov     sr, r1
        bci     16
        call    bits
        mov     sr, r2
        bci     8
        call    bits
        set     D, 0
        delay   50*US
        set     D, 1
        jmp     top
bits:   set     D, 0
        delay   50*US
        tstb
        out     15
        set     D, 1
        jmp     z, long
        delay   26*US
        jmp     bcn, bits
        ret
long:   delay   70*US
        jmp     bcn, bits
        ret
