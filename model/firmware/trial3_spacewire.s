; SpaceWire link interface (ECSS-E-ST-50-12C), blind trial 3, Primary 2. Three contexts on the v2.1 chip:
;
;   context 0  R  receiver and exchange-level state machine (8.5): DS decode, parity, escape, credit and
;                 character-sequence errors, NULL detection, the 6.4 and 12.8 us timers
;   context 1  T  transmitter (8.4.4): DS encode; time-code, FCT, N-char or NULL; credit; spill on reset
;   context 2  W  disconnect watchdog: no transition on D or S for about 850 ns (8.9.2.1, 8.11.2)
;
; Pins (external LVDS transceivers assumed):
;   L0 Dout   L4 Sout   L2 Din   L3 Sin
;   L1 PA, L5 PB: R's state, read by T and W. (PA,PB) = 00 ErrorReset, 10 ErrorWait/Ready, 11 Started,
;                 01 Connecting/Run
;   L6 G0, L7 G1: FCTs R has received in Run, as a 2-bit Gray count, for T's credit
; The four state lines are driven and read back by the chip itself and left unconnected on the board.
;
; Host words in (T):  data 0x00dd, time-code 0x01tt, FCT 0x0200 (the host has room for 8 more N-chars),
;   EEP 0x0201, EOP 0x0202 (the low bits are the control code, first bit sent in bit 0)
; Host words out (R): data dd<<8, EOP 0x0001, EEP 0x0002, 0x0003 then tt<<8 for a time-code, FCT received
;   0x0004, Run 0x0010, ErrorReset 0x0020 | reason: 0x21 disconnect, 0x22 parity, 0x23 escape, 0x24
;   credit, 0x25 character sequence, 0x26 Connecting timeout, 0x27 Started timeout, 0x20 power-up
; Link 0 (T and W to R), added to R's r1, the N-chars R still expects: FCT sent +8 (T), credit error
;   +0x8000 (T), disconnect +0xC000 (W)

