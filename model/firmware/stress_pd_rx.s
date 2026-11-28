; USB Power Delivery receiver, BMC on CC. Stress trial (lab/explore/stress-pool.md). Two contexts.
; Context 0 follows the BMC line with the line coder (code bmc, sync), finds the end of the preamble and
; sends each 5-bit symbol, first bit in bit 4, to context 1 through link 0, then 0x8000 when the line stops.
; Context 1 decodes 4b5b with a table, recognises the ordered set (any 3 of its 4 K-codes, as the spec
; allows), packs nibbles into bytes, runs CRC-32 in firmware across two 16-bit registers, and checks the
; residual at EOP.
;
; Routes: context 0 pushes to link 0 (reg 21 = 1); context 1 pulls from link 0 (reg 20 = 4).
; To the host, per message: 0xB0k0 (k = 0 SOP, 1 SOP', 2 SOP'', 3 Hard Reset, 4 Cable Reset), then for
; SOP* the payload one byte a word, 0x00bb, in wire order (the CRC's 4 bytes last), then a status: 0xA000
; good, 0xC000 CRC wrong, 0xE100 bad symbol, 0xE200 the line stopped before EOP, 0xE300 an odd nibble,
; 0xE400 no ordered set matched. Status words have a high byte, payload words don't.
.equ HB, 83                 ; half a bit: 301 kbit/s nominal; sync re-phases on every edge
.equ CC, 4                  ; the CC line from the BMC receiver's comparator
        jmp     r_start

; Decode table 1, by symbol (first bit in bit 4): data 0x10 | nibble, K-codes 0x20 | id, invalid 0x40.
; ids: 1 Sync-1, 2 Sync-2, 3 Sync-3, 4 RST-1, 5 RST-2, 6 EOP
T1:     .word 0x40, 0x40, 0x40, 0x21, 0x40, 0x12, 0x40, 0x1e, 0x40, 0x18, 0x14, 0x1c, 0x23, 0x1a, 0x16, 0x10
        .word 0x40, 0x22, 0x11, 0x25, 0x40, 0x13, 0x26, 0x1f, 0x40, 0x19, 0x15, 0x1d, 0x24, 0x1b, 0x17, 0x40
; Table 2: data nibble << 4, K-code id, 0 for invalid
T2:     .word 0x00, 0x00, 0x00, 0x01, 0x00, 0x20, 0x00, 0xe0, 0x00, 0x80, 0x40, 0xc0, 0x03, 0xa0, 0x60, 0x00
        .word 0x00, 0x02, 0x10, 0x05, 0x00, 0x30, 0x06, 0xf0, 0x00, 0x90, 0x50, 0xd0, 0x04, 0xb0, 0x70, 0x00
; Ordered-set votes, by position * 8 + id: a 1 in the 3-bit field of each ordered set that has this K-code
; at this position (fields at bit 0 SOP, 3 SOP', 6 SOP'', 9 Hard Reset, 12 Cable Reset)
MT:     .word 0x0000, 0x0049, 0x0000, 0x0000, 0x1200, 0x0000, 0x0000, 0x0000
        .word 0x0000, 0x1009, 0x0000, 0x0040, 0x0200, 0x0000, 0x0000, 0x0000
        .word 0x0000, 0x0041, 0x0000, 0x0008, 0x1200, 0x0000, 0x0000, 0x0000
        .word 0x0000, 0x0000, 0x0001, 0x1048, 0x0000, 0x0200, 0x0000, 0x0000
KW:     .word 0xB000, 0xB010, 0xB020, 0xB030, 0xB040

; ---------------------------------------------------------------- context 0: BMC bits to symbols
r_start: tsrc   CC, off       ; period timer; CC is the line clock recovery follows
        tset    HB
        msb     1             ; first bit ends up highest
ridle:  code    off
        cmpu    r0, 0         ; F = 0
        wait    CC, lo
        wait    CC, rise      ; the preamble's first edge (the line idles low)
        tphase  half          ; first sample a quarter bit in
        code    bmc, lvl 0, sync
        ; The preamble is counted, not searched for its end: the first K-code may be the one of four that
        ; is wrong, and then where the alternation breaks says nothing about where the symbol starts
        ldi     r1, 64
        ldi     r2, 3
        sri     1             ; so the first bit can't look like a repeat
rp:     in.t    CC
        jmp     f, ridle      ; no change at a bit's start: not BMC, start again
        mov     r0, sr
        and     r0, r2
        jmp     z, ridle      ; two zeros or two ones: not a preamble
        cmpi    r0, 3
        jmp     z, ridle
        djnz    r1, rp
rsym:   sri     0
        bci     5
rs:     inb.t   CC, rs
        jmp     f, rend       ; the line stopped: after EOP, or cut off
        push
        jmp     rsym
rend:   sri     0x80, 8
        push
        jmp     ridle

; ---------------------------------------------------------------- context 1: symbols to messages
.ctx1   d_start
d_start: ldi    r2, 0x8320
        poly    r2            ; low half of the reflected CRC-32 polynomial 0xEDB88320
d_idle: pullw   0
        cmpu    sr, 0x8000
        jmp     z, d_idle     ; a stray end marker
        ldi     r0, 0         ; votes
        ldi     r1, MT
osl:    mov     r3, sr
        ldi     r2, T2
        add     r3, r2        ; tables may sit above 255, past ADD's 8 bits
        ldp     r2, r3
        bci     7
        and     r2, bc        ; K-code id, 0 for data or invalid
        add     r2, r1
        ldp     r2, r2
        add     r0, r2
        add     r1, 8
        cmpu    r1, MT+32
        jmp     z, osdone
        pullw   0
        cmpu    sr, 0x8000
        jmp     z, e_stop
        jmp     osl
osdone: ldi     r1, 0
        bci     7
ck:     mov     r2, r0
        and     r2, bc
        cmpu    r2, 3
        jmp     nf, found     ; 3 or 4 of this ordered set's K-codes
        shr     r0
        shr     r0
        shr     r0
        add     r1, 1
        cmpu    r1, 5
        jmp     nz, ck
        ldi     r2, 0xE400
        jmp     report
found:  ldi     r2, KW
        add     r1, r2
        ldp     r2, r1
        mov     sr, r2
        push
        cmpu    r2, 0xB030
        jmp     nf, drain     ; a reset: no payload, no EOP
        ldi     r0, 0xFFFF    ; CRC, low and high halves
        ldi     r1, 0xFFFF
        ldi     r3, 0x80      ; byte being packed: the marker leaves after the 2nd nibble
        mov     to, r3
dl:     pullw   0
        cmpu    sr, 0x8000
        jmp     z, e_stop
        mov     r3, sr
        ldi     r2, T1
        add     r3, r2
        ldp     r2, r3
        cmpu    r2, 0x20
        jmp     nf, dk        ; not data
        mov     sr, r2        ; nibble in bits 3..0, first bit lowest
        bci     4
        call    crc4
        add     r3, T2-T1
        ldp     r2, r3        ; nibble << 4
        mov     r3, to
        shr     r3
        shr     r3
        shr     r3
        shr     r3
        xor     r3, r2        ; keeps F, the marker
        mov     to, r3
        jmp     nf, dl
        mov     sr, r3
        push
        ldi     r3, 0x80
        mov     to, r3
        jmp     dl
dk:     cmpi    r2, 0x26
        jmp     nz, e_sym
        mov     r3, to
        cmpu    r3, 0x80
        jmp     nz, e_align
        cmpu    r0, 0x20E3    ; CRC-32 residual 0xDEBB20E3
        jmp     nz, crcbad
        cmpu    r1, 0xDEBB
        jmp     nz, crcbad
        ldi     r2, 0xA000
        jmp     report
crcbad: ldi     r2, 0xC000
        jmp     report
e_sym:  ldi     r2, 0xE100
        jmp     report
e_align: ldi    r2, 0xE300
report: mov     sr, r2
        push
drain:  pullw   0             ; skip to context 0's end marker
        cmpu    sr, 0x8000
        jmp     nz, drain
        jmp     d_idle
e_stop: ldi     r2, 0xE200
        mov     sr, r2
        push
        jmp     d_idle

; One CRC-32 step per bit of SR's low 4 (BC = 4), reflected, state r1:r0. POLY holds the low half, so CRC
; on r0 leaves the feedback bit in bit 15 (0x8320 has bit 15 set and r0 >> 1 doesn't); the high half and
; the bit that crosses from r1 into r0 are done by hand.
crc4:   out     15            ; the bit, for CRC; line 15 drives nothing
        crc     r0, lsb
        cmpu    r0, 0x8000
        jmp     f, c_n        ; feedback 0
        shr     r1
        ldi     r2, 0xEDB8
        xor     r1, r2        ; XOR keeps F: r1's old bit 0
        jmp     c_h
c_n:    shr     r1
c_h:    jmp     nf, c_d
        ldi     r2, 0x8000
        xor     r0, r2
c_d:    jmp     bcn, crc4
        ret
