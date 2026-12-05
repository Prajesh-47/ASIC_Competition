# Generates the T (transmitter) section of trial3_spacewire.s. Run once; the output is pasted in the file.
def sv(d, k):          # strobe for data d at clock phase k: S = D xor K
    return d ^ k

def static(d, k, comment=""):
    return f"        set.t DOUT, {d} side={sv(d, k)}" + (f"         ; {comment}" if comment else "")

def dbit(name, k, after, final=None):
    """One data bit from r0's low bit: shr, branch, SET with the strobe. `after` = lines both paths join."""
    out = [f"{name}:  shr r0" if len(name) < 6 else f"{name}: shr r0",
           f"        jmp f, {name}h",
           f"        set.t DOUT, 0 side={sv(0, k)}"]
    if final:
        out += final(name + "l")
        out += [f"{name}h: set.t DOUT, 1 side={sv(1, k)}"]
        out += final(name + "m")
    else:
        out += [f"        jmp {name}j",
                f"{name}h: set.t DOUT, 1 side={sv(1, k)}",
                f"{name}j:"] + after
    return out

L = []
w = L.append
w("; ====================================================================== T, context 1")
w("; r0 the character going out, r1 credit (8.3), r2 the next character's sender (or parity), r3 the routine")
w("; that looks for the Gray lines' next step, SR the next host word (NONE: none), TO nonzero while a packet")
w("; is part sent. Every bit is one SET on the tick, data and strobe together (side-set). The slots between")
w("; bits decide the next character, so nothing waits at a character boundary. K, the clock phase D xor S,")
w("; is 1 on a character's even bits (the parity bit is one) and 0 on its odd bits.")
w(".ctx1 tx")
w("")
w("; ---- NULL in Started: nothing else may be sent (8.4.4)")
w("sP0:" + static(0, 1, "ESC: P = 0")[3:])
w("        probe PB")
w("        jmp lo, toff")
w(static(1, 0))
w(static(1, 1))
w(static(1, 0))
w(static(0, 1, "FCT: P = 0"))
w("        probe PA                ; Connecting now?")
w("        ldi r2, sP0")
w("        jmp hi, sP0a")
w("        ldi r2, nP0")
w("sP0a:" + static(1, 0)[5:])
w("        cmpk sr, NONE           ; fetch a host word")
w("        jmp nz, sP0b")
w("        pull")
w("sP0b:" + static(0, 1)[5:])
w("        cmpui r2, nP0           ; Connecting and an FCT waiting: send it straight away")
w("        jmp nz, sP0c")
w("        cmpk sr, 0x200")
w("        jmp nz, sP0c")
w("        ldi r2, fP0")
w("sP0c:" + static(0, 0)[5:])
w("        jmpr r2")
w("")
w("; ---- NULL in Connecting and Run, deciding the next character. P = parity of the last control bits")
w("nP1:" + static(1, 1)[3:])
w("        jmp nc0")
w("nP0:" + static(0, 1)[3:])
w("nc0:    probe PB                ; reset?")
w("        jmp lo, toff")
w("        ldi r2, nP0             ; by default another NULL")
w("        cmpui r1, 57            ; FCTs took the credit past 56: credit error (8.3)")
w("        jmp nf, tcred")
w(static(1, 0))
w("        call gchk")
w(static(1, 1))
w("        cmpk sr, NONE           ; fetch a host word")
w("        jmp nz, nc2")
w("        pull")
w("nc2:    mov r0, sr")
w(static(1, 0))
w("        cmpk r0, 0x203          ; EOP, EEP (or FCT, data: put right below), with credit")
w("        jmp nf, nc3")
w("        cmpui r1, 1")
w("        jmp f, nc3")
w("        ldi r2, eP0")
w("nc3:" + static(0, 1, "FCT")[3:])
w("        cmpui r0, 0x100         ; data, with credit")
w("        jmp nf, nc4")
w("        cmpui r1, 1")
w("        jmp f, nc4")
w("        ldi r2, dP1")
w("nc4:" + static(1, 0)[3:])
w("        call gchk")
w(static(0, 1))
w("        cmpui r0, 0x100         ; time-code")
w("        jmp f, nc6")
w("        cmpk r0, 0x200")
w("        jmp nf, nc6")
w("        ldi r2, tP0")
w("nc6:" + static(0, 0)[3:])
w("        cmpk r0, 0x200          ; FCT, whatever the credit")
w("        jmp nz, nc7")
w("        ldi r2, fP0")
w("nc7:    jmpr r2")
w("")
w("; ---- FCT: P = 0, 1, 0, 0. R first counts 8 more N-chars to come. A NULL follows")
w("fP0:" + static(0, 1)[3:])
w("        sri 8, 0")
w("        push")
w("        sri 0x81, 2             ; SR = NONE")
w("        pull")
w(static(1, 0))
w(static(0, 1))
w(static(0, 0))
w("        jmp nP0")
w("")
w("; ---- EOP, EEP: P = 0, 1, then the code from the host word's low bits. An N-char; the packet ends")
w("eP0:" + static(0, 1)[3:])
w("        mov r0, sr")
w("        sri 0x81, 2")
w("        pull")
w("        djnz r1, ep0")
w("ep0:    ldi r2, 0")
w("        mov to, r2")
w(static(1, 0))
w("        shr r0")
w("        jmp f, ep10")
w(static(0, 1, "c0 = 0"))
w(static(1, 0, "EOP"))
w("        jmp nP1")
w("ep10:" + static(1, 1, "EEP")[5:])
w(static(0, 0))
w("        jmp nP1")
w("")
w("; ---- data character: P, 0, d0..d7 (7.2). SR holds d; the next host word is fetched as d leaves")
w("dP0:" + static(0, 1)[3:])
w("        jmp dc0")
w("dP1:" + static(1, 1)[3:])
w("dc0:    mov r0, sr")
w("        ldi r2, 0               ; parity of d")
w("        crcw r2, lsb, 0")
w("        crcw r2, lsb, 1")
w("        crcw r2, lsb, 2")
w("        crcw r2, lsb, 3")
w(static(0, 0, "F"))
w("        call gchk")
L += dbit("dd0", 1, ["        sri 0x81, 2", "        pull", "        djnz r1, dg0",
                      "dg0:    mov to, r3              ; a packet is part sent"])
