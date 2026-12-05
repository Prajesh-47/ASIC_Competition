; SMPTE/EBU linear timecode (LTC) reader. Trial 3 (lab/trial3/ltc.md), Alternate 1. Three contexts.
;
; Any speed from about 0.07x to past 10x, at 24, 25, 29.97 and 30 frame/s, forward or backward, with no
; rate set beforehand. The line coder's biphase receive (CODE bmc) and TCAP can't cover that range: TCAP
; saturates at 65,535 cycles (1.31 ms) and the period timer can't be set past that either, while a bit cell
; at 0.1x and 24 frame/s is 5.2 ms. So the bit cells are timed in firmware, by counting ticks of a fixed
; sample clock, and the decoder adapts to them.
;
; Context 0 (A) samples RX every P cycles and counts samples between edges. At each edge it decides
; whether the interval was a whole cell (a 0) or the first half of a 1 (shorter than 3/4 of the cell
; estimate B), and the interval after a first half must be its second half. B follows the speed: it moves
; 1/8 of the way to each whole cell measured (a 0, or a 1's two halves), jumps to an interval more than
; 1.5 B (the tape slowed) and to a 1 shorter than B/2 (it sped up). It pushes 0, 1, or 2 for a broken code
; (a first half followed by a whole cell, a jump, or no edge for MAXC samples) to link 0. (Forgetting B on a
; short 1 instead relocked a sudden 1x to 10x step one frame sooner, but cost the frame after a lost
; cell-edge transition, which is the likelier event on tape: not kept.)
;
; Context 1 (B) finds a sync word in the bits, forward (0011 1111 1111 1101) or backward (1011 ... 1100),
; then reads 64 data bits and 16 more that must be a sync word in the same direction. Words go to link 1 as
; they fill, then a status. The trailing sync is the next frame's leading one, so it carries straight on.
; Data words are in frame order bit for bit (bit k of the frame at bit k%16 of word k/16); backwards they
; come word 3 first.
;
; Context 2 (C) takes the 4 words and the status and passes the frame to the host only if it is good,
; in frame order: words 0-3, then the status. 0 forward, 2 backward. Others are dropped:
; status bit 0 the 80 bits hold an odd number of zeros (polarity), bit 2 a broken code, bit 3 no sync at
; the end. With ODD_OK = 1, a frame with odd zeros passes too (bit 0 set), for generators without the
; polarity bit.
;
; Routes: context 0 pushes to link 0; context 1 pulls link 0 and pushes link 1; context 2 pulls link 1 and
; pushes to the host. Registers 20 = 0x24, 21 = 0x09.
.equ RX, 0
.equ SLOTS, 24              ; a context's slots between samples
.equ P, SLOTS * NCTX        ; the sample period, in cycles: 72 with 3 contexts, 96 with 4
.equ MAXC, 8000             ; samples with no edge: the line has stopped (0.77 s at P = 96). Also the
                            ; longest B, since 8B must fit 16 bits: 0.045x at 24 frame/s with 3 contexts
.equ ODD_OK, 0

; ---------------------------------------------------------------- context 0: edges to bits
; r1 samples since the last edge, r2 B (a whole cell, in samples), r0 and r3 scratch, TO a pending first
; half, BC 1 while a first half waits for its second.
        tset    P
        ldi     r2, 0
        bci     0
dead:   probe   RX            ; wait for an edge without timing: the first interval is partial
        jmp     hi, dhi
dlo:    probe.t RX
        jmp     lo, dlo
        jmp     h0
dhi:    probe.t RX
        jmp     hi, dhi
        jmp     l0

h0:     ldi     r1, 0
        jmp     m, hi1        ; clear a stale missed tick
hi1:    add     r1, 1
        cmpu    r1, MAXC
        jmp     nf, stop
        probe.t RX
        jmp     hi, hi1
        call    edge          ; the line fell
        jmp     lo1
l0:     ldi     r1, 0
        jmp     m, lo1
lo1:    add     r1, 1
        cmpu    r1, MAXC
        jmp     nf, stop
        probe.t RX
        jmp     lo, lo1
        call    edge          ; the line rose
        jmp     hi1
stop:   sri     2
        push
        bci     0
        jmp     dead

; One interval, r1 samples. Returns with r1 = 0, or 1 if a tick was missed meanwhile (M), so the next
; count stays exact as long as this takes under two sample periods.
edge:   jmp     bcn, second
first:  mov     r3, r2
        addr    r3, r2
        addr    r3, r2        ; 3B
        mov     r0, r1
        addr    r0, r0
        addr    r0, r0        ; 4c
        cmpu    r0, r3
        jmp     nf, zero      ; c >= 3B/4: a whole cell
        mov     to, r1        ; the first half of a 1
        bci     1
        jmp     done
zero:   mov     r3, r2
        shr     r3
        addr    r3, r2        ; 1.5B
        cmpu    r3, r1
        jmp     nf, zero1     ; c <= 1.5B
        mov     r2, r1        ; much longer than B: the tape slowed, or a dropout. Start again from this
        jmp     lost          ; cell, and call the bit broken
zero1:  sri     0
        push
        jmp     avg
second: bci     0
        mov     r3, r2
        addr    r3, r2
        addr    r3, r2
        shr     r3, 2         ; 3B/4
        cmpu    r1, r3
        jmp     nf, broken    ; a half, then a whole cell
        mov     r0, to
        addr    r0, r1        ; the 1's whole cell
        mov     r3, r2
        shr     r3            ; B/2
        cmpu    r0, r3
        jmp     nf, one
        mov     r2, r0        ; much shorter than B: the tape sped up, or a glitch. Start again
        jmp     lost
one:    sri     1
        push
        mov     r1, r0
avg:    mov     r3, r2        ; B = (7B + cell) / 8
        shl     r3, 3
        sub     r3, r2
        addr    r3, r1
        shr     r3, 3
        mov     r2, r3
done:   ldi     r1, 0
        jmp     m, late
        ret
late:   ldi     r1, 1
        ret
lost:   sri     2
        push
        jmp     done
broken: sri     2
        push
        jmp     first         ; and take this interval afresh

; ---------------------------------------------------------------- context 1: bits to frames
; r0 the window, then each word; r1 bits left in a word; r2 status (bit 1 backward); r3 scratch. SR the bit.
.ctx1   b_start
b_start: ldi    r0, 0
hunt:   pullw   0
        mov     r3, sr
        cmpui   r3, 2
        jmp     z, b_start    ; a broken code: start the window again
        addr    r0, r0
        addr    r0, r3        ; the newest bit lowest
        cmpu    r0, 0x3FFD
        jmp     z, fwd
        cmpu    r0, 0xBFFC
        jmp     nz, hunt
        ldi     r2, 2         ; backward: the sync's bit 79 came first
        jmp     frame
fwd:    ldi     r2, 0
frame:  ldi     r3, 0         ; TO counts the data words sent, so an aborted frame can be padded
        mov     to, r3
        call    word
        call    wpush
        call    word
        call    wpush
        call    word
        call    wpush
        call    word
        call    wpush
        call    word          ; the sync word that ends the frame
        cmpu    r0, 0xBFFC    ; read in frame order either way
        jmp     z, synced
        add     r2, 8
        mov     sr, r2
        push
        mov     r3, r2        ; not a sync: hunt on from these 16 bits, in the window's order
        shr     r3
        shr     r3
        jmp     f, hunt       ; backward they are in it already
        ldi     r1, 16        ; forward they are reversed
        ldi     r3, 0
rv:     addr    r3, r3
        shr     r0
        jmp     nf, rv1
        add     r3, 1
rv1:    djnz    r1, rv
        mov     r0, r3
        jmp     hunt
synced: mov     sr, r2
        push
        mov     r3, r2
        shr     r3
        shr     r3            ; F: backward
        jmp     f, b_rev
        ldi     r2, 0
        jmp     frame
b_rev:  ldi     r2, 2
        jmp     frame
wpush:  mov     sr, r0
        push
        mov     r3, to
        add     r3, 1
        mov     to, r3
        ret

; A broken code inside a frame: pad the data words to 4, send the status, and hunt from the next bit.
abort:  ldi     r3, 0xFFFB    ; set bit 2: there's no OR
        and     r2, r3
        add     r2, 4
pad:    mov     r3, to
        cmpui   r3, 4
        jmp     z, padded
        add     r3, 1
        mov     to, r3
        sri     0
        push
        jmp     pad
padded: mov     sr, r2
        push
        jmp     b_start

; 16 bits into r0 in frame order: forward each bit enters at the top and moves down, backward at the
; bottom and moves up. Bit 0 of r2 counts the 1s, bit 2 records a broken code.
word:   ldi     r1, 16
wbit:   pullw   0
        mov     r3, sr
        cmpui   r3, 2
        jmp     z, abort      ; leaves the call: abort doesn't return
wgood:  xor     r2, sr
        mov     r3, r2
        shr     r3
        shr     r3
        jmp     f, wrev
        shr     r0
        mov     r3, sr
        cmpui   r3, 0
        jmp     z, wnext
        sri     128, 8        ; 0x8000
        xor     r0, sr
        jmp     wnext
wrev:   addr    r0, r0
        addr    r0, sr
wnext:  djnz    r1, wbit
        ret

; ---------------------------------------------------------------- context 2: good frames to the host
.ctx2   c_start
c_start: pullw  0
        mov     r0, sr
        pullw   0
        mov     r1, sr
        pullw   0
        mov     r2, sr
        pullw   0
        mov     r3, sr
        pullw   0             ; the status
        mov     to, sr
        cmpu    sr, 0
        jmp     z, c_fwd
        cmpu    sr, ODD_OK
        jmp     z, c_fwd
        cmpu    sr, 2
        jmp     z, c_rev
        cmpu    sr, 2 | ODD_OK
        jmp     z, c_rev
        jmp     c_start       ; a bad frame: dropped
c_fwd:  mov     sr, r0
        push
        mov     sr, r1
        push
        mov     sr, r2
        push
        mov     sr, r3
        push
        mov     sr, to
        push
        jmp     c_start
c_rev:  mov     sr, r3
        push
        mov     sr, r2
        push
        mov     sr, r1
        push
        mov     sr, r0
        push
        mov     sr, to
        push
        jmp     c_start
