# Changelog

All notable changes to this project are documented in this file.

## [Unreleased]

### Breaking / Upgrade Notes
- Ubuntu 26.04 (systemd 258 or later): gliders can't log in. `pam_systemd` writes an escape sequence (`ESC]3008;...`) to the terminal at login, and the glider, which expects nothing between its password and the prompt, hangs up about 16 s after connecting; nothing shows on the basestation side. The sequence grows once process IDs pass 100000, so a server can work for a while after the upgrade and then stop (seaglider.pub, 2026-12-06). Fix: keep `pam_systemd` out of `/etc/pam.d/login` - see the PAM section of Readme.md. On an existing basestation run `sudo bash -c 'source install/lib_install.sh && patch_pam_login'` from `/usr/local/basestation3`; `install_basestation.sh` now makes the edit
- The basestation programs no longer set `TZ=UTC` for their own process: every time is converted as UTC whatever the machine's time zone is. Programs they start (`.pre_login`, `.post_dive` and other hooks, extensions run as scripts) no longer inherit `TZ=UTC` from them either - if a hook relies on it, set `TZ` in the environment that starts the basestation (login shell, cron or systemd unit)

### User-Facing Changes
- `cdsapi` is a new Python dependency, for the PMAR add-on's ERA5 download: update the server's Python environment (`uv sync`) when installing this version. The add-on goes in `pmar/`, as adcp's does in `adcp/`
- Section plots: `log: true` in `sections.yml` colors a variable by the log10 of its values, for values that span decades (e.g. the dissipation rate epsilon). The color bar is labeled in decades of the variable's units, the hover text shows the values themselves, and `min`/`max` stay in the variable's units. Values of zero or below are left out. Off by default
- GliderDAC: `--gliderdac_split_profiles` (`gliderdac_split_profiles` in the `[gliderdac]` section) writes each dive as two files, a down profile and an up profile, instead of one. The down profile's `profile_id` is `2*dive-1` and the up profile's `2*dive`; each file is named for its own start time (the down profile keeps the dive's start time), and both carry the dive's `trajectory`. The split is at the deepest sample, or in binned output (`--gliderdac_bin_width`) after the deepest bin, which stays with the down profile, so together the two files hold exactly the points of the unsplit file. With `--gliderdac_plot_dives` each leg is plotted to `dvNNNN_gliderdac_down_*`/`dvNNNN_gliderdac_up_*`. Off by default
- `comm_merged.log` lines now say which file each came from, right after the time stamp: `1796849192[C]: Disconnected at 2026-12-09T20:46:32Z (normal)` - `[C]` comm.log, `[H]` history.log, `[R]` the RUDICS server's lines (the mission's `rudics.log`). Was `1796849192: ...`. The time is now truncated to the second rather than rounded, so a RUDICS line at 20:46:32.8 shows the same second as comm.log's 20:46:32. The glider's own comm.log lines (logged in, the counter line, `ver=`, `Iridium bars`, ...), which carry no time, now take the time of the history.log command that wrote them, so they follow it instead of sitting at the Connected line's time; within one second a command comes first, then comm.log's lines, then the RUDICS lines. Without history.log they take the line before's time, as before
- The Download Statistics plot (`eng_download_stats`) shows each call's overhead: the bytes rudicsd counted (from the mission's `rudics.log`) less the file payload in `comm.log`, split into the glider's text lines, transfer protocol framing and the rest (login, unlogged commands, the shell's echo), from and to the glider. They come with an `Overhead` button; calls without rudicsd byte counts (rudicsd before 2026-12-08) show none, and missions without any have no overhead traces. comm.log's sessions now count their non-file traffic too (the glider's lines, rawrcv runs, headers and verdicts, rawsend runs)
- `comm_merged.log` now also has the RUDICS server's lines for each call (`/var/log/rudics.log`, written by rudicsd and xinetd; see rudicsd's README for the rsyslog and logrotate setup), next to the comm.log and history.log lines, so one file shows a call from the server's side as well as the glider's. A call belongs to the mission when it logged in as the glider's user (`sgNNN`) and overlaps one of the mission's comm.log sessions, so a glider with several missions keeps them apart. Each run copies the new lines into the mission's own `rudics.log` (append only), which survives the server's log rotation and feeds later runs and reprocessing. The first run also reads the rotated copies still on the server. A call that ends after Base.py starts is finished on the next run. `--rudics_log` names another server log (default `/var/log/rudics.log`); with none there nothing changes. `comm_merged.log` is now also written when there's no `history.log` but there are RUDICS lines
- Jails: `jail/update_jails.py` (new in the repo; it was a server-side admin script) updates every jailed site's jail listed in a BaseRunnerMulti sites file (default `/home/admin/sites.yml`), or the sites named, and runs `create_jail`'s jail check on each after a full update - a jail that fails is listed as FAILED and the run exits 1. It loads SiteConfig and create_jail from the install it's part of
- Jails: `create_jail.py --update` on Ubuntu 26.04 copied the new libraries to the jail's `/usr/lib/<arch>` (where `ldd` names them now), but a jail built before usrmerge has a real `/lib/<arch>` directory, searched first, so its old libc was still used and every glider login failed (`tcsh: ... version 'GLIBC_2.42' not found`; iopbase3, 2026-12-08). A library is now also copied over a same-named file in the jail's other library directory, and each is replaced by a rename rather than rewritten in place, so a glider mid-call isn't hit by a library changing under it. As its last step, `--create`/`--update` now checks the jail from inside (chroot): every binary it copied must find its libraries there and tcsh must run, or it prints "JAIL CHECK FAILED" and exits 1; `--check` runs just that check
- Jails: `jail/create_jail.py --update` (and `--create`) crashed on Ubuntu 26.04, which has no `/lib/terminfo`, after copying the binaries and libraries but before copying `/etc/pam.d`. It now copies whichever of `/etc/terminfo`, `/lib/terminfo` and `/usr/share/terminfo` exist (to the same paths in the jail), and `/etc/pam.d` first. After upgrading a server to 26.04, rerun `--update` on each jail
- Raw transfers: a fragment that arrived at full size but failed rawrcv's check on its last attempt (`E2`, MD5 mismatch, or `E1`) used to pass the fragment checks as good, and showed up later as a gzip CRC error. It now gets its own warning and conversion alert, with the resend command. A short fragment's size warning notes `E0` when rawrcv reported it. A rawrcv run that gave up part way through the last call ("did not receive 52 header bytes", "did not receive four size bytes for ...", "bad filename") is logged as a warning.
- Raw transfers (rawxfer, rebuild and install with `make -C rawxfer && sudo make -C rawxfer install`): rawrcvb crashed, writing nothing to comm.log, when it couldn't create a file it was sent (one left read-only by another user, a full disk), and the rest of the glider's data went to the login shell. It now logs "cannot create <file>: <reason> - file discarded" (or "write error on <file>"), reads the file off the line and answers `E0`, so the glider resends it and the run goes on; the fragment checks warn of such a fragment, with the resend command. rawrcv (single file) logs the same line before refusing. rawsend no longer spins forever on a read error or miscounts on a write error (dropped line): it logs "read error"/"write error after N bytes of <file>", its "Sent" line gives the bytes that really went out, and it exits 1
- Times no longer depend on the time zone of the process reading them. vis's mission summary (connect, disconnect and fix times, read from comm.log in the vis process, which never set `TZ=UTC`) and the mission energy plot's end date were off by the server's offset from UTC on a server not running in UTC
- Whole-mission files (timeseries and profile): `standard_name` was latitude for a longitude, or the reverse, on `start_longitude`, `end_latitude`, `mean_latitude` and `mean_longitude`. The data and units were right
- Whole-mission timeseries: variables could be in the file with no data behind them (reading as NaN, zeros or whatever was in memory), when a sensor was on for only part of the mission, or a dive brought in a new instrument on an existing dimension. A dive with no data for a variable now has missing values in it (its `_FillValue`, else NaN, or QC 9), and the other dives' data is kept. A dive that can't be used is left out whole. Missions whose CTD moved between scicon and the truck lost the dives after the move if they had `ctd_pressure_qc` - fixed
- Whole-mission timeseries, missions whose CTD moved between scicon and the truck, or there and back (an SBE CT, e.g. sg180 SMODE_Aug22, sg686 2025_11_11_SG686_TH_Line): the CTD's variables are on `ctd_data_point`, as in any other mission, not `new_ctd_data_point`. `time`, `depth`, `pressure` and the `*_dive_number` variables, which were left out of these files, are in them. Another instrument's results changing dimension no longer makes a dive be skipped. Remake these missions' files with MakeMissionTimeSeries `--force`
- Whole-mission files (timeseries and profile): `hour` and `dd` are the decimal hour of the day and day of the year they're described as, stored as doubles. They were int32, which dropped the fraction, and `hour` was computed from the seconds instead of the minutes. Scripts that read them should expect float64
- Dive files: the text columns of log tables (`log_MODEM_MSG__msg`, `log_EXED__exec_file`, `log_EXED__why`, `log_MR_0__msg`) were written as digits instead of their text since 2026-08-08 - fixed. Reprocess affected dives with `--force` to restore the text from the `.log` files. Reprocessing a dive from its netCDF file (without `--force`, or with the log file gone) also dropped all the log tables' columns - fixed
- Section plots and vis time series read from parquet files: a variable lost, with no message, every dive that lacked one of its dimension's time columns (e.g. `aanderaa4330_results_time`) - fixed. The parquet files themselves were right, so nothing needs reprocessing
- Parquet files: a dive reprocessed without data it used to have (e.g. its ADCP solution) kept the old parquet file for that dimension, and plots and vis went on using it. It's now removed when the dive's parquet files are written
- Section plots, vis time series and KML read from parquet files: a variable that's on one dimension in some dives and another in others (`speed_gsm` and the other `*_gsm` variables on 10 missions; the CTD on sg686 2025_11_11_SG686_TH_Line) gave an error, or only some of the dives - all its dives are now used. Nothing needs reprocessing
- Section plots and vis time series read from parquet files could stop at the last dive of one instrument that had been turned off, instead of the mission's last dive - fixed
- Reading a dive's netCDF file: a variable stored as a different numeric type from the one now declared is used if its values fit (double as float, float as double, double as integer for whole numbers), instead of an error and the variable dropped. That lost raw data when an old file was rewritten, e.g. the PMAR counts and statistics written before 2025-10, and calibration constants such as `use_adcppressure` (read as the default 0 instead of the 1 the dive was processed with)
- Reading a dive's netCDF file: a dive whose raw instrument data is on a dimension with an older name (e.g. the OCR504I and AA4831 on sg197, sg219, sg220, sg226 and sg249 missions from 2014-2021) failed to load at all - it now loads
- Section plots, vis profiles and vis dive plots, for missions with dives that don't surface (`$N_NOSURFACE`, or ice): those dives were blank, and the next dive that surfaced had their samples averaged into its down profile. Each dive's samples were picked between its GPS fixes, but a dive without a fix of its own repeats the last one (e.g. sg156 Ellett_Array_16b, 542 of 842 dives). Samples are now picked by their dive number. Nothing needs reprocessing. A whole-mission timeseries file written by older code doesn't have the dive numbers: its plots stay as they were, with a warning, until it is remade (`MakeMissionTimeSeries --force`)
- GPS pagers: a call whose GPS line gives no usable fix (e.g. sg262's under-ice nav fixes with a DDMM,HHMM time, which are marked invalid) sent no GPS pager at all, although the pager is how pilots know the glider called in. It now sends "No GPS fix available for this call". That message, sent for any call without a fix, now also carries the dive/call prefix in its subject and any recovery code or escape reason (it used to be a bare "GPS" subject, and a recovery wasn't flagged). The `commloggps` extensions also run for such a call, with the session's `gps_fix` None
- GPS positions that aren't GPS fixes (an HDOP 99 line, which carries the receiver's last position, or an acoustic, Iridium or post-processed position) are now named as such: the GPS pager text appends e.g. "(no fix - last position)" or "(acoustic fix)" (the `nmea` format is unchanged), KML surface placemarks say "Position at ... (acoustic fix)" with a "Fix type" row, and `SG_<id>_positions.txt` (MakePositions) marks them IsEstimate=1. The drift prediction ("drift" pagers) now uses GPS fixes only. The KML last-position placemark's "ViaSMS" row showed another position's value
- Path options (in `.conf` files and on the command line) can start with a placeholder: `${mission_dir}`, `${group_etc}`, `${basestation_dir}` or `${basestation_etc}` - e.g. `gliderdac_deployment_config = ${mission_dir}/sg123.yml`. Each expands to its option's final value; an unknown or unset placeholder is a usage error. See the header of sg000/sg000.conf

