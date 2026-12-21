; SPI man-in-the-middle, mode 0: a controller on lines 0-3 reads a register from a target on lines 4-7, and gets a
; value of our choosing. Everything else passes straight through, 60 ns late: other commands, other registers, and
; every byte after the forged one.
;
; The command is read as it passes. If it's CMD, MISO is taken over for one byte, changing as SCK falls like the
; target's own bits. The target sends its real answer and can't tell that nobody heard it.
; Transfers must end on whole bytes: a chip select that rises inside the command byte isn't noticed.
.equ SCK, 0
.equ CS, 1
.equ MOSI, 2
.equ MISO, 3                  ; to the controller. The target's own MISO is line 7
.equ CMD, 0x83                ; read register 3
.equ FORGED, 0x55
        mode    SCK + 4, pass
        mode    CS + 4, pass
        mode    MOSI + 4, pass
        mode    MISO, pass
        msb     1
top:    wait    CS, hi
        wait    CS, lo
        bci     8
cmd:    wait    SCK, rise
        in      MOSI
        jmp     bcn, cmd
        mov     r0, sr
        ldi     r1, 0xFF
        and     r0, r1
        cmpi    r0, CMD
        jmp     nz, top
        sri     FORGED, 8
        bci     8
bit:    wait    SCK, fall
        out     MISO          ; sets the level, then the line is ours
        mode    MISO, eng
        jmp     bcn, bit
        wait    SCK, rise     ; the last bit has to stay until it has been read
        wait    SCK, fall
        mode    MISO, pass
        jmp     top
