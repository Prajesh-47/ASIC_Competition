; MIL-STD-1553B bus controller, bus A. Trial 3, primary 1 (lab/trial3/1553.md). One context.
;
; Pins as the RT's (trial3_1553_rt.s): RX+ (line 4) high while the bus is positive, TX+ and TX- (lines 0
; and 1) drive it, both low to leave it idle. The receive side (hunt, nextw, decode) and the word senders
; are the RT's, with its windows.
;
; From the host, per message: a header, then the command(s), then the BC's data words.
;   header bit 15: RT->RT (two commands follow: the receive command, then the transmit command)
;   header bits 11-0: extra intermessage gap in us, on top of the minimum (about 4.4 us, mid-parity to
;   mid-sync)
; The BC's data words (a receive command's count, or one for a mode code 16-31 with T/R = 0) are pulled as
; they are sent, so the host keeps the FIFO fed; an empty FIFO ends the message (0xE6nn).
;
; To the host, per message: every word the RT(s) sent, in order (0xFFFF sent twice), then 0xFFFF and a
; result: 0xA0nn done with nn words received, 0xB0nn a broadcast (no status expected) after nn, 0xD0nn no
; response (the no-response timeout) after nn, 0xE1nn a bad word after nn, 0xE2nn the reply stopped short
; (a status with Busy, or a gap), 0xE3nn a status from the wrong address after nn, 0xE5nn a word after the
; reply ended, 0xE6nn the host's data ran out after nn sent.
.equ RA, 4
.equ TXP, 0
.equ TXN, 1
.equ HB, 25                 ; cycles a half bit
.equ T1, 37                 ; nextw's windows, as the RT's
.equ T2, 40
.equ CONF, 50
.equ H1, 59
.equ H2, 22                 ; as the RT's: a sync's first half ends by 1.75 us
.equ NR, 660                ; from the bus going idle (+0.5 us after our last mid-parity): the status sync's
                            ; first half must start within 13.2 us, so a mid-sync up to about 15 us after
                            ; the mid-parity is taken (1553B 4.5.1.? / picks.md: no-response >= 14 us)
.equ NR2, 545               ; RT->RT: the receiving RT's sync, from nextw finding the bus quiet (+2.4 us)
.equ GAP, 43                ; minimum intermessage gap, with the host pull and the start (picks.md: >= 4 us;
                            ; 4.3 us after a broadcast, the shortest case)

start:  ldi     r1, 1
        poly    r1            ; parity: a one-bit CRC
        set     TXP, 0
        set     TXN, 0
        mode    TXP, eng
        mode    TXN, eng
        side    TXN
        msb     1
next:   dly     GAP
        pullw   0
        mov     r3, sr        ; the header
        ldi     r0, 0xFFF
        and     r0, r3
        jmp     z, go
gl:     dly     47            ; 50 cycles a round
        nop
        djnz    r0, gl
go:     ldi     r0, 0x8000
        and     r0, r3
        jmp     nz, rtrt

; Registers from here: r1 the words to come (high byte) and the words received (low byte), r3 the top
; byte of the command whose RT must answer (address, T/R, 3 bits of subaddress), r0 and r2 scratch (the
; receive routines use both). A status must be checked and pushed by S+25, so the paths after decode are
; short.

; ---- one command: BC->RT, RT->BC, a mode code, or a broadcast
        pullw   0
        mov     r3, sr        ; r3 = the command
        mov     r0, sr
        call    count         ; r2 = the message's data words
        tset    HB
        call    txcmd
        ldi     r0, 0x400
        and     r0, r3
        jmp     nz, c_tx
        cmpi    r2, 0         ; T/R = 0: the BC sends r2 words
        jmp     z, c_end
c_dl:   pull
        jmp     f, c_under
        call    txdata
        djnz    r2, c_dl
c_end:  set.t   TXP, 0 side=0
        ldi     r1, 0         ; the RT sends its status only
        jmp     c_bc
c_tx:   set.t   TXP, 0 side=0 ; T/R = 1: status and r2 words back
        mov     r1, r2
        shl     r1, 8
c_bc:   mov     sr, r3
        mov     r3, low
        ldi     r0, 0xF8
        and     r0, r3
        cmpu    r0, 0xF8      ; broadcast: no status
        jmp     z, c_bcast
        ldi     r0, NR
        call    huntd
        cmpi    r0, 3
        jmp     nz, r_none
