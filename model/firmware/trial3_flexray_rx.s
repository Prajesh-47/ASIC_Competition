; FlexRay channel A frame decoder, 2.5 Mbit/s (trial 3, primary 3). Context 0 of a two-context image (NCTX = 2),
; so this context has a slot every 2 cycles and a 400 ns bit is 20 cycles = 10 slots.
;
; RxD from the bus driver on L0. Every decoded element goes to the link (host register 21: context 0 pushes to link
; 0), where context 1 checks it:
;   0x0300        frame start, pushed a fixed time after the secondary time reference point (the BSS edge after
;                 the FSS; the node firmware times the clock sync from it)
;   0x02bb        a data byte bb (header, payload or CRC byte) whose BSS was correct
;   0x0100        frame end: FES correct
;   0x0140        coding error: the second BSS bit was HIGH (no falling edge), the first wrong bit ends the frame
;   0x0180        coding error: the second FES bit was LOW
;   0x01C0        coding error before the header: TSS too long, or more than 3 HIGH bits before the first BSS edge
;
; Decoding (FlexRay CSP v2.1 Rev A sections 3.2.2-3.2.6, which v3.0.1 keeps): the spec samples every 50 ns (8 a bit),
; majority-votes the last 5 samples, re-aligns the sample counter on a voted falling edge (only between the two BSS
; bits inside a frame, and on the TSS edge), and strobes at sample 5 after it. The voted value at the strobe is then
; the majority of raw samples 2-6 of the bit, i.e. a 200 ns window centred on the middle of the bit. This decoder
; takes the majority of three raw samples at 6, 10 and 14 cycles (120, 200, 280 ns) after the bit's start, with the
; bit start re-aligned on every BSS falling edge, and on the TSS edge. A glitch of up to one sample period (50 ns,
; 3 cycles after the synchronizer), which is the spec's stated tolerance (3.2.7), changes at most one of the three.
; An edge that turns out to be shorter than 6 cycles is treated as a glitch and the edge is waited for again.

.equ NCTX, 2
.equ RXD, 0
.equ TSSTX, 15                 ; gdTSSTransmitter (3-15). TSS accepted with 1 to TSSTX + 1 strobed LOW bits (3.2.5)
.equ TO_FSS, 30                ; slots from the FSS strobe to the BSS edge: up to 3 HIGH bits are accepted (3.2.6.3)
.equ TO_BSS, 9                 ; slots past the end of the first BSS bit before the second counts as HIGH
.equ TO_IDLE, 105              ; slots of HIGH for channel idle: cChannelIdleDelimiter = 11 bits (3.2.4)
.equ PHASE, 22                 ; TPHASE value putting the first data bit's first sample 26 cycles after the edge

rx_start:
    msb   1
    tset  20                   ; one bit, gdBit = 400 ns
    ldi   r1, PHASE
    ldi   r3, TO_BSS
rx_idle:                       ; channel idle: TO_IDLE slots of HIGH in a row
    ldi   r2, TO_IDLE
    mov   to, r2
rx_idle_l:
    cmpu  r0, r0               ; clear F: a WAIT timeout sets it
    wait  RXD, lo
    jmp   f, rx_quiet
    jmp   rx_idle_l
rx_quiet:
    ldi   r2, 0
    mov   to, r2               ; no timeout while waiting for a TSS
rx_tss:
    wait  RXD, lo
    tphase r1                  ; this bit's first sample 6 cycles in, then one every 20
    probe RXD
    jmp   lo, rx_tss_ok
    probe RXD
    jmp   hi, rx_tss           ; HIGH 4 and 8 cycles after: a glitch, not a TSS
rx_tss_ok:
    ldi   r0, 1                ; LOW bits of TSS so far
rx_tsl:                        ; majority of 3 at 6, 10, 14 cycles into the bit
    probe.t RXD
    jmp   hi, rx_tsl_a1
    probe RXD
    jmp   lo, rx_tss_low
    probe RXD
    jmp   lo, rx_tss_low
    jmp   rx_fss
