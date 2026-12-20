; I2S controller, 16-bit stereo. WS changes one clock before each word's MSB. Host: left, right, left, ...
.equ HALF, 16                 ; SCK at 50 MHz / 32 = 1.5625 MHz, a 48.8 kHz frame rate
.equ SCK, 4
.equ WS, 5
.equ SD, 6
        set     SCK, 0
        mode    SCK, eng
        set     WS, 1
        mode    WS, eng
        mode    SD, eng
        msb     1
        side    SCK
        tset    HALF
        set.t   WS, 0 side=0  ; one clock with WS moving, or a receiver misses the first MSB
        set     SD, 0
        nop.t   side=1
top:    pullw   15
lb:     out.t   SD side=0
        nop.t   side=1
        jmp     bcn, lb
        set.t   WS, 1 side=0  ; the LSB goes with WS for the next word
        out     SD
        nop.t   side=1
        pullw   15
rb:     out.t   SD side=0
        nop.t   side=1
        jmp     bcn, rb
        set.t   WS, 0 side=0
        out     SD
        nop.t   side=1
        jmp     top
