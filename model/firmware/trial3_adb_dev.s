; Trial 3, ADB device role: a keyboard (address 2, handler 1) and a mouse (address 3, handler 1) on one
; open-drain line, one context each, running the same code. lab/trial3/adb.md.
;
; Host setup: line L open-drain (register 1), two contexts (or more, -D NCTX=n), context 1 at mouse_init.
; Routing: context 0 (keyboard) pulls the host FIFO and pushes to link 0; context 1 (mouse) pulls link 0.
; Host words, one per event:
;   bit 7 = 0: a key, code in bits 15-8 (bit 15 = key up). The keyboard reports it as R0 = code, FF
;   bit 7 = 1: a mouse report, the R0 word as sent: bit 15 button up, 14-8 Y, 7 = 1, 6-0 X
; A device takes a word at an attention only while its R0 is empty, so events are delivered in order.
;
; Per context: r0 = pending R0 (0 = none), r2 = register 2, r3 = register 3 plus two private bits that
; Talk R3 masks off: bit 15 = which device (1 = mouse), bit 12 = collided since the last complete packet.
; r1, TO and SR are scratch. Edges are timed with TSRC both + TCAP, so cells of any length decode by
; comparing each cell's low time with its high time.
.equ L, 0
.equ US, 50
.equ ATT_MIN, 400 * US      ; cycles: shorter lows are someone's bits or an SRQ
.equ LONG, 200 * US         ; a low this long inside a frame is the next attention, or a reset
.ctx1 mouse_init

kbd_init:
        ldi     r3, 0x6201      ; exceptional event unused (1), SRQ enabled, address 2, handler 1
        jmp     common
mouse_init:
        ldi     r3, 0xE301      ; bit 15: the mouse
common:
        set     L, 1
        mode    L, eng
        msb     1
        ldi     r0, 0
        ldi     r2, 0xFFFF
        jmp     idle

; command dispatch on the low nibble, for a command addressed to this device. Kept below address 256
table:  jmp     idle            ; 0 SendReset: handled before
        jmp     flush           ; 1 Flush
        jmp     idle            ; 2, 3 reserved
        jmp     idle
        jmp     idle            ; 4-7 reserved
        jmp     idle
        jmp     idle
        jmp     idle
        jmp     lis_x           ; 8-11 Listen R0-R3
        jmp     lis_x
        jmp     lis_2
        jmp     lis_3
        jmp     tk_0            ; 12-15 Talk R0-R3
        jmp     idle
        jmp     tk_2
        jmp     tk_3

idle:   tsrc    L, both
wait_e: tcap.t  r1              ; the next edge, and the time since the one before
        probe   L
        jmp     lo, wait_e
classify:                       ; r1 = the low that just ended
        cmpu    r1, 0xFFFF      ; saturated: 1.31 ms or more, a global reset
        jmp     z, greset
        cmpu    r1, ATT_MIN
        jmp     f, wait_e
; attention: while the sync runs, take one event if R0 is free
        cmpui   r0, 0
        jmp     nz, in_done
        pull
        jmp     nf, in_got
        delay   20              ; again, after the keyboard has passed a mouse word on
        pull
        jmp     f, in_done
in_got: ldi     r1, 0x80
        and     r1, sr
        jmp     z, in_kbd
        cmpu    r3, 0x8000      ; F: this is the keyboard, so pass the mouse's word on
        jmp     f, in_fwd
        mov     r0, sr
        jmp     in_done
in_kbd: cmpu    r3, 0x8000
        jmp     nf, in_done
        mov     r0, sr
        ldi     r1, 0xFF00
        and     r0, r1
        add     r0, 255
        jmp     in_done
in_fwd: push
in_done:
        tcap.t  r1              ; the sync ends: the first cell starts
        bci     8
        call    rxbits
; at the stop bit's falling edge; SR's low byte is the command
        ldi     r1, 15
        and     r1, sr
        jmp     z, greset       ; SendReset, to every address
        ldi     r1, 0x0F00
        mov     to, r1
        mov     r1, sr
        shl     r1, 4
        xor     r1, r3
        and     r1, to          ; Z: the address is ours
        jmp     z, mine
        cmpui   r0, 0           ; another device's command: SRQ if we have data and may ask
        jmp     z, idle
        ldi     r1, 0x2000
        and     r1, r3
        jmp     z, idle
        set     L, 0            ; hold the stop bit low to 300 us from its start
        delay   (300 * US) // NCTX - 30
        set     L, 1
        jmp     idle
mine:   ldi     r1, 15
        and     r1, sr
        add     r1, table
        jmpr    r1

flush:  ldi     r0, 0
        jmp     idle

lis_x:  call    rxdata          ; Listen R0, R1: taken and dropped
        jmp     idle
lis_2:  call    rxdata          ; Listen R2: the LED bits 2-0
        ldi     r1, 7
        and     r1, sr
        mov     to, r1
        ldi     r1, 0xFFF8
        and     r2, r1
        add     r2, to
        jmp     idle