rx_tsl_a1:
    probe RXD
    jmp   hi, rx_fss
    probe RXD
    jmp   hi, rx_fss
rx_tss_low:
    add   r0, 1
    cmpu  r0, TSSTX + 2
    jmp   f, rx_tsl
    jmp   rx_err_tss           ; TSS too long (or a CAS/MTS, which a frame decoder doesn't decode)
rx_fss:                        ; the FSS strobed HIGH: the next falling edge is the secondary TRP
    ldi   r2, TO_FSS
    mov   to, r2
    sri   3, 8                 ; frame start word, pushed at the edge
    cmpu  r0, r0               ; F is set from the TSS count; inside a frame nothing sets it
    jmp   rx_wait
rx_edge:                       ; a BSS falling edge: re-align, push the last byte (or the start word)
    mov   to, r3
rx_wait:
    wait  RXD, lo
    jmp   f, rx_noedge
    tphase r1
    probe RXD                  ; the second BSS bit, 6, 10 and 14 cycles after the edge
    jmp   lo, rx_bl
    probe RXD
    jmp   hi, rx_wait          ; HIGH at 6 and 10: the edge was a glitch (a glitch changes one sample at most)
    probe RXD
    jmp   hi, rx_noedge        ; HIGH, LOW, HIGH: the second BSS bit is HIGH
    jmp   rx_push
rx_bl:
    probe RXD
    jmp   lo, rx_push
    probe RXD
    jmp   hi, rx_noedge        ; LOW, HIGH, HIGH
rx_push:
    push                       ; the last byte, or the start word
rx_byte:
    sri   2                    ; SR = 0x0002, then 8 bits shift in: 0x02bb
    bci   8
rx_d:                          ; 8 data bits, MSB first
    probe.t RXD
    jmp   hi, rx_d_a1
    probe RXD
    jmp   lo, rx_d0
    probe RXD
    jmp   lo, rx_d0
    jmp   rx_d1
rx_d_a1:
    probe RXD
    jmp   hi, rx_d1
    probe RXD
    jmp   hi, rx_d1
rx_d0:
    out   15                   ; line 15 drives nothing: shifts a 0 into SR
    jmp   bcn, rx_d
    jmp   rx_bh
rx_d1:
    in    15                   ; line 15 reads 1: shifts a 1 into SR
    jmp   bcn, rx_d
rx_bh:                         ; the bit after a byte: HIGH is a BSS, LOW is an FES
    probe.t RXD
    jmp   hi, rx_bh_a1
    probe RXD
    jmp   lo, rx_fes
    probe RXD
    jmp   lo, rx_fes
    jmp   rx_edge
rx_bh_a1:
    probe RXD
    jmp   hi, rx_edge
    probe RXD
    jmp   hi, rx_edge
rx_fes:                        ; second FES bit must be HIGH
    probe.t RXD
    jmp   hi, rx_fes_a1
    probe RXD
    jmp   lo, rx_fes_bad
    probe RXD
    jmp   lo, rx_fes_bad
    jmp   rx_eof
rx_fes_a1:
    probe RXD
    jmp   hi, rx_eof
    probe RXD
    jmp   hi, rx_eof
rx_fes_bad:
    push
    sri   3, 7                 ; 0x0180
    push
    jmp   rx_idle
rx_eof:
    push
    sri   1, 8                 ; 0x0100
    push
    jmp   rx_idle
rx_noedge:                     ; no falling edge in time
    cmpk  sr, 0x0300
    jmp   z, rx_err_tss        ; after the FSS: too many HIGH bits
    push                       ; after a byte: it was complete, the BSS wasn't
rx_err_bss:
    sri   5, 6                 ; 0x0140
    push
    jmp   rx_idle
rx_err_tss:
    sri   7, 6                 ; 0x01C0
    push
    jmp   rx_idle
