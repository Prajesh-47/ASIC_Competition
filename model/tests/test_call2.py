# SPDX-FileCopyrightText: © 2026 Prajesh-47
# SPDX-License-Identifier: Apache-2.0
"""v2.1's two-level CALL in the assembler and the golden model. Run from model/: python -m pytest tests"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from splice.asm import assemble  # noqa: E402
from splice.model import Splice  # noqa: E402


def _run(source, cycles, nctx=1):
    prog = assemble(source)
    m = Splice()
    m.load(prog.words)
    m.nctx, m.ctx_pc = nctx, list(prog.ctx)
    m.start()
    trace = []
    for _ in range(cycles):
        m.step()
        trace.append(list(m.eng))
    return m, prog, trace


def test_a_routine_can_call_another_and_both_return_to_their_callers():
    # Each SET marks one return: main's line 0 after outer returns, outer's line 1 after inner returns
    m, prog, _ = _run("""
        call  outer
        set   0, 0
        halt
outer:  call  inner
        set   1, 0
        ret
inner:  set   2, 0
        ret
""", 30)
    assert m.ctx[0].halted and m.eng[0:3] == [0, 0, 0]
    assert not prog.warnings, prog.warnings


def test_call_and_ret_take_one_slot_each():
    # A nested call costs what a flat one does: CALL, RET, CALL, RET, one slot each
    _, _, nested = _run("call a\nset 0, 0\nhalt\na: call b\nret\nb: ret", 12)
    _, _, inline = _run("nop\nnop\nnop\nnop\nset 0, 0\nhalt", 12)
    assert nested == inline


def test_a_third_level_drops_the_outermost_return():
    # The hardware keeps two. After three CALLs the outer routine's RET returns to its own CALL's next
    # word, as a second RET with nothing left does: the defined behaviour the assembler warns about
    m, prog, _ = _run("""
        call  a
        set   0, 0       ; never reached: a's return address was dropped
        halt
a:      call  b
        add   r0, 1      ; reached twice: after b returns, and again after a's own RET
        cmpi  r0, 2
        jmp   z, done
        ret
b:      call  c
        ret
c:      ret
done:   halt
""", 60)
    assert m.ctx[0].halted and m.ctx[0].R[0] == 2 and m.eng[0] == 1
    assert any("two levels deep" in w for w in prog.warnings), prog.warnings


def test_ret_with_nothing_left_returns_to_the_outer_address_again():
    # lr2 isn't cleared by RET, so after a nested pair returns, an unmatched RET goes back to word 1 again
    m, _, _ = _run("call o\nadd r1, 1\ncmpi r1, 2\njmp z, done\nret\no: call i\nret\ni: ret\ndone: halt", 40)
    assert m.ctx[0].halted and m.ctx[0].R[1] == 2 and m.ctx[0].lr == m.ctx[0].lr2 == 1


def test_four_contexts_each_keep_two_return_addresses():
    src = "\n".join(f"c{k}: call o{k}\nset {k}, 0\nhalt\no{k}: call i{k}\nset {k + 4}, 0\nret\n"
                    f"i{k}: delay {10 * k + 1}\nret" for k in range(4))
    src += "\n.ctx1 c1\n.ctx2 c2\n.ctx3 c3"
    m, _, _ = _run(src, 300, nctx=4)
    assert all(c.halted for c in m.ctx)
    assert m.eng[0:8] == [0] * 8


def test_nested_call_warning_follows_layout_two_deep():
    flat = assemble("call a\ncall b\nhalt\na: call b\nret\nb: nop\nret")
    assert not flat.warnings, flat.warnings
    # A routine that calls itself would be unbounded: the second level is fine, the third is reported
    recursive = assemble("call r\nhalt\nr: call r\nret")
    assert any("two levels deep" in w for w in recursive.warnings), recursive.warnings