### Engineering / Internal Changes
- `[postnetcdf]` extensions can report other dives' netCDF files they rewrote: they append them to the `nc_files_created` list they're given. `MakeDiveProfiles.make_dive_profile` passes them back through its new `nc_files_updated` output list, and Base.py and Reprocess.py add them to the run's files, so those dives get the per-dive steps too: database, parquet, per-dive plots and dive extensions. Their `.nc.gz` copies are remade with the dive's. adcp's BaseADCP uses it to report the previous dive it redoes (`next_dive_gps` 2). Base.py's list of the run's netCDF files no longer repeats a dive the flight model regenerated
- `CommLog` parses rawrcv/rawrcvb's verdict lines (`OK`, `E0`, `E1`, `E2`) and run aborts: per session in `ConnectSession.raw_status` and `raw_aborts`, and each file's last verdict across the whole comm.log in `CommLog.raw_final_status`. That includes calls with no Disconnected line, which `sessions` leaves out. `file_expected_actual_nt` has a third field, `raw_status`, defaulting to None. A rawsend upload keeps its `Sending` size as the expected size, so a short upload shows.
- Email alerts and pagers: a mail server that refuses the connection or times out (e.g. the local MTA restarting during a server upgrade) is logged as one ERROR line with the subject, address, server and error, not a traceback. Other send failures still log the traceback.
- `install/lib_install.sh` `patch_pam_login`: run twice in the same second, it removed the first run's backup of `/etc/pam.d/login`; backups now have unique names. New testlong `test_pam_login.py` runs the PAM step on Ubuntu 22.04, 24.04 and 26.04
- Glider times are converted UTC-only: `calendar.timegm` instead of `time.mktime` (74 places), `time.gmtime` instead of `time.localtime`, tz-aware `datetime`s; log line times are UTC by the formatter (`BaseLog.log_formatter`), still reading "... UTC". ruff bans the local-time calls (`TID251`: `time.mktime`, `time.localtime`, `time.ctime`, `time.asctime`) and naive datetimes (`DTZ`); the few deliberate local times carry a `noqa`. The test suite runs under Australia/Adelaide (tests/conftest.py), so a local-time conversion fails a test instead of passing; `run_mission` no longer sets `TZ`
- `GPS.FixType` and `GPS.fix_type_from_hdop` (and `GPSFix.fix_type`) decode a GPS line's HDOP into the kind of fix it reports - GPS, no fix (99), post-processed (100), Iridium (9999), acoustic (>= 2000) or unknown - by the rule agreed for under-ice fixes. MakeDiveProfiles (which fixes count as GPS for DAC) and MakeKML (switching to the Iridium position on no fix) use it instead of testing the HDOP; their output is unchanged. `CommLog.ConnectSession.unusable_gps_line` keeps a counter line's GPS line that gave no usable fix
- `BaseNetCDF.create_nc_var` doesn't create a variable whose value doesn't fit its dimensions (one logged error); it used to leave it in the file with no data behind it. If an assignment fails for another reason, the variable holds missing values
- netCDF variable declarations are a validated pydantic model, `NcVarMeta`, instead of 4-element lists: `BaseNetCDF.nc_var_metadata` holds one per variable, and code reads its fields by name. Extensions and `.cnf` files can still hand over the 4-element list or tuple; one that isn't valid is a logged error naming the extension, variable and field, and only that variable is skipped. netCDF output is unchanged
- The netCDF metadata comment lines in sensor `.cnf` files are parsed as python literals (plus `nc_nan`, `nc_scalar` and `nc_sg_data_info`), no longer run with `eval()`. The shipped extensions declare their variables as `NcVarMeta`
- Sensor extension hooks (`.sensors` in Sensors/, group etc and the mission) are checked at load against the call each hook name always gets (`Sensors.hook_positional_args`): a hook that can't take it is logged and dropped (an `init_sensor`/`init_logger` drops the extension), instead of a TypeError deep in processing. Found by it: the `.cnf` logger handler `conf_file_process_data_files` (echo.cnf) didn't take the `calib_consts` Base.py passes, so a logdev `.cnf` logger's data file raised a TypeError - fixed
- Basestation extensions are checked before each call: a `main`, `init_extension` or `load_additional_arguments` that can't take the arguments its section passes (or a module with no `main`) is logged in one line and skipped, instead of a traceback on every call. The check is whether the call binds (`Utils.call_mismatch`), so extra parameters with defaults and `**kwargs` are fine
- Documentation site built with Zensical instead of MkDocs/Material (MkDocs is unmaintained; Material reaches end of life 2027-05-05): `mkdocs/gen_pages.py` now writes the pages into `docs_build/` before the build, replacing the mkdocs-gen-files plugin; `make doc` / `make doc-serve` run it, then `zensical build` / `serve`. The docs tools are a new `docs` extra; the unused MkDocs pins in `ctd_sampling` are gone
- New Docs workflow publishes the site to GitHub Pages on every push to master

