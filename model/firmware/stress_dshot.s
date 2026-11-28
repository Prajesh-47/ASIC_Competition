; Bidirectional DShot master (flight controller side). Stress trial (lab/explore/stress-pool.md). One context.
; One line, idle high. A command frame is 16 bits MSB first: 11-bit throttle, telemetry bit, and the
; complement of the XOR of the three nibbles above it. Each bit starts with a fall; the line comes back up
; after T0 (a 0) or T1 (a 1). The ESC answers about 30 us later on the same line, at 5/4 of the bit rate:
; 21 bits, a 0 start bit then a change for every 1 of four 5-bit GCR groups, which decode to 12 bits of
; eRPM period and a 4-bit check (the XOR of all four nibbles is 0xF).
;
; Host: a word with the 12 bits above the check (throttle << 1 | telemetry). Back: a status, then the
; ESC's 16 bits: 0xA000 good, 0xC000 check failed, 0xE001 no reply within TMO, 0xE002 a 5-bit group that
; isn't GCR.
.equ BIT, 83                ; DShot600: 1.67 us
.equ T0, 31                 ; 625 ns low for a 0
.equ T1, 62                 ; 1250 ns low for a 1
.equ RB, 67                 ; reply bit, 5/4 of the rate: 1.33 us
.equ TMO, 5000              ; reply wait, in WAIT slots: 100 us
.equ L, 0
        jmp     start

; GCR decode, indexed by the line coder's output (NRZI receive gives 1 for no change, the complement)
GT:     .word 0x10, 0x0c, 0x04, 0x10, 0x01, 0x08, 0x00, 0x10, 0x07, 0x06, 0x05, 0x10, 0x03, 0x02, 0x10, 0x10
        .word 0x0f, 0x0e, 0x0d, 0x10, 0x0b, 0x0a, 0x09, 0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x10

start:  set     L, 1
        mode    L, eng
        msb     1
        tsrc    L, off        ; L is the line clock recovery follows
cmd:    pullw   0
        mov     r0, sr        ; the 12 bits
        mov     r1, sr
        mov     r2, sr
        call    fold          ; r1 = r1 ^ r2 >> 4 ^ r2 >> 8 ^ r2 >> 12
        bci     15
        and     r1, bc
        mov     r2, bc
        xor     r1, r2        ; complemented: bidirectional DShot
        shl     r0
        shl     r0
        shl     r0
        shl     r0
        xor     r0, r1
        mov     sr, r0
        set     L, 1
        mode    L, eng
        tset    BIT           ; a fresh phase, so the first bit is whole
        bci     16
bit:    set.t   L, 0
        tstb
        jmp     z, b1
        delay   T0-3
        set     L, 1
        out     15            ; next bit, BC - 1
        jmp     bcn, bit
        jmp     rel
b1:     delay   T1-3
        set     L, 1
        out     15
        jmp     bcn, bit
rel:    mode.t  L, hiz        ; at the end of the last bit: let the ESC have the line
        cmpu    r0, 0         ; F = 0
        ldi     r0, TMO
        mov     to, r0
        wait    L, fall       ; the reply's start bit
        jmp     f, none
        tset    RB
        tphase  threehalf     ; first sample mid-way through the first data bit
        code    nrzi, lvl 0, sync
        ldi     r0, 0         ; set if a group isn't GCR
        ldi     r1, 0
        ldi     r3, 4
grp:    sri     0
        bci     5
g5:     inb.t   L, g5
        mov     r2, sr
        add     r2, GT
        ldp     r2, r2
        cmpu    r2, 16
        jmp     f, okg
        ldi     r0, 1
        ldi     r2, 0
okg:    shl     r1
        shl     r1
        shl     r1
        shl     r1
        xor     r1, r2
        djnz    r3, grp
        code    off
        mov     to, r0        ; TO is free now: keep the GCR flag there
        mov     r2, r1
        mov     r0, r1        ; keep the reply
        call    fold
        bci     15
        and     r1, bc
        cmpi    r1, 15
        jmp     nz, bad
        mov     r1, to
        cmpi    r1, 0
        jmp     nz, nogcr
        ldi     r2, 0xA000
        jmp     report
bad:    mov     r1, to
        cmpi    r1, 0
        jmp     nz, nogcr     ; a bad group explains a bad check
        ldi     r2, 0xC000
        jmp     report
nogcr:  ldi     r2, 0xE002
        jmp     report
none:   ldi     r2, 0xE001
        ldi     r0, 0
report: mov     sr, r2
        push
        mov     sr, r0
        push
        ldi     r0, 0
        mov     to, r0
        jmp     cmd

; r1 ^= r2 >> 4, r2 >> 8 and r2 >> 12. Uses r2
fold:   shr     r2
        shr     r2
        shr     r2
        shr     r2
        xor     r1, r2
        shr     r2
        shr     r2
        shr     r2
        shr     r2
        xor     r1, r2
        shr     r2
        shr     r2
        shr     r2
        shr     r2
        xor     r1, r2
        ret
