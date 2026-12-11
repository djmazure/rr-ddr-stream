# SPDX-FileCopyrightText: 2026 Daniel J. Mazure
# SPDX-License-Identifier: MIT
#
# Project timing constraints for axe5_eagle_lpddr4_validator (Quartus Prime Pro).
#
# The board has no fabric oscillator. The HPS and EMIF IP constrain their own
# clocks, and the design logic runs on the HPS h2f_user0_clk. The one clock no
# IP constrains is the JTAG clock: the JTAG debug masters inside hps_subsys and
# the two LPDDR4 controllers are clocked by altera_reserved_tck. Without a
# clock on it, its paths are not analysed and rr impl stops on the
# unconstrained clock.
#
# 30 ns (33.3 MHz) is the JTAG clock limit Quartus uses for its own default
# constraint. The JTAG domain has no synchronous transfer with any other clock.

create_clock -name altera_reserved_tck -period 30.000 [get_ports {altera_reserved_tck}]
set_clock_groups -asynchronous -group [get_clocks {altera_reserved_tck}]
