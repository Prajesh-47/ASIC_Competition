; DMX512 transmitter: break, mark after break, then slots at 250 kbaud, 8N2.
; Host: a count of slots, start code included, then one word per slot.
.equ BIT, 200
.equ TX, 4
        set     TX, 1
        mode    TX, eng
        tset    BIT
top:    pullw   16
        mov     r0, sr
        set     TX, 0
        delay   5000          ; break, 100 us (at least 92)
        set     TX, 1
        delay   800           ; mark after break, 16 us (at least 12)
slot:   pullw   8
        set.t   TX, 0
bit:    outb.t  TX, bit
        set.t   TX, 1         ; two stop bits
        nop.t
        nop.t                 ; one idle bit between slots
        djnz    r0, slot
        jmp     top
