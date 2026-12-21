# SPDX-FileCopyrightText: © 2026 Prajesh-47
# SPDX-License-Identifier: Apache-2.0
"""SPLICE assembler. Usage: python -m splice.asm firmware/uart_tx.s [-o out.hex] [-D BIT=434]

    label:
    set.t  4, 1  side=1 dly=3     ; ".t" waits for the next tick, side= also drives the SIDE line
    outb.t 4, label               ; branch back within 15 words
    out    4 ns                   ; hold SR, for full duplex
    wait   0, fall
    jmp    bcn, label             ; or: jmp label
    ldi    r0, 0x1234             ; pseudo: two words if the value needs them
    cmpu   r0, 400                ; a constant: CMPUI (one word) up to 511, else CMPK (two words, two slots)
    delay  1000                   ; pseudo: spend exactly this many of the context's slots
    delay  868 cycles             ; pseudo: spend exactly this many clock cycles, whatever NCTX is
    .equ   BIT, 434
    .ctx1  label                  ; where context 1 starts; .ctx2 and .ctx3 likewise

Operands may use + - * / // << >> and parentheses over numbers and .equ names.

NCTX is the number of contexts running, which the host sets at START. With n running, each context gets
every nth cycle, so an instruction and each DLY count take n cycles. It is 1 + the highest .ctxN in the
source, as the host loader counts, unless -D NCTX=n or .equ NCTX, n says otherwise; fewer contexts than
the .ctx lines start is an error. "delay N cycles" is N / NCTX slots, and an error unless that is whole:
edges can only land on the context's own slots.
"""
import ast
import argparse
import operator
import re
import sys

from .isa import COND, COND_ALIAS, CRCDIR, OPERAND, PHASE, SRC, TABLE, WAITC, WANT, encode


class AsmError(Exception):
    pass


OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.floordiv,
       ast.FloorDiv: operator.floordiv, ast.LShift: operator.lshift, ast.RShift: operator.rshift,
       ast.BitOr: operator.or_, ast.BitAnd: operator.and_, ast.BitXor: operator.xor}


def evaluate(text, names):
    """Evaluate a constant expression without ever calling eval()."""
    def walk(node):
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, int):
            return node.value
        if isinstance(node, ast.Name):
            if node.id not in names:
                raise AsmError(f"unknown name {node.id}")
            return names[node.id]
        if isinstance(node, ast.BinOp) and type(node.op) in OPS:
            return OPS[type(node.op)](walk(node.left), walk(node.right))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -walk(node.operand)
        raise AsmError(f"bad expression: {text}")
    try:
        return walk(ast.parse(text.strip(), mode="eval"))
    except SyntaxError as err:
        raise AsmError(f"bad expression: {text}") from err


class Program:
    def __init__(self, words, labels, ctx1, listing, warnings=(), ctx=None, nctx=None):
        self.words, self.labels, self.ctx1, self.listing = words, labels, ctx1, listing
        self.warnings = list(warnings)
        self.ctx = ctx or [ctx1, 0, 0]  # start addresses of contexts 1-3
        # contexts running, NCTX: what host register 0 must hold, plus one
        self.nctx = nctx or 1 + max([k for k, pc in enumerate(self.ctx, 1) if pc] or [0])


def _clean(line):
    return line.split(";", 1)[0].strip()


def _delay_words(n):
    """Fewest instructions that spend exactly n cycles, as (op, fields) tuples."""
    if n < 0:
        raise AsmError(f"delay of {n} cycles can't be met")
    out = []
    while n > 0:
        if n == 1:
            out.append(("NOP", {}))
            n = 0
        else:
            step = min(n - 1, 4095)
            out.append(("DLY", {"n": step}))
            n -= step + 1
    return out


