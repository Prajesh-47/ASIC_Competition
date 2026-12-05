; UART man-in-the-middle: chip A (a sensor, line 0) talks to chip B (line 4) through SPLICE, which
; replaces the reading in every frame and repairs the checksum, so B accepts the forgery.
;
; The sensor's frame is 4 bytes, 8N1: HDR (0xAA), a sequence number, the reading, and a check byte that is
; the XOR of the other three. Everything is passed on unchanged except the reading, which becomes FORGED,
; and the check byte, which is XORed with (reading ^ FORGED) so it still matches.
;
; Store and forward through a link, two contexts (host register 0 = 1):
;   context 0: UART receive on line 0, PUSH to link 0          (register 21 bits 1:0 = 1)
;   context 1: PULLW from link 0, edit, UART transmit on line 4 (register 20 bits 3:2 = 1)
; B sees each byte about one frame after A sent it. The host isn't involved once START is given.
.equ BIT, 434                 ; 115200 baud at 50 MHz
.equ RX, 0
.equ TX, 4
.equ HDR, 0xAA
.equ FORGED, 0x55
        tset    BIT
top:    wait    RX, fall
        tphase  threehalf     ; first sample is the middle of data bit 0
        bci     8
rx:     inb.t   RX, rx
        push                  ; to link 0: the byte is in the top 8 bits
        jmp     top

edit:   set     TX, 1
        mode    TX, eng
        tset    BIT
hunt:   call    get           ; pass bytes on until a header, so a frame cut at START is skipped
        call    send
        cmpi    r0, HDR
        jmp     nz, hunt
frame:  call    get           ; sequence number: unchanged
        call    send
        call    get           ; the reading
        mov     r2, r0
        ldi     r0, FORGED
        xor     r2, r0        ; r2 = reading ^ FORGED, what the check byte must absorb
        call    send
        call    get           ; the check byte, repaired
        xor     r0, r2
        call    send
        call    get           ; the next frame's header, if it is one
        call    send
        cmpi    r0, HDR
        jmp     z, frame
        jmp     hunt

get:    pullw   8             ; from link 0
        mov     r0, low       ; SR >> 8: the byte
        ret

send:   mov     sr, r0
        bci     8
        set     TX, 0         ; start bit now, and the bit clock from here
        tphase  period
sbit:   outb.t  TX, sbit
        set.t   TX, 1         ; stop bit
        nop.t                 ; a whole stop bit before the next start
        ret
.ctx1 edit
