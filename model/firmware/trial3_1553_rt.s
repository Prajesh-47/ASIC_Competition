; MIL-STD-1553B remote terminal, bus A. Trial 3, primary 1 (lab/trial3/1553.md). One context.
;
; Pins (a transceiver's logic side): RX+ (line 4) is high while the bus is positive, TX+ and TX- (lines 0
; and 1) drive it positive or negative, both low to leave it idle. AUX_IN0-3 (lines 8-11), active low, set
; the status word's Service Request, Busy, Subsystem Flag and Terminal Flag bits.
;
; Receiving. A sync is found by its shape, with WAIT timeouts: a level held 1.26-1.75 us that ends in a
; crossing, then the opposite level held at least 1.2 us. No Manchester bit holds a level longer than 1 us,
; so nothing inside a word passes. The crossing between the two is the sync's middle and its direction is
; the word's kind. After the first word of a message, the next one must start at once: its mid-sync must
; fall 1.5-2.4 us after the last parity bit's middle, with no crossing at all from 0.76 us after it (a bit
; there means a long word). Then the line coder decodes Manchester with clock recovery, F on a bad bit, and
; parity is a one-bit CRC.
;
; Registers: r3 the last valid command to this RT (kept for Transmit Last Command), r1 the status flags
; (Message Error, Broadcast Command Received) between messages and the data word count during one, r0 and
; r2 scratch, TO the WAIT timeouts.
;
; To the host, per message to this RT: the command word, its data words (0xFFFF sent twice), then 0xFFFF
; and a result: 0xA0nn answered with status after nn data words, 0xB0nn broadcast taken (no status),
; 0xC0nn busy (status only, no data sent), 0xE1nn a bad word after nn, 0xE2nn the data stopped short
; (count low or a gap), 0xE3nn too many words, 0xE4nn superseded by a new command, 0xE5nn RT->RT: no
; valid status from the transmitting RT, 0xE6nn a word after a transmit command, 0xE7nn another RT's
; command in the middle, 0xE8nn an illegal broadcast, 0xE900 a transmit command that was a long word
; (ignored, no Message Error). Transmit commands take their data words from the
; host (0 if it has none).
.equ RT, 5                  ; this terminal's address (0-30)
.equ RA, 4
.equ TXP, 0
.equ TXN, 1
.equ HB, 25                 ; cycles a half bit
.equ T1, 37                 ; from the parity's middle + 0.76 us: no crossing until + 1.5 us (a long word's
                            ; extra bit crosses at + 1.0 us; the next mid-sync, 2.0 us nominal, can come at
                            ; 1.68 us with 150 ns on each of its two intervals)
.equ T2, 40                 ; then the mid-sync, by + 2.4 us (2.32 us late at 150 ns an interval)
.equ CONF, 50               ; the level after a mid-sync holds 1.04 us, and decode's first sample lands mid-way
                            ; between the sync's end and bit 0's middle (1.75 us after the mid-sync)
.equ H1, 59                 ; hunting: a sync's first half holds at least 1.26 us
.equ H2, 22                 ; and ends by 1.75 us: a data sync followed by a 1 holds 2.0 us, so it never
                            ; passes for a command sync, even at 160 ns (a data sync then a 0 fails CONF)
.equ RESP, 150              ; quiet decided, to the status word's first tick
.equ RTRT, 2740             ; RT->RT: the transmitting RT's status must start within about 57 us

start:  ldi     r1, 1
        poly    r1            ; parity: a one-bit CRC
        set     TXP, 0
        set     TXN, 0
        mode    TXP, eng
        mode    TXN, eng
        side    TXN
        msb     1
        ldi     r1, 0
        ldi     r3, 0
idle:   call    hunt
        cmpi    r0, 3
        jmp     nz, idle