# How many comma-separated operands each instruction takes: (fewest, most)
OPERANDS = {"LDI": (2, 2), "DELAY": (1, 1), "SET": (2, 2), "MODE": (2, 2), "OUT": (1, 1), "IN": (1, 1),
            "OUTB": (2, 2), "INB": (2, 2), "JMP": (1, 2), "CALL": (1, 1), "DJNZ": (2, 2), "WAIT": (2, 2),
            "TSET": (1, 1), "TSETR": (1, 1), "POLY": (1, 1), "CRC": (2, 3), "CRCW": (3, 3), "LANES": (1, 1),
            "LDP": (2, 2), "JMPR": (1, 1), "TPHASE": (1, 1), "TSRC": (1, 2), "DLY": (1, 1), "DLYR": (1, 1),
            "SRI": (1, 2), "ADD": (2, 2), "ADDR": (2, 2), "CMPI": (2, 2), "AND": (2, 2), "XOR": (2, 2),
            "MOV": (2, 2), "CMPUI": (2, 2), "CMPK": (2, 2), "CMP": (2, 2), "CMPU": (2, 2), "SUB": (2, 2),
            "TCAP": (1, 1), "BCI": (1, 1), "PULLW": (1, 1), "MSB": (1, 1), "PROBE": (1, 1), "SIDE": (1, 1),
            "SHL": (1, 2), "SHR": (1, 2), "RAND": (1, 1), "NOP": (0, 0), "PUSHW": (0, 0)}
LINES = 12  # L0-L7 the bus, L8-L11 AUX: AUX_IN when read, AUX_OUT when driven. 12-15 are nowhere


def _plural(n):
    return "no operands" if n == 0 else "1 operand" if n == 1 else f"{n} operands"


def _translate(mnemonic, args, flags, named, names, labels, pc, final):
    """Return a list of (op, fields). `final` is False on the sizing pass, when labels may be missing.
    Checks what the instruction accepts first, so a slip gets a message that says what went wrong."""
    op = mnemonic.upper()
    if op in TABLE and not TABLE[op][1] and op not in OPERANDS:
        low = high = 0
    else:
        low, high = OPERANDS.get(op, (0, 99))
    if not low <= len(args) <= high and op not in ("CODE", ".WORD"):
        want = _plural(low) if low == high else f"{low} to {high} operands"
        hint = ", separated by commas" if any(" " in a for a in args) else ""
        raise AsmError(f"{mnemonic.lower()} takes {want}{hint}, got {len(args)}: {', '.join(args) or 'none'}")
    out = _translate_ops(mnemonic, args, flags, named, names, labels, pc, final)
    for name in named:
        if name not in ("dly", "side") or not any(name in dict(TABLE[o][1]) for o, _ in out if o in TABLE):
            raise AsmError(f"{mnemonic.lower()} doesn't take {name}=")
    for o, fields in out:
        # OUT and IN on 12-15 shift without touching a pin (out 15 drops a bit), but these can only be slips
        if o in ("SET", "MODE", "WAIT", "TSRC") and final and fields["line"] >= LINES:
            raise AsmError(f"line {fields['line']} doesn't exist: {o.lower()} needs 0-7 (the bus) or 8-11 (AUX)")
    return out


