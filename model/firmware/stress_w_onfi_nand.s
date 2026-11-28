; ONFI NAND flash host, asynchronous data interface, timing mode 0. Stress trial (lab/explore/stress-wild.md).
; One context. An 8-bit bus that turns around between writes and reads, with three strobes.
;
; Lines: IO0-7 on uio 0-7 (LANES 8: one OUT or IN moves the whole bus), CLE on AUX 0 (line 8), ALE on
; AUX 1 (9), WE# on AUX 2 (10), RE# on AUX 3 (11). CE# is tied low and WP# high on the board; R/B# is
; not wired (ui[7:4] would share pins with the quad host link), so the host polls Read Status (70h) for
; RDY instead, which ONFI allows.
;
; Host words in, one bus cycle each:
;   0x01cc  command cycle: CLE high, cc on IO, a WE# pulse
;   0x02aa  address cycle: ALE high
;   0x03dd  data input cycle (program data)
;   0x04nn  read nn bytes (nn even, 0 means 256): RE# pulses with IO released. Pushes nn/2 words,
;           the first byte of each pair in the low half
; Timing, mode 0 (ONFI 2.2 table 22), at 20 ns a cycle with one context:
;   WE# low 5 cycles (tWP >= 50 ns), CLE/ALE set 2 cycles before it falls and held 2 after it rises
;   (tCLS/tALS >= 50, tCLH/tALH >= 20), data from WE#'s fall (tDS >= 40) to 2 cycles after its rise
;   (tDH >= 20). RE# low 6 cycles (tRP >= 50), sampled 4 cycles after its fall: tREA <= 40 ns plus the
;   2-cycle input synchronizer; high 3 (tREH >= 30). Turnarounds wait tWHR (120) and tRHW (200).
.equ CLE, 8
.equ ALE, 9
.equ WE, 10
.equ RE, 11
        set     WE, 1         ; AUX_OUT is 0 at reset and while stopped, so WE# and RE# are asserted
        set     RE, 1         ; until here: the target sees one stray cycle at START (see the report)
        set     CLE, 0
        set     ALE, 0
        lanes   8
        side    WE
        ldi     r0, 1         ; r0 = 1 while IO is released
cmd:    pullw   0
        mov     r1, low
        cmpi    r1, 4
        jmp     z, read
        cmpi    r0, 0
        jmp     z, drv
        delay   10            ; tRHW: RE# high to WE# low >= 200 ns, with the turn below
        mode    0, eng        ; one MODE a line: the bus turns in 8 instructions
        mode    1, eng
        mode    2, eng
        mode    3, eng
        mode    4, eng
        mode    5, eng
        mode    6, eng
        mode    7, eng
        ldi     r0, 0
drv:    cmpi    r1, 1
        jmp     nz, drv2
        set     CLE, 1
        jmp     pulse
drv2:   cmpi    r1, 2
        jmp     nz, pulse
        set     ALE, 1
pulse:  nop                   ; tCLS / tALS
        out     0 side=0      ; the byte, and WE# low, on the same edge
        delay   4
        set     WE, 1         ; WE# low 5 cycles
        nop                   ; tDH, tCLH, tALH
        set     CLE, 0
        set     ALE, 0
        jmp     cmd

read:   ldi     r2, 0xFF
        mov     r3, sr
        and     r3, r2        ; bytes
        jmp     nz, rn
        ldi     r3, 256
rn:     shr     r3            ; pairs
        cmpi    r0, 1
        jmp     z, rgo
        mode    0, hiz
        mode    1, hiz
        mode    2, hiz
        mode    3, hiz
        mode    4, hiz
        mode    5, hiz
        mode    6, hiz
        mode    7, hiz
        ldi     r0, 1
rgo:    delay   2             ; tWHR: WE# high to RE# low >= 120 ns, with the turn above
rl:     set     RE, 0 dly=5
        in      0             ; IO as it was 2 cycles ago: 4 after RE# fell
        set     RE, 1
        delay   2             ; tREH
        set     RE, 0 dly=5
        in      0
        set     RE, 1
pw:     cmpu    r3, r3        ; F = 0
        push
        jmp     f, pw         ; the host's FIFO is full: wait, with RE# high (tREH has no maximum)
        djnz    r3, rl
        jmp     cmd