## [3.0.9] - 2026-11-25

### Breaking / Upgrade Notes
- **Python 3.14 is now required** (`requires-python = ">=3.14,<3.15"`), along with major dependency updates: numpy 2.5, scipy 1.18, plotly 6.8, kaleido 1.3, xarray 2026.7, pydantic 2.13 (`ead188c`, `31a415e`)
- Chromium/Playwright are no longer runtime dependencies - thumbnails render without Chrome; Chromium is only needed for CI (`1fc0ee7`, `914b510`, `8b087be`)
- FlightModel's default plot engine is now plotly; the two plot-timeout options are deprecated (`914b510`)
- `BaseLogin.py` merged into `GliderEarlyGPS.py` (`e95698f`)
- A config-file value that won't convert (boolean, path) is now an error rather than being silently dropped (`9966030`); option definitions are checked for bad types and conflicts (`c5227fb`); `--mission_dir` must be an existing, readable directory (`02772d4`)
- `rawrcv` read timeout raised from 20 s to 40 s - rebuild/redeploy `rawxfer` to ride through ~30 s RUDICS gateway stalls (`97feda4`)

### User-Facing Changes

#### Data processing / calibration
- Malformed GPS date/times (e.g. under-ice `DDMM,HHMM` nav fixes) are marked invalid instead of guessed at; MakeDiveProfiles times such a fix from `$RAFOS_FIX` and marks it bad; CommLog drops it for that call (`548b654`)
- A `$GPS2` without magnetic variation takes `$GPS1`'s or `$GPS`'s, instead of failing the dive (`798de20`); a missing `$GPS` falls back correctly (`fda58d2`)
- FlightModel:
  - `hydro_model` converges in up to 100 iterations (was 61), fixing long runs of "Unable to determine vbdbias" (`037e35a`)
  - A dive earlier than every dive in the flight database starts from the defaults instead of stopping FlightModel for the rest of the mission (`0199f09`); fixed a crash on out-of-order dives (`a69cd4c`)
  - The flight database is rebuilt when `sg_calib_constants.m` assumptions change (`3a830be`)
  - Uses `velo_NNNN.mat` files (reshape bug) and fixed decimation without salinity QC (`ddf909f`)
