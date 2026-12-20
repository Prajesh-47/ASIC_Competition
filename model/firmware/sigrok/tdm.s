; TDM audio controller: four 16-bit slots a frame. The frame pulse is one clock long and one clock early, over the
; last bit of the frame before (DSP mode A).
.equ HALF, 16
.equ CK, 4
.equ FS, 5
.equ SD, 6
        set     CK, 0
        mode    CK, eng
        set     FS, 0
        mode    FS, eng
        set     SD, 0
        mode    SD, eng
        msb     1
        side    CK
        tset    HALF
        set.t   FS, 1 side=0
        nop.t   side=1
top:    ldi     r0, 3
        pullw   16
        set.t   FS, 0 side=0
        out     SD
        nop.t   side=1
        jmp     bit
more:   pullw   16
bit:    out.t   SD side=0
        nop.t   side=1
        jmp     bcn, bit
        djnz    r0, more
        pullw   15            ; the fourth slot, with the pulse on its last bit
last:   out.t   SD side=0
        nop.t   side=1
        jmp     bcn, last
        set.t   FS, 1 side=0
        out     SD
        nop.t   side=1
        jmp     top
