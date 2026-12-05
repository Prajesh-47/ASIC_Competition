; Trial 3, ADB host role, on one open-drain line. lab/trial3/adb.md.
;
; Host words in, replies out:
;   01cc      one transaction with command byte cc. A Listen (cc = aaaa10rr) takes its 16 data bits from the
;             next word. Replies: each byte a device sends as 01bb, then the status
;             A000 | (cc & 0C) << 8 | 80 if a device held the stop bit (SRQ) | 40 if the answer's last cell
;             wasn't a lone stop bit | the number of bytes
;   0200      global reset: 3.2 ms low, then 3 ms for the devices. Reply F002
;   0300      address resolution (TN HW01's walk): Talk R3 to 1-15, then for each used address 1-7, Listen R3
;             $FE to the highest free address from 14 down, Talk R3 there, until Talk R3 at the address gets
;             no answer; the last device moved goes back. Replies C0na for each move of a device from a to
;             n, C1an for the move back, then D000 and the bitmap of used addresses
;   04aa      autopoll: Talk R0 to the active address (aa's low nibble) over and over, replying as for 01;
;             after an SRQ, Talk R0 to every other used address in turn until one answers, which then
;             becomes the active device. Any host word stops it, and is dropped. Reply F004
; r3 = the bitmap of used addresses (from 0300), r2 = the walk's state: bit 15 quiet (no byte replies),
; bits 11-8 the last address moved to, 7-4 the address being tried, 3-0 the shared address.
.equ L, 0
.equ US, 50
.equ HSH, 1                 ; shifts that turn a cell in cycles into half a cell in slots: log2(2 NCTX)

        set     L, 1
        mode    L, eng
        msb     1
        ldi     r3, 0
        ldi     r2, 0
main:   pullw   0
        mov     r0, low         ; the word's high byte
        cmpui   r0, 1
        jmp     z, one
        cmpui   r0, 2
        jmp     z, greset
        cmpui   r0, 3
        jmp     z, walk
        cmpui   r0, 4
        jmp     z, poll
        jmp     main

one:    ldi     r1, 0xFF
        and     r1, sr          ; the command byte
        ldi     r0, 0x0C
        and     r0, r1
        cmpui   r0, 8
        jmp     nz, one_go
        pullw   0               ; Listen: its data
        mov     to, sr
one_go: call    setcmd
        call    xact
        mov     sr, r0
        push
        jmp     main

greset: set     L, 0            ; 4 x 800 us low
        ldi     r0, 4
gr_lo:  ldi     r1, (800 * US) // NCTX - 4
        dlyr    r1
        djnz    r0, gr_lo
        set     L, 1            ; 4 x 750 us for the devices
        ldi     r0, 4
gr_hi:  ldi     r1, (750 * US) // NCTX - 4
        dlyr    r1
        djnz    r0, gr_hi
        ldi     r1, 0xF002
        mov     sr, r1
        push
        jmp     main

; SR = r1 << 8 | r1, the command byte twice: the high copy is sent, the low one is what's left after
setcmd: mov     r0, r1
        shl     r0, 8
        add     r0, r1
        mov     sr, r0
        ret

; r1 = 1 << r1 (0-15), using r0
bitof:  mov     r0, r1
        ldi     r1, 1
        cmpui   r0, 0
        jmp     z, bo_end
bo_l:   shl     r1
        djnz    r0, bo_l
bo_end: ret

; ------------------------------------------------------------------ one transaction
; In: SR = command byte twice, TO = Listen data. Out: r0 = status. Uses r1, SR, BC, TO. Calls nothing.
xact:   set     L, 0            ; attention
        ldi     r1, (800 * US) // NCTX - 4
        dlyr    r1
        set     L, 1            ; sync
        delay   (65 * US) // NCTX - 2
        bci     8
xc:     set     L, 0
        delay   (35 * US) // NCTX - 1
        out     L               ; a 1 lets go here, a 0 stays low
        delay   (30 * US) // NCTX - 1
        set     L, 1
        delay   (35 * US) // NCTX - 2
        jmp     bcn, xc
        set     L, 0            ; stop bit
        delay   (65 * US) // NCTX - 1
        set     L, 1
        ldi     r0, 0x0C00      ; the status, with the command's code
        and     r0, sr
        ldi     r1, 0xA000
        add     r0, r1
        mov     sr, to          ; Listen data, if any
        delay   (20 * US) // NCTX
        probe   L               ; still low: a device is asking for service
        jmp     hi, x_nosrq
        add     r0, 0x80
        ldi     r1, (1000 * US) // NCTX
        mov     to, r1
        cmpu    r0, r0
        wait    L, hi
x_nosrq:
        cmpu    r0, 0xAC00
        jmp     nf, x_talk
        cmpu    r0, 0xA800
        jmp     nf, x_lis
        ret

x_lis:  delay   (180 * US) // NCTX  ; Tlt, then a start bit, 16 bits and a stop bit
        set     L, 0
        delay   (35 * US) // NCTX - 1
        set     L, 1
        delay   (65 * US) // NCTX - 3
        bci     16
xl:     set     L, 0
        delay   (35 * US) // NCTX - 1
        out     L
        delay   (30 * US) // NCTX - 1
        set     L, 1
        delay   (35 * US) // NCTX - 2
        jmp     bcn, xl
        set     L, 0
        delay   (65 * US) // NCTX - 1
        set     L, 1
        delay   (200 * US) // NCTX  ; the bus idles a Tlt before the next attention
        ret

; Talk: a start bit within 300 us, then each cell is sampled half the previous cell after its fall
x_talk: tsrc    L, fall
        ldi     r1, (300 * US) // NCTX
        mov     to, r1
        cmpu    r0, r0
        wait    L, fall
        jmp     f, x_end        ; no answer
        ldi     r1, (200 * US) // NCTX
        mov     to, r1
        wait    L, fall         ; the start bit's cell ends
        jmp     f, x_bad
        tcap    r1              ; its length, in cycles
x_byte: sri     1               ; a marker that ends up in bits 15-8 after 8 samples: 01bb
        bci     8
x_bit:  shr     r1, HSH
        dlyr    r1
        in      L               ; low half way through the cell: a 0
        ldi     r1, (100 * US) // NCTX
        mov     to, r1
        cmpu    r0, r0
        wait    L, fall
        jmp     f, x_last       ; no next cell: that one was the stop bit
        tcap    r1
        jmp     bcn, x_bit
        add     r0, 1           ; a byte
        cmpu    r2, 0x8000      ; F: not quiet
        jmp     nf, x_byte
        push
        jmp     x_byte
x_last: mov     r1, bc
        cmpui   r1, 7           ; one sample, the stop bit, in the byte after the last
        jmp     z, x_end
x_bad:  add     r0, 0x40
x_end:  ret

; ------------------------------------------------------------------ address resolution
walk:   ldi     r3, 0
        ldi     r2, 0x8001      ; quiet, address 1
w_scan: ldi     r1, 15
        and     r1, r2
        shl     r1, 4
        add     r1, 0x0F        ; Talk R3
        call    setcmd
        call    xact
        ldi     r1, 15
        and     r1, r0
        jmp     z, w_next
        ldi     r1, 15
        and     r1, r2
        call    bitof
        add     r3, r1
w_next: add     r2, 1
        ldi     r1, 15
        and     r1, r2
        jmp     nz, w_scan
        ldi     r2, 0x8001      ; now each used address 1-7
w_addr: ldi     r1, 15
        and     r1, r2
        call    bitof
        and     r1, r3
        jmp     z, w_done_a
w_move: ldi     r1, 0x8F0F      ; the next try starts at 14
        and     r2, r1
        add     r2, 0xE0
w_free: ldi     r1, 0xF0
        and     r1, r2
        shr     r1, 4
        call    bitof
        and     r1, r3
        jmp     z, w_found
        ldi     r1, 0x10
        sub     r2, r1
        ldi     r1, 0xF0
        and     r1, r2
        cmpui   r1, 0x80
        jmp     f, w_back       ; nothing free from 8 to 14
        jmp     w_free
w_found:
        ldi     r1, 0xF0        ; Listen R3 to the shared address: (20 | new) << 8 | FE
        and     r1, r2
        shl     r1, 4
        ldi     r0, 0x20FE
        add     r1, r0
        mov     to, r1
        ldi     r1, 15
        and     r1, r2
        shl     r1, 4
        add     r1, 0x0B
        call    setcmd
        call    xact
        ldi     r1, 0xF0        ; Talk R3 at the new address: did one move?
        and     r1, r2
        add     r1, 0x0F
        call    setcmd
        call    xact
        ldi     r1, 15
        and     r1, r0
        jmp     z, w_back
        ldi     r1, 0xF0
        and     r1, r2
        shr     r1, 4
        call    bitof
        add     r3, r1
        ldi     r1, 0xFF        ; report C0na
        and     r1, r2
        ldi     r0, 0xC000
        add     r1, r0
        mov     sr, r1
        push
        ldi     r1, 0x80FF      ; last = new
        and     r2, r1
        ldi     r1, 0xF0
        and     r1, r2
        shl     r1, 4
        add     r2, r1
        ldi     r1, 15          ; Talk R3 at the shared address: anyone left?
        and     r1, r2
        shl     r1, 4
        add     r1, 0x0F
        call    setcmd
        call    xact
        ldi     r1, 15
        and     r1, r0
        jmp     nz, w_move
w_back: ldi     r1, 0x0F00      ; move the last one back, if any
        and     r1, r2
        jmp     z, w_done_a
        ldi     r1, 15          ; Listen R3 to it: (20 | a) << 8 | FE
        and     r1, r2
        shl     r1, 8
        ldi     r0, 0x20FE
        add     r1, r0
        mov     to, r1
        ldi     r1, 0x0F00
        and     r1, r2
        shr     r1, 4
        add     r1, 0x0B
        call    setcmd
        call    xact
        mov     sr, r2          ; r1 = the last address: r2's bits 11-8
        mov     r1, low
        ldi     r0, 15
        and     r1, r0
        mov     to, r1          ; kept for the report
        call    bitof
        xor     r3, r1
        ldi     r1, 15          ; report C1an: from n back to a
        and     r1, r2
        shl     r1, 4
        add     r1, to
        ldi     r0, 0xC100
        add     r1, r0
        mov     sr, r1
        push
        ldi     r1, 0x800F
        and     r2, r1
w_done_a:
        add     r2, 1
        ldi     r1, 15
        and     r1, r2
        cmpui   r1, 8
        jmp     f, w_addr
        ldi     r2, 0
        ldi     r1, 0xD000
        mov     sr, r1
        push
        mov     sr, r3
        push
        jmp     main

; ------------------------------------------------------------------ autopoll with SRQ
poll:   ldi     r1, 15
        and     r1, sr
        mov     r2, r1          ; the active address
p_loop: pull
        jmp     nf, p_stop
        ldi     r1, 15
        and     r1, r2
        shl     r1, 4
        add     r1, 0x0C        ; Talk R0
        call    setcmd
        call    xact
        mov     sr, r0
        push
        ldi     r1, 0x80
        and     r1, r0
        jmp     z, p_loop
        ldi     r1, 0x0F        ; SRQ: try the others, from address 1
        and     r2, r1
        add     r2, 0x10
p_srq:  ldi     r1, 0xF0
        and     r1, r2
        shr     r1, 4
        call    bitof
        and     r1, r3
        jmp     z, p_nxt
        ldi     r1, 0xF0
        and     r1, r2
        shr     r1, 4
        ldi     r0, 15
        and     r0, r2
        cmpu    r0, r1
        jmp     z, p_nxt
        ldi     r1, 0xF0
        and     r1, r2
        add     r1, 0x0C
        call    setcmd
        call    xact
        mov     sr, r0
        push
        ldi     r1, 15
        and     r1, r0
        jmp     z, p_nxt
        ldi     r1, 0xF0        ; it answered: the new active device
        and     r1, r2
        shr     r1, 4
        mov     r2, r1
        jmp     p_loop
p_nxt:  add     r2, 0x10
        ldi     r1, 0xF0
        and     r1, r2
        jmp     nz, p_srq
        ldi     r1, 15
        and     r2, r1
        jmp     p_loop
p_stop: ldi     r1, 0xF004
        mov     sr, r1
        push
        jmp     main