- Truck sensor timeout counts/times now reach the netCDF for WETlabs and QSP2150 (`03044eb`) and RBR Tridente (`e5f442e`)
- Partial dives: interpolated and binned even when later depths are still NaN, kept consistent, and GSM surface drift guarded (`4d3b1b4`, `8362ae5`)
- `solve_flare_apogee_speed` no longer fails the dive on short flare/apogee intervals; fixed auxB pressure, `interp_gc_temperatures` and garbled GPS line handling (`71cec1f`, `d651513`)
- Interpolated depth/lat/lon are marked `QC_INTERPOLATED` in GliderDAC output (`40fd0d5`); GliderDAC templates are validated and later templates override earlier ones (`5f6b91a`, `8b96da7`)
- Non-numeric calibration constants are rejected where they're read; `mass` is checked (`ac48d88`); a `legato_sealevel` mismatch is flagged as critical in the selftest calib check (`4941da8`)
- `mission_title` falls back to `UNKNOWN` when missing from `sg_calib_constants.m` (`e45c1aa`)
- Damaged data is skipped with one logged error instead of a traceback: garbled scicon rows, cast headers and logger header times, data files and sensors with missing columns or header lines, malformed `.nlog` lines (`f152d37`, `4886185`, `bbbdfd4`, `1091b3f`, `d6b4f08`, `d3cded7`)
- NaN-safe energy estimates, endurance, magcal and `$GC` handling (`ebec012`, `d0c63e6`, `95247cd`, `1917788`, `390b922`, `133285b`, `18e283b`, `fcee1bc`)
- Legacy multi-valued log strings are split when reloading dive netCDFs (`474660a`); fixed an orphaned `_qc` variable when the glider did not dive (`661ec3c`)

