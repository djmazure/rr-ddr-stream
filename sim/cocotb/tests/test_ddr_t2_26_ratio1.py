# SPDX-License-Identifier: MIT
"""DDR-T2.26: ratio 1 (G_USER_DATA_WIDTH = G_DDR_DATA_WIDTH) must not write without input.

At ratio 1, C_MSGS_PER_WORD = 1 and ddr_fifo_intf's pad-count width C_PAD_COUNT_W = ceil(log2(1)) = 0, so
partial_cnt_r, partial_eff and auto_drain_r are null vectors. numeric_std "/=" on a null array returns TRUE
and "=" returns FALSE, so at 912c627b:

  * write side: the idle flush starts after C_IDLE_FLUSH_THRES (128) idle CLK_SYS cycles with nothing
    pending, and "partial_cnt_r = C_MSGS_PER_WORD - 1" is never TRUE, so pad_active_r never drops: zero words
    are written to DDR without end, before any input (seen in nvc by the Vega integration, RTL-T2.389).
  * read side: "auto_drain_r /= 0" is TRUE, so the pad strip would drain every word the downloader returns.

Every message fills one DDR word at ratio 1, so no word is ever partial and no flush is needed.

Tests, elaborated at 128/128 (the geometry that failed) and 64/64:

  * no_write_before_input: 4,000 CLK_SYS cycles after reset with no input, no W beat is offered
    (M_AXI_WVALID stays 0), no AW is issued and WR_COMMIT_ADDR stays 0.
  * flush_ends_and_data_correct: N messages, then idle. WR_COMMIT_ADDR = N words exactly, the ring holds
    exactly the N messages, M_AXIS returns exactly the N messages in order, the number of W beats is N, and
    M_AXI_WVALID is 0 for the last 2,000 CLK_DDR cycles of the idle (the flush, if any, has ended).
  * Every case also checks the routertl Axi4Monitor reports no AXI4 protocol violation.

Expected values are hard-coded (ROUTERTL-002): the message values are FIRST + i, never zero.
"""
from __future__ import annotations

import json
import logging
import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import cocotb
from cocotb.clock import Clock
from cocotb.handle import Immediate
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge, Timer
from cocotbext.axi import AxiBus, AxiRam
from rr_cocotb_tb.drivers.axi4 import Axi4Bus
from rr_cocotb_tb.monitors.axi4_monitor import Axi4Monitor

try:
    from engine.simulation import run_simulation  # type: ignore
    from sdk.cocotb_helpers import requires       # type: ignore
except ImportError:
    run_simulation = None

    def requires(*_args, **_kwargs):  # type: ignore[no-redef]
        def _wrap(fn):
            return fn
        return _wrap

import test_demo_axi_partial_tail_conformance as _pt   # its library list and clock periods

IP_ROOT = Path(__file__).resolve().parents[3]
MUTANT_DIR = IP_ROOT / "sim" / "cocotb" / "tests" / "mutants"
MUTANT_ENV = "DDR_T226_DUT_MUTANT"   # e.g. sim/cocotb/tests/mutants/ddr_fifo_intf__ratio1_flush_enabled.json

RAM_SIZE = 1 << 20
FIRST = 0x1000                   # message i = FIRST + i (never zero)
N_MSGS = 37                      # not a multiple of any burst size
IDLE_SYS = 4000                  # CLK_SYS cycles of idle: 31 times the 128-cycle flush threshold
READY_WAIT_MAX = 1000           # CLK_SYS cycles one message may wait for S_AXIS_READY before the test fails
TEST_TIMEOUT_US = 200            # sim-time bound per test; a passing run ends near 44 us
QUIET_DDR = 2000                 # CLK_DDR cycles at the end of the idle that must have WVALID = 0


async def _start(dut):
    cocotb.start_soon(Clock(dut.CLK_DDR, _pt.DDR_PERIOD, unit="ns").start())
    cocotb.start_soon(Clock(dut.CLK_SYS, _pt.SYS_PERIOD, unit="ns").start())
    logging.getLogger(f"{dut._log.name}.M_AXI").setLevel(logging.WARNING)
    ram = AxiRam(AxiBus.from_prefix(dut, "M_AXI"), dut.CLK_DDR, dut.RST_DDR, size=RAM_SIZE)
    mon = Axi4Monitor(Axi4Bus.from_prefix(dut, "M_AXI"), dut.CLK_DDR, dut.RST_DDR, log=dut._log,
                      channel="t2_26_m_axi_mon")
    cocotb.start_soon(mon.run())
    return ram, mon