def _translate_ops(mnemonic, args, flags, named, names, labels, pc, final):
    op = mnemonic.upper()
    tick = 1 if flags.get("t") else 0

    def num(text):
        try:
            return evaluate(text, {**names, **labels})
        except AsmError:
            if final:
                raise
            return 0

    def side():
        if "side" not in named:
            return 0
        value = num(named["side"])
        if value not in (0, 1):
            raise AsmError("side= must be 0 or 1")
        return 2 | value

    def key(table, text):
        if text.upper() not in table:
            raise AsmError(f"expected one of {sorted(table)}, got {text}")
        return table[text.upper()]

    def reg(text):
        m = re.fullmatch(r"[rR]([0-3])", text)
        if not m:
            raise AsmError(f"expected r0-r3, got {text}")
        return int(m.group(1))

    dly = num(named["dly"]) if "dly" in named else 0
    if op == "LDI":
        r, value = reg(args[0]), num(args[1])
        if not 0 <= value <= 0xFFFF:
            raise AsmError(f"ldi value {value} out of range")
        out = [("LDI", {"r": r, "hl": 0, "v": value & 0xFF})]
        if value > 255:  # one word when it fits. The sizing passes repeat until labels stop moving
            out.append(("LDI", {"r": r, "hl": 1, "v": value >> 8}))
        return out
    if op == "DELAY":
        n = num(args[0])
        if "cycles" in flags:  # clock cycles: each of the context's slots is NCTX of them
            nctx = names.get("NCTX", 1)
            if n % nctx:
                if final:
                    raise AsmError(f"delay of {n} cycles isn't a whole number of slots with NCTX = {nctx}: "
                                   f"the nearest are {n - n % nctx} and {n - n % nctx + nctx}")
            n //= nctx
        return _delay_words(n) if final else _delay_words(max(n, 0))
    if op == "SET":
        return [(op, {"line": num(args[0]), "v": num(args[1]), "tick": tick, "side": side(), "dly": dly})]
    if op == "MODE":
        return [(op, {"line": num(args[0]), "src": key(SRC, args[1]), "tick": tick, "dly": dly})]
    if op == "OUT":
        return [(op, {"line": num(args[0]), "ns": 1 if "ns" in flags else 0, "tick": tick, "side": side(), "dly": dly})]
    if op == "IN":
        return [(op, {"line": num(args[0]), "tick": tick, "side": side(), "dly": dly})]
    if op in ("OUTB", "INB"):
        rel = pc - num(args[1]) if final else 0
        if not 0 <= rel <= 15:
            raise AsmError(f"{op} can only branch back up to 15 words, got {rel}")
        return [(op, {"line": num(args[0]), "tick": tick, "side": side(), "rel": rel})]
    if op == "JMP":
        if len(args) == 1:
            return [(op, {"c": COND["AL"], "to": num(args[0])})]
        cond = COND_ALIAS.get(args[0].upper(), args[0])
        return [(op, {"c": key(COND, cond), "to": num(args[1])})]
    if op == "CALL":
        return [(op, {"to": num(args[0])})]
    if op == "DJNZ":
        return [(op, {"r": reg(args[0]), "to": num(args[1])})]
    if op == "WAIT":
        return [(op, {"line": num(args[0]), "c": key(WAITC, args[1]), "stamp": 1 if "stamp" in flags else 0})]
    # A register operand picks the register form: "add r0, r1" is ADDR, "tset r1" is TSETR
    if op == "TSETR" or (op == "TSET" and args[0].upper() in OPERAND):
        return [("TSETR", {"s": key(OPERAND, args[0])})]
    if op == "TSET":
        return [(op, {"p": num(args[0])})]
    if op == "POLY":
        return [(op, {"s": key(OPERAND, args[0])})]
    if op in ("CRC", "CRCW"):  # crc r, msb[, lane]: the bit last shifted. crcw r, msb, lane: a word of SR
        lane = num(args[2]) if len(args) > 2 else 0
        return [("CRC", {"r": reg(args[0]), "dir": key(CRCDIR, args[1]), "word": int(op == "CRCW"), "lane": lane})]
    if op == "CODE":  # code off | code nrzi, ones 6, diff, lvl 1 | code equal 5 | code man [thomas] | code bmc [space]
        f = {"nrzi": 0, "lvl": 0, "kind": 0, "n": 0, "man": 0, "pol": 0, "diff": 0, "sync": 0}
        for arg in args:
            words = arg.split()
            name = words[0].upper()
            if name == "OFF" and len(args) == 1:
                continue
            if name == "NRZI":
                f["nrzi"] = 1
            elif name == "SYNC":  # clock recovery: an edge on the TSRC line re-phases the period timer
                f["sync"] = 1
            elif name == "DIFF":  # also drive line ^ 1 with the complement: USB D+/D-, RS-485
                f["diff"] = 1
            elif name in ("ONES", "EQUAL"):
                f["kind"], f["n"] = int(name == "EQUAL"), num(words[1])
                if not 1 <= f["n"] <= 7:
                    raise AsmError("stuffing takes a run of 1 to 7 bits")
            elif name == "LVL":
                f["lvl"] = num(words[1])
            elif name == "MAN":
                f["man"], f["pol"] = 1, int(len(words) > 1 and words[1].upper() == "THOMAS")
            elif name == "BMC":  # biphase: a change at every bit's start, and one mid-bit for a 1 (or 0: space)
                f["man"], f["nrzi"], f["pol"] = 1, 1, int(len(words) > 1 and words[1].upper() == "SPACE")
            else:
                raise AsmError(f"code: unknown option {arg}")
        if f["man"] and f["n"]:
            raise AsmError("Manchester and biphase don't combine with stuffing")
        if f["man"] and f["nrzi"] and not any(a.split()[0].upper() == "BMC" for a in args):
            raise AsmError("Manchester doesn't combine with NRZI: biphase is code bmc")
        return [(op, f)]
    if op == "LANES":
        width = num(args[0])
        if width not in (1, 2, 4, 8):
            raise AsmError("lanes takes 1, 2, 4 or 8")
        return [(op, {"w": width.bit_length() - 1})]
    if op == "LDP":  # ldp rd, rs: rd = program word at the address in rs. Add the table's address first
        return [(op, {"d": reg(args[0]), "s": reg(args[1])})]
    if op == "JMPR":
        return [(op, {"s": key(OPERAND, args[0])})]
    if op == ".WORD":
        return [("WORD", {"v": num(a) & 0xFFFF}) for a in args]
    if op == "TPHASE":
        return [(op, {"mode": key(PHASE, args[0])})]
    if op == "TSRC":
        if args[0].upper() == "OFF":
            return [(op, {"line": 0, "want": WANT["OFF"]})]
        return [(op, {"line": num(args[0]), "want": key(WANT, args[1])})]
    if op == "DLY":
        return [(op, {"n": num(args[0])})]
    if op == "DLYR":
        return [(op, {"r": reg(args[0])})]
    if op == "SRI":
        return [(op, {"v": num(args[0]), "sh": num(args[1]) if len(args) > 1 else 0})]
    if op == "ADDR" or (op == "ADD" and args[1].upper() in OPERAND):
        return [("ADDR", {"d": reg(args[0]), "s": key(OPERAND, args[1])})]
    if op in ("ADD", "CMPI"):
        field = "r" if op == "ADD" else "a"
        return [(op, {field: reg(args[0]), "v": num(args[1])})]
    if op in ("AND", "XOR"):
        return [(op, {"d": reg(args[0]), "s": key(OPERAND, args[1])})]
    if op == "MOV":
        return [(op, {"d": key(OPERAND, args[0]), "s": key(OPERAND, args[1])})]
    # A constant picks a constant form: "cmpu r0, 400" is CMPUI, one word, when the operand is r0-r3 and the
    # constant fits 9 bits; otherwise CMPK, two words with the constant second
    if op == "CMPUI":
        return [(op, {"a": reg(args[0]), "v": num(args[1])})]
    if op == "CMPK" or (op == "CMPU" and args[1].upper() not in OPERAND):
        value = num(args[1])
        if not 0 <= value <= 0xFFFF:
            raise AsmError(f"cmpk constant {value} out of range")
        if op == "CMPU" and value < 512 and re.fullmatch(r"[rR][0-3]", args[0]):
            return [("CMPUI", {"a": reg(args[0]), "v": value})]
        return [("CMPK", {"a": key(OPERAND, args[0])}), ("WORD", {"v": value})]
    if op in ("CMP", "CMPU"):
        return [(op, {"a": key(OPERAND, args[0]), "b": key(OPERAND, args[1])})]
    if op == "SUB":
        return [(op, {"d": reg(args[0]), "s": key(OPERAND, args[1])})]
    if op == "TCAP":
        return [(op, {"r": reg(args[0]), "tick": tick})]
    if op in ("BCI", "PULLW"):
        return [(op, {"n": num(args[0])})]
    if op == "MSB":
        return [(op, {"v": num(args[0])})]
    if op == "NOP":
        return [(op, {"tick": tick, "side": side()})]
    if op == "PROBE":
        return [(op, {"line": num(args[0]), "tick": tick})]
    if op == "SIDE":
        return [(op, {"line": num(args[0])})]
    if op in ("SHL", "SHR") and len(args) == 2:  # shr r0, 4: that many one-bit shifts, F the last bit out
        n = num(args[1])
        if not 1 <= n <= 16:
            raise AsmError(f"{op.lower()} by {n}: the count must be 1 to 16")
        return [(op, {"r": reg(args[0])})] * n
    if op in ("SHL", "SHR", "RAND"):
        return [(op, {"r": reg(args[0])})]
    if op == "PUSHW":  # push, retrying while the FIFO is full. PUSH sets F when full but never clears it,
        # so CMPU r0, r0 clears F first (and sets Z, which the caller loses). 3 words, 3 slots a try
        return [("CMPU", {"a": key(OPERAND, "R0"), "b": key(OPERAND, "R0")}), ("PUSH", {}),
                ("JMP", {"c": COND["F"], "to": pc})]
    if op in TABLE and not TABLE[op][1]:
        return [(op, {})]
    raise AsmError(f"unknown instruction {mnemonic}")