#### Sensor / driver support
- **QSP2150 PAR** sensor extension: calibration-mode metadata (modes A-D), in-water `qsp_PAR`, a dedicated plot, and `tools/GetQSPConstants.py` to pull the constants from a selftest capture (`38c414a`)
- Truck-mounted **RBR Tridente** processed to netCDF (compressed names expanded) (`e5f442e`)
- Network profile files (`.npro_ct.dat`/`.npro_wl.dat`) handled and plotted, with a sanity checker for `.nlog` files to catch converter mismatches (`a9114f1`, `46be8c9`, `9c55012`)
- Ignored truck Legato columns are kept in the netCDF without errors (`6c1b48c`); SBE43 fixes (`c007a6b`)
- Magcal gained dive/climb phase-splitting switches and a copy button (`f059631`, `2f24667`)

#### Alerts / notifications
- Glider `$WARN` events are counted per dive and alert per kind only above a threshold (`GLIDER_TIMEOUT`, `FUEL_GAUGE_MISSED`, `CT_PARSE_ERRORS`, `TCM2MAT_ERROR`) instead of one alert line per event (`9c45497`)
- Sensor timeouts alert only above `--timeout_alert_threshold` (default 5) (`416f54e`)
- Passwords, webhook URLs and ntfy topics are redacted from logs; binary file content is kept out of logs and notifications (`7bf2bbc`, `f830f9a`, `47abe64`)
- Multi-line Slack/Mattermost output is fenced as a code block (`3519283`); `.mailer` gzip attachments, email format and pagers endpoint checks fixed (`4904e06`, `4e372a9`)

