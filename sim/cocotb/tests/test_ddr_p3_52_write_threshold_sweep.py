# SPDX-License-Identifier: MIT
"""DDR-P3.52: time accepted writes against the two write-path thresholds DDR-REQ-FLUSH-2 left unswept.

DDR-T2.24 showed that a write landing on a threshold cycle can desync a counter (ddr_fifo_intf's idle flush). The
write path has two more thresholds of the same shape. These tests time a write against each one. Both tests run at
G_DDR_DATA_WIDTH 128 (ratio 4) and 256 (ratio 8), G_USER_DATA_WIDTH 32, olo FIFOs.

burst_wait_sweep -- burstw_setter.vhd C_MIN_BURST (15)
  In IDLE, burstw_setter starts a write burst when the upload FIFO holds more than 15 words or when
  cnt_wait_burst_r reaches 15 CLK_DDR cycles. The next cycle (latch_data_cnt_s1_r = 1) it latches the FIFO word
  count, and the count goes through fifo_data_cnt_s1/s2/s3 to cmd_len_o. For w = 1 .. 15 words in the FIFO, one more
  DDR word reaches the FIFO (burstw_setter.fifo_cnt_i goes w -> w+1) on each of these CLK_DDR cycles:
    cnt14   cnt_wait_burst_r = 14
    cnt15   cnt_wait_burst_r = 15, the start cycle (the cycle before the latch)
    latch   latch_data_cnt_s1_r = 1, the cycle after the start ("cnt_wait_burst_r = 16")
    latch+1 the cycle after the latch
  These four cycles are "14, 15 and 16" and "the latch cycle +/- 1" of the ticket (they overlap on two cycles).
  How: the AXI slave holds AWREADY low while a 1-word primer burst waits, so the counter stays at 0 (bus_ready_i = 0)
  while the test loads w words and ratio-1 messages of the next word. AWREADY then goes high; after the primer's
  BRESP the counter runs. The last message of the extra word is written at a chosen CLK_SYS edge, and AWREADY is
  released at a chosen CLK_DDR edge, so the arrival can be placed on any CLK_DDR cycle. A monitor reads
  cnt_wait_burst_r, latch_data_cnt_s1_r and fifo_cnt_i every CLK_DDR cycle and classifies the arrival. The search
  retries with a corrected timing. A cycle it cannot hit raises RuntimeError("not exercised").
  Expected per case, hard-coded (words = 1 + w + 1, all whole DDR words, so no idle flush pads anything):
    * M_AXI W beats in total = words; sum of AWLEN+1 = words;
    * WR_COMMIT_ADDR = words * bytes per word, and the ring holds exactly the messages, in order;
    * M_AXIS = exactly the accepted messages, in order (distinct non-zero values);
    * no burst has AWLEN+1 above the FIFO word count latched for it; AWLEN <= 15 and no 4 KiB crossing
      (DDR-REQ-204 / DDR-REQ-203).

fifo_fill_edge_sweep -- ddr_fifo_intf.vhd C_FIFO_PROG_FULL_THRES and the upload FIFO full
  C_FIFO_PROG_FULL_THRES = 2^depth * ratio - 40 messages (2008 at ratio 4, 4056 at ratio 8). rr_fifo_async_mixed
  turns it into the olo AlmFull level THRES / ratio = 502 / 507 words. The upload FIFO's prog_full output is read by
  nothing in ddr_fifo_intf (only the download FIFO's prog_full is used), so S_AXIS_READY does NOT fall at this
  threshold. It falls when the FIFO is full (fifo_in_full_o = full or pad_active_r, 512 words), behind the 2-deep
  ingress skid. This test sweeps both levels:
    * level cases: the AXI slave holds AWREADY low, so nothing leaves the FIFO. The producer writes L words and
      p messages, L = THRES/ratio - 1, THRES/ratio, THRES/ratio + 1, p = 1 and ratio - 1, then stops. The
      monitor checks the exact occupancy, partial count, and prog-full flag before release or padding.
    * full case: the producer streams 512 * ratio + ratio + 3 messages into the stalled FIFO. S_AXIS_READY falls,
      the producer keeps S_AXIS_VALID high, and the test checks that two messages wait in the width converter.
  In each case AWREADY is released so that the release reaches the producer side of the FIFO (the first cycle its
  write-side level shows a word read by the uploader; for the full case, the cycle full falls) at
  delta = -2 .. +2 CLK_SYS cycles from the idle-flush trigger cycle (idle_cnt_r = 128 with partial_cnt_r /= 0).
  For the full case at delta = 0 the held write lands on the trigger cycle (the DDR-T2.24 path); at delta > 0 the
  flush pads the partial word while the FIFO is full (the DDR-T2.14 pad-under-full path).
  Expected per case, hard-coded:
    * M_AXIS = exactly the accepted messages, in order; no zero;
    * WR_COMMIT_ADDR covers one rounded-up segment for the level cases and the early full releases. The full
      case at delta >= 0 commits two flushed segments: the 512 full words plus the waiting messages (plus
      the one that lands on the trigger at delta = 0), then the rest. The fixed full-case expectations are
      514 words for an early or on-time release (on-time leaves one whole word in the second segment)
      and 515 words for a late release;
    * every interval in which ddr_fifo_intf reports full to the producer (fifo_in_full_o = 1): the uploader accepts
      no producer writes during that interval. S_AXIS accepts at
      most 2 messages (the ingress skid depth, its ready is registered) and S_AXIS_READY is low on every cycle of
      the interval after the first two. Positive controls, so these checks cannot pass on an interval that never
      happened: the full case must show at least one such interval longer than the skid with S_AXIS_VALID high on
      every cycle and S_AXIS_READY low on at least one. In the level cases the FIFO itself never reports full, and the
      only interval is the idle-flush pad (fifo_in_full_o = full or pad_active_r): exactly ratio - p cycles.

BFMs (rr sim bfms -i axi_stream): S_AXIS is driven by the shipped AxiStreamSource (send_frame, stall=None, so a
message is offered on the CLK_SYS edge the test chooses and held until accepted). M_AXIS is accepted by the shipped
AxiStreamSink (backpressure=None, always ready) and read back through a shipped AxiStreamMonitor (record_beats).
Both buses carry the strict protocol monitors; every case asserts zero violations.
M_AXI (rr sim bfms -i axi4, rr sim monitors): the bus is sampled by the shipped Axi4Monitor (AXI4_RST, AXI4_WLAST_BAD);
every case asserts zero violations and, as its positive control, that the monitor counted one B handshake per AW
handshake (burst_wait_sweep) or at least ceil(committed words / 256) B handshakes (fifo_fill_edge_sweep; the wrapper
leaves G_MAX_BURST_LEN at 256). The slave is cocotbext-axi AxiRam, as in the sibling tests, because the shipped
Axi4Slave cannot express these sweeps: it has only a fixed awready_latency, so it cannot hold AWREADY low until a
CLK_DDR edge the test chooses at run time. Both sweeps place the AWREADY release on a chosen edge (AxiRam
aw_channel.pause). No RTL ticket covered this gap when this was written (2026-12-01); it is reported with DDR-P3.52
for filing.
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
from cocotb.triggers import ClockCycles, RisingEdge, Timer
from cocotbext.axi import AxiBus, AxiRam
from rr_cocotb_tb.drivers.axi4 import Axi4Bus
from rr_cocotb_tb.drivers.axi_stream import AxiStreamBus, AxiStreamSink, AxiStreamSource
from rr_cocotb_tb.monitors.axi4_monitor import Axi4Monitor
from rr_cocotb_tb.monitors.axi_stream_monitor import AxiStreamMonitor

try:
    from engine.simulation import run_simulation  # type: ignore
    from sdk.cocotb_helpers import requires       # type: ignore
except ImportError:
    run_simulation = None

    def requires(*_args, **_kwargs):  # type: ignore[no-redef]
        def _wrap(fn):
            return fn
        return _wrap

import test_demo_axi_partial_tail_conformance as _pt   # shared wrapper library list

DDR_PERIOD_PS = 3330
SYS_PERIOD_PS = 10_000
THRES_IDLE = 128                 # ddr_fifo_intf.vhd C_IDLE_FLUSH_THRES
MIN_BURST = 15                   # burstw_setter.vhd C_MIN_BURST
MAX_BURST_BEATS = 256            # G_MAX_BURST_LEN, wrapper default (AXI4); AWLEN <= 15 only at 16 (DDR-REQ-204)
FIFO_WORDS = 512                 # 2 ** G_FIFO_DEPTH (G_FIFO_DEPTH = 9)
SKID_DEPTH = 2                   # ddr_stream_axi.vhd i_skid_in (skid_buffer, 2 entries)
PROG_FULL_WORDS = {4: 502, 8: 507}   # (2**9 * ratio - 40) / ratio, the olo AlmFull level of the upload FIFO
FULL_CASE_MESSAGES = {4: 2055, 8: 4107}
# The continuous source lands two further beats while the final packed word
# moves through the converter's output register and into the async FIFO.
FULL_PARTIAL_MESSAGES = 2
RAM_SIZE = 1 << 20
FIRST = 0x1000                   # message values: FIRST + i, never zero
PHASES = ("cnt14", "cnt15", "latch", "latch+1")
PHASE_POS = {"cnt14": 13, "cnt15": 14, "latch": 15, "latch+1": 16}   # CLK_DDR cycles after cnt_wait_burst_r = 1
DELTAS = (-2, -1, 0, 1, 2)
TRIES = 10
IP_ROOT = Path(__file__).resolve().parents[3]
# The env var selects one tracked mutation recipe, relative to the project root.
# No complete duplicate entity is present for normal source discovery.
MUTANT_ENV = "DDR_P352_DUT_MUTANT"
MUTANT_DIR = Path(__file__).resolve().parent / "mutants"


def _ratio(dut) -> int:
    return len(dut.M_AXI_WDATA) // 32


def _bpw(dut) -> int:
    return len(dut.M_AXI_WDATA) // 8


def _setter(dut):
    return dut.u_ddr_stream_axi.g_write_plane.i_uploader.i_burstw_setter


def _up(dut):
    return dut.u_ddr_stream_axi.i_ddr_fifo_intf.GEN_UPLOADER_BLOCK


def _words(n: int, ratio: int) -> int:
    return -(-n // ratio)


class _Env:
    """The clocks and the shipped BFMs, started once per test (one elaboration per width)."""

    def __init__(self, dut):
        # The nvc harness resolves the DDR clock at 1 ps. Keep both periods integral in that unit.
        cocotb.start_soon(Clock(dut.CLK_DDR, DDR_PERIOD_PS, unit="ps").start())
        cocotb.start_soon(Clock(dut.CLK_SYS, SYS_PERIOD_PS, unit="ps").start())
        # Each sweep already logs its timing cases and checks every handshake.
        # Suppress the RAM model's routine transaction dumps, not monitor verdicts.
        logging.getLogger(f"{dut._log.name}.M_AXI").setLevel(logging.WARNING)
        self.ram = AxiRam(AxiBus.from_prefix(dut, "M_AXI"), dut.CLK_DDR, dut.RST_DDR, size=RAM_SIZE)
        s_bus = AxiStreamBus(tvalid=dut.S_AXIS_VALID, tready=dut.S_AXIS_READY, tdata=dut.S_AXIS_DATA)
        m_bus = AxiStreamBus(tvalid=dut.M_AXIS_VALID, tready=dut.M_AXIS_READY, tdata=dut.M_AXIS_DATA)
        self.src = AxiStreamSource(s_bus, dut.CLK_SYS, dut.RST_SYS, log=dut._log, channel="p352_s_axis", stall=None)
        self.sink = AxiStreamSink(m_bus, dut.CLK_SYS, dut.RST_SYS, log=dut._log, channel="p352_m_axis",
                                  backpressure=None)
        self.s_mon = AxiStreamMonitor(s_bus, dut.CLK_SYS, dut.RST_SYS, log=dut._log, channel="p352_s_axis_mon",
                                      record_beats=True)
        self.m_mon = AxiStreamMonitor(m_bus, dut.CLK_SYS, dut.RST_SYS, log=dut._log, channel="p352_m_axis_mon",
                                      record_beats=True)
        self.a_mon = Axi4Monitor(Axi4Bus.from_prefix(dut, "M_AXI"), dut.CLK_DDR, dut.RST_DDR, log=dut._log,
                                 channel="p352_m_axi_mon")
        cocotb.start_soon(self.sink.start())
        cocotb.start_soon(self.s_mon.run())
        cocotb.start_soon(self.m_mon.run())
        cocotb.start_soon(self.a_mon.run())

    def got_since(self, mark):
        """M_AXIS_DATA of every beat the monitor saw accepted after beat index `mark`."""
        return [b.tdata for b in self.m_mon.beats[mark:]]

    def accepted_since(self, mark):
        return [b.tdata for b in self.s_mon.beats[mark:]]

    def bresp(self):
        """M_AXI B handshakes (BVALID & BREADY) the shipped Axi4Monitor has counted so far."""
        return self.a_mon.observed("AXI4_WRITE")

    def check_protocol(self, where):
        n_s, n_m, n_a = self.s_mon.violation_count, self.m_mon.violation_count, self.a_mon.violation_count
        assert n_s == 0 and n_m == 0 and n_a == 0, (
            f"{where}: AXIS / AXI4 protocol violations\n{self.s_mon.report()}\n{self.m_mon.report()}\n"
            f"{self.a_mon.report()}")


async def _reset(dut, ram):
    ram.write_if.aw_channel.pause = False
    dut.RST_DDR.value = 1
    dut.RST_SYS.value = 1
    await ClockCycles(dut.CLK_DDR, 6)
    ram.write(0, bytes(RAM_SIZE // 16))
    dut.RST_DDR.value = 0
    await ClockCycles(dut.CLK_DDR, 5)
    await ClockCycles(dut.CLK_SYS, 6)
    dut.RST_SYS.value = 0
    await ClockCycles(dut.CLK_SYS, 5)
    await Timer(3, unit="us")
    await RisingEdge(dut.CLK_SYS)


async def _ddr_monitor(dut, rec, axi, stop):
    """Every CLK_DDR edge, the values of the cycle that edge closes: cnt_wait_burst_r, latch_data_cnt_s1_r,
    latch_data_cnt_s2_r, fifo_cnt_i, and a word read from the FIFO (rd_en with the FIFO not empty). Also every AW handshake (AWADDR, AWLEN) and the W handshake count."""
    s = _setter(dut)
    intf = dut.u_ddr_stream_axi.i_ddr_fifo_intf
    while not stop["v"]:
        await RisingEdge(dut.CLK_DDR)
        rec.append((int(s.cnt_wait_burst_r.value), int(s.latch_data_cnt_s1_r.value),
                    int(s.latch_data_cnt_s2_r.value), int(s.fifo_cnt_i.value),
                    int(intf.fifo_up_rd_en_i.value) & (1 - int(intf.fifo_up_empty_o.value))))
        if int(dut.M_AXI_AWVALID.value) and int(dut.M_AXI_AWREADY.value):
            axi["aw"].append((len(rec) - 1, int(dut.M_AXI_AWADDR.value), int(dut.M_AXI_AWLEN.value)))
        if int(dut.M_AXI_WVALID.value) and int(dut.M_AXI_WREADY.value):
            axi["w"] += 1


async def _sys_monitor(dut, rec, stop):
    """Every CLK_SYS edge, the values of the cycle that edge closes (ddr_fifo_intf GEN_UPLOADER_BLOCK): idle_cnt_r,
    partial_cnt_r, pad_active_r, a producer write landing, FIFO full, fifo_in_full_o, the write-side level in words,
    a word pushed into the async FIFO, and the S_AXIS handshake signals."""
    up = _up(dut)
    olo = up.i_uploader_fifo.GEN_OLO_UPSIZE
    intf = dut.u_ddr_stream_axi.i_ddr_fifo_intf
    ratio = _ratio(dut)
    while not stop["v"]:
        await RisingEdge(dut.CLK_SYS)
        full = int(up.full.value)
        rec.append({
            "idle": int(up.idle_cnt_r.value),
            "partial": int(up.partial_cnt_r.value),
            "pad": int(up.pad_active_r.value),
            "land": int(intf.fifo_in_wren_i.value),
            "full": full,
            "in_full": int(intf.fifo_in_full_o.value),
            "prog_full": int(up.prog_full.value),
            "level": int(up.wr_data_count.value) // ratio,
            "push": int(olo.wconv_out_valid.value) & int(olo.wconv_out_ready.value),
            "valid": int(dut.S_AXIS_VALID.value),
            "ready": int(dut.S_AXIS_READY.value),
        })


async def _finish(dut, env, mark, want_len, monitors_stop):
    for _ in range(40000):
        await RisingEdge(dut.CLK_SYS)
        # beats returns a copy of the entire history. Use the monitor's
        # count on each poll and copy the payloads only for the final check.
        if env.m_mon.beat_count - mark >= want_len:
            break
    await ClockCycles(dut.CLK_SYS, 2 * THRES_IDLE + 200)     # a trailing flush and anything extra shows up
    monitors_stop["v"] = True
    await ClockCycles(dut.CLK_SYS, 2)
    return env.got_since(mark)


def _ring(ram, commit):
    raw = ram.read(0, commit)
    return [int.from_bytes(raw[i:i + 4], "little") for i in range(0, len(raw), 4)]


# ---------------------------------------------------------------------------------------------------------------
# burst_wait_sweep
# ---------------------------------------------------------------------------------------------------------------

async def _release_after(dut, ram, ddr_edges):
    for _ in range(ddr_edges):
        await RisingEdge(dut.CLK_DDR)
    ram.write_if.aw_channel.pause = False


async def _burst_case(dut, env, w, inject_sys, release_ddr):
    """One run. Returns the measurement and the outputs."""
    ratio = _ratio(dut)
    ram = env.ram
    await _reset(dut, ram)
    ram.write_if.aw_channel.pause = True
    mstop = {"v": False}
    mark = env.m_mon.beat_count
    accepted_mark = env.s_mon.beat_count
    b0 = env.bresp()
    rec, axi = [], {"aw": [], "w": 0}
    cocotb.start_soon(_ddr_monitor(dut, rec, axi, mstop))
    sent = [FIRST + i for i in range((w + 2) * ratio)]
    await env.src.send_frame(sent[:ratio])                 # primer word
    for _ in range(400):                                   # its burst is commanded and waits for AWREADY
        await RisingEdge(dut.CLK_DDR)
        if int(dut.M_AXI_AWVALID.value):
            break
    else:
        raise RuntimeError("harness: the primer burst never asserted M_AXI_AWVALID")
    await env.src.send_frame(sent[ratio:-1])               # w words and ratio-1 messages of the extra word
    release_at = len(rec)
    cocotb.start_soon(_release_after(dut, ram, release_ddr))
    if inject_sys:
        await ClockCycles(dut.CLK_SYS, inject_sys)
    await env.src.send_frame(sent[-1:])                    # completes the extra word
    got = await _finish(dut, env, mark, len(sent), mstop)

    # ---- classify the arrival. Words that reached the FIFO = fifo_cnt_i + words the uploader read before.
    # A classification problem is returned, not raised: the caller checks the outputs first.
    arrived, pulled = [], 0
    for c in rec:
        arrived.append(c[3] + pulled)
        pulled += c[4]
    phase, pos, harness = None, None, None
    if max(arrived) != w + 2 or any(b < a for a, b in zip(arrived, arrived[1:])):
        harness = f"words that reached the FIFO peak at {max(arrived)} (want {w + 2}) or fall"
    else:
        a_idx = next(i for i in range(release_at, len(rec)) if arrived[i] == w + 2)
        s_idx = next((i for i in range(release_at, len(rec)) if rec[i][0] == 1), None)
        pos = -100 if s_idx is None else a_idx - s_idx
        cnt, l1, l2 = rec[a_idx][:3]
        if rec[a_idx - 1][3] != w or rec[a_idx][3] != w + 1:
            harness = f"FIFO occupancy at arrival was {rec[a_idx - 1][3]} -> {rec[a_idx][3]}, want {w} -> {w + 1}"
        elif s_idx is not None and a_idx < s_idx:
            phase = None
        elif cnt == 14:
            phase = "cnt14"
        elif cnt == 15:
            phase = "cnt15"
        elif l1 == 1:
            phase = "latch"
        elif l2 == 1:
            phase = "latch+1"
    latches = [(i, c[3]) for i, c in enumerate(rec) if c[1] == 1]
    return {
        "phase": phase, "pos": pos, "harness": harness, "sent": sent, "got": got, "aw": axi["aw"], "wbeats": axi["w"],
        "accepted": env.accepted_since(accepted_mark),
        "commit": int(dut.WR_COMMIT_ADDR.value), "latches": latches,
        "ring": _ring(ram, int(dut.WR_COMMIT_ADDR.value)), "bresp": env.bresp() - b0,
    }


def _first_diff(got, sent):
    return next((i for i, (a, b) in enumerate(zip(got, sent)) if a != b), min(len(got), len(sent)))


@cocotb.test()
@requires("DDR-REQ-FLUSH-2", "DDR-REQ-FLUSH-3", "DDR-REQ-FLUSH-4", "DDR-REQ-203", "DDR-REQ-212")
async def burst_wait_sweep(dut):
    """Every run is checked, also the ones the search discards for missing their target cycle."""
    env = _Env(dut)
    ratio, bpw = _ratio(dut), _bpw(dut)
    est = {}                     # phase -> (inject_sys, release_ddr) that hit it last time
    hits = []
    for w in range(1, MIN_BURST + 1):
        words = w + 2            # primer + w + the extra word, all whole DDR words
        for phase in PHASES:
            inj, rel = est.get(phase, (4, 0))
            tried = set()
            for _ in range(TRIES):
                tried.add((inj, rel))
                r = await _burst_case(dut, env, w, inj, rel)
                where = f"ratio {ratio} w={w} want {phase} got {r['phase']} (inj {inj}, rel {rel})"
                dut._log.info("burst %s pos %s", where, r["pos"])
                assert r["accepted"] == r["sent"], f"{where}: S_AXIS did not accept the stimulus sequence"
                env.check_protocol(where)
                aw = r["aw"]                                              # (index, M_AXI_AWADDR, M_AXI_AWLEN)
                lens = [awlen + 1 for _, _, awlen in aw]
                # M_AXI_WVALID & M_AXI_WREADY beats, and the AWLEN+1 of all bursts, equal the DDR words accepted
                assert r["wbeats"] == words, f"{where}: M_AXI W beats {r['wbeats']}, want {words}"
                assert sum(lens) == words, f"{where}: sum of M_AXI_AWLEN+1 {lens} = {sum(lens)}, want {words}"
                assert r["commit"] == words * bpw, (
                    f"{where}: WR_COMMIT_ADDR {r['commit']:#x}, want {words * bpw:#x}")
                assert r["ring"] == r["sent"], f"{where}: the ring does not hold exactly the accepted messages"
                assert r["got"] == r["sent"], (
                    f"{where}: M_AXIS_DATA {len(r['got'])}/{len(r['sent'])} messages, first difference at "
                    f"{_first_diff(r['got'], r['sent'])}")
                assert lens[0] == 1, f"{where}: the primer burst has {lens[0]} beats, want 1"
                assert len(r["latches"]) == len(aw), (
                    f"{where}: {len(r['latches'])} count latches for {len(aw)} bursts")
                for (latched_at, held), (aw_at, _, _), beats in zip(r["latches"], aw, lens):
                    assert latched_at < aw_at and beats <= held, (
                        f"{where}: M_AXI_AWLEN describes {beats} beats, the FIFO held {held} words at the latch")
                # positive control of the M_AXI monitor: it counted one B handshake per AW handshake of the case
                assert r["bresp"] == len(r["aw"]), (
                    f"{where}: Axi4Monitor counted {r['bresp']} B handshakes for {len(r['aw'])} AW handshakes")
                for _, addr, awlen in aw:
                    assert awlen <= MIN_BURST, f"{where}: M_AXI_AWLEN {awlen} > 15 (DDR-REQ-204)"
                    assert (addr % 4096) + (awlen + 1) * bpw <= 4096, (
                        f"{where}: M_AXI_AWADDR {addr:#x} burst crosses 4 KiB (DDR-REQ-203)")
                if r["pos"] is None:
                    raise RuntimeError(f"not exercised: {where}: {r['harness']}")
                if r["phase"] == phase:
                    break
                err = r["pos"] - PHASE_POS[phase]                 # CLK_DDR cycles late (+) or early (-)
                err = max(-12, min(12, err))
                if err > 0:
                    rel += err                                     # later release: the count starts later
                else:
                    step = -(-(-err) // 3)
                    inj += step                                    # later injection: 3 CLK_DDR per CLK_SYS
                    rel += 3 * step + err
                while (inj, rel) in tried:
                    rel += 1
            else:
                raise RuntimeError(
                    f"not exercised: ratio {ratio} w={w}: no run reached the FIFO on {phase}"
                    f" ({r['harness'] or where})"
                )
            est[phase] = (inj, rel)
            hits.append((w, phase, lens))
    dut._log.info("ratio %d burst-wait cases (w, phase, burst beats after the release): %s", ratio, hits)
    assert [(h[0], h[1]) for h in hits] == [(w, ph) for w in range(1, MIN_BURST + 1) for ph in PHASES]


# ---------------------------------------------------------------------------------------------------------------
# fifo_fill_edge_sweep
# ---------------------------------------------------------------------------------------------------------------

async def _release_at_sys(dut, ram, rec, sys_index, ddr_edges):
    while len(rec) < sys_index:
        await RisingEdge(dut.CLK_SYS)
    for _ in range(ddr_edges):
        await RisingEdge(dut.CLK_DDR)
    ram.write_if.aw_channel.pause = False


def _edge_and_delta(rec):
    """The first cycle the write-side level shows a word read by the uploader (pushes so far minus the level),
    and its offset from the idle-flush trigger cycle (idle_cnt_r = 128, partial_cnt_r /= 0, pad_active_r = 0)."""
    pushes = 0
    edge = None
    for i, c in enumerate(rec):
        if pushes - c["level"] >= 1:
            edge = i
            break
        pushes += c["push"]
    if edge is None:
        return None, None, None
    last_land = max(i for i in range(edge) if rec[i]["land"])
    trig = next((i for i in range(last_land + 1, len(rec))
                 if rec[i]["idle"] == THRES_IDLE and rec[i]["partial"] != 0 and rec[i]["pad"] == 0), None)
    if trig is not None and trig <= edge + 2:
        return edge, edge - trig, trig
    # A release before the scheduled trigger can restart the idle timer.
    return edge, rec[edge]["idle"] - THRES_IDLE, trig


async def _fill_case(dut, env, kind, n_msgs, release_off):
    """kind 'level': the producer writes n_msgs and stops. kind 'full': it streams n_msgs into the full FIFO.
    The AXI slave is released release_off CLK_DDR cycles (3 per CLK_SYS) after the last write landed before idle."""
    ram = env.ram
    await _reset(dut, ram)
    ram.write_if.aw_channel.pause = True
    mstop = {"v": False}
    mark = env.m_mon.beat_count
    accepted_mark = env.s_mon.beat_count
    b0 = env.bresp()
    rec = []
    cocotb.start_soon(_sys_monitor(dut, rec, mstop))
    sent = [FIRST + i for i in range(n_msgs)]
    prod = cocotb.start_soon(env.src.send_frame(sent))
    if kind == "level":
        await prod
    else:
        for _ in range(4 * n_msgs):
            await RisingEdge(dut.CLK_SYS)
            if len(rec) > 4 and rec[-1]["full"] and not rec[-1]["ready"] and not rec[-2]["ready"]:
                break
        else:
            raise RuntimeError("harness: the upload FIFO never filled")
    await ClockCycles(dut.CLK_SYS, 2)
    last_land = max(i for i, c in enumerate(rec) if c["land"])
    q, rel = divmod(release_off, 3)
    cocotb.start_soon(_release_at_sys(dut, ram, rec, last_land + q, rel))
    if kind == "full":
        await prod
    got = await _finish(dut, env, mark, n_msgs, mstop)
    edge, delta, trig = _edge_and_delta(rec)
    landed_before = sum(c["land"] for c in rec[:edge]) if edge is not None else None
    return {
        "edge": edge, "delta": delta, "trig": trig, "sent": sent, "got": got, "rec": rec,
        "accepted": env.accepted_since(accepted_mark),
        "commit": int(dut.WR_COMMIT_ADDR.value), "ring": _ring(ram, int(dut.WR_COMMIT_ADDR.value)),
        "landed_before": landed_before, "last_land": last_land, "bresp": env.bresp() - b0,
    }


def _full_intervals(rec):
    """[start, end) of every run of cycles on which ddr_fifo_intf reports full to the producer (fifo_in_full_o)."""
    out, i = [], 0
    while i < len(rec):
        if rec[i]["in_full"]:
            j = i
            while j < len(rec) and rec[j]["in_full"]:
                j += 1
            out.append((i, j))
            i = j
        else:
            i += 1
    return out


def _expected_fill(sent, ratio, kind, level, delta):
    """Return the commit word count and the padded contents from the stimulus alone."""
    if kind == "level":
        segments = [sent]
        words = level + 1
    elif delta < 0:
        segments = [sent]
        words = 514
    else:
        # At delta 0 the first held message lands on the trigger and joins the first segment.
        split = FIFO_WORDS * ratio + FULL_PARTIAL_MESSAGES + (delta == 0)
        segments = [sent[:split], sent[split:]]
        words = 514 if delta == 0 else 515
    ring = [msg for segment in segments for msg in segment + [0] * (-len(segment) % ratio)]
    return words, ring


@cocotb.test()
@requires("DDR-REQ-FLUSH-2", "DDR-REQ-FLUSH-3", "DDR-REQ-FLUSH-4", "DDR-REQ-003")
async def fifo_fill_edge_sweep(dut):
    """Check each transfer, including retries to align the level cases with the idle timer."""
    env = _Env(dut)
    ratio, bpw = _ratio(dut), _bpw(dut)
    th = PROG_FULL_WORDS[ratio]
    cases = [("level", lv, p) for lv in (th - 1, th, th + 1) for p in (1, ratio - 1)] + [("full", FIFO_WORDS, None)]
    full_trigger_release = 3 * (THRES_IDLE + 1) - 12  # AWREADY lead time for the full FIFO and its read CDC
    level_release = full_trigger_release - 6       # initial estimate for the level cases
    done = []
    for kind, lv, p in cases:
        n = lv * ratio + p if kind == "level" else FULL_CASE_MESSAGES[ratio]
        for delta_t in DELTAS:
            off = (level_release if kind == "level" else full_trigger_release) + 3 * delta_t
            tried = set()
            for _ in range(TRIES if kind == "level" else 1):
                tried.add(off)
                r = await _fill_case(dut, env, kind, n, off)
                where = f"ratio {ratio} {kind} L={lv} p={p} want delta {delta_t} got {r['delta']} (off {off})"
                dut._log.info("fill %s edge %s trig %s", where, r["edge"], r["trig"])
                assert r["accepted"] == r["sent"], f"{where}: S_AXIS did not accept the stimulus sequence"
                env.check_protocol(where)
                assert 0 not in r["got"], f"{where}: a zero message reached M_AXIS_DATA"
                rec, edge = r["rec"], r["edge"]
                if edge is None:
                    raise RuntimeError(f"not exercised: {where}: the release never reached the FIFO")
                # The write-side level has settled by the middle of the idle wait. Sample before
                # release or padding can change it and prove the intended pre-edge occupancy.
                stalled = rec[r["last_land"] + THRES_IDLE // 2]
                want_partial = p if kind == "level" else FULL_PARTIAL_MESSAGES
                if (stalled["level"], stalled["partial"], stalled["prog_full"], stalled["full"]) != (
                    lv, want_partial, int(lv >= th), int(kind == "full")
                ):
                    raise RuntimeError(
                        f"not exercised: {where}: stalled FIFO level/partial/prog-full/full = "
                        f"{stalled['level']}/{stalled['partial']}/{stalled['prog_full']}/{stalled['full']}, "
                        f"want {lv}/{want_partial}/{int(lv >= th)}/{int(kind == 'full')}"
                    )
                if kind == "level":
                    assert r["landed_before"] == n, f"{where}: {r['landed_before']} writes landed before the release"
                    # below full, the prog-full level is not a back-pressure point
                    held = [i for i, c in enumerate(r["rec"][:r["last_land"] + 1]) if c["valid"] and not c["ready"]]
                    assert not held, f"{where}: S_AXIS_READY low on cycle {held[0]} with the FIFO below full"
                else:
                    if not rec[edge - 1]["full"] or rec[edge]["full"]:
                        raise RuntimeError(f"not exercised: {where}: no full falling edge")
                    want_landed = FIFO_WORDS * ratio + FULL_PARTIAL_MESSAGES
                    assert r["landed_before"] == want_landed, (
                        f"{where}: {r['landed_before']} writes landed before full fell, "
                        f"want {want_landed}")
                    if r["delta"] != delta_t:
                        raise RuntimeError(f"not exercised: {where}: the full release missed the target cycle")
                    if delta_t == 0:
                        assert r["trig"] == edge and rec[edge]["land"], (
                            f"not exercised: {where}: no held write landed on the trigger cycle")
                want_words, want_ring = _expected_fill(r["sent"], ratio, kind, lv, delta_t)
                assert r["commit"] == want_words * bpw, (
                    f"{where}: WR_COMMIT_ADDR {r['commit']:#x} = {r['commit'] // bpw} words, want {want_words}")
                assert r["ring"] == want_ring, (
                    f"{where}: the ring is not the messages then zeros per flushed segment")
                # positive control of the M_AXI monitor: a burst carries at most G_MAX_BURST_LEN = 256 beats, so
                # the stimulus takes at least ceil(ceil(N / ratio) / 256) B handshakes.
                min_b = _words(n, ratio * MAX_BURST_BEATS)
                assert r["bresp"] >= min_b, (
                    f"{where}: Axi4Monitor counted {r['bresp']} B handshakes, want at least {min_b}")
                intervals = _full_intervals(r["rec"])
                if kind == "level":
                    # positive control, level: L + 1 words is below 512, so the FIFO itself never reports full.
                    # fifo_in_full_o = full or pad_active_r (ddr_fifo_intf.vhd:411), so its only interval is the one
                    # idle-flush pad: one pad per CLK_SYS (wr_ready = 1 below full), ratio - p cycles.
                    assert not any(c["full"] for c in r["rec"]), f"{where}: upload FIFO full with {lv} words written"
                    pads = [(i, j, all(c["pad"] for c in r["rec"][i:j])) for i, j in intervals]
                    assert [(j - i, is_pad) for i, j, is_pad in pads] == [(ratio - p, True)], (
                        f"{where}: fifo_in_full_o intervals {pads} (start, end, all pad), want one pad interval of "
                        f"{ratio - p} cycles")
                else:
                    # positive control, full: the READY checks below must have an interval to check. One interval
                    # longer than the skid, VALID high on every cycle of it, READY low on at least one.
                    held_full = [(i, j) for i, j in intervals
                                 if j - i > SKID_DEPTH and all(c["valid"] for c in r["rec"][i:j])
                                 and any(not c["ready"] for c in r["rec"][i:j])]
                    assert held_full, (
                        f"{where}: no fifo_in_full_o interval longer than {SKID_DEPTH} cycles with S_AXIS_VALID held "
                        f"and S_AXIS_READY low (intervals {intervals}); the full-edge READY check would be vacuous")
                for i, j in intervals:
                    window = r["rec"][i:j]
                    assert not any(c["land"] for c in window), (
                        f"{where}: uploader received a write while reporting full, cycles {i}..{j - 1}")
                    accepted = sum(c["valid"] & c["ready"] for c in window)
                    assert accepted <= SKID_DEPTH, (
                        f"{where}: {accepted} messages accepted on S_AXIS while the FIFO reported full, "
                        f"cycles {i}..{j - 1}")
                    if all(c["valid"] for c in window):
                        late = [i + k for k, c in enumerate(window) if k >= SKID_DEPTH and c["ready"]]
                        assert not late, (
                            f"{where}: S_AXIS_READY high on cycle {late[0]} of the full interval {i}..{j - 1}")
                assert r["got"] == r["sent"], (
                    f"{where}: M_AXIS_DATA {len(r['got'])}/{len(r['sent'])} messages, first difference at "
                    f"{_first_diff(r['got'], r['sent'])}")
                if r["delta"] == delta_t:
                    break
                off -= 3 * (r["delta"] - delta_t)
                while off in tried:
                    off += 1 if r["delta"] < delta_t else -1
            else:
                raise RuntimeError(f"not exercised: ratio {ratio} {kind} L={lv} p={p}: no run put the release at "
                                   f"delta {delta_t} from the idle-flush trigger (last {r['delta']})")
            if kind == "level":
                level_release = off - 3 * delta_t
            done.append((kind, lv, p, delta_t))
    dut._log.info("ratio %d fill-edge cases: %s", ratio, done)
    assert done == [(k, lv, p, d) for k, lv, p in cases for d in DELTAS]
    assert any(c[0] == "full" and c[3] == 0 for c in done), "the trigger-cycle write at the full edge never ran"


@contextmanager
def _libraries():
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
    with TemporaryDirectory(prefix="ddr-p352-mutant-") as temp:
        replacement = Path(temp) / target
        replacement.write_text(source.replace(edit["before"], edit["after"], 1))
        files[index] = str(replacement)
        print(f"DDR-P3.52: DUT MUTANT {recipe.name} replaces {target}", flush=True)
        yield libs


def main() -> None:
    if run_simulation is None:
        raise RuntimeError("invoke via `rr sim run test_ddr_p3_52_write_threshold_sweep`")
    for ddr_w in (128, 256):
        with _libraries() as libs:
            run_simulation(
                top_level="wrapper_ddr_stream_axi",
                module="test_ddr_p3_52_write_threshold_sweep",
                custom_libraries=libs,
                work_lib="rr",
                generics={"G_AXI_ID": 0, "G_FIFO_DEPTH": 9, "G_USER_DATA_WIDTH": 32, "G_DDR_DATA_WIDTH": ddr_w,
                          "G_DDR_ADDR_WIDTH": 32, "G_BUFFER_WIDTH": 20, "G_FIFO_IMPL": "olo"},
                waves=False,
                simulator="nvc",
            )


if __name__ == "__main__":
    main()