gaps = [["        probe PB", "        jmp lo, toff"],
        ["        cmpui r2, 0             ; next, a NULL: P = parity of the 8 bits ...", "        ldi r2, nP0",
         "        jmp z, dg2", "        ldi r2, nP1", "dg2:"],
        [], [], [], []]
def final(tag):
    return [f"        cmpk sr, 0x100          ; ... or data, P = its complement, with credit",
            f"        jmp nf, {tag}",
            f"        cmpui r1, 1",
            f"        jmp f, {tag}",
            f"        add r2, dP0 - nP1",
            f"{tag}:  jmpr r2"]
for k in range(1, 8):
    if k < 7:
        L += dbit(f"db{k}", 1 - (k & 1), gaps[k - 1])
    else:
        L += dbit(f"db{k}", 1 - (k & 1), [], final)
w("")
w("; ---- time-code: ESC, then a data character with P = 1 (7.3) and t from the host word; its last 7 bits")
w("; and the choice of what follows are the data character's")
w("tP0:" + static(0, 1, "ESC: P = 0")[3:])
w("        mov r0, sr")
w("        ldi r2, 0               ; parity of t, xor 1 (the word's bit 8)")
w("        crcw r2, lsb, 0")
w("        crcw r2, lsb, 1")
w("        crcw r2, lsb, 2")
w("        crcw r2, lsb, 3")
w(static(1, 0))
w("        sri 0x81, 2")
w("        pull")
w("        probe PB")
w("        jmp lo, toff")
w(static(1, 1))
w("        call gchk")
w(static(1, 0))
w("        cmpui r2, 0             ; parity of t")
w("        ldi r2, 1")
w("        jmp z, tc3")
w("        ldi r2, 0")
w("tc3:" + static(1, 1, "P = 1")[3:])
w("        call gchk")
w(static(0, 0, "F"))
L += dbit("tb0", 1, ["        jmp db1"])
w("")
w("""; ---- credit error: tell R and send NULLs until it resets the link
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
""")
print("\n".join(L))