#### Configuration validation (pydantic)
- `pagers.yml` validated with errors at file:line, bad entries dropped (not the whole file), a `PAGERS_YML` alert, check commands and a `.pagers` converter (`babf890`, `b659571`, `baef652`, `dd8b1cc`)
- New validators/checkers for `divescience.yml`, `NODC.yml`, `sites.yaml`, `sections.yml` (extensions can check their own variables), `missions.yml`, `users.yml` and the whole-mission config (`WHOLE_MISSION_CONFIG` alert) (`803e322`, `a9c4c77`, `73c0fef`, `0ca8d3b`, `64a831d`, `5ba745a`, `0f9eebb`, `b43bcf2`, `a167437`)

#### Comms / runtime
- **BaseRunnerMulti**: one multi-tenant watcher replaces per-site BaseRunner processes, with a privileged exec helper, per-site cgroup CPU throttling, per-job memory limits/tracking, job completion tracking and systemd units (`e600ba8`, `ed24ad6`, `96366e3`, `06b07be`, `7ee76e8`, `b0f8fea`, and fixes)
- SSH/KML and AVISO cron jobs converted to systemd timers; multi-site SSH KML generation runs as each site's runner (`052428d`, `b6ea648`)
- The commit ID is read directly from `.git` and logged by GliderEarlyGPS (`c474525`)
- Plotting no longer holds the mission db write lock; locked sessions are retried (`98e7dee`, `f39880b`)
- A glider call without a GPS fix is a warning, not an error, and isn't retried (`e295cb4`, `bb7ae7b`); a `comm.log` with no sessions no longer crashes Base (`1496ba5`)
- Mission product file lists, backups and `gzip_netcdf` names fixed (`ac90d97`, `b0f67be`, `70bf881`); network ncdfs no longer added to the mission db (`0098718`)

