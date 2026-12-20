; EM4100 RFID tag data, Manchester at 16 carrier clocks a bit. Host: the 40-bit ID as 16, 16 and 8 bits (in the
; top byte). On this pin a 1 is low, then high, which sigrok calls active-low. Row and column parity are worked out here.
.equ HALF, 3200               ; 8 clocks of 125 kHz
.equ L, 4
        set     L, 0
        mode    L, eng
        msb     1
        tset    HALF
top:    sri     0xFF, 8       ; nine 1s
        bci     8
        code    man
hd:     outb.t  L, hd
        ldi     r0, 0xFFFF
        mov     sr, r0
        out.t   L
        ldi     r0, 0         ; all words XORed, for the column parity
        ldi     r1, 10        ; rows
word:   pullw   16
        mov     r3, sr
        xor     r0, r3
row:    ldi     r2, 0         ; row parity, in bit 15
        bci     4
nib:    tstb
        jmp     nz, zero
        ldi     r3, 0x8000
        xor     r2, r3
zero:   out.t   L
        jmp     bcn, nib
        mov     r3, sr
        mov     sr, r2
        out.t   L
        mov     sr, r3
        djnz    r1, chk
        mov     sr, r0        ; fold four nibbles into the top one, then four bits and a stop 0
        mov     r1, sr
        shl     r1, 8
        xor     r0, r1
        mov     r1, r0
        shl     r1, 4
        xor     r0, r1
        ldi     r1, 0xF000
        and     r0, r1
        mov     sr, r0
        bci     5
col:    outb.t  L, col
        jmp     top
chk:    cmpi    r1, 6         ; a new word after every four rows
        jmp     z, word
        cmpi    r1, 2
        jmp     z, word
        jmp     row
