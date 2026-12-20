// SPDX-FileCopyrightText: © 2026 Prajesh-47
// SPDX-License-Identifier: Apache-2.0
//
// Runs one SPLICE program on the RTL, loaded over the host SPI port as a real host would, and writes the bus
// lines' changes to a text file, one "cycle levels" pair a line. run.py builds and drives it. Plain Verilog with delays, so Verilator (--timing)
// and Icarus both take it.
//
// +prog=FILE  hex words        +words=N    how many
// +host=FILE  host script, one 32-bit hex word a line: 0000wwww pushes wwww, waiting for room;
//             1rrrrrrr waits that many clock cycles; 2000rrvv writes register rr; 30000000 is START
// +host_words=N   +cycles=N   how long to run after the script's START
// +down=MASK lines that idle low through a pull-down; the rest have pull-ups
// +device=N   0 none, 1 a DHT22's host on line 4, 2 a 93C46 EEPROM on lines 4-7, 3 a 1-Wire device on line 4,
//             4 a JTAG target's TDO on line 7, 5 an I2C target that ACKs everything: SCL line 4, SDA 5
// +trace=FILE where the changes go
`default_nettype none
`timescale 1ns / 1ps

module bench;
  reg clk = 0, rst_n = 0;
  reg sck = 0, mosi = 0, cs_n = 1;
  wire [7:0] uo, uio_out, uio_oe;
  reg [7:0] pull = 8'h00;  // lines a device holds low
  reg [7:0] down = 8'h00;  // lines whose idle resistor pulls down, not up
  wire [7:0] bus = ((uio_oe & uio_out) | (~uio_oe & ~down)) & ~pull;

  always #10 clk = ~clk;

  tt_um_prajesh47_splice dut (
      .ui_in({4'hF, 1'b0, cs_n, mosi, sck}), .uo_out(uo), .uio_in(bus), .uio_out(uio_out), .uio_oe(uio_oe),
      .ena(1'b1), .clk(clk), .rst_n(rst_n));

  reg [15:0] prog[0:511];
  reg [31:0] script[0:1023];
  reg [8*256-1:0] prog_file, host_file, trace_file;
  integer words, host_words, cycles, device, trace;
  integer now = -1;  // clock cycles since START
  integer i, k;
  reg [7:0] got, room;

  // SCK is the core clock / 10
  task ticks(input integer n);
    repeat (n) @(negedge clk);
  endtask

  task xfer(input [7:0] value);
    for (k = 7; k >= 0; k = k - 1) begin
      mosi = value[k];
      ticks(5);
      got = {got[6:0], uo[0]};
      sck = 1;
      ticks(5);
      sck = 0;
    end
  endtask

  task select; begin cs_n = 0; ticks(5); end endtask
  task deselect; begin ticks(5); cs_n = 1; ticks(10); end endtask

  task free_words;
    begin
      select; xfer(8'h12); xfer(0); xfer(0); xfer(0); deselect;
      room = got;
    end
  endtask

  // Waveform: the levels as each clock edge finds them, which is how a logic analyser sees them
  reg [7:0] last;
  always @(posedge clk) if (now >= 0) begin
    if (now == 0 || bus != last) $fwrite(trace, "%0d %02x\n", now, bus);
    last <= bus;
    now <= now + 1;
  end

  // Device 1: the host of a DHT22 asks every 12 ms with a 1.2 ms start pulse. This is a counter because the loop
  // of waits it replaced hung on CI (Verilator 5.020)
  integer ask;
  always @(negedge clk) if (device == 1) begin
    ask = ask == 599999 ? 0 : ask + 1;
    if (ask == 50000) pull[4] = 1;
    if (ask == 110000) pull[4] = 0;
  end

  // Device 2: a 93C46 in 16-bit mode, reads only: SK line 4, CS 5, SI 6, SO 7. Word n holds n * 0x1234 ^ 0xA5C3.
  // Written from the datasheet: start bit, opcode 10, six address bits, then a dummy 0 and 16 bits, MSB first,
  // SO changing after SK rises.
  reg [8:0] cmd;
  integer bits;
  reg [16:0] word;
  always @(posedge bus[4] or negedge bus[5]) if (device == 2) begin
    if (!bus[5]) begin
      bits = 0; cmd = 0; pull[7] = 0;
    end else if (bits < 9) begin
      if (bits > 0 || bus[6]) begin
        cmd = {cmd[7:0], bus[6]};
        bits = bits + 1;
      end
      if (bits == 9 && cmd[8:6] == 3'b110) begin
        word = {1'b0, 16'h1234 * {10'd0, cmd[5:0]} ^ 16'hA5C3};
        pull[7] <= #200 1;
      end
    end else begin
      word = {word[15:0], 1'b1};
      pull[7] <= #200 ~word[16];
    end
  end

  // Device 3: a 1-Wire device that only says it's there: 120 us low, 30 us after a reset pulse
  integer fell;
  always @(bus[4]) if (device == 3 && now >= 0) begin
    if (!bus[4]) fell = now;
    else if (now - fell > 20000) begin
      pull[4] <= #30000 1;
      pull[4] <= #150000 0;
    end
  end

  // Device 4: a TAP whose IDCODE is 0x4BA00477. TDO changes on TCK falling, as IEEE 1149.1 has it. Only the states
  // on the program's path are here: reset, idle, Select-DR, Capture-DR, Shift-DR.
  reg [31:0] idcode;
  integer state;
  always @(posedge bus[4]) if (device == 4 && now >= 0)
    case (state)
      0: if (!bus[5]) state = 1;
      1: if (bus[5]) state = 2;
      2: if (!bus[5]) state = 3;
      3: begin idcode = 32'h4BA00477; state = 4; end
      default: idcode = idcode >> 1;
    endcase
  always @(negedge bus[4]) if (device == 4) pull[7] <= #100 state == 4 && !idcode[0];

  // Device 5: an I2C target, for its ACKs
  integer clocks;
  always @(negedge bus[5]) if (device == 5 && bus[4]) clocks = -1;
  always @(negedge bus[4]) if (device == 5) begin
    clocks = clocks == 8 ? 0 : clocks + 1;
    pull[5] <= #300 clocks == 8;
  end

  initial begin
    if (!$value$plusargs("prog=%s", prog_file)) $fatal(1, "no +prog");
    if (!$value$plusargs("host=%s", host_file)) $fatal(1, "no +host");
    if (!$value$plusargs("trace=%s", trace_file)) $fatal(1, "no +trace");
    trace = $fopen(trace_file, "w");
    if (!$value$plusargs("words=%d", words)) words = 512;
    if (!$value$plusargs("host_words=%d", host_words)) host_words = 0;
    if (!$value$plusargs("cycles=%d", cycles)) cycles = 10000;
    if (!$value$plusargs("device=%d", device)) device = 0;
    if (!$value$plusargs("down=%h", down)) down = 0;
    ask = 0; bits = 0; cmd = 0; fell = 0; state = 0; idcode = 0; clocks = 0; word = 0;
    $readmemh(prog_file, prog, 0, words - 1);
    $readmemh(host_file, script, 0, host_words - 1);
    ticks(10);
    rst_n = 1;
    ticks(5);
    select; xfer(8'h01); xfer(0); xfer(0);
    for (i = 0; i < words; i = i + 1) begin xfer(prog[i][15:8]); xfer(prog[i][7:0]); end
    deselect;
    for (i = 0; i < host_words; i = i + 1)
      case (script[i][31:28])
        4'd0: begin
          free_words;
          while (room == 0) begin ticks(2000); free_words; end
          select; xfer(8'h20); xfer(script[i][15:8]); xfer(script[i][7:0]); deselect;
        end
        4'd1: ticks(script[i][27:0]);
        4'd2: begin select; xfer(8'h05); xfer(script[i][15:8]); xfer(script[i][7:0]); deselect; end
        default: begin
          now = 0;
          select; xfer(8'h10); deselect;
        end
      endcase
    while (now < cycles) ticks(1000);
    // What the program pushed back to the host
    select; xfer(8'h12); xfer(0); xfer(0); deselect;
    room = got;
    if (room != 0) begin
      select; xfer(8'h21);
      for (i = 0; i < room; i = i + 1) begin
        xfer(0); $write("host %02x", got);
        xfer(0); $write("%02x\n", got);
      end
      deselect;
    end
    $fwrite(trace, "%0d %02x\n", now, bus);
    $fclose(trace);
    $finish;
  end
endmodule