lis_3:  call    rxdata
        ldi     r1, 0xFF
        and     r1, sr          ; the handler field; Z: $00
        jmp     z, h00
        cmpui   r1, 0xFE
        jmp     z, hfe
        cmpui   r1, 1
        jmp     z, hset
        cmpui   r1, 2
        jmp     z, hset
        cmpu    r3, 0x8000      ; the keyboard also speaks handler 3
        jmp     nf, idle
        cmpui   r1, 3
        jmp     z, hset
        jmp     idle            ; $FD, $FF and handlers we don't speak: ignored
hset:   mov     to, r1
        ldi     r1, 0xFF00
        and     r3, r1
        add     r3, to
        jmp     idle
hfe:    ldi     r1, 0x1000      ; move only without a collision since the last complete packet
        and     r1, r3
        jmp     nz, idle
        ldi     r1, 0x0F00
        and     r1, sr
        mov     to, r1
        ldi     r1, 0xF0FF
        and     r3, r1
        add     r3, to
        jmp     idle
h00:    ldi     r1, 0x2F00      ; address and SRQ enable
        and     r1, sr
        mov     to, r1
        ldi     r1, 0xD0FF
        and     r3, r1
        add     r3, to
        jmp     idle

tk_0:   cmpui   r0, 0           ; no new data: no answer, the host times out
        jmp     z, idle
        mov     sr, r0
        call    talkw
        ldi     r0, 0
        jmp     idle
tk_2:   cmpu    r3, 0x8000      ; the keyboard's modifiers and LEDs; the mouse has no R2
        jmp     nf, idle
        mov     sr, r2
        call    talkw
        jmp     idle
tk_3:   rand    r1              ; register 3 with a random address field, private bits cleared
        mov     to, r1
        ldi     r1, 0x0F00
        and     r1, to
        mov     to, r1
        ldi     r1, 0x60FF
        and     r1, r3
        add     r1, to
        mov     sr, r1
        call    talkw
        jmp     idle

greset: cmpu    r3, 0x8000
        jmp     f, kbd_init
        jmp     mouse_init

; Receive BC cells from a falling edge: each bit is 1 when its low part is shorter than its high part.
; Returns at the falling edge after the last cell. A long low aborts to classify.
rxbits: tcap.t  r1              ; rise: the low part
        cmpu    r1, LONG
        jmp     nf, classify
        mov     to, r1
        tcap.t  r1              ; fall: the high part ends, the next cell starts
        in      L               ; SR <<= 1 (the line is low now), BC -= 1
        cmpu    to, r1          ; F: low < high, a 1
        jmp     nf, rx0
        mov     r1, sr
        add     r1, 1
        mov     sr, r1
rx0:    jmp     bcn, rxbits
        ret

; Listen data: the stop bit ends, the host's start bit falls, then start bit and 16 bits
rxdata: tcap.t  r1
        tcap.t  r1
        bci     17
        jmp     rxbits

; Talk: Tlt after the stop bit, a start bit, SR's 16 bits MSB first, a stop bit. Wherever the device lets
; the line go high it checks that it is high; if not, another device is talking: stop at once.
talkw:  tcap.t  r1              ; the stop bit's rise
        delay   (200 * US) // NCTX - 3
        probe   L
        jmp     lo, collide     ; already busy: someone answered first
        set     L, 0            ; start bit, a 1
        delay   (35 * US) // NCTX - 1
        set     L, 1
        delay   (15 * US) // NCTX - 1
        probe   L
        jmp     lo, collide
        delay   (32 * US) // NCTX - 2
        probe   L
        jmp     lo, collide
        delay   (18 * US) // NCTX - 3
        bci     16
txb:    set     L, 0
        tstb                    ; Z: the next bit is a 1
        jmp     z, tx1
        delay   (65 * US) // NCTX - 3
        set     L, 1
        delay   (17 * US) // NCTX - 1
        probe   L
        jmp     lo, collide
        in      L               ; shift SR, BC -= 1
        delay   (18 * US) // NCTX - 4
        jmp     bcn, txb
        jmp     txstop
tx1:    delay   (35 * US) // NCTX - 3
        set     L, 1
        delay   (15 * US) // NCTX - 1
        probe   L
        jmp     lo, collide
        delay   (32 * US) // NCTX - 2
        probe   L
        jmp     lo, collide
        in      L
        delay   (18 * US) // NCTX - 4
        jmp     bcn, txb
txstop: set     L, 0            ; stop bit, a 0
        delay   (65 * US) // NCTX - 1
        set     L, 1
        ldi     r1, 0xEFFF      ; a complete packet: clear the collision mark
        and     r3, r1
        ret
collide:
        set     L, 1
        ldi     r1, 0x1000
        and     r1, r3
        jmp     nz, idle
        ldi     r1, 0x1000
        add     r3, r1
        jmp     idle
