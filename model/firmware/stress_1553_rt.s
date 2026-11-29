; MIL-STD-1553B remote terminal. Stress trial (lab/explore/stress-pool.md). One context.
; A transceiver's logic side: RXA (line 4) is high while the bus is positive; TXA and TXB (lines 0 and 1)
; drive it positive or negative, both low when idle. 1 Mbit/s Manchester II, a 1 being positive then
; negative. A word is a 3-bit-time sync (command/status: 1.5 positive then 1.5 negative; data: the
; reverse), 16 bits MSB first and odd parity.
;
; Syncs are found by measuring the line's runs with TCAP on every edge: no valid bit has a level for more
; than one bit time (50 cycles), and a sync half lasts 1.5 (75, or 100 when it joins a half-bit of the
; same level). The edge that ends one is the sync's middle; its direction says which sync it is. From
; there the line coder decodes Manchester with clock recovery, which re-phases the half-bit timer at every
; edge. Holt's 1553 tutorial measures zero-crossing deviation from the previous crossing, and against that
; this holds +-10 cycles (200 ns) a crossing, past the +-150 ns receivers must take (stress-pool.md).
;
; To the host, per message to this RT: the command word, then for a receive command its data words (0-32;
; 0 in the count means 32), padded with zeros to the count if the message failed, then a status:
; 0xA0nn answered after nn data words, 0xE1nn a parity or Manchester error in word nn, 0xE2nn the data
; stopped after nn words. Transmit commands send the status word, then that many words pulled from the
; host (0 when it has none). Status word sent: RT address << 11. Mode codes and broadcast aren't handled.
.equ HB, 25                 ; half a bit
.equ RA, 4
.equ TA, 0
.equ TB, 1
.equ RT, 5                  ; this terminal's address
.equ SLO, 60                ; a sync half is 60-110 cycles long
.equ SHI, 111
.equ K, 75+12-12            ; from the sync's middle to the first half-bit's centre, less the code's latency
.equ GAP, 10                ; half bits between the last word and the status sync: response about 7 us

        ldi     r1, 1
        poly    r1            ; parity as a one-bit CRC
        set     TA, 0
        set     TB, 0
        mode    TA, eng
        mode    TB, eng
        side    TB
        msb     1
hunt:   code    off
        tsrc    RA, both      ; a tick at every edge
h:      tcap.t  r0
        cmpu    r0, SLO
        jmp     f, h
        cmpu    r0, SHI
        jmp     nf, h
        probe   RA
        jmp     hi, h         ; a data sync: not a command
        call    word
        jmp     f, hunt       ; a broken command: not ours to answer
        mov     r3, sr
        mov     r0, sr
        ldi     r2, 0xF800
        and     r0, r2
        cmpu    r0, RT << 11
        jmp     nz, hunt
        push                  ; the command, to the host
        bci     31
        mov     r2, r3
        and     r2, bc
        jmp     nz, wc
        ldi     r2, 32
wc:     ldi     r0, 0x0400    ; T/R
        and     r0, r3
        jmp     nz, xmit
        ldi     r3, 0         ; words received
rd:     tcap.t  r0        ; word left the timer on edges
        cmpu    r0, SHI
        jmp     nf, stopped   ; a long quiet: the data stopped
        cmpu    r0, SLO
        jmp     f, rd
        probe   RA
        jmp     lo, stopped   ; a command sync: a new message, ours is short
        call    word
        jmp     f, perr
        push
        add     r3, 1
        cmp     r3, r2
        jmp     nz, rd
        call    status        ; all here: answer
        call    idle
        mov     r1, r3
        ldi     r0, 0xA000
        jmp     rep
perr:   ldi     r0, 0xE100
        jmp     pad
stopped: ldi    r0, 0xE200
pad:    mov     r1, r3        ; how many came; then zeros up to the count, so the host can count words
padl:   cmp     r3, r2
        jmp     z, rep
        sri     0
        push
        add     r3, 1
        jmp     padl
rep:    xor     r0, r1
        mov     sr, r0
        push
        jmp     hunt

xmit:   call    status
        mov     r3, r2        ; data words to send
xw:     pull                  ; F if the host has none: send 0
        jmp     nf, xd
        sri     0
xd:     call    dword
        djnz    r3, xw
        call    idle
        ldi     r0, 0xA000
        mov     r1, r2
        jmp     rep

; The rest of a word after its sync's middle: SR = 16 bits, F set on a Manchester or parity error
word:   tsrc    RA, off
        tset    HB
        ldi     r1, K
        tphase  r1
        code    man thomas, sync  ; re-phase on every edge: the deviation that matters is from the last one
        cmpu    r0, 0         ; F = 0
        ldi     r1, 0
        bci     16
wb:     in.t    RA
        crc     r1, lsb
        jmp     bcn, wb
        mov     r0, sr
        in.t    RA            ; parity
        tsrc    RA, both      ; edges again at once: the next sync's middle may be 87 cycles away
        crc     r1, lsb
        mov     sr, r0
        code    off
        jmp     f, wr
        cmpi    r1, 1         ; odd parity over 17 bits
        jmp     z, wr
        cmpu    r1, 2         ; F = 1: r1 is 0, under 2
wr:     ret

; The status word, GAP half bits after the last word's parity bit. CALL is one level, so this jumps
; into sword rather than calling it, and sword's RET returns to status's caller
status: tsrc    RA, off       ; back to the period timer
        tset    HB
        ldi     r1, GAP
sg:     nop.t
        djnz    r1, sg
        sri     RT << 3, 8
        jmp     sword

; Data word: data sync (negative then positive), the 16 bits of SR, odd parity. On the half-bit timer
dword:  set.t   TA, 0 side=1
        nop.t
        nop.t
        set.t   TA, 1 side=0
        nop.t
        nop.t
        jmp     bits
; Status word: command/status sync, then the bits
sword:  set.t   TA, 1 side=0
        nop.t
        nop.t
        set.t   TA, 0 side=1
        nop.t
        nop.t
bits:   code    man thomas, diff
        ldi     r1, 1         ; odd parity: start at 1
        bci     16
tb:     out.t   TA
        crc     r1, lsb
        jmp     bcn, tb
        mov     r0, r1
        sri     0
        cmpi    r0, 0
        jmp     z, tp
        sri     0x80, 8
tp:     out.t   TA
        code    off
        ret
idle:   set.t   TA, 0 side=0  ; after the last bit's second half
        ret