; a status word in SR
        mov     r0, low
        xor     r0, r3
        ldi     r2, 0xF8
        and     r0, r2
        jmp     nz, r_addr
        add     r1, 1
        push
        cmpu    sr, 0xFFFF
        jmp     nz, r_s1
        push
r_s1:   cmpu    r1, 256
        jmp     f, r_last
r_dw:   call    nextw
        cmpi    r0, 2
        jmp     nz, r_bad
        push
        cmpu    sr, 0xFFFF
        jmp     nz, r_d1
        push
r_d1:   ldi     r0, 0xFF01    ; one more received, one fewer to come
        add     r1, r0
        cmpu    r1, 256
        jmp     nf, r_dw
r_last: call    nextw         ; the bus must go quiet
        cmpi    r0, 0
        jmp     nz, r_more
        ldi     r0, 0xA000
r_fin:  ldi     r2, 0xFF
        and     r1, r2
        add     r0, r1
        call    term
        jmp     next
r_bad:  cmpi    r0, 0         ; quiet: stopped short (Busy, or a gap)
        ldi     r0, 0xE200
        jmp     z, r_fin
r_bad1: call    quiet
        ldi     r0, 0xE100
        jmp     r_fin
r_more: call    quiet
        ldi     r0, 0xE500
        jmp     r_fin
r_addr: call    quiet
        ldi     r0, 0xE300
        jmp     r_fin
r_none: cmpi    r0, 0         ; huntd: 0 no response, else a bad word
        ldi     r0, 0xD000
        jmp     z, r_fin
        jmp     r_bad1
c_bcast: ldi    r0, 0xB000
        jmp     r_fin
c_under: set.t  TXP, 0 side=0 ; the host's data ran out: the message ends here
        mov     r1, r2        ; the words not sent
        ldi     r0, 0xE600
        jmp     r_fin

; ---- RT->RT: the receive command, then the transmit command, back to back
rtrt:   pullw   0
        mov     r3, sr        ; the receive command
        pullw   0             ; SR = the transmit command
        mov     r0, sr
        call    count         ; r2 = its data words
        mov     r1, r2
        shl     r1, 8
        mov     r2, sr        ; r2 = the transmit command
        mov     r0, low
        mov     sr, r3
        mov     r3, low
        shl     r3, 8
        add     r3, r0        ; r3 = the receiving RT's top byte, then the transmitting RT's
        tset    HB
        call    txcmd         ; the receive command
        mov     sr, r2
        call    txcmd         ; the transmit command
        set.t   TXP, 0 side=0
        ldi     r0, NR
        call    huntd
        cmpi    r0, 3
        jmp     nz, r_none
        mov     r0, low       ; the transmitting RT's status
        xor     r0, r3
        ldi     r2, 0xF8
        and     r0, r2
        jmp     nz, r_addr
        add     r1, 1
        push
        cmpu    sr, 0xFFFF
        jmp     nz, t_s1
        push
t_s1:   cmpu    r1, 256
        jmp     f, t_last
t_dw:   call    nextw
        cmpi    r0, 2
        jmp     nz, r_bad
        push
        cmpu    sr, 0xFFFF
        jmp     nz, t_d1
        push
t_d1:   ldi     r0, 0xFF01
        add     r1, r0
        cmpu    r1, 256
        jmp     nf, t_dw
t_last: call    nextw         ; its data ends: quiet, then the receiving RT's status
        cmpi    r0, 0
        jmp     nz, r_more
        shr     r3, 8
        ldi     r0, 0xF8
        and     r0, r3
        cmpu    r0, 0xF8
        jmp     z, c_bcast    ; a broadcast receive: no status
        ldi     r0, NR2
        call    huntd
        cmpi    r0, 3
        jmp     nz, r_none
        mov     r0, low
        xor     r0, r3
        ldi     r2, 0xF8
        and     r0, r2
        jmp     nz, r_addr
        add     r1, 1
        push
        cmpu    sr, 0xFFFF
        jmp     nz, r_last
        push
        jmp     r_last

; ---- subroutines. CALL is one level: none of these calls another

; r2 = the data words the command in r0 carries: mode codes 16-31 one, other mode codes none, else the
; count, 0 meaning 32. r0 is kept
count:  ldi     r2, 0x3E0
        and     r2, r0
        jmp     z, cnt_m
        cmpu    r2, 0x3E0
        jmp     z, cnt_m
        ldi     r2, 0x1F
        and     r2, r0
        jmp     nz, cnt_r
        ldi     r2, 32
cnt_r:  ret
cnt_m:  ldi     r2, 0x10
        and     r2, r0
        jmp     z, cnt_r
        ldi     r2, 1
        ret

