"""DDR-P2.32 — the write-domain upload empty must not see a rd-side level-step transient.

The defect
----------
In ``ddr_fifo_intf`` the upload FIFO writes on ``clk_sys_i`` and reads on
``clk_ddr_i``. Its read-side ``empty`` crosses into ``clk_sys_i`` through
``i_sync_cdc_empty`` and becomes ``inIsEmpty``, which drives
``fifo_pipe_empty_o``. On the olo backend ``empty`` is ``Out_Empty`` of
``olo_base_fifo_async``, a combinational decode ``ro.OutLevel = 0`` of a
multi-bit register. When the level steps 1 -> 2 (``01`` -> ``10``) the two bits
settle at different times after the ``clk_ddr_i`` edge. For that moment the
decode reads 0, so ``empty`` is 1 while the FIFO holds data. The rd domain never
samples that moment (the decode meets timing), but the ``clk_sys_i``
synchroniser samples asynchronously to ``clk_ddr_i`` and can capture it. The
result is a spurious ``fifo_pipe_empty_o`` = 1 with a word in the FIFO.

How the test models it
----------------------
A zero-delay simulator has no bit skew, so the transient never appears on its
own. This test puts it on the ``empty`` net (the olo ``Out_Empty`` as
``ddr_fifo_intf`` sees it): on the ``clk_ddr_i`` edge where ``fifo_up_cnt_o``
(the FIFO's rd-side level) steps 1 -> 2, it forces ``empty`` = 1 from 0.5 ns
after that edge to 0.5 ns before the next one, then releases it. A real
transient is much shorter. The window is wide so that a ``clk_sys_i`` edge is
certain to fall inside it (``clk_sys_i`` is 6 ns, ``clk_ddr_i`` 8 ns), which is
the case where the asynchronous sampler catches it. The window never contains a
``clk_ddr_i`` edge, which is what "the decode meets timing in ``clk_ddr_i``"
means.

* Without the DDR-P2.32 register, the synchroniser captures the forced 1 and
  ``fifo_pipe_empty_o`` pulses high while two words sit in the FIFO.
* With it, ``empty`` is sampled only at ``clk_ddr_i`` edges, so the transient
  never reaches ``clk_sys_i`` and ``fifo_pipe_empty_o`` stays 0.

Positive controls keep the test from passing on a stuck-at-0 empty:
``fifo_pipe_empty_o`` is 1 after reset, falls once a word is written, and
rises again after the FIFO is drained.

Run via ``rr sim run test_ddr_p2_32_empty_cdc_level_step``. The pytest guard
``tests/test_ddr_p2_32_empty_cdc_registered.py`` runs this module.
"""
from __future__ import annotations

from pathlib import Path as _Path

import cocotb
from cocotb.clock import Clock
from cocotb.handle import Force, Release
from cocotb.triggers import ClockCycles, ReadOnly, RisingEdge, Timer
from cocotb.utils import get_sim_time

try:
    from engine.simulation import run_simulation  # type: ignore
except ImportError:
    run_simulation = None

_IP_ROOT = _Path(__file__).resolve().parents[3]
_RTL_DIR = _IP_ROOT / "rtl"
_SUPPORT_DIR = _RTL_DIR / "support"
_OLO = _IP_ROOT / "libs" / "open-logic"
_OLO_SYNC_DIR = _OLO / "olo_base_fifo_sync" / "src" / "base" / "vhdl"
_OLO_ASYNC_DIR = _OLO / "olo_base_fifo_async" / "src" / "base" / "vhdl"
_OLO_WCN_DIR = _OLO / "olo_base_wconv_n2xn" / "src" / "base" / "vhdl"
_OLO_WCXN_DIR = _OLO / "olo_base_wconv_xn2n" / "src" / "base" / "vhdl"

# clk_sys_i (upload FIFO write side) is faster than clk_ddr_i (read side), so
# every clk_ddr_i period holds at least one clk_sys_i rising edge. clk_ddr_i
# starts 3 ns late: clk_sys_i edges sit at 6m ns, clk_ddr_i edges at 3 + 8k ns,
# never closer than 1 ns, so a window 0.5 ns inside a clk_ddr_i period never
# touches a clk_ddr_i edge.
CLK_SYS_NS = 6
CLK_DDR_NS = 8
CLK_DDR_PHASE_NS = 3
WINDOW_MARGIN_NS = 0.5

