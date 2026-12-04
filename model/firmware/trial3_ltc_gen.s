; SMPTE/EBU linear timecode (LTC) generator. Trial 3 (lab/trial3/ltc.md), Alternate 1. One context.
;
; The host pushes 5 words: the half-cell period in cycles (13021 for 24 frame/s, 12500 for 25, 10427 for
; 29.97, 10417 for 30), then frame words 0-3 of the first frame, bit k of the frame at bit k%16 of word
; k/16: the start time in BCD, the user bits, and the flags (bit 10 drop frame, 11 colour frame, the BGFs).
; From then on the generator counts by itself, frame after frame, with no further host help.
;
; The line coder sends each word with OUTB in biphase-mark (CODE bmc: a change at every cell's start and
; one mid-cell for a 1), LSB first, then the sync word 0011 1111 1111 1101 (bit 64 first). Between the
; last sync bit and the next frame's first tick it counts the time on: frame units and tens, wrapping at
; 24, 25 or 30; seconds; minutes; hours, wrapping at 24; with drop frame (word 0 bit 10) frames 00 and 01
; are skipped at each minute not divisible by 10. Then it sets the polarity-correction bit (bit 27, or bit 59
; at 25 frame/s) so the frame's 80 bits hold an even number of zeros.
;
; The rate family (24, 25 or 30-based) isn't kept in a register, since all four hold frame words: TCAP
; reads the interval between the last two ticks of the period timer, which is the half-cell period itself.
;
; r0, r1, r2 frame words 0-2, TO frame word 3, r3 scratch, SR the word being sent (scratch in between).
.equ TX, 4
.equ F30, 11500             ; half cells shorter than this: 29.97 or 30 frame/s
.equ F25, 12760             ; shorter than this: 25; longer: 24
        msb     0
        set     TX, 0
        mode    TX, eng
        pullw   0
        mov     r0, sr
        tset    r0            ; the half cell
        pullw   0
        mov     r0, sr
        pullw   0
        mov     r1, sr
        pullw   0
        mov     r2, sr
        pullw   0
        mov     to, sr
        code    bmc
        waitt                 ; two ticks, so TCAP reads the period
        waitt
        call    parity
frame:  mov     sr, r0
        bci     16
g0:     outb.t  TX, g0
        mov     sr, r1
        bci     16
g1:     outb.t  TX, g1
        mov     sr, r2
        bci     16
g2:     outb.t  TX, g2
        mov     sr, to
        bci     16
g3:     outb.t  TX, g3
        ldi     r3, 0xBFFC    ; the sync word, bit 64 lowest
        mov     sr, r3
        bci     16
gs:     outb.t  TX, gs

; The next frame, inside the half cell before its first tick.
        add     r0, 1         ; frame units
        sri     15            ; SR = 0x000F
        mov     r3, r0
        and     r3, sr
        cmpui   r3, 10
        jmp     nz, if1
        add     r0, 246       ; units 10 to 0, and a carry into the tens at bit 8
if1:    ldi     r3, 0x030F
        and     r3, r0        ; frame tens and units
        mov     sr, r3
        tcap    r3
        cmpu    r3, F30
        jmp     f, if30
        cmpu    r3, F25
        jmp     f, if25
        cmpu    sr, 0x0204
        jmp     z, fwrap
        jmp     next
if25:   cmpu    sr, 0x0205
        jmp     z, fwrap
        jmp     next
if30:   cmpu    sr, 0x0300
        jmp     nz, next
fwrap:  ldi     r3, 0xFCF0
        and     r0, r3        ; frame 00
        add     r1, 1         ; seconds
        sri     15
        mov     r3, r1
        and     r3, sr
        cmpui   r3, 10
        jmp     nz, is1
        add     r1, 246
is1:    sri     7, 8          ; SR = 0x0700, the tens
        mov     r3, r1
        and     r3, sr
        cmpu    r3, 0x0600
        jmp     nz, next
        ldi     r3, 0xF8F0
        and     r1, r3        ; second 00
        add     r2, 1         ; minutes
        sri     15
        mov     r3, r2
        and     r3, sr
        cmpui   r3, 10
        jmp     nz, im1
        add     r2, 246
im1:    sri     7, 8
        mov     r3, r2
        and     r3, sr
        cmpu    r3, 0x0600
        jmp     nz, idf
        ldi     r3, 0xF8F0
        and     r2, r3        ; minute 00
        mov     sr, r2        ; hours, in TO: r2 is borrowed
        mov     r3, to
        add     r3, 1
        ldi     r2, 15
        and     r2, r3
        cmpui   r2, 10
        jmp     nz, ih1
        add     r3, 246
ih1:    ldi     r2, 0x030F
        and     r2, r3
        cmpu    r2, 0x0204
        jmp     nz, ih2
        ldi     r2, 0xFCF0
        and     r3, r2        ; hour 00
ih2:    mov     to, r3
        mov     r2, sr
idf:    ldi     r3, 0x0400    ; a new minute. Drop frame?
        and     r3, r0
        jmp     z, next
        sri     15
        mov     r3, r2
        and     r3, sr        ; minute units: 0 means a tenth minute, which keeps its frames
        jmp     z, next
        add     r0, 2         ; frame 02
next:   call    parity
        jmp     frame

; The polarity-correction bit: cleared, then set if the data's ones are even (the sync has 13, so the
; frame's ones and zeros are then both even).
parity: mov     sr, r2        ; r2 is borrowed
        ldi     r2, 0xF7FF
        tcap    r3
        cmpu    r3, F30
        jmp     f, p27
        cmpu    r3, F25
        jmp     nf, p27
        mov     r3, to        ; 25 frame/s: bit 59, word 3's bit 11
        and     r3, r2
        mov     to, r3
        jmp     pcount
p27:    and     r1, r2        ; bit 27, word 1's bit 11
pcount: mov     r3, r0
        xor     r3, r1
        xor     r3, sr
        xor     r3, to
        ldi     r2, 0
pl:     shr     r3
        jmp     nf, ps
        add     r2, 1
ps:     cmpui   r3, 0
        jmp     nz, pl
        shr     r2            ; F: the ones are odd already
        jmp     f, pdone
        ldi     r2, 0x0800
        tcap    r3
        cmpu    r3, F30
        jmp     f, q27
        cmpu    r3, F25
        jmp     nf, q27
        mov     r3, to
        addr    r3, r2
        mov     to, r3
        jmp     pdone
q27:    addr    r1, r2
pdone:  mov     r2, sr
        ret