; after an error, the bus must be quiet (no rise on RX+ for 2.5 us) before the next message
quiet:  ldi     r2, 125
        mov     to, r2
        cmpu    r2, r2
        wait    RA, hi
        jmp     f, q_done
        ldi     r2, 0
        mov     to, r2
        wait    RA, lo
        jmp     quiet
q_done: ret

; end a record: 0xFFFF, then r0
term:   ldi     r2, 0xFFFF
        mov     sr, r2
        push
        mov     sr, r0
        push
        ret

; ---- words out, on the half-bit timer (tset HB first). Each starts at the next tick and leaves the
; parity's second half on the bus: the caller sends the next word, or idles, at the tick after
txcmd:  set.t   TXP, 1 side=0
        nop.t
        nop.t
        set.t   TXP, 0 side=1
        nop.t
        nop.t
        jmp     txbits
txdata: set.t   TXP, 0 side=1
        nop.t
        nop.t
        set.t   TXP, 1 side=0
        nop.t
        nop.t
txbits: code    man thomas, diff
        ldi     r0, 1         ; odd parity
        bci     16
txb:    out.t   TXP
        crc     r0, lsb
        jmp     bcn, txb
        sri     0
        cmpi    r0, 0
        jmp     z, txp
        sri     0x80, 8
txp:    out.t   TXP
        code    off
        ret

; ---- words in (as the RT's). F must be clear before each WAIT whose success is tested

; huntd: r0 = a timeout in cycles for a command or status sync to start. Returns r0: 0 timed out, 1 not a
; sync, 3 a valid command or status word in SR, 4 an invalid word
huntd:  bci     1
        mov     to, r0
hu1:    cmpu    r0, r0        ; F = 0
        wait    RA, hi
        jmp     f, hu_to
        ldi     r0, H1
        mov     to, r0
        wait    RA, lo        ; the first half holds
        jmp     nf, hu_no
        ldi     r0, H2
        mov     to, r0
        cmpu    r0, r0
        wait    RA, lo        ; and ends: the mid-sync
        jmp     f, hu_no
        ldi     r0, CONF
        mov     to, r0
        wait    RA, hi        ; the second half holds
        jmp     nf, hu_no
        ldi     r0, 3
        mov     to, r0
        jmp     decode
hu_no:  ldi     r0, 1
        ret
hu_to:  ldi     r0, 0
        ret

; nextw: from right after a word, by S+25 (S the parity's last sample). Returns r0: 0 the bus went quiet,
; 1 a crossing where none may be, 2 a data word in SR, 3 a command or status word in SR, 4 an invalid word
nextw:  ldi     r0, T1
        waitt                 ; S+25
        probe   RA
        jmp     hi, nw_h
        mov     to, r0
        cmpu    r0, r0
        wait    RA, hi        ; no crossing
        jmp     nf, nw_bad
        ldi     r0, T2
        mov     to, r0
        cmpu    r0, r0
        wait    RA, hi        ; a rising mid-sync: a data word
        jmp     f, nw_q
        ldi     r0, CONF
        mov     to, r0
        wait    RA, lo
        jmp     nf, nw_bad
        ldi     r0, 2
        mov     to, r0
        jmp     decode
nw_h:   mov     to, r0
        cmpu    r0, r0
        wait    RA, lo
        jmp     nf, nw_bad
        ldi     r0, T2
        mov     to, r0
        cmpu    r0, r0
        wait    RA, lo        ; a falling mid-sync: a command or status word
        jmp     f, nw_q
        ldi     r0, CONF
        mov     to, r0
        wait    RA, hi
        jmp     nf, nw_bad
        ldi     r0, 3
        mov     to, r0
        jmp     decode
nw_q:   ldi     r0, 0
        ret
nw_bad: ldi     r0, 1
        ret

; decode: entered a fixed time after a mid-sync, TO = the word's kind. Returns with r0 = TO, or 4 for
; a bad word, and the half-bit timer running from the parity's last sample, S
decode: tsrc    RA, off
        tset    HB
        code    man thomas, sync
        cmpu    r0, r0        ; F = 0
        ldi     r2, 0
        bci     16
db:     in.t    RA
        crc     r2, lsb
        jmp     bcn, db
        mov     r0, sr
        in.t    RA            ; parity: S
        code    off
        crc     r2, lsb
        mov     sr, r0
        jmp     f, d_bad
        cmpi    r2, 1
        jmp     nz, d_bad
        mov     r0, to
        ret
d_bad:  ldi     r0, 4
        ret