#### Visualization (map/plots)
- Vis SST overlay switched to GHRSST MUR, SSH overlay to Copernicus Marine DUACS SLA (`6a955b2`, `eb41f83`)
- Thumbnail ribbon (collapsible, smaller thumbnails), mission menu pulldown, ESRI ocean basemap, map index tile, ship TTG and JSON ship markers, RAFOS piloting parameters, more robust next-call estimates (Jason Gobat: `83f2e90`, `e9ce098`, `6bf5b4d`, `dc1147e`, `a03542a`, `7098b99`, `7314cea`, and others)
- Selftest summarizer lists installed batch files and highlights auto-exec ones (`a116335`, `c5bcc58`)
- `--gliderdac_plot_dives` quick-check plots (`1f3fbd9`); WKB sampling tools and schedule plot (opt-in) (`ead188c`, `9f719d8`); hidden max depth trace on `mission_int_sensors` (`9144c78`); `reduced_ts` in priority plots (`8dab8a0`)
- Plots skip missing or degenerate data with one error instead of a traceback (`5725ec2`, `a05ed35`, `1785463`, `c640a7f`, `f0e17e1`); fixed the single-pack MissionEnergy fuel gauge trace (`2c8574b`)

#### Documentation
- Documentation site (mkdocs, Material): Readme, `docs/` guide and a per-module API reference (`make doc`) (`a0ab0fc`, `0dd8db5`)
- BaseRunnerMulti documentation and service files (`18d7b08`, `7ee76e8`)

### Engineering / Internal Changes
- Full type-checking pass with `ty`, fixing dozens of latent bugs it found (`c423819`, `b9a2495`, `4e5070e`, `33cf834`, `6c30229`, `5bac155`, and others)
- Test suite runs in parallel with pytest-xdist (~3.5x faster) (`dcecbfd`)
- `set_globals()` resets moved out of production `main()`s into the test harness - `run_mission()` resets module state before each run, so production no longer pays for it (`e22c76b`)
- Kaleido/Chrome server management removed; thumbnails via a custom webp/matplotlib path (`1fc0ee7`, `914b510`)
- Subprocess exit-status checks fixed (`6b5f7a4`); `BaseGZip.compress` Python 2 leftovers fixed (`fb9bcc0`)
- CI builds numcodecs with `-std=gnu17` on ubuntu-26.04 (`bf8a2e8`)
- Version bumped to 3.0.9 (`5d4765a`, `5c36ff3`)

## [3.0.8] - 2026-07-23

### User-Facing Changes

#### Data processing / calibration
- Added a `sg_calib_constants.m` validator (new `CalibConstCheck.py`), wired into the selftest HTML output as a new "sg_calib_constants.m validation" section; migrated the CTD-configuration cross-checks previously buried in `selftest.sh` into this checker, and expanded the `sg000/sg_calib_constants.m` reference file to document all known variables with improved formatting (`3b6d8c0`)
- Fixed a bug where, when reprocessing from an existing netCDF file, an edit to `sg_calib_constants.m` (or the `.log`/`.eng`/directives files) made in the same filesystem timestamp tick as the netCDF file could be silently ignored, because the reload check required a strictly-newer mtime (`9e92f1c`)
- Fixed a regression in parsing old-style `tcm2mat.cal` files where magnetometer calibration returned before constructing the pitch-dependent PQR correction, so the correction was never applied (`3b6d8c0`)
- Added optional pressure smoothing and auto-calibration parameters in `sg_calib_constants.m` to smooth noisy truck pressure readings and auto-correct sensor drift against a reference sensor (e.g. AD2CP); original unsmoothed data is preserved as `pressure_raw` (`c98379d`, `759a0c0`, `ab471c5`)
- `depth_raw` is now visible by default in output (`88aace4`)
- Added `sigma_t` as a migratable vector (`e53e664`)
- Added direct specification of output precision in `.eng` files (`16d25ef`)
- Fixed compass calibration output formatting (`1f7124b`)
- Fixed a bug in science file creation (`846cc9f`)
- Fixed minute formatting for `nc_ISO8601_date` (`02095ea`)
- Issue a clear error instead of a traceback when there are no valid depth points (`1892f14`)

#### Sensor / driver support
- Handle the new `legatoPollv4` driver (`76f2e03`)
- Handle the mission `coordinateSystem` variable in AD2CP `.mat` files (`23e6bc2`, `aa7d5fe`, `713114c`)
- Added compressed namespace support for serdev Tridente (`7ecd684`)
- Added new Suna columns; fixed Suna color/traces (`f2ddfc9`, `c4ba83d`)
- New extension to correct a slow SciCon clock, and to propagate SciCon eng file start/stop times to the netCDF (`4187c0b`, `88a773a`)
- New extension hook for handling sensor data issues during dive-profile load (`54cad00`)