async def _reset(dut, ram):
    dut.RST_DDR.value = 1
    dut.RST_SYS.value = 1
    dut.S_AXIS_VALID.value = 0
    dut.S_AXIS_DATA.value = 0
    dut.M_AXIS_READY.value = 1
    await ClockCycles(dut.CLK_DDR, 6)
    ram.write(0, bytes(RAM_SIZE // 16))
    dut.RST_DDR.value = 0
    await ClockCycles(dut.CLK_DDR, 5)
    await ClockCycles(dut.CLK_SYS, 6)
    dut.RST_SYS.value = 0
    await ClockCycles(dut.CLK_SYS, 5)
    await Timer(3, unit="us")
    await RisingEdge(dut.CLK_SYS)


class _WCount:
    """CLK_DDR cycles with M_AXI_WVALID = 1, W beats (WVALID & WREADY), AW handshakes, and the last cycle
    index WVALID was seen high."""

    def __init__(self):
        self.cycle = 0
        self.wvalid_cycles = 0
        self.w_beats = 0
        self.aw = 0
        self.last_wvalid = -1
        self.stop = False


async def _count(dut, c):
    while not c.stop:
        await RisingEdge(dut.CLK_DDR)
        c.cycle += 1
        if int(dut.M_AXI_WVALID.value):
            c.wvalid_cycles += 1
            c.last_wvalid = c.cycle
            if int(dut.M_AXI_WREADY.value):
                c.w_beats += 1
        if int(dut.M_AXI_AWVALID.value) and int(dut.M_AXI_AWREADY.value):
            c.aw += 1


async def _write(dut, words):
    for w in words:
        dut.S_AXIS_DATA.value = Immediate(w)
        dut.S_AXIS_VALID.value = Immediate(1)
        await RisingEdge(dut.CLK_SYS)
        waited = 0
        while not int(dut.S_AXIS_READY.value):
            waited += 1
            assert waited < READY_WAIT_MAX, (
                f"S_AXIS_READY low for {READY_WAIT_MAX} CLK_SYS cycles at message {w:#x}: the input is stalled"
            )
            await RisingEdge(dut.CLK_SYS)
    dut.S_AXIS_VALID.value = Immediate(0)


async def _collect(dut, out, stop):
    while not stop["v"]:
        await FallingEdge(dut.CLK_SYS)
        if int(dut.M_AXIS_VALID.value) and int(dut.M_AXIS_READY.value):
            out.append(int(dut.M_AXIS_DATA.value))


def _word_bytes(dut) -> int:
    return len(dut.M_AXI_WDATA) // 8


def _check_ratio_1(dut):
    user_w, ddr_w = len(dut.S_AXIS_DATA), len(dut.M_AXI_WDATA)
    if user_w != ddr_w:
        raise RuntimeError(f"not exercised: ratio {ddr_w // user_w}, this test needs ratio 1")


@cocotb.test(timeout_time=TEST_TIMEOUT_US, timeout_unit="us")
@requires("DDR-REQ-FLUSH-5")
async def no_write_before_input(dut):
    _check_ratio_1(dut)
    ram, mon = await _start(dut)
    await _reset(dut, ram)
    c = _WCount()
    cocotb.start_soon(_count(dut, c))
    await ClockCycles(dut.CLK_SYS, IDLE_SYS)
    c.stop = True
    commit = int(dut.WR_COMMIT_ADDR.value)
    assert (c.wvalid_cycles, c.w_beats, c.aw, commit) == (0, 0, 0, 0), (
        f"ratio 1, no input for {IDLE_SYS} CLK_SYS cycles: WVALID high {c.wvalid_cycles} cycles, "
        f"{c.w_beats} W beats, {c.aw} AW, WR_COMMIT_ADDR {commit:#x}; expected 0, 0, 0, 0")
    assert mon.violation_count == 0, mon.report()


@cocotb.test(timeout_time=TEST_TIMEOUT_US, timeout_unit="us")
@requires("DDR-REQ-FLUSH-5", "DDR-REQ-FLUSH-3", "DDR-REQ-FLUSH-4")
async def flush_ends_and_data_correct(dut):
    _check_ratio_1(dut)
    ram, mon = await _start(dut)
    await _reset(dut, ram)
    stop, got = {"v": False}, []
    cocotb.start_soon(_collect(dut, got, stop))
    c = _WCount()
    cocotb.start_soon(_count(dut, c))
    sent = [FIRST + i for i in range(N_MSGS)]
    await _write(dut, sent)
    await ClockCycles(dut.CLK_SYS, IDLE_SYS)
    stop["v"] = True
    c.stop = True
    await ClockCycles(dut.CLK_SYS, 2)
    wb = _word_bytes(dut)
    commit = int(dut.WR_COMMIT_ADDR.value)
    raw = ram.read(0, N_MSGS * wb + 4 * wb)
    ring = [int.from_bytes(raw[i:i + wb], "little") for i in range(0, len(raw), wb)]
    quiet = c.cycle - c.last_wvalid
    assert commit == N_MSGS * wb, f"WR_COMMIT_ADDR {commit:#x}, expected {N_MSGS * wb:#x} ({N_MSGS} words)"
    assert ring == sent + [0, 0, 0, 0], (
        f"ring: first {[hex(w) for w in ring[:3]]}, around the end {[hex(w) for w in ring[N_MSGS - 2:]]}")
    assert got == sent, f"M_AXIS returned {len(got)} of {N_MSGS} messages: {[hex(w) for w in got[:4]]}"
    assert c.w_beats == N_MSGS, f"{c.w_beats} W beats for {N_MSGS} messages"
    assert quiet >= QUIET_DDR, (
        f"WVALID still high {quiet} CLK_DDR cycles before the end of the idle; the flush did not end")
    assert mon.violation_count == 0, mon.report()


@contextmanager
def _libraries():
    """The production source list, or with one RTL file replaced by a mutant recipe (same format as DDR-P3.52)."""
    libs = _pt._custom_libraries()
    mutant = os.environ.get(MUTANT_ENV, "").strip()
    if not mutant:
        yield libs
        return
    recipe = (IP_ROOT / mutant).resolve()
    if recipe.parent != MUTANT_DIR or recipe.suffix != ".json" or not recipe.is_file():
        raise RuntimeError(f"{MUTANT_ENV}={mutant} is not a JSON recipe under {MUTANT_DIR}")
    target = recipe.name.split("__", 1)[0] + ".vhd"
    matches = [(files, i, Path(f)) for files in libs.values() for i, f in enumerate(files)
               if Path(f).name == target]
    if len(matches) != 1:
        raise RuntimeError(f"{MUTANT_ENV}={mutant}: {target} is in the source list {len(matches)} times, want 1")
    files, index, original = matches[0]
    source = original.read_text()
    edit = json.loads(recipe.read_text())
    if source.count(edit["before"]) != 1:
        raise RuntimeError(f"{recipe.name}: fault site in {target} must match exactly once")
    with TemporaryDirectory(prefix="ddr-t226-mutant-") as temp:
        replacement = Path(temp) / target
        replacement.write_text(source.replace(edit["before"], edit["after"], 1))
        files[index] = str(replacement)
        print(f"DDR-T2.26: DUT MUTANT {recipe.name} replaces {target}", flush=True)
        yield libs


def main() -> None:
    if run_simulation is None:
        raise RuntimeError("invoke via `rr sim run test_ddr_t2_26_ratio1`")
    for width in (128, 64):
        with _libraries() as libs:
            run_simulation(
                top_level="wrapper_ddr_stream_axi",
                module="test_ddr_t2_26_ratio1",
                custom_libraries=libs,
                work_lib="rr",
                generics={"G_AXI_ID": 0, "G_FIFO_DEPTH": 9, "G_USER_DATA_WIDTH": width, "G_DDR_DATA_WIDTH": width,
                          "G_DDR_ADDR_WIDTH": 32, "G_BUFFER_WIDTH": 20, "G_FIFO_IMPL": "olo"},
                waves=False,
                simulator="nvc",
            )


if __name__ == "__main__":
    main()
