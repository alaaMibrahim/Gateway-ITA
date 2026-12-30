# Gateway testing

`client-tester.py` implements the 24 cases in `TestCases.docx` as pytest tests.
The cases exercise the TCP gateway protocol and binary data, then check the
backend API and frontend behavior. They assert the expected behavior; they do
not modify the simulator or application when a case fails.

## Test case map

| Case | Pytest function | What it checks |
| --- | --- | --- |
| TC-01 | `test_tc_01_gateway_connection_is_established` | Opens a TCP connection to the configured gateway and verifies that the socket is live and connected to the expected port. |
| TC-02 | `test_tc_02_commands_require_carriage_return` | Confirms an unterminated `ID?` gets no reply, then verifies a new, `\r`-terminated `ID?` gets a valid response. |
| TC-03 | `test_tc_03_text_replies_end_with_carriage_return` | Sends each documented text command and checks its response is ASCII, ends with `\r`, and has no line feed. |
| TC-04 | `test_tc_04_joined_and_rapid_commands_preserve_order` | Sends semicolon-joined settings and rapid commands; verifies every reply arrives in command order. |
| TC-05 | `test_tc_05_device_identification_is_ascii` | Checks that `ID?` returns a non-empty ASCII identification line terminated with `\r`. |
| TC-06 | `test_tc_06_valid_channels_survive_required_load` | Performs 21 acquisitions: six each on channels 1–3 and three on channel 4; checks the binary header channel each time. |
| TC-07 | `test_tc_07_out_of_range_channels_do_not_corrupt_selection` | Sends `CH 0` and `CH 5`; verifies the device remains responsive and reports a valid selected channel. |
| TC-08 | `test_tc_08_gain_random_values_and_boundaries_are_safe` | Sends ten deterministic random gains from 1–100 and boundary values 0 and 101; checks acceptance/error replies and continued responsiveness. |
| TC-09 | `test_tc_09_signal_settings_match_binary_payload` | Tests typical and constrained-random `SP`, `SR`, and `TL` settings; verifies the acquired binary frame length matches `16 + TL × 4`. |
| TC-10 | `test_tc_10_filters_leave_acquisition_operational` | Sends `HF` and `BF`, then performs an acquisition and checks the resulting block. |
| TC-11 | `test_tc_11_command_during_acquisition_is_serialized_safely` | Queues `ID?` immediately after `AQ`; checks ordered replies and confirms a complete block can still be read. |
| TC-12 | `test_tc_12_process_values_are_in_expected_range` | Reads ten `AP?` values and checks each is numeric, finite, and in the documented 0–3 range. |
| TC-13 | `test_tc_13_binary_block_has_exact_framing` | Collects `BD?` bytes until 250 ms of silence; checks the exact frame length and trace-length header without a text reply. |
| TC-14 | `test_tc_14_binary_receiver_handles_more_than_300ms_pause` | Uses a local TCP peer that pauses 350 ms mid-frame; verifies the exact frame is received without truncation. This isolated client-receive check does not require the gateway fixture. |
| TC-15 | `test_tc_15_header_status_range_and_channel_are_valid` | Acquires data on channels 1–4 and validates status, range, and selected-channel header bytes. |
| TC-16 | `test_tc_16_header_trace_length_and_speed_are_correct` | Checks the requested trace length and verifies running speed is finite, positive, and within 5% of 1500 RPM. |
| TC-17 | `test_tc_17_int32_samples_decode_to_finite_g_values` | Decodes big-endian signed 32-bit samples using the documented ADC and sensitivity formula; checks finite values within ±100 g. |
| TC-18 | `test_tc_18_mean_rms_are_plausible_across_channels_and_rounds` | Takes 21 readings across channels 1–3; checks mean bias, nonzero/plausible RMS, and per-channel RMS stability. |
| TC-19 | `test_tc_19_fft_peak_tracks_running_speed` | Computes a radix-2 FFT on a zero-mean trace and checks its dominant non-DC bin is within one bin of RPM/60. |
| TC-20 | `test_tc_20_samples_are_not_stuck_or_dead` | Takes four blocks per channel 1–3; rejects all-zero blocks, identical repeated blocks, and sample flatlines of 64 or more. |
| TC-21 | `test_tc_21_channels_are_isolated_and_repeatable_under_load` | Takes 24 blocks across channels 1–4; checks headers, distinct buffers, channel RMS consistency, and acquisition duration. |
| TC-22 | `test_tc_22_backend_api_contract_and_unreachable_gateway` | Checks backend health, a successful channel read, and a 404 response. Starts a temporary backend pointed at an unused gateway port and verifies a 502 error does not crash it. |
| TC-23 | `test_tc_23_backend_data_matches_raw_gateway_read` | Compares a direct channel-2 acquisition with backend JSON for channel, header, RPM, mean, RMS, sample rate, and waveform shape. |
| TC-24 | `test_tc_24_frontend_ui_structure_and_script_integrity` | Checks required UI elements and script syntax, runs the frontend script in a Node.js DOM/canvas mock to exercise rendering, auto-refresh, and error/recovery states, then checks a live API read. It does not launch a real browser or inspect browser DevTools. |

## Run the tests

Requirements: Python with `pytest`, Node.js, the gateway simulator, and the
mini-app backend. Start the simulator and backend in separate terminals, then
run the tests from the repository root:

```powershell
# Terminal 1: disable the simulator's optional injected bugs for a baseline run
$env:BUGS = "none"
node .\mini-gateway-sim.js

# Terminal 2
node .\mini-app\backend\server.js

# Terminal 3
python .\client-tester.py
```

The backend defaults to `http://127.0.0.1:3100` and connects to the gateway on
`127.0.0.1:8020`. The test runner supports these overrides:

| Environment variable | Default | Purpose |
| --- | --- | --- |
| `GW_HOST` | `127.0.0.1` | Gateway host used by the direct TCP tests. |
| `GW_PORT` | `8020` | Gateway TCP port used by the direct tests. |
| `API_HOST` | `127.0.0.1` | Backend host used by HTTP tests. |
| `API_PORT` | `3100` | Backend HTTP port used by HTTP tests. |
| `NODE` | `node` | Node.js executable used by the backend and frontend checks. |

Useful pytest options can be passed through the script:

```powershell
python .\client-tester.py --collect-only -q
python .\client-tester.py -q -k tc_19
```

## Reading failures

The simulator defaults to `BUGS=all`, which intentionally injects faults; tests
are expected to report those violations. `BUGS=none` disables those injections
but does not change the simulator's normal behavior. In particular, its current
`AP?` values are around 4, while TC-12 expects the 0–3 range from the test-case
document, so TC-12 can still fail with fault injection disabled. A failure is
the assertion that identifies the observed behavior; this test suite does not
silently convert it to a pass.

The tests use shared helpers in `client-tester.py`: `configure` applies channel
and acquisition settings, `acquire_block` runs `AQ`/`BD?`, `receive_exact` and
`receive_until_idle` collect binary data, and `decode_header`,
`decode_samples`, and `signal_stats` validate and analyze it.
