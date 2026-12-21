; CAN man-in-the-middle. The wire between one node and the rest of the bus is cut, and SPLICE joins the ends: the
; node is on A, the bus on B. Frames go from A to B, and in frames with ID TARGET the first data byte becomes FORGED.
; The CRC and the stuff bits are made again on the way, so the bus gets a valid frame. 250 kbit/s.
;
; Cut-through: B starts two words (32 bits) after A, long before A's frame has ended. A's CRC is known before B has
; to send one. If A's frame turns out bad, B gets an error flag (seven dominant bits) in place of the CRC, so a
; broken frame can't come out looking good. The node gets its ACK from SPLICE.
;
; Context 0 is can_rx.s on line A. Its words go through link 0 to context 1, the sender.
; Host: register 0 = 1, 4/5 = edit, 20 = 0x04 (context 1 pulls link 0), 21 = 0x01 (context 0 pushes to it), and
; register 1 = 0x01 (A is open-drain).
; Limits: one direction, standard data frames, DLC 8 or less. B doesn't arbitrate, so nothing else may be sending
; there, and the node must leave the usual gap between frames.
.equ BIT, 200
.equ A, 0
.equ B, 4
.equ TARGET, 0x123
.equ FORGED, 0x55
.ctx1 edit

        msb     1
        set     A, 1
        mode    A, eng
        tset    BIT
idle:   ldi     r2, 10        ; a new frame needs 10 recessive bits first
i1:     probe.t A
        jmp     hi, i2
        jmp     idle
i2:     djnz    r2, i1
        ldi     r1, 0
        mov     to, r1        ; no timeout
        wait    A, fall       ; start of frame: hard sync
        tphase  half
        ldi     r1, BIT/2/NCTX ; the timeout counts slots, not cycles
        mov     to, r1
        ldi     r0, 0
        ldi     r3, 0x81      ; the bus was recessive
        ldi     r2, 19        ; SOF, ID, RTR, IDE, r0, DLC
        bci     16
f1:     call    bit
        cmpi    r2, 0
        jmp     nz, f1
        mov     r2, sr        ; DLC is in the low 4 bits
        ldi     r1, 15
        and     r2, r1
        shl     r2
        shl     r2
        shl     r2
        add     r2, 15        ; data, then CRC
f2:     call    bit
        cmpi    r2, 0
        jmp     nz, f2
        cmpi    r0, 0         ; the CRC of data plus its own CRC is 0
        jmp     nz, badcrc
        nop.t                 ; middle of the CRC delimiter
        tphase  half
        set.t   A, 0          ; drive the ACK slot
        nop.t
        set     A, 1
        call    flush
        sri     0
        push
        jmp     idle
badcrc: call    flush
        sri     1
        push
        jmp     idle
err:    call    flush
        sri     2
        push
        jmp     idle

flush:  in      A             ; fill the word in progress, then send it
        jmp     bcn, flush
        push
        ret

; One bit on the wire. Stuff bits are checked and dropped, and everything else goes to the CRC and SR.
bit:    probe.t A
        ldi     r1, 0x80
        jmp     z, one
        cmpi    r3, 0x85      ; five ones, then this 0: stuff bit
        jmp     z, st0
        cmpi    r3, 5         ; a sixth 0
        jmp     z, err
        and     r1, r3
        jmp     nz, new0
        add     r3, 1
        jmp     crc0
new0:   ldi     r3, 1
crc0:   shl     r0            ; CRC feedback is its top bit XOR this bit
        jmp     nf, keep
        ldi     r1, 0x8B32
        xor     r0, r1
        jmp     keep
st0:    ldi     r3, 1
        jmp     sync
one:    cmpi    r3, 5         ; five zeros, then this 1: stuff bit
        jmp     z, st1
        cmpi    r3, 0x85      ; a sixth 1
        jmp     z, err
        and     r1, r3
        jmp     z, new1
        add     r3, 1
        jmp     crc1
new1:   ldi     r3, 0x81
crc1:   shl     r0
        jmp     f, keep
        ldi     r1, 0x8B32
        xor     r0, r1
        jmp     keep
st1:    ldi     r3, 0x81
        jmp     sync
keep:   in      A
        jmp     bcn, cnt
        push
        bci     16
cnt:    djnz    r2, sync
sync:   ldi     r1, 0
        shr     r1            ; clear F, so it shows only a timeout
        wait    A, fall
        jmp     f, done
        tphase  half
done:   ret

; ---------------------------------------------------------------- context 1: the sender on B
; r0 CRC. r1 data bits left. r2 the second word, r3 the first
edit:   msb     1
        set     B, 1
        mode    B, eng
        tset    BIT
        ldi     r1, 0x8B32
        poly    r1
next:   pullw   16            ; SOF, ID, RTR, IDE, r0, and the top bit of DLC
        mov     r3, sr
        pullw   16            ; the rest of DLC, then data from bit 12 down
        mov     r2, sr
        mov     r1, low       ; DLC * 8 from its low three bits: they're at the top of the word
        shr     r1, 2
        ldi     r0, 0x38
        and     r1, r0
        ldi     r0, 1
        and     r0, r3
        jmp     z, short
        add     r1, 64
short:  add     r1, 3         ; with the 3 DLC bits in this word
        mov     sr, r3        ; is it ours? Compare all but the DLC bit
        ldi     r0, 0xFFFE
        and     r0, sr
        cmpu    r0, TARGET << 4
        jmp     nz, go
        ldi     r0, 0xE01F    ; swap the first data byte
        and     r2, r0
        ldi     r0, FORGED << 5
        add     r2, r0
go:     ldi     r0, 0
        bci     16
        code    equal 5       ; the line coder adds the stuff bits
        tphase  period
w0:     out.t   B
        crc     r0, msb
        jmp     bcn, w0
        mov     sr, r2
        bci     16
w1:     out.t   B
        crc     r0, msb
        djnz    r1, more
        pull                  ; what came after the data: A's own CRC
        jmp     f, bad
        pull                  ; and its verdict, 0 for a good frame
        jmp     f, bad
        mov     r1, sr
        cmpi    r1, 0
        jmp     nz, bad
        mov     sr, r0
        bci     15
c:      outb.t  B, c
        sri     0x80, 8       ; the CRC delimiter goes through the coder: a stuff bit may still be due
        bci     1
d:      outb.t  B, d
        code    off
        set     B, 1
gap:    ldi     r1, 11        ; ACK, its delimiter, end of frame, and part of the pause
g1:     nop.t
        djnz    r1, g1
        jmp     next
more:   jmp     bcn, w1
        pull
        bci     16
        jmp     nf, w1        ; nothing there: A's frame broke off
bad:    code    off
        set.t   B, 0
        ldi     r1, 6
b1:     nop.t
        djnz    r1, b1
        set.t   B, 1
drain:  pull
        jmp     nf, drain
        jmp     gap