#### CLI / workflow behavior
- `.ftps` support added (`2193ad7`)
- Removed the `--reprocess` and `--make_dive_profiles` options — dive-profile reprocessing is now always on, simplifying the CLI (`7200f04`, `ecb9193`)
- Removed `FullPath`/`FullPathTrailingSlash`; general CLI interface cleanup (`7d35f67`)
- Base now exits cleanly if it can't open/process `comm.log`, instead of failing obscurely (`c1314f2`)
- File backup moved to `GliderEarlyGPS`; default comm-session selection changed to "last comm session" rather than "last complete comm session" (`24df2f7`)
- Login now cleans up stray `upload_files` in place and reports errors for problem files (`aacfcdd`)
- Removed the data mask that filtered points before plotting, improving deck-dive and diagnostic plots (`eb2cdba`)
- Added timeouts around plot generation so a single bad plot can't hang a run (`38fcfd5`, `3978018`)

#### Visualization (map/plots)
- Added an option to generate FlightModelSystem plots as interactive plotly figures, in addition to the existing matplotlib output (`96c71b4`)
- Added help links across all plot files, plus plot-help cleanup (`d252982`, `ab929ce`)
- Timeline scrubber switched to a double-handled time slider; extended to glider tracks (`d573f93`, `297bcca`)
- Map app: glider icons/tails now show color info from notifications; active mission used as default when otherwise unspecified (`fab176b`)
- Improved toolbar aesthetics (`297bcca`)
- Added total bytes/dive, total seconds/dive, and total session seconds traces (`63ee2ce`)
- Various glider-track fixes (`3c66a99`)
- Fixed parquet-directory variable dumping and handling of stray files in that directory (`b18256e`, `e992cbb`)
- Corrected a channel name (`dad390a`)

#### Documentation
- New sensor integration guide, with formatting fixes for GitHub rendering (`0711f02`, `bff76d9`, notes on configurable plotting services `f324c30`, plus several markdown/link fixes)
- Added an example extension demonstrating plot generation (`a7a675c`)

### Engineering / Internal Changes

- **Large-scale `pathlib` migration**: replaced string/`os.path`-based path handling across the codebase (`MoveData`, `netcdf_filename`, config, `base_log`, `mission_dir`, and many call sites) — roughly 20+ commits from May through June
- **Typing pass**: added type coverage across extensions and core modules, removed the `mypy` toolchain in favor of `ruff`'s type checking, multiple rounds of type fixes (`bda4151`, `4872738`, `a8c1f2f`, `dc0e5f8`, `b7d85d5`, `c143ca5`, etc.)
- Updated `ruff` version and did a full type-annotation pass; removed the blanket `unresolved-attribute` ignore rule, handling `BaseOptions` as a special case (`9f75a7f`, `79799b3`, `7b8d5fa`)
- Added substantial new test coverage, including CLI interface tests, pressure-smoothing test cases, Legato selftest variants, the new calib-constants checker, FlightModel plotly plots, and a system-dependencies check (`7d35f67`, `759a0c0`, `96c71b4`, `3b6d8c0`)
- CI pipeline, `Dockerfile`, and `Readme.md` updated to install `tcsh`, `bc`, and `dos2unix` — runtime dependencies of `selftest.sh` that were previously undocumented and missing from a minimal install (`3b6d8c0`)
- Removed a completed dev-plan doc (`0a726bc`)
- Removed `notify_vis` from `BaseRunner`; added an option to suppress vis notifications to support unit tests (`ffb8089`, `3ec07f3`)
- Backup naming fix for files with existing extensions (`2d229f9`)
- Misc. cleanup: removed unused arguments, unneeded pathlib constructors, debug logging, symlink resolution fix (`.absolute` → `.resolve`) (`e35647a`, `975eb82`, `d5b19c7`, `9d464ef`, `339a1f0`)
- `.gitignore` tightened to local-only directories; updated sample `.conf` file (`4114b21`, `1552aae`, `f893824`)
- Documentation build added (`e4f0290`)
- Version bumped to 3.0.8 (`d8aa29b`, `bea719f`, `96be24b`)

## [3.0.7] and earlier

See git history prior to this file's introduction.
