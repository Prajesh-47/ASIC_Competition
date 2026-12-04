; Read an SPI flash and record the transaction in the capture unit, for PulseView.
;
; The host sets the capture unit's watched lines first (registers 6 and 7: 0x54, 0x76 for SCK, MOSI, CS,
; MISO as channels 0-3), then pushes the transaction, byte << 8 a word: the READ command (0x03), three
; address bytes and one 0 for each byte to read. Each reply comes back to the host in the low 8 bits.
; CAPON and CAPOFF bracket the transaction, so capture memory holds just it, and host/splice_host's
; capture.py turns that memory into a VCD.
.equ HALF, 25                 ; SPI mode 0 at 1 MHz
.equ N, 10                    ; bytes in the transaction: command, 3 address bytes, 6 data bytes
.equ SCK, 4
.equ MOSI, 5
.equ CS, 6
.equ MISO, 7
        set     SCK, 0        ; set values first, or the lines glitch when they're taken
        mode    SCK, eng
        set     MOSI, 0
        mode    MOSI, eng
        set     CS, 1
        mode    CS, eng
        msb     1
        side    SCK
        tset    HALF
        ldi     r0, N
        capon
        nop.t                 ; a little idle in the capture before CS falls
        nop.t
        set.t   CS, 0
top:    pullw   8
bit:    out.t   MOSI ns side=0
        inb.t   MISO, bit side=1
        push
        djnz    r0, top
        set.t   SCK, 0        ; mode 0: the clock idles low
        set.t   CS, 1
        nop.t
        nop.t
        capoff
        halt