; ---- a valid command word in SR, about S+10 (S: the parity's last sample). nextw must start by S+25
cmd:    mov     r0, low       ; r0 = address << 3 | T/R << 2 | ...
        cmpu    r0, RT * 8 + 4
        jmp     f, cmd_rx
        cmpu    r0, RT * 8 + 8
        jmp     nf, cmd_hi
cmd_tx: push                  ; a transmit command or mode code for us: it stays in SR if the bus is quiet
        call    nextw
tx_chk: cmpi    r0, 0
        jmp     z, tx_go
        cmpi    r0, 3
        jmp     z, tx_sup
        cmpi    r0, 1         ; a crossing straight after the parity: the command was a long word,
        jmp     nz, tx_dw     ; invalid, so ignored without Message Error
        ldi     r0, 0xE900
        call    term
        jmp     idle
tx_dw:  ldi     r0, 0xE600    ; a word after a transmit command: not answered
        jmp     fail
tx_sup: ldi     r1, 0
        call    term4
        ldi     r1, 0x400
        jmp     cmd_late
cmd_rx: cmpu    r0, RT * 8
        jmp     f, other
rx_new: push
        mov     r3, sr
        ldi     r1, 0
rxw:    call    nextw
rx_got: cmpi    r0, 2
        jmp     nz, rx_not
        push                  ; a data word, 0xFFFF twice
        cmpu    sr, 0xFFFF
        jmp     nz, rx_1
        push
rx_1:   add     r1, 1
        jmp     rxw
cmd_hi: cmpu    r0, 0xF8
        jmp     f, other
        cmpu    r0, 0xFC      ; broadcast: received as ours, never answered
        jmp     f, rx_new
        jmp     cmd_tx

; another RT's message, or another RT's status word: follow its words, so its data words are skipped and a
; command after it is seen. The bus monitor (stretch tier) reports each such burst to the host as a record:
; the first word, the data words straight after it, then 0xFFFF and 0xF0kk, kk being how it ended (0 the bus
; went quiet, 1 a crossing where none may be, 3 a command or status word straight after, 4 an invalid word)
other:  push
        call    nextw_late
oth:    cmpi    r0, 0
        jmp     z, idle_m
        cmpi    r0, 2
        jmp     z, oth_d
        cmpi    r0, 3
        jmp     z, oth_c
        call    mterm
        jmp     idle
oth_c:  call    mterm         ; SR (the next command) kept
        jmp     cmd_late
; quiet: hunt at once, since a status word's sync can start 2.5 us after the parity's middle, as nextw
; decides the bus is quiet; end the record after (or after 14 us of quiet). If RX+ is already high, it rose
; since nextw saw it low, a few cycles ago, so the first half's 1.26 us is shortened by that much
idle_m: probe   RA
        jmp     lo, idle_h
        ldi     r0, H1 - 14
        bci     1
        call    huntq
        jmp     idle_r
idle_h: ldi     r0, 700       ; or nothing within 14 us: the record ends anyway
        call    huntd
idle_r: cmpi    r0, 3
        jmp     z, idle_c
        ldi     r0, 0xFFFF    ; 14 us of quiet, or not a sync: end the record in 8 cycles (SR need not be
                              ; kept, and the record says 0xF000 either way), then
        mov     sr, r0        ; look again at once: a sync that began in those cycles is taken with its
        push                  ; first half shortened by them
        ldi     r0, 0xF000
        mov     sr, r0
        push
        probe   RA
        jmp     lo, idle
        ldi     r0, H1 - 12
        bci     1
        call    huntq
        cmpi    r0, 3
        jmp     z, cmd_late
        jmp     idle
idle_c: ldi     r0, 0
        call    mterm
        jmp     cmd_late      ; (hunt found a command or status word: mterm made it late)
oth_d:  push
        cmpu    sr, 0xFFFF
        jmp     nz, oth1
        push
oth1:   call    nextw
        jmp     oth

; a command word too late for nextw: sorted the same way, then nextw_late
cmd_late: mov   r0, low
        cmpu    r0, RT * 8
        jmp     f, other
        cmpu    r0, RT * 8 + 8
        jmp     f, cl_ours
        cmpu    r0, 0xF8
        jmp     f, other
cl_ours: push
        ldi     r2, 4
        and     r2, r0
        jmp     nz, cl_tx
        mov     r3, sr
        ldi     r1, 0
        call    nextw_late
        jmp     rx_got
cl_tx:  call    nextw_late
        jmp     tx_chk

; ---- receiving data: r0 is what nextw found
rx_not: cmpi    r0, 3
        jmp     z, rx_cmd
        cmpi    r0, 0
        jmp     z, rx_end
        ldi     r0, 0xE100    ; a bad word
        add     r0, r1
        jmp     fail
; a command word in the middle of a message
rx_cmd: mov     r0, low
        cmpu    r0, RT * 8
        jmp     f, rc_oth
        cmpu    r0, RT * 8 + 8
        jmp     f, rc_sup
rc_oth: cmpu    r0, 0xF8
        jmp     nf, rc_sup
        cmpi    r1, 0         ; another RT's: RT->RT if it is a transmit command and no data came yet
        jmp     nz, rc_bad
        ldi     r2, 4
        and     r2, r0
        jmp     z, rc_bad
        ldi     r0, RTRT      ; RT->RT, receiving: the transmitting RT's status, then its data
        bci     1
        call    huntd
        cmpi    r0, 3
        jmp     z, rxw
        ldi     r0, 0xE500
        add     r0, r1
        jmp     fail
rc_bad: call    term7         ; ends ours with an error, then the new command is looked at
        ldi     r1, 0x400     ; Message Error
        jmp     cmd_late
rc_sup: call    term4         ; superseded: this record ends, the new command is obeyed
        ldi     r1, 0x400
        jmp     cmd_late

; ---- the bus went quiet after a message to us: r3 the receive command, r1 the data words that came
rx_end: tset    RESP          ; one tick when the status word may start
        mov     r0, r3
        call    count         ; r2 = words expected
        cmp     r1, r2
        jmp     nz, rx_short
        mov     sr, r3
        mov     r0, low
        shr     r0, 3
        cmpi    r0, 31
        jmp     z, rx_bc
        ldi     r1, 0
        call    status
        waitt
        tset    HB
        call    txcmd
        set.t   TXP, 0 side=0
        ldi     r0, 0xA000
        add     r0, r2
        call    term
        ldi     r1, 0
        jmp     idle
rx_bc:  ldi     r0, 0xB000
        add     r0, r1
        call    term
        ldi     r1, 0x10      ; Broadcast Command Received
        jmp     idle
rx_short: mov   r0, r1        ; fewer or more words than the count
        ldi     r1, 0xE200
        cmpu    r0, r2
        jmp     f, rx_s1
        ldi     r1, 0xE300
rx_s1:  add     r0, r1
fail:   call    term          ; r0 = the result
        ldi     r1, 0x400     ; Message Error, and no status
        jmp     idle

; ---- a transmit command or mode code (SR), and the bus quiet after it
tx_go:  tset    RESP
        mov     r0, sr
        mov     r2, low
        shr     r2, 3
        cmpi    r2, 31
        jmp     z, tx_bc
        ldi     r2, 0x3E0     ; subaddress 0 or 31: a mode code
        and     r2, r0
        jmp     z, mc
        cmpu    r2, 0x3E0
        jmp     z, mc
        mov     r3, r0        ; transmit: status, then the count's data words from the host
        call    count
        ldi     r1, 0
        call    status
        probe   9             ; Busy (low): status only
        jmp     lo, tx_busy
        waitt
        tset    HB
        call    txcmd
        mov     r1, r2
txl:    pull
        jmp     nf, txd
        sri     0
txd:    call    txdata
        djnz    r1, txl
        set.t   TXP, 0 side=0
        ldi     r0, 0xA000
        add     r0, r2
        call    term
        ldi     r1, 0
        jmp     idle
tx_busy: waitt
        tset    HB
        call    txcmd
        set.t   TXP, 0 side=0
        ldi     r0, 0xC000
        call    term
        ldi     r1, 0
        jmp     idle
tx_bc:  ldi     r2, 0x3E0     ; broadcast: only mode codes without data to send
        and     r2, r0
        jmp     z, tb_mc
        cmpu    r2, 0x3E0
        jmp     nz, tb_bad
tb_mc:  ldi     r2, 0x1F
        and     r2, r0
        cmpi    r2, 2         ; Transmit Status Word can't be broadcast
        jmp     z, tb_bad
        cmpu    r2, 16        ; nor anything with a data word to send
        jmp     nf, tb_bad
        mov     r3, r0
        ldi     r0, 0xB000
        call    term
        ldi     r1, 0x10
        jmp     idle
tb_bad: ldi     r0, 0xE800
        jmp     fail

; mode codes to us with T/R = 1: r0 the command
mc:     ldi     r2, 0x1F
        and     r2, r0
        cmpi    r2, 2         ; Transmit Status Word: the last status, unchanged
        jmp     z, mc_tsw
        cmpi    r2, 18        ; Transmit Last Command: unchanged, and the last command as data
        jmp     z, mc_tlc
        mov     r3, r0        ; the rest (Synchronize, Reset, Transmit Vector Word, ...): flags cleared
        ldi     r1, 0
        call    status
        waitt
        tset    HB
        call    txcmd
        cmpu    r2, 16        ; Transmit Vector Word and other codes with a data word: from the host
        jmp     f, mc_end
        pull
        jmp     nf, mc_v
        sri     0
mc_v:   call    txdata
mc_end: set.t   TXP, 0 side=0
        ldi     r0, 0xA000
        cmpu    r2, 16
        jmp     f, mc_e1
        ldi     r0, 0xA001
mc_e1:  call    term          ; Reset Remote Terminal: answered, and the flags are cleared
        jmp     idle
mc_tsw: call    status
        waitt
        tset    HB
        call    txcmd
        set.t   TXP, 0 side=0
        ldi     r0, 0xA000
        call    term
        jmp     idle
mc_tlc: call    status
        waitt
        tset    HB
        call    txcmd
        mov     sr, r3
        call    txdata
        set.t   TXP, 0 side=0
        ldi     r0, 0xA001
        call    term
        jmp     idle

; ---- subroutines. CALL is one level: none of these calls another

; r2 = the data words the command in r0 carries: mode codes 16-31 one, other mode codes none, else the
; count, 0 meaning 32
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

; SR = the status word: the address, r1's flags, and the flag pins (AUX_IN, low = set)
status: ldi     r0, RT << 11
        add     r0, r1
        probe   8
        jmp     hi, st1
        add     r0, 128
        add     r0, 128       ; Service Request
st1:    probe   9
        jmp     hi, st2
        add     r0, 8         ; Busy
st2:    probe   10
        jmp     hi, st3
        add     r0, 4         ; Subsystem Flag
st3:    probe   11
        jmp     hi, st4
        add     r0, 1         ; Terminal Flag
st4:    mov     sr, r0
        ret

; end a record: 0xFFFF, then r0 (term). term4 and term7 send 0xE400 or 0xE700 plus r1 and keep SR
term4:  ldi     r2, 0xE400
        jmp     tm_n
term7:  ldi     r2, 0xE700
tm_n:   add     r2, r1
        ldi     r1, 0xFFFF
        mov     r0, sr
        mov     sr, r1
        push
        mov     sr, r2
        push
        mov     sr, r0
        ret
; the monitor's record end: 0xFFFF, then 0xF000 + r0. SR, r1 and r3 are kept
mterm:  ldi     r2, 0xF000
        add     r2, r0
        mov     to, r2
        mov     r2, sr
        ldi     r0, 0xFFFF
        mov     sr, r0
        push
        mov     sr, to
        push
        mov     sr, r2
        ret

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

; ---- words in. F must be clear before each WAIT whose success is tested: a WAIT that is met leaves F
; alone, one that times out sets it

; hunt: wait for a command or status sync on a quiet bus, forever. huntd: r0 = a timeout in cycles for
; the sync to start, BC = 1. Both return r0: 0 timed out, 1 not a sync (huntd), 3 a valid command or
; status word in SR, 4 an invalid word
hunt:   ldi     r0, 0
        bci     0
huntd:  mov     to, r0
hu1:    cmpu    r0, r0        ; F = 0
        wait    RA, hi
        jmp     f, hu_to
        ldi     r0, H1
huntq:  mov     to, r0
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
hu_no:  jmp     bcn, hu_bad
        ldi     r0, 0
        mov     to, r0
        jmp     hu1
hu_to:  ldi     r0, 0
        ret
hu_bad: ldi     r0, 1
        ret

; nextw: from right after a word, by S+25. Returns r0: 0 the bus went quiet, 1 a crossing where none may
; be, 2 a data word in SR, 3 a command or status word in SR, 4 an invalid word. nextw_late: from after
; S+25 and by S+50, with a shorter first window
nextw_late: waitt
        ldi     r2, T1 - 25
        jmp     nw_e
nextw:  ldi     r2, T1
nw_e:   waitt                 ; S+25, or S+50
        probe   RA
        jmp     hi, nw_h
        mov     to, r2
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
nw_h:   mov     to, r2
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