def _parse(line):
    head, _, rest = line.partition(" ")
    parts = head.split(".")
    mnemonic, flags = parts[0], {p: True for p in parts[1:]}
    named = {}
    # name=value pairs and bare flags come after the comma-separated operands
    tail = re.findall(r"(\w+)=([^\s,]+)", rest)
    for k, v in tail:
        named[k] = v
    rest = re.sub(r"\w+=[^\s,]+", "", rest)
    for word in ("ns", "stamp"):
        if re.search(rf"\b{word}\b", rest):
            flags[word] = True
            rest = re.sub(rf"\b{word}\b", "", rest)
    if mnemonic.upper() == "DELAY" and re.search(r"\bcycles\b", rest):  # delay N cycles: clock cycles, not slots
        flags["cycles"] = True
        rest = re.sub(r"\bcycles\b", "", rest)
    args = [a.strip() for a in rest.split(",") if a.strip()]
    return mnemonic, flags, named, args


def assemble(source, defines=None):
    """Assemble text into a Program, or raise AsmError with the line number."""
    names, lines, ctx_labels, first_line = dict(defines or {}), [], [None, None, None], {}
    for number, raw in enumerate(source.splitlines(), 1):
        line = _clean(raw)
        while True:
            m = re.match(r"(\w+):\s*(.*)", line)
            if not m:
                break
            if m.group(1) in first_line:
                raise AsmError(f"line {number}: label {m.group(1)} is already defined on line {first_line[m.group(1)]}")
            first_line[m.group(1)] = number
            lines.append((number, m.group(1) + ":"))
            line = m.group(2)
        if line:
            lines.append((number, line))
    # NCTX, the contexts running: 1 + the highest .ctxN, as the host counts them, unless -D or .equ sets it.
    # Found before the passes, since delays sized by it move labels
    started = max([int(m.group(1)) for _, line in lines if (m := re.match(r"\.ctx([123])\b", line))] or [0])
    if "NCTX" not in names and not any(re.match(r"\.equ\s+NCTX\s*,", line) for _, line in lines):
        names["NCTX"] = 1 + started
    labels = {}
    # Sizes depend on values and values on labels, so iterate until the layout stops moving.
    for _ in range(8):
        pc, new, equ_line = 0, {}, {}
        for number, line in lines:
            try:
                if line.endswith(":"):
                    new[line[:-1]] = pc
                elif line.startswith(".equ"):
                    name, value = line[4:].split(",", 1)
                    name = name.strip()
                    if name not in (defines or {}):  # a -D on the command line wins
                        value = evaluate(value, names)
                        # Names are global and every use sees the last value, so a second, different
                        # definition would silently change the words before it. Trial 2 lost a test to this
                        if name in equ_line and names[name] != value:
                            raise AsmError(f"{name} is already {names[name]}, from line {equ_line[name]}")
                        names[name], equ_line[name] = value, number
                elif re.match(r"\.ctx[123]\b", line):
                    ctx_labels[int(line[4]) - 1] = line[5:].strip()
                elif line.startswith(".") and not line.startswith(".word"):
                    pass
                else:
                    pc += len(_translate(*_args(line), names, labels, pc, False))
            except (AsmError, IndexError) as err:
                raise AsmError(f"line {number}: {line}: {err}") from err
        if new == labels:
            break
        labels = new
    else:
        raise AsmError("label layout didn't settle")
    words, listing, pc = [], [], 0
    for number, line in lines:
        if line.endswith(":"):
            if labels[line[:-1]] != pc:  # a wrong label would silently misdirect a jump
                raise AsmError(f"line {number}: label {line[:-1]} moved from {labels[line[:-1]]} to {pc}")
            continue
        if line.startswith(".") and not line.startswith(".word"):
            continue
        try:
            for op, fields in _translate(*_args(line), names, labels, pc, True):
                word = fields["v"] if op == "WORD" else encode(op, **fields)
                words.append(word)
                listing.append((pc, word, line, number))
                pc += 1
        except (AsmError, ValueError, IndexError) as err:
            raise AsmError(f"line {number}: {line}: {err}") from err
    for k, label in enumerate(ctx_labels, 1):
        if label is not None and label not in labels:
            raise AsmError(f".ctx{k}: unknown label {label}")
    ctx = [labels[label] if label else 0 for label in ctx_labels]
    nctx = names.get("NCTX")
    if not isinstance(nctx, int) or not 1 <= nctx <= 4:
        raise AsmError(f"NCTX must be 1 to 4, got {nctx}")
    if nctx < 1 + started:
        # Trial 2 hit this: two programs in one image, one still saying it ran alone, so its timing was wrong
        raise AsmError(f"NCTX is {nctx}, but .ctx{started} starts context {started}, so {1 + started} run")
    # PROBE sets Z when the line is high, so `jmp z` after it reads backwards. It caused 3 bugs in the
    # adaptability trial. `jmp hi` / `jmp lo` say what's meant; this flags the old spelling.
    warnings, previous = [], None
    for pc_, _, line, number in listing:
        mnemonic, _, _, args = _parse(line)
        if previous == "PROBE" and mnemonic.upper() == "JMP" and args and args[0].upper() in ("Z", "NZ"):
            warnings.append(f"line {number}: {line}: after PROBE, write jmp hi/lo (z means the line is high)")
        previous = mnemonic.upper()
        if mnemonic.upper() == "CODE" and any(a.split()[0].upper() == "DIFF" for a in args) and not any(
                a.split()[0].upper() in ("NRZI", "ONES", "EQUAL", "MAN", "BMC") for a in args):
            warnings.append(f"line {number}: {line}: diff does nothing without nrzi, stuffing or man; "
                            "for a plain complementary pair use side=")
    # A .t waits for the context's next tick, and with no TSET or TSRC anywhere no tick ever comes: the
    # context stops there with no sign of why. The host could set nothing else up, so this can't be meant
    heads = [_parse(line)[0] for _, _, line, _ in listing]
    if not any(h.split(".")[0].upper() in ("TSET", "TSETR", "TSRC") for h in heads):
        first = next(((n, line) for _, _, line, n in listing if "t" in _parse(line)[1] or
                      _parse(line)[0].upper() == "WAITT"), None)
        if first:
            warnings.append(f"line {first[0]}: {first[1]}: waits for a tick, but nothing sets the timer "
                            "(tset or tsrc), so it waits forever")
    # CALL keeps one return address per context. A CALL between a routine's entry and its first RET
    # overwrites it, and the outer RET then returns into the inner caller. The check is by layout, not by
    # control flow, so it's a warning.
    ops = {pc_: (_parse(line)[0].upper(), number, line) for pc_, _, line, number in listing}
    for pc_, (mnemonic, number, line) in ops.items():
        if mnemonic != "CALL":
            continue
        target = labels.get(_parse(line)[3][-1])
        at = target
        while at is not None and at in ops and ops[at][0] not in ("RET", "HALT"):
            if ops[at][0] == "CALL":
                warnings.append(f"line {ops[at][1]}: {ops[at][2]}: CALL inside a routine called from line "
                                f"{number}; calls are one level deep, so its RET would return here")
                break
            at += 1
    warnings = list(dict.fromkeys(warnings))
    return Program(words, labels, ctx[0], listing, warnings, ctx, nctx)


