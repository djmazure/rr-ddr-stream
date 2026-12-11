# DDR-P3.52 simulation fault injections

Each JSON recipe replaces exactly one source fragment in a temporary copy of the
named RTL file. RouteRTL's normal source discovery never sees a duplicate entity.
The bench fails setup if the fragment no longer matches the production RTL.

| Recipe | Fault |
|---|---|
| `burstw_setter__latch_one_beat_long.json` | Remove the word count's `-1`, so the burst requests an extra AXI W beat. |
| `ddr_fifo_intf__overstrip_on_full_release.json` | The flush event requests one extra strip when a held write lands on the trigger with prog-full asserted. Physical padding, the write-count snapshot and all FIFO handshakes are unchanged. |
| `axi4w__awvalid_during_reset.json` | Drive AWVALID high in reset to trip the AXI4 monitor. |
| `ddr_fifo_intf__ratio1_flush_enabled.json` | Keep the idle flush enabled at ratio 1 (reverts DDR-T2.26). Run by `test_ddr_t2_26_ratio1` with `DDR_T226_DUT_MUTANT`. |

Run a recipe by setting `DDR_P352_DUT_MUTANT` to its project-relative path and
passing `--pass-env DDR_P352_DUT_MUTANT` to
`rr sim run test_ddr_p3_52_write_threshold_sweep`.