MSG_WIDTH = 32
FIFO_WIDTH = 128
RATIO = FIFO_WIDTH // MSG_WIDTH  # 4 messages per FIFO word

_GENERICS = {
    "fifo_depth_g": 9,
    "fifo_width_g": FIFO_WIDTH,
    "msg_width_g": MSG_WIDTH,
    "fifo_fwft_g": 1,
    "fifo_impl_g": "olo",
}


def _custom_libraries() -> dict:
    return {
        "olo": [
            str(_OLO_ASYNC_DIR / "olo_base_pkg_array.vhd"),
            str(_OLO_ASYNC_DIR / "olo_base_pkg_math.vhd"),
            str(_OLO_ASYNC_DIR / "olo_base_pkg_logic.vhd"),
            str(_OLO_ASYNC_DIR / "olo_base_pkg_string.vhd"),
            str(_OLO_ASYNC_DIR / "olo_base_pkg_attribute.vhd"),
            str(_OLO_ASYNC_DIR / "olo_base_cc_bits.vhd"),
            str(_OLO_ASYNC_DIR / "olo_base_cc_reset.vhd"),
            str(_OLO_ASYNC_DIR / "olo_base_ram_sdp.vhd"),
            str(_OLO_SYNC_DIR / "olo_base_fifo_sync.vhd"),
            str(_OLO_ASYNC_DIR / "olo_base_fifo_async.vhd"),
            str(_OLO_WCN_DIR / "olo_base_wconv_n2xn.vhd"),
            str(_OLO_WCXN_DIR / "olo_base_wconv_xn2n.vhd"),
        ],
        "rr": [
            str(_SUPPORT_DIR / "ddr_sync_cdc.vhd"),
            str(_SUPPORT_DIR / "xilinx" / "rr_fifo_sync_xpm_body.vhd"),
            str(_SUPPORT_DIR / "xilinx" / "rr_fifo_async_mixed_xpm_body.vhd"),
            str(_SUPPORT_DIR / "rr_fifo_sync.vhd"),
            str(_SUPPORT_DIR / "rr_fifo_async_mixed.vhd"),
            str(_RTL_DIR / "ddr_fifo_intf.vhd"),
        ],
    }


async def _write_word(dut, base: int) -> None:
    """Write RATIO distinct non-zero messages (one full FIFO word) on clk_sys_i."""
    for i in range(RATIO):
        await RisingEdge(dut.clk_sys_i)
        assert int(dut.fifo_in_full_o.value) == 0, "upload FIFO unexpectedly full"
        dut.fifo_in_data_i.value = base + i
        dut.fifo_in_wren_i.value = 1
    await RisingEdge(dut.clk_sys_i)
    dut.fifo_in_wren_i.value = 0


async def _wait_level(dut, level: int, max_cycles: int = 40) -> None:
    """Wait on clk_ddr_i until the upload FIFO's rd-side level equals `level`."""
    for _ in range(max_cycles):
        await RisingEdge(dut.clk_ddr_i)
        await ReadOnly()
        if int(dut.fifo_up_cnt_o.value) == level:
            return
    raise AssertionError(
        f"upload FIFO rd-side level fifo_up_cnt_o never reached {level} "
        f"(last {int(dut.fifo_up_cnt_o.value)})")


async def _wait_pipe_empty(dut, want: int, max_cycles: int) -> int:
    """Return the number of clk_sys_i cycles until fifo_pipe_empty_o == want."""
    for n in range(max_cycles):
        await RisingEdge(dut.clk_sys_i)
        await ReadOnly()
        if int(dut.fifo_pipe_empty_o.value) == want:
            return n
    raise AssertionError(
        f"fifo_pipe_empty_o did not become {want} within {max_cycles} clk_sys_i cycles")


