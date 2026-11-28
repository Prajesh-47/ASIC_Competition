# SPDX-FileCopyrightText: © 2026 Prajesh-47
# SPDX-License-Identifier: Apache-2.0
"""v2.1's NCTX name and `delay n cycles` in the assembler, checked on the golden model. Run from model/:
python -m pytest tests"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from splice.asm import AsmError, assemble  # noqa: E402
from splice.isa import decode  # noqa: E402
from splice.model import Splice  # noqa: E402


def _starts(n):
    """Context 0 drives line 4 low, waits 600 cycles, and drives it high; the other n - 1 contexts only
    halt. The .ctx lines alone say how many contexts run."""
    src = "set 4, 0\ndelay 600 cycles\nset 4, 1\nhalt\nidle: halt\n"
    return src + "".join(f".ctx{k} idle\n" for k in range(1, n))


def _edges(prog, cycles, nctx):
    m = Splice()
    m.load(prog.words)
    m.nctx, m.ctx_pc = nctx, list(prog.ctx)
    m.start()
    levels = []
    for _ in range(cycles):
        m.step()
        levels.append(m.eng[4])
    return [t for t in range(1, cycles) if levels[t] != levels[t - 1]]


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_nctx_is_one_more_than_the_highest_ctx_line(n):
    prog = assemble(_starts(n))
    assert prog.nctx == n
    assert assemble("ldi r0, NCTX\n" + "".join(f".ctx{k} x\n" for k in range(1, n)) + "x: halt").words[0] \
        == assemble(f"ldi r0, {n}\nx: halt").words[0]


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_delay_in_cycles_is_the_same_time_whatever_runs(n):
    # The rise is the delay's 600 cycles after the fall, plus the first SET's own slot, which is n cycles
    edges = _edges(assemble(_starts(n)), 2000, n)
    assert len(edges) == 2 and edges[1] - edges[0] == 600 + n, edges


def test_delay_in_cycles_is_the_slot_form_divided():
    for n, slots in ((1, 600), (2, 300), (3, 200), (4, 150)):
        assert assemble(_starts(n)).words == assemble(_starts(n).replace("600 cycles", str(slots))).words


def test_a_delay_that_is_not_whole_slots_is_an_error():
    with pytest.raises(AsmError, match="the nearest are 600 and 603"):
        assemble(_starts(3).replace("600 cycles", "601 cycles"))
    assert assemble(_starts(1).replace("600 cycles", "601 cycles")).words  # one context: every cycle is a slot


def test_plain_delay_still_counts_slots():
    # The old form is unchanged, so every existing program assembles as before
    assert assemble(_starts(2).replace("600 cycles", "600")).words != assemble(_starts(2)).words
    assert assemble("delay 5").words == assemble("delay 5 cycles").words


def test_nctx_can_be_given_but_not_below_the_ctx_lines():
    assert assemble(_starts(2), {"NCTX": 4}).nctx == 4  # the host may run more, starting the rest at 0
    assert assemble(".equ NCTX, 3\n" + _starts(2)).nctx == 3
    for src, defines in ((".equ NCTX, 1\n" + _starts(2), None), (_starts(3), {"NCTX": 2}), (_starts(1), {"NCTX": 5})):
        with pytest.raises(AsmError, match="NCTX"):
            assemble(src, defines)


def test_delay_sized_by_nctx_defined_later_settles():
    # .equ after the delay: the sizing passes see the value from the pass before, and the layout settles
    prog = assemble("delay 8000 cycles\nend: halt\n.equ NCTX, 2")
    assert prog.labels["end"] == 1 and decode(prog.words[0]) == ("DLY", {"n": 3999})