.equ BIT, 24                ; cycles a bit, both ways: 50 MHz / BIT. A multiple of 3. -D BIT=n
.equ DOUT, 0
.equ PA, 1
.equ DIN, 2
.equ SIN, 3
.equ SOUT, 4
.equ PB, 5
.equ G0, 6
.equ G1, 7
.equ NONE, 0x0204           ; T: no host word waiting (sri 0x81, 2)
.equ T_RESET, 321           ; 6.4 us of ErrorReset, in cycles (8.11.3: 5.82 to 7.22 us)
.equ NW, (640 + BIT // 2) // BIT           ; 12.8 us in bits (8.11.3: 11.64 to 14.33 us)
.equ NC, (640 + 2 * BIT) // (4 * BIT)      ; 12.8 us in 4-bit control characters
.equ RDLY, BIT // 3 * 3     ; strobe reset, data one bit later (8.11.1)

        jmp rx

; ====================================================================== T, context 1
; r0 the character going out, r1 credit (8.3), r2 the next character's sender (or parity), r3 the routine
; that looks for the Gray lines' next step, SR the next host word (NONE: none), TO nonzero while a packet
; is part sent. Every bit is one SET on the tick, data and strobe together (side-set). The slots between
; bits decide the next character, so nothing waits at a character boundary. K, the clock phase D xor S,
; is 1 on a character's even bits (the parity bit is one) and 0 on its odd bits.
.ctx1 tx

; ---- NULL in Started: nothing else may be sent (8.4.4)
sP0:     set.t DOUT, 0 side=1         ; ESC: P = 0
        probe PB
        jmp lo, toff
        set.t DOUT, 1 side=1
        set.t DOUT, 1 side=0
        set.t DOUT, 1 side=1
        set.t DOUT, 0 side=1         ; FCT: P = 0
        probe PA                ; Connecting now?
        ldi r2, sP0
        jmp hi, sP0a
        ldi r2, nP0
sP0a:   set.t DOUT, 1 side=1
        cmpk sr, NONE           ; fetch a host word
        jmp nz, sP0b
        pull
sP0b:   set.t DOUT, 0 side=1
        cmpui r2, nP0           ; Connecting and an FCT waiting: send it straight away
        jmp nz, sP0c
        cmpk sr, 0x200
        jmp nz, sP0c
        ldi r2, fP0
sP0c:   set.t DOUT, 0 side=0
        jmpr r2

; ---- NULL in Connecting and Run, deciding the next character. P = parity of the last control bits
nP1:     set.t DOUT, 1 side=0
        jmp nc0
nP0:     set.t DOUT, 0 side=1
nc0:    probe PB                ; reset?
        jmp lo, toff
        ldi r2, nP0             ; by default another NULL
        cmpui r1, 57            ; FCTs took the credit past 56: credit error (8.3)
        jmp nf, tcred
        set.t DOUT, 1 side=1
        call gchk
        set.t DOUT, 1 side=0
        cmpk sr, NONE           ; fetch a host word
        jmp nz, nc2
        pull
nc2:    mov r0, sr
        set.t DOUT, 1 side=1
        cmpk r0, 0x203          ; EOP, EEP (or FCT, data: put right below), with credit
        jmp nf, nc3
        cmpui r1, 1
        jmp f, nc3
        ldi r2, eP0
nc3:     set.t DOUT, 0 side=1         ; FCT
        cmpui r0, 0x100         ; data, with credit
        jmp nf, nc4
        cmpui r1, 1
        jmp f, nc4
        ldi r2, dP1
nc4:     set.t DOUT, 1 side=1
        call gchk
        set.t DOUT, 0 side=1
        cmpui r0, 0x100         ; time-code
        jmp f, nc6
        cmpk r0, 0x200
        jmp nf, nc6
        ldi r2, tP0
nc6:     set.t DOUT, 0 side=0
        cmpk r0, 0x200          ; FCT, whatever the credit
        jmp nz, nc7
        ldi r2, fP0
nc7:    jmpr r2

; ---- FCT: P = 0, 1, 0, 0. R first counts 8 more N-chars to come. A NULL follows
fP0:     set.t DOUT, 0 side=1
        sri 8, 0
        push
        sri 0x81, 2             ; SR = NONE
        pull
        set.t DOUT, 1 side=1
        set.t DOUT, 0 side=1
        set.t DOUT, 0 side=0
        jmp nP0

; ---- EOP, EEP: P = 0, 1, then the code from the host word's low bits. An N-char; the packet ends
eP0:     set.t DOUT, 0 side=1
        mov r0, sr
        sri 0x81, 2
        pull
        djnz r1, ep0
ep0:    ldi r2, 0
        mov to, r2
        set.t DOUT, 1 side=1
        shr r0
        jmp f, ep10
        set.t DOUT, 0 side=1         ; c0 = 0
        set.t DOUT, 1 side=1         ; EOP
        jmp nP1
ep10:   set.t DOUT, 1 side=0         ; EEP
        set.t DOUT, 0 side=0
        jmp nP1

; ---- data character: P, 0, d0..d7 (7.2). SR holds d; the next host word is fetched as d leaves
dP0:     set.t DOUT, 0 side=1
        jmp dc0
dP1:     set.t DOUT, 1 side=0
dc0:    mov r0, sr
        ldi r2, 0               ; parity of d
        crcw r2, lsb, 0
        crcw r2, lsb, 1
        crcw r2, lsb, 2
        crcw r2, lsb, 3
        set.t DOUT, 0 side=0         ; F
        call gchk
dd0:  shr r0
        jmp f, dd0h
        set.t DOUT, 0 side=1
        jmp dd0j
dd0h: set.t DOUT, 1 side=0
dd0j:
        sri 0x81, 2
        pull
        djnz r1, dg0
dg0:    mov to, r3              ; a packet is part sent
db1:  shr r0
        jmp f, db1h
        set.t DOUT, 0 side=0
        jmp db1j
db1h: set.t DOUT, 1 side=1
db1j:
        probe PB
        jmp lo, toff
db2:  shr r0
        jmp f, db2h
        set.t DOUT, 0 side=1
        jmp db2j
db2h: set.t DOUT, 1 side=0
db2j:
        cmpui r2, 0             ; next, a NULL: P = parity of the 8 bits ...
        ldi r2, nP0
        jmp z, dg2
        ldi r2, nP1
dg2:
db3:  shr r0
        jmp f, db3h
        set.t DOUT, 0 side=0
        jmp db3j
db3h: set.t DOUT, 1 side=1
db3j:
db4:  shr r0
        jmp f, db4h
        set.t DOUT, 0 side=1
        jmp db4j
db4h: set.t DOUT, 1 side=0
db4j:
db5:  shr r0
        jmp f, db5h
        set.t DOUT, 0 side=0
        jmp db5j
db5h: set.t DOUT, 1 side=1
db5j:
db6:  shr r0
        jmp f, db6h
        set.t DOUT, 0 side=1
        jmp db6j
db6h: set.t DOUT, 1 side=0
db6j:
db7:  shr r0
        jmp f, db7h
        set.t DOUT, 0 side=0
        cmpk sr, 0x100          ; ... or data, P = its complement, with credit
        jmp nf, db7l
        cmpui r1, 1
        jmp f, db7l
        add r2, dP0 - nP1
db7l:  jmpr r2
db7h: set.t DOUT, 1 side=1
        cmpk sr, 0x100          ; ... or data, P = its complement, with credit
        jmp nf, db7m
        cmpui r1, 1
        jmp f, db7m
        add r2, dP0 - nP1
db7m:  jmpr r2

; ---- time-code: ESC, then a data character with P = 1 (7.3) and t from the host word; its last 7 bits
; and the choice of what follows are the data character's
tP0:     set.t DOUT, 0 side=1         ; ESC: P = 0
        mov r0, sr
        ldi r2, 0               ; parity of t, xor 1 (the word's bit 8)
        crcw r2, lsb, 0
        crcw r2, lsb, 1
        crcw r2, lsb, 2
        crcw r2, lsb, 3
        set.t DOUT, 1 side=1
        sri 0x81, 2
        pull
        probe PB
        jmp lo, toff
        set.t DOUT, 1 side=0
        call gchk
        set.t DOUT, 1 side=1
        cmpui r2, 0             ; parity of t
        ldi r2, 1
        jmp z, tc3
        ldi r2, 0
tc3:     set.t DOUT, 1 side=0         ; P = 1
        call gchk
        set.t DOUT, 0 side=0         ; F
tb0:  shr r0
        jmp f, tb0h
        set.t DOUT, 0 side=1
        jmp tb0j
tb0h: set.t DOUT, 1 side=0
tb0j:
        jmp db1

; ---- credit error: tell R and send NULLs until it resets the link
tcred:  sri 0x80, 8
        push
        sri 0x81, 2
        jmp toff

; ---- the Gray lines: one step a call is 8 more credit (8.3)
gchk:   jmpr r3
g00:    probe G0
        jmp hi, g00s
        ret
g00s:   ldi r3, g01
        jmp gadd
g01:    probe G1
        jmp hi, g01s
        ret
g01s:   ldi r3, g11
        jmp gadd
g11:    probe G0
        jmp lo, g11s
        ret
g11s:   ldi r3, g10
        jmp gadd
g10:    probe G1
        jmp lo, g10s
        ret
g10s:   ldi r3, g00
gadd:   add r1, 8
        ret

; ---- transmitter reset. R or W has forced both lines low, strobe first. A packet part sent is spilled:
; what's queued of it goes, up to its EOP or EEP (8.9.4)
tx:     tset BIT
        side SOUT
        ldi r2, 1
        poly r2                 ; CRC with polynomial 1: a running parity
        sri 0x81, 2
        jmp tkeep
toff:   mov r2, to
        cmpui r2, 0
        jmp z, tkeep
tsp:    cmpk sr, NONE
        jmp nz, tsp1
        pull
        cmpk sr, NONE
        jmp z, tkeep            ; the rest isn't queued: the host hears of the reset from R
tsp1:   cmpk sr, 0x200
        jmp z, tkeep            ; an FCT request stays
        sri 0x81, 2             ; the word goes
        jmp f, tsp              ; data or time-code: more to spill. EOP, EEP: done
tkeep:  ldi r2, 0
        mov to, r2
        ldi r1, 0               ; credit 0 (8.3)
        ldi r3, g00             ; R starts the Gray count at 00 in ErrorReset
        wait PB, hi             ; Started
        set DOUT, 0 side=0
        mode DOUT, eng
        mode SOUT, eng
        jmp sP0                 ; first bit a parity of 0 (7.5), and a NULL before any FCT

; ====================================================================== W, context 2
; Armed once R has left ErrorReset and a first edge has come (8.9.2.1; here an edge of D). Then a D edge since the
; last look sets M (TSRC on D's edges, its tick never taken) and S is looked at directly: a look is 3
; slots, 9 cycles, and 4 looks in a row with no change are a disconnect.
.ctx2 wd
wd:     tsrc DIN, both
woff:   probe PA
        jmp hi, wfirst
        probe PB
        jmp hi, wfirst
        jmp woff
wfirst: probe DIN               ; arm on the first edge of D: it also leaves a tick pending, so
        jmp hi, wf1             ; every later D edge sets M
wf0:    probe DIN
        jmp lo, wf0
        jmp warm
wf1:    probe DIN
        jmp hi, wf1
warm:   probe SIN
        jmp hi, wh1
wl:     jmp m, wl1              ; S low: a D edge or S rising starts the count again
wl1:    probe SIN
        jmp hi, wh1
        jmp m, wl1
        probe SIN
        jmp hi, wh1
        jmp m, wl1
        probe SIN
        jmp hi, wh1
        jmp m, wl1
        probe SIN
        jmp hi, wh1
        mode SOUT, f0           ; disconnect
        jmp wdisc1
wh1:    probe SIN
        jmp lo, wl1
        jmp m, wh1
        probe SIN
        jmp lo, wl1
        jmp m, wh1
        probe SIN
        jmp lo, wl1
        jmp m, wh1
        probe SIN
        jmp lo, wl1
wdisc:  mode SOUT, f0           ; disconnect: stop transmitting, strobe first
wdisc1: sri 0xC0, 8
        delay RDLY - 3 cycles
        mode DOUT, f0
        push                    ; tell R
wwait:  probe PA                ; until R is in ErrorReset
        jmp hi, wwait
        probe PB
        jmp hi, wwait
        jmp woff

; ====================================================================== R, context 0
; r0 scratch and data parity, r1 N-chars still expected (8.3) plus link 0's events, r2 the 12.8 us timer
; in characters, r3 what an FCT does (e_seq before Connecting, fct_first in Connecting, then the Gray
; step for T), so r3 >= rg00 means Run. TO is nonzero while a received packet is open.
; Bits are read on R's tick, which an edge on Din re-phases to mid-bit (CODE sync). acc is 1 xor the
; parity of the last character's data or control bits: P xor F must equal it (7.4).

rx:     set PA, 0
        set PB, 0
        set G0, 0
        set G1, 0
        set DOUT, 0
        mode PA, eng
        mode PB, eng
        mode G0, eng
        mode G1, eng
        mode SOUT, f0
        mode DOUT, f0
        side PB                 ; "set PA, a side=b" moves both state lines on one edge
        tset BIT                ; a tick a bit; an edge on Din re-phases it
        tsrc DIN, off
        code sync
        ldi r0, 1
        poly r0                 ; CRC with polynomial 1: a running parity
        ldi r0, 0x20            ; power-up: ErrorReset
        jmp rerr

; ---- errors (8.9): r0 the reason
e_par:  ldi r0, 0x22
        jmp rerr
e_esc:  ldi r0, 0x23
        jmp rerr
e_cred: ldi r0, 0x24
        jmp rerr
e_seq:  ldi r0, 0x25
        jmp rerr
e_tmo:  ldi r0, 0x26
        jmp rerr
e_event: ldi r0, 0x24           ; T: credit past 56; or data with no credit outstanding (r1 wrapped)
        cmpk r1, 0xC000
        jmp f, rerr
        cmpk r1, 0xFF00
        jmp nf, rerr
e_disc: ldi r0, 0x21            ; W: disconnect
rerr:   mode SOUT, f0           ; ErrorReset: transmitter reset, strobe first
        set PA, 0 side=0
        set G0, 0               ; the Gray count starts again at 00
        set G1, 0
        mov r2, to              ; a packet open: end it with EEP in the receive buffer (8.9.4)
        cmpui r2, 0
        jmp z, rerr1
        sri 2, 0
        push
rerr1:  mov sr, r0
        push
        sri 0, 0
        mov to, sr
        delay RDLY - 6 cycles
        mode DOUT, f0
        delay T_RESET - RDLY - 39 cycles
rflush: pull                    ; events from before the reset are stale
        jmp nf, rflush
        ldi r1, 0x17            ; NULL detection: the last 8 bits 11101000 ...
        ldi r3, 0x80            ; ... and a 0 before them (8.5.3.2)
        set PA, 1 side=0        ; ErrorWait: receiver on, transmitter off
        ldi r2, NW
sw:     in.t DIN
        cmp low, r1
        jmp z, cw
        djnz r2, sw
        pull                    ; 12.8 us over. A disconnect seen meanwhile?
        jmp nf, e_disc
        set PA, 1 side=1        ; Ready, and Started at once (link enabled): T sends NULLs
        ldi r2, NW
ss:     in.t DIN
        cmp low, r1
        jmp z, cs
        djnz r2, ss
        ldi r0, 0x27            ; Started for 12.8 us and no NULL
        jmp rerr
cw:     probe.t DIN             ; the next character's flag is 1
        jmp lo, sw
        mov r0, sr
        and r0, r3              ; and the NULL's first parity bit 0
        jmp nz, sw
        ldi r3, e_seq         ; gotNULL in ErrorWait: in step with characters; only NULLs now
        shr r2, 2               ; what's left of 12.8 us, in characters
        add r2, 1               ; (at least one)
        ldi r1, 0
        jmp rctl
cs:     probe.t DIN
        jmp lo, ss
        mov r0, sr
        and r0, r3
        jmp nz, ss
        set PA, 0 side=1        ; gotNULL in Started: Connecting, T may send FCTs
        ldi r3, fct_first
        ldi r2, NC
        ldi r1, 0
        jmp rctl

; ---- characters. acc 1: after FCT, ESC, NULL. acc 0: after EOP, EEP. Data sets it from r0
E1:     probe.t DIN             ; P
        jmp hi, Tdat
        jmp Tctl
E0:     probe.t DIN
        jmp hi, Tctl
Tdat:   sri 0, 0                ; P says data (F = 0) or a parity error
        pull                    ; events
        addr r1, sr
        cmpk r1, 0x8000
        probe.t DIN             ; F
        jmp nf, e_event
        jmp lo, rdat
        jmp e_par
Tctl:   sri 0, 0                ; P says control (F = 1)
        pull
        addr r1, sr
        cmpk r1, 0x8000
        probe.t DIN
        jmp nf, e_event
        jmp lo, e_par
rctl:   probe.t DIN             ; c0
        jmp hi, rc1
        probe.t DIN             ; c1
        jmp hi, reop
        jmpr r3                 ; FCT
rc1:    probe.t DIN
        sri 2, 0                ; EEP
        jmp lo, rnc
        djnz r2, resc           ; ESC: a character of the timer
        cmpui r3, rg00          ; (Run has no timer: r2 runs on round)
        jmp nf, resc
        ldi r0, resc
        jmp rtmo
resc:   probe.t DIN             ; P, acc 1
        jmp hi, rescp
        probe.t DIN             ; F must be 1
        jmp lo, e_par
        probe.t DIN             ; c0
        jmp hi, e_esc           ; ESC EEP, ESC ESC
        probe.t DIN             ; c1
        jmp hi, e_esc           ; ESC EOP
        djnz r2, E1             ; NULL
        cmpui r3, rg00
        jmp nf, E1
        ldi r0, E1
        jmp rtmo
rescp:  probe.t DIN             ; P = 1 after ESC: F = 0, a time-code
        jmp hi, e_par
        sri 3, 0
        push                    ; a time-code follows
        jmp rd8s
reop:   sri 1, 0                ; EOP
rnc:    cmpui r3, rg00          ; N-chars only in Run
        jmp f, e_seq
        cmpui r1, 1             ; and only with a credit outstanding (8.5.3.6)
        jmp f, e_cred
        djnz r1, rnc1
rnc1:   push
        mov to, low             ; the packet is closed
        jmp E0
rdat:   djnz r1, rdat1          ; none outstanding: r1 wraps, and the next character's check sees it
rdat1:  mov to, r3              ; a packet is open
rd8s:   sri 0, 0                ; 8 bits, LSB first; r0 ends as 1 xor their parity, acc for what follows
        ldi r0, 1
        bci 8
rd8:    in.t DIN
        cmpui r3, rg00          ; only in Run
        jmp f, e_seq
        crc r0, lsb
        jmp bcn, rd8
        push                    ; dd<<8
        jmp z, E0
        jmp E1

; ---- the 12.8 us are up, r0 where to go on
rtmo:   cmpui r3, e_seq
        jmp nz, e_tmo           ; Connecting and no FCT
        set PA, 0 side=1        ; ErrorWait over: Ready, Started, and Connecting since gotNULL
        ldi r3, fct_first
        ldi r2, NC
        jmpr r0
fct_first:                      ; FCT in Connecting: Run (8.5.2.6). It counts for T too
        set G0, 1               ; 00 -> 01
        ldi r3, rg01
        probe.t DIN             ; P, acc 1
        sri 0x10, 0
        push                    ; Run
        jmp hi, Tdat
        jmp Tctl

; ---- Run: an FCT moves the Gray count on, for T
rg00:   set G0, 1
        ldi r3, rg01
        jmp rgd
rg01:   set G1, 1
        ldi r3, rg11
        jmp rgd
rg11:   set G0, 0
        ldi r3, rg10
        jmp rgd
rg10:   set G1, 0
        ldi r3, rg00
rgd:    probe.t DIN             ; P, acc 1
        sri 4, 0
        push                    ; FCT received
        jmp hi, Tdat
        jmp Tctl