def _args(line):
    if line.startswith(".word"):  # raw data words, for tables read with LDP
        return ".word", [a.strip() for a in line[5:].split(",") if a.strip()], {}, {}
    mnemonic, flags, named, args = _parse(line)
    return mnemonic, args, flags, named


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source")
    parser.add_argument("-o", "--output", help="hex file, one word per line")
    parser.add_argument("-D", action="append", default=[], metavar="NAME=VALUE")
    parser.add_argument("-l", "--list", action="store_true", help="print a listing")
    opts = parser.parse_args()
    try:
        defines = {k: int(v, 0) for k, v in (d.split("=", 1) for d in opts.D)}
    except ValueError:
        sys.exit(f"-D {' '.join(opts.D)}: expected NAME=NUMBER")
    try:
        with open(opts.source, encoding="utf-8") as f:
            source = f.read()
    except OSError as err:
        sys.exit(f"{opts.source}: can't read it: {err.strerror}")
    try:
        prog = assemble(source, defines)
    except AsmError as err:
        sys.exit(f"{opts.source}: {err}")
    if opts.list:
        for pc, word, line, _ in prog.listing:
            print(f"{pc:3d}  {word:04x}  {line}")
    if opts.output:
        with open(opts.output, "w", encoding="utf-8") as out:
            out.writelines(f"{w:04x}\n" for w in prog.words)
    for warning in prog.warnings:
        print(f"{opts.source}: warning: {warning}", file=sys.stderr)
    print(f"{opts.source}: {len(prog.words)} words", file=sys.stderr)


if __name__ == "__main__":
    main()
