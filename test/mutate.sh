#!/bin/bash
# Mutation check: deliberately break the RTL, and confirm the tests notice. Run from test/.
# A mutant that survives points at a gap in the tests. ONLY=regex runs a subset, SHARD=k/n one of n
# interleaved shares (run each share from its own copy of the tree, since sim_build is shared). MAKE_ARGS is passed to
# make, for example MAKE_ARGS=COCOTB_TEST_MODULES=test to run one module.
SRC=$(cd ../src && pwd)
OUT=${1:-mutation_results.txt}
: > "$OUT"
run() {
  name=$1; file=$2; from=$3; to=$4
  if [ -n "$ONLY" ] && ! [[ "$name" =~ $ONLY ]]; then return; fi
  # SHARD=k/n runs every n-th mutant from the k-th (0-based), so n copies of the tree can run side by side
  if [ -n "$SHARD" ]; then
    idx=$((${idx:--1} + 1))
    (( idx % ${SHARD#*/} == ${SHARD%/*} )) || return
  fi
  dir=$(mktemp -d)
  cp "$SRC"/*.v "$dir"/
  if ! python3 - "$dir/$file" "$from" "$to" <<'PY'
import sys
path, a, b = sys.argv[1:4]
s = open(path).read()
if a not in s:
    sys.exit(1)
open(path, "w").write(s.replace(a, b, 1))
PY
  then echo "NOT APPLIED  $name" | tee -a "$OUT"; rm -rf "$dir"; return; fi
  rm -rf sim_build results.xml
  # A mutant can make a test loop forever. Never finishing counts as caught, since the real suite finishes.
  timeout "${MUTANT_LIMIT:-1200}" make SRC_DIR="$dir" $MAKE_ARGS >/dev/null 2>&1
  if [ $? -eq 124 ]; then
    echo "caught(hang) $name" | tee -a "$OUT"
    rm -rf "$dir"
    return
  fi
  if [ ! -f results.xml ]; then
    # No results means the build or the test harness broke, not that a test caught the mutant
    echo "NO RESULTS   $name" | tee -a "$OUT"
  elif python -m cocotb_tools.check_results results.xml >/dev/null 2>&1; then
    echo "SURVIVED     $name" | tee -a "$OUT"
  else
    fails=$(grep -c '<failure' results.xml)
    echo "caught($fails)   $name" | tee -a "$OUT"
  fi
  rm -rf "$dir"
}
E=splice_engine.v; T=tt_um_prajesh47_splice.v; H=splice_host.v
run "OUT always shifts (ignores ns)" $E "wire sr_out = ((is_out && !ins[6]) || is_outb) && !rep;" "wire sr_out = (is_out || is_outb) && !rep;"
run "taken jump goes one word late" $E "wire [8:0] pc_taken = to_target ? ins[8:0]" "wire [8:0] pc_taken = to_target ? ins[8:0] + 9'd1"
run "JMP BC!=0 tests BC==0" $E "3'd6: take_jmp = bc[c] != 0;" "3'd6: take_jmp = bc[c] == 0;"
run "delay one cycle short" $E "(is_ldp || is_cmpk) ? 16'd1 : {12'd0, dly_field};" "(is_ldp || is_cmpk) ? 16'd1 : ({12'd0, dly_field} == 0 ? 16'd0 : {12'd0, dly_field} - 16'd1);"
run "timer period off by one" $E "{1'b0, tp[i]} : tcnt[i] - 17'd1" "{1'b0, tp[i]} + 17'd1 : tcnt[i] - 17'd1"
run "half phase wrong" $E "2'd1: tcnt[c] <= phase_half - 17'd1;" "2'd1: tcnt[c] <= phase_half;"
run "ADDR adds only the low byte" $E "{1'b0, is_sub ? ~opnd_alu : opnd_alu}" "{1'b0, is_sub ? ~opnd_alu : {8'd0, opnd_alu[7:0]}}"
run "ADDR doesn't set Z" $E "((is_addr || is_sub) && alu_addr == 0)" "(is_sub && alu_addr == 0)"
run "TSETR cut to 13 bits" $E "tp[c] <= opnd_cmp;" "tp[c] <= {3'd0, opnd_cmp[12:0]};"
run "TSETR keeps the old tick pending" $E "tcnt[c] <= {1'b0, opnd_cmp};
                pending[c] <= 1'b0;" "tcnt[c] <= {1'b0, opnd_cmp};"
run "CRC always shifts left" $E "wire        crc_dir  = ins[5];" "wire        crc_dir  = 1'b1;"
run "CRC ignores the shifted bit" $E "ins[4] ? crc_bits[3] : lastb_c[crc_lane]" "ins[4] ? crc_bits[3] : 1'b0"
run "IN doesn't record the bit for CRC" $E "if ((is_in || is_inb) && !rep) lastb[c] <= grp_in;" ";"
run "OUT doesn't record the bit for CRC" $E "if ((is_out || is_outb) && !rep) lastb[c] <= grp_out;" ";"
run "contexts share a polynomial" $E "wire [15:0] poly_c   = poly[c];" "wire [15:0] poly_c   = poly[0];"
run "TPHASE R1 cut to 14 bits" $E "default: tcnt[c] <= {1'b0, rr[{c, 2'd1}]};" "default: tcnt[c] <= {3'd0, rr[{c, 2'd1}][13:0]};"
run "tcap: TCAP.t reads the interval before its tick" $E "wire [15:0] tint_now = tick_now[c] ? since_inc : tint[c];" "wire [15:0] tint_now = tint[c];"
run "tcap: interval one short" $E "wire [15:0] since_inc = since[c] == 16'hFFFF ? 16'hFFFF : since[c] + 16'd1;" "wire [15:0] since_inc = since[c];"
run "tcap: interval wraps instead of saturating" $E "end else if (since[i] != 16'hFFFF) begin" "end else begin"
run "tcap: contexts share an interval" $E "wire [15:0] tint_now = tick_now[c] ? since_inc : tint[c];" "wire [15:0] tint_now = tick_now[c] ? since_inc : tint[0];"
run "tcap: CMPU compares the wrong way" $E "(is_cmpu && opnd_cmp < opnd_mov)" "(is_cmpu && opnd_cmp > opnd_mov)"
run "tcap: CMPU doesn't set Z" $E "((is_cmp || is_cmpu) && opnd_cmp == opnd_mov)" "(is_cmp && opnd_cmp == opnd_mov)"
run "missed tick doesn't set M" $E "if (tick_now[i] && pending[i]) m[i] <= 1'b1;" ";"
run "missed tick sets F as well" $E "if (tick_now[i] && pending[i]) m[i] <= 1'b1;" "if (tick_now[i] && pending[i]) begin m[i] <= 1'b1; f[i] <= 1'b1; end"
run "JMP M doesn't clear M" $E "if (is_jmp && ins[11:9] == 3'd7) m[c] <= 1'b0;" ";"
run "contexts share M" $E "default: take_jmp = m[c];" "default: take_jmp = m[0];"
run "tick not consumed" $E "if (active && tick_q) pending[c] <= 1'b0;" ";"
run "side-set applies before its tick" $E "wire active = gated && (!tick_q || pend_eff);" "wire active = gated;"
run "falling edge wait acts as rising" $E "default: wait_met = wait_was && !wait_bit;" "default: wait_met = !wait_was && wait_bit;"
run "WAIT timeout never expires" $E "wire        to_expired = to_on && to_dec == 0;" "wire        to_expired = 1'b0;"
run "SHR doesn't set F" $E "(is_shr && sft_reg[0]) ||" ""
run "MSB-first IN shifts wrong way" $E "sr_shifted_in = msb_c ? {sr_c[14:0], grp_in[0]} : {grp_in[0], sr_c[15:1]};" "sr_shifted_in = {grp_in[0], sr_c[15:1]};"
run "RET returns to the wrong place" $E "if (is_call) lr[c] <= pc_inc;" "if (is_call) lr[c] <= pc[c];"
run "contexts share a link register" $E ": is_ret    ? lr[c]" ": is_ret    ? lr[0]"
run "context 1 return address not saved" $E "if (is_call) lr[c]" "if (is_call) lr[0]"
run "edge memory shared by contexts" $E "last[c] <= lines_in;" "begin last[0] <= lines_in; last[1] <= lines_in; end"
run "LFSR taps wrong" $E "16'hB400" "16'hB401"
run "PUSH full doesn't set F" $E "(is_push && out_full) || is_shift" "is_shift"
run "INV acts as PASS" $T "3'd3: {line_oe[x], line_out[x]} <= {!(!level[x] && odrain[x]), !level[x] && !odrain[x]};" "3'd3: {line_oe[x], line_out[x]} <= {!(level[x] && odrain[x]), level[x] && !odrain[x]};"
run "open-drain drives high" $T "3'd1: {line_oe[x], line_out[x]} <= {!(eng_nx[x] && odrain[x]), eng_nx[x] && !odrain[x]};" "3'd1: {line_oe[x], line_out[x]} <= {1'b1, eng_nx[x]};"
run "fast pass-through ignored" $T "wire [7:0] level = (fast & partner_fast) | (~fast & partner);" "wire [7:0] level = partner;"
run "extra synchronizer stage missing" $T "sync2 <= sync1;" "sync2 <= pins_in;"
run "reset leaves a line driven" $T "      line_oe <= 8'd0;
    end else begin" "      line_oe <= 8'h01;
    end else begin"
run "host write skips a word" $H "if (mem_req && mem_we) mem_addr <= mem_addr + 9'd1;" "if (mem_req && mem_we) mem_addr <= mem_addr + 9'd2;"
run "FIFO read loses the low byte" $H "tx <= rd_word[7:0];" "tx <= 8'd0;"
run "STOP doesn't release lines" $T "wire engine_rst = !rst_n || start || stop;" "wire engine_rst = !rst_n || start;"
run "FIFO read pops the word after the last one read" $H "if (pop_next) begin" "if (pop_next || (byte_done && cmd == 8'h21)) begin"
run "hostlink: XFER pops past the level" $H "pop_next <= xf_rd != 0;" "pop_next <= !fifo_empty;"
run "hostlink: XFER pushes past nw" $H "fifo_push <= xf_wr != 0 && !fifo_full;" "fifo_push <= !fifo_full;"
run "hostlink: XFER sends level as free" $H "          tx <= xf_free;" "          tx <= fifo_level;"
run "hostlink: XFER takes the pad byte as a slot" $H "if (phase != 3'd2) word_lo <= !word_lo;" "word_lo <= !word_lo;"
run "hostlink: STATUS level byte is 0" $H "if (phase == 1) tx <= fifo_level;" "if (phase == 1) tx <= 8'd0;"
run "hostlink: free space one short" $T "FIFO_WORDS - {1'b0, h2e_level}" "FIFO_WORDS - {1'b0, h2e_level} - 9'd1"
run "hostlink: level one high" splice_fifo.v "8'd255 : count16[7:0];" "8'd255 : count16[7:0] + 8'd1;"
run "empty FIFO returns stale data" splice_fifo.v "empty ? 16'd0 : mem[rp[DEPTH_LOG2-1:0]]" "mem[rp[DEPTH_LOG2-1:0]]"
run "CMP ignores its second operand" $E "((is_cmp || is_cmpu) && opnd_cmp == opnd_mov)" "((is_cmp && opnd_cmp == 16'd0) || (is_cmpu && opnd_cmp == opnd_mov))"
run "AND acts as XOR" $E "({16{is_and}} & alu_and)" "({16{is_and}} & alu_xor)"
C=splice_capture.v
B=splice_bridge.v
run "post-trigger count ignored" $C "wire [8:0] remaining = triggered ? post_left : post;" "wire [8:0] remaining = 9'd0;"
run "capture dt starts wrong" $C "wire [11:0] entry_dt = first ? 12'd0 :" "wire [11:0] entry_dt = first ? 12'd1 :"
run "ring wraps without flag" $C "if (ptr == 9'd511) wrapped <= 1'b1;" ";"
run "full capture keeps running" $C "if (ptr == 9'd511 && !mode[0]) active <= 1'b0;" ";"
run "mark costs time" $C "wire clears_dt = first || change || (repeat_due && !mark);" "wire clears_dt = first || change || repeat_due || mark;"
run "prescaler off by one" $C "wire tick = pre == prescale;" "wire tick = pre == prescale + 16'd1;"
run "TRIG_IN can't start capture" $C "else if (on || (mode[1] && trig_rise)) begin" "else if (on) begin"
run "repeat entry late" $C "localparam [11:0] DT_REPEAT = 12'hFFF, DT_MARK = 12'hFFE, DT_LIMIT = 12'hFFD;" "localparam [11:0] DT_REPEAT = 12'hFFF, DT_MARK = 12'hFFE, DT_LIMIT = 12'hFFC;"
run "CAPOFF ignored" $T ".off      (engine_cap_off || host_cap_off || stop)," ".off      (host_cap_off || stop),"
run "bridge never holds off" $B "state_nx = HOLDOFF;
          cnt_nx = holdoff;
        end
        B_HOLDS" "state_nx = IDLE;
          cnt_nx = holdoff;
        end
        B_HOLDS"
run "bridge drives the wrong side" $B "assign low_a_nx = state_nx == B_HOLDS;" "assign low_a_nx = state_nx == A_HOLDS;"
run "bridge ignores B" $B "else if (!line_b) state_nx = B_HOLDS;" ";"
run "bridge holdoff ignores the register" $T ".holdoff (holdoff)," ".holdoff (8'd2),"
run "RAND seed ignored" $E "if (is_rand || (is_mov && ins[7:5] == 3'd7)) lfsr[c] <= is_rand ? lfsr_nx : mov_val;" "if (is_rand) lfsr[c] <= lfsr_nx;"
# explore/isa-lanes-int: LANES, CRCW, LDP and JMPR (ROUTE dropped for the links)
run "lanes: LANES ignored" $E "if (is_lanes) lw[c] <= ins[7:6];" ";"
run "lanes: contexts share a width" $E "wire [1:0]  lw_c = lw[c];" "wire [1:0]  lw_c = lw[0];"
run "lanes: 2-lane IN swaps its lines" $E "grp_in = {6'd0, lines[{ln_a[3:1], 1'b0} +: 2]};" "grp_in = {6'd0, lines[{ln_a[3:1], 1'b0}], lines[{ln_a[3:1], 1'b1}]};"
run "lanes: 4-lane shift moves 3 bits" $E "sr_shifted_out = msb_c ? {sr_c[11:0], 4'd0} : {4'd0, sr_c[15:4]};" "sr_shifted_out = msb_c ? {sr_c[12:0], 3'd0} : {3'd0, sr_c[15:3]};"
run "lanes: 4-lane LSB-first IN fills the wrong end" $E "sr_shifted_in = msb_c ? {sr_c[11:0], grp_in[3:0]} : {grp_in[3:0], sr_c[15:4]};" "sr_shifted_in = {sr_c[11:0], grp_in[3:0]};"
run "lanes: 8-lane IN always takes the low byte" $E "grp_in = ln_a[3] ? lines[15:8] : lines[7:0];" "grp_in = lines[7:0];"
run "lanes: OUT drives only the named line" $E "if ((l >> lw_c) == (ln_a >> lw_c))" "if (l == ln_a)"
run "lanes: CRCW at 8 lanes uses stride 4" $E "wire        crc_wide = lw_c == 2'd3;" "wire        crc_wide = 1'b0;"
run "lanes: CRCW takes bits newest first" $E "crc_bits = msb_c ? {sr_pad[12 + crc_lane]" "crc_bits = !msb_c ? {sr_pad[12 + crc_lane]"
run "lanes: CRCW does 3 steps" $E "wire [15:0] crc_s4   = crc_step(crc_step(crc_s2, crc_bits[1], crc_dir, poly_c), crc_bits[0], crc_dir, poly_c);" "wire [15:0] crc_s4   = crc_step(crc_s2, crc_bits[1], crc_dir, poly_c);"
run "lanes: CRC ignores its lane" $E "ins[4] ? crc_bits[3] : lastb_c[crc_lane]" "ins[4] ? crc_bits[3] : lastb_c[0]"
run "lanes: CRCW acts as one CRC step" $E "wire [15:0] alu_crc  = !ins[4] ? crc_s1" "wire [15:0] alu_crc  = 1'b1 ? crc_s1"
run "ldp: word lands in R0" $E "rr[{c, ldp_dst[c]}] <= mem_data;" "rr[{c, 2'd0}] <= mem_data;"
run "ldp: one context reads the next instruction" $E ": (ex && is_ldp) ? ldp_src : pc_next;" ": pc_next;"
run "ldp: several contexts read the next one's instruction" $E ": nctx_m1 != 0 ? (ldp_pend[cur_nx] ? ldp_addr[cur_nx] : pc[cur_nx])" ": nctx_m1 != 0 ? pc[cur_nx]"
run "ldp: the word goes to the wrong context" $E "ldp_pend[cur_nx] ? ldp_addr[cur_nx]" "ldp_pend[c] ? ldp_addr[c]"
run "ldp: address from the wrong register" $E "wire [8:0] ldp_src = rr[{c, ins[5:4]}][8:0];" "wire [8:0] ldp_src = rr[{c, ins[7:6]}][8:0];"
run "ldp: no second slot" $E "(is_ldp || is_cmpk) ? 16'd1 :" "is_cmpk ? 16'd1 :"
run "jmpr: lands one word late" $E ": is_jmpr   ? opnd_cmp[8:0]" ": is_jmpr   ? opnd_cmp[8:0] + 9'd1"
run "jmpr: jumps to the wrong operand" $E ": is_jmpr   ? opnd_cmp[8:0]" ": is_jmpr   ? opnd_mov[8:0]"
# Four contexts and links (explore/uarch-contexts, added to the script for v2)
run "contexts: round robin wraps after context 2" $E "wire [CW-1:0] cur_nx = (cur == nctx_m1[CW-1:0] || cur == LAST)" "wire [CW-1:0] cur_nx = (cur == nctx_m1[CW-1:0] || cur == 2'd2)"
run "links: link 1 never pops" $T ".pop(eng_pop && pull_from == 2'd2), .head(l1_head)" ".pop(1'b0), .head(l1_head)"
# Quad host mode (v2)
run "quad: IO1-3 ignored on input" $H "wire [3:0] nib_in = {io_s[5:3], mosi_s[1]};" "wire [3:0] nib_in = {3'd0, mosi_s[1]};"
run "quad: low nibble first" $H "wire [7:0] byte_in = q ? {rx[3:0], nib_in}" "wire [7:0] byte_in = q ? {nib_in, rx[3:0]}"
run "quad: output nibble lanes reversed" $H "{io_out, miso} <= tx[7:4];" "{miso, io_out} <= tx[7:4];"
run "quad: AUX_OUT stays the engine's" $T "host_quad ? host_io : aux_pins[2:0]" "aux_pins[2:0]"
run "quad: register 23 doesn't read back" $T "5'd23: reg_rdata = {7'd0, host_quad};" ""
# CODE, the line coder (v2)
run "code: a stuff bit doesn't repeat on transmit" $E "wire        rep      = (shop_tx || shop_rx) && rep_r;" "wire        rep      = shop_rx && rep_r;"
run "code: a stuff bit is shifted in on receive" $E "wire        rep      = (shop_tx || shop_rx) && rep_r;" "wire        rep      = shop_tx && rep_r;"
run "code: NRZI transmit toggles on 1" $E ": cd_nrzi[c] ? (tx_d ? tx_cur : !tx_cur) : tx_d;" ": cd_nrzi[c] ? (tx_d ? !tx_cur : tx_cur) : tx_d;"
run "code: NRZI receive inverted" $E ": cd_nrzi[c] ? rx_same : rx_raw;" ": cd_nrzi[c] ? !rx_same : rx_raw;"
run "code: CAN stuff bit not complemented" $E "wire        stuff_bit = cd_kind[c] ? !runv[c] : 1'b0;" "wire        stuff_bit = cd_kind[c] ? runv[c] : 1'b0;"
run "code: diff drives the same value" $E "eng_nx[ln_pair] = !tx_line;" "eng_nx[ln_pair] = tx_line;"
run "code: Manchester halves equal" $E ": (half[c] ? !man_first : man_first))" ": man_first)"
run "code: sync re-phases a whole period" $E "tcnt[i] <= resync[i] ? {2'd0, tp[i][15:1]}" "tcnt[i] <= resync[i] ? {1'b0, tp[i]}"
run "code: stuff error not flagged" $E ": stuff_due && rx_bit != stuff_bit);" ": 1'b0);"
run "code: CRC sees stuff bits" $E "if ((is_out || is_outb) && !rep) lastb[c] <= grp_out;" "if (is_out || is_outb) lastb[c] <= grp_out;"
# Not a mutant: the run counter saturating at 7. It only matters with stuffing on, where it resets at
# n <= 7, so the saturation is never reached. ("CRC sees stuff bits" looked equivalent too on v2, but the
# Manchester receive tests catch it, so it's back.)
# Manchester and biphase receive, biphase transmit (explore/isa-code-rx)
run "code: Manchester receive takes the first half" $E "(cd_pol[c] ? rxp[c] : rx_raw)" "(cd_pol[c] ? rx_raw : rxp[c])"
run "code: biphase receive inverted" $E "? rx_same == cd_pol[c] :" "? rx_same != cd_pol[c] :"
run "code: a broken Manchester or biphase pair not flagged" $E "(cd_man[c] ? rx_same && (cd_nrzi[c] ? !half[c] : half[c])" "(cd_man[c] ? 1'b0"
run "code: biphase checked on the second half" $E "rx_same && (cd_nrzi[c] ? !half[c] : half[c])" "rx_same && half[c]"
run "code: biphase transmit has no change at a bit's start" $E "(half[c] ? tx_cur ^ tx_b ^ cd_pol[c] : !tx_cur)" "(half[c] ? tx_cur ^ tx_b ^ cd_pol[c] : tx_cur)"
run "code: biphase-space sent as mark" $E "tx_cur ^ tx_b ^ cd_pol[c]" "tx_cur ^ tx_b"
run "code: receive doesn't step the half-bit" $E "if ((code_tx || code_rx) && cd_man[c]) half[c] <= !half[c];" "if (code_tx && cd_man[c]) half[c] <= !half[c];"
# v2.1: SUB and CMPK
run "sub: borrow inverted" $E "(is_sub && !alu_as[16])" "(is_sub && alu_as[16])"
run "sub: no carry in" $E " + {16'd0, is_sub};" ";"
run "sub: adds instead" $E "is_sub ? ~opnd_alu : opnd_alu" "opnd_alu"
run "sub: doesn't set Z" $E "((is_addr || is_sub) && alu_addr == 0)" "(is_addr && alu_addr == 0)"
run "cmpk: F compares the wrong way" $E "f[c] <= kval < ins;" "f[c] <= kval > ins;"
run "cmpk: doesn't set Z" $E "z[c] <= kval == ins;" ";"
run "cmpk: runs its constant as an instruction" $E "(ex && !rep) ? pc_taken : kpend[c] ? pc_inc : pc[c];" "(ex && !rep) ? pc_taken : pc[c];"
run "cmpk: takes no second slot" $E "(is_ldp || is_cmpk) ? 16'd1" "is_ldp ? 16'd1"
run "cmpk: contexts share the operand" $E "operand(ksrc[c]," "operand(ksrc[0],"
run "cmpui: F compares the wrong way" $E "(is_cmpui && ui_reg < ui_k)" "(is_cmpui && ui_reg > ui_k)"
run "cmpui: doesn't set Z" $E "(is_cmpui && ui_reg == ui_k) || " ""
run "cmpui: constant cut to 8 bits" $E "{7'd0, ins[8:0]}" "{8'd0, ins[7:0]}"
run "cmpui: compares the wrong register" $E "rr[{c, ins[10:9]}]" "rr[{c, ins[9:8]}]"
run "aux idle: stopped AUX_OUT is 0" $T "show_idle ? aux_idle : aux_q" "show_idle ? 4'd0 : aux_q"
run "aux idle: a run's AUX state starts from 0" $E "eng <= {aux_idle, 8'hFF};" "eng <= 12'h0FF;"
run "aux idle: shown only on the reset or stop edge" $T "show_idle <= engine_rst || !running;" "show_idle <= engine_rst;"
run "aux idle: shown while running" $T "show_idle <= engine_rst || !running;" "show_idle <= 1'b1;"
run "aux idle: register 24 not written" $T "5'd24: aux_idle <= reg_wdata[3:0];" ""
run "aux idle: register 24 doesn't read back" $T "5'd24: reg_rdata = {4'd0, aux_idle};" ""
run "aux idle: register 23 clears it" $T "5'd23: host_quad <= reg_wdata[0];" "5'd23: begin host_quad <= reg_wdata[0]; aux_idle <= 4'd0; end"
run "aux idle: choice not registered, so START glitches" $T "wire [3:0] aux_pins = show_idle ?" "wire [3:0] aux_pins = (engine_rst || !running) ?"
run "aux idle: a run starts from it bit-reversed" $E "eng <= {aux_idle, 8'hFF};" "eng <= {aux_idle[0], aux_idle[1], aux_idle[2], aux_idle[3], 8'hFF};"
rm -rf sim_build results.xml
echo done | tee -a "$OUT"