@cocotb.test()
async def level_step_transient_never_reaches_write_domain_empty(dut):
    """A rd-side empty transient on the 1 -> 2 level step must not reach fifo_pipe_empty_o."""
    cocotb.start_soon(Clock(dut.clk_sys_i, CLK_SYS_NS, unit="ns").start())
    await Timer(CLK_DDR_PHASE_NS, unit="ns")
    cocotb.start_soon(Clock(dut.clk_ddr_i, CLK_DDR_NS, unit="ns").start())

    dut.rst_sys_i.value = 1
    dut.rst_ddr_i.value = 1
    dut.fifo_in_data_i.value = 0
    dut.fifo_in_wren_i.value = 0
    dut.fifo_out_rden_i.value = 0
    dut.fifo_up_rd_en_i.value = 0
    dut.fifo_down_wr_en_i.value = 0
    dut.fifo_down_data_i.value = 0
    await ClockCycles(dut.clk_sys_i, 20)
    dut.rst_sys_i.value = 0
    dut.rst_ddr_i.value = 0

    for _ in range(200):
        await RisingEdge(dut.clk_sys_i)
        await ReadOnly()
        if int(dut.busy_o.value) == 0:
            break
    else:
        raise AssertionError("busy_o never fell after reset")
    await ClockCycles(dut.clk_sys_i, 10)
    await ReadOnly()
    # Positive control 1: an empty pipe reports empty.
    assert int(dut.fifo_pipe_empty_o.value) == 1, (
        "fifo_pipe_empty_o must be 1 after reset with both FIFOs empty")

    # One word in: level 0 -> 1. Positive control 2: the pipe stops reporting empty.
    await RisingEdge(dut.clk_sys_i)
    await _write_word(dut, 0x1000)
    await _wait_level(dut, 1)
    await _wait_pipe_empty(dut, 0, max_cycles=20)
    await ClockCycles(dut.clk_sys_i, 10)

    spurious: list[str] = []
    monitor_on = True

    async def monitor() -> None:
        while monitor_on:
            await RisingEdge(dut.clk_sys_i)
            await ReadOnly()
            if monitor_on and int(dut.fifo_pipe_empty_o.value) == 1:
                spurious.append(
                    f"t={get_sim_time('ns'):.1f} ns "
                    f"fifo_up_cnt_o={int(dut.fifo_up_cnt_o.value)}")

    mon = cocotb.start_soon(monitor())

    # The second word: level 1 -> 2. Wait for the clk_ddr_i edge of that step and
    # put the decode transient on `empty` for the rest of that clk_ddr_i period.
    empty_net = dut.GEN_UPLOADER_BLOCK.empty
    cocotb.start_soon(_write_word(dut, 0x2000))
    await _wait_level(dut, 2)
    await Timer(WINDOW_MARGIN_NS, unit="ns")
    empty_net.value = Force(1)
    await Timer(CLK_DDR_NS - 2 * WINDOW_MARGIN_NS - 0.5, unit="ns")
    await ReadOnly()
    # The force must have reached the net, else a dead injection would pass.
    assert int(empty_net.value) == 1, "Force(1) on GEN_UPLOADER_BLOCK.empty had no effect"
    assert int(dut.fifo_up_cnt_o.value) == 2, "the level moved during the injection window"
    await Timer(0.5, unit="ns")
    empty_net.value = Release()
    await Timer(0.1, unit="ns")
    await ReadOnly()
    assert int(empty_net.value) == 0, (
        "GEN_UPLOADER_BLOCK.empty did not return to 0 after Release (2 words in the FIFO)")

    # Give the 3-stage synchroniser (plus the DDR-P2.32 flop) time to show the pulse.
    await ClockCycles(dut.clk_sys_i, 20)
    monitor_on = False
    await mon

    assert not spurious, (
        "spurious write-domain empty: fifo_pipe_empty_o=1 with 2 words in the upload "
        "FIFO after a rd-side empty transient on the 1 -> 2 level step "
        "(i_sync_cdc_empty samples a combinational empty, DDR-P2.32): "
        + "; ".join(spurious))

    # Positive control 3: drain both words; the write domain sees empty again.
    await RisingEdge(dut.clk_ddr_i)
    dut.fifo_up_rd_en_i.value = 1
    for _ in range(10):
        await RisingEdge(dut.clk_ddr_i)
        await ReadOnly()
        if int(dut.fifo_up_empty_o.value) == 1:
            break
    else:
        raise AssertionError("upload FIFO did not drain with fifo_up_rd_en_i held high")
    await Timer(0.1, unit="ns")
    dut.fifo_up_rd_en_i.value = 0
    await _wait_pipe_empty(dut, 1, max_cycles=20)


def main() -> None:
    if run_simulation is None:
        raise RuntimeError(
            "engine.simulation.run_simulation not available — "
            "invoke this test via rr sim run test_ddr_p2_32_empty_cdc_level_step.")
    run_simulation(
        top_level="ddr_fifo_intf",
        module="test_ddr_p2_32_empty_cdc_level_step",
        custom_libraries=_custom_libraries(),
        work_lib="rr",
        generics=_GENERICS,
        waves=False,
        simulator="nvc",
    )


if __name__ == "__main__":
    main()
