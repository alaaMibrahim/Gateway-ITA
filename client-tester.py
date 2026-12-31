"""Integration tests for the Gateway exercise.

The instructions in this module docstring apply to the suite as a whole.
Start mini-gateway-sim.js and mini-app/backend/server.js before running.
Node.js must be available as `node` (or set NODE to its executable path):
    python client-tester.py

GW_HOST, GW_PORT, API_HOST, and API_PORT can override the default endpoints.
"""

# TC-20 and TC-21 use SHA-256 digests to identify unchanged sample buffers.
import hashlib
# TC-24 parses HTML tags and attributes to find the frontend's required UI IDs.
import html.parser
# TC-22 and TC-24 decode HTTP JSON bodies returned by the backend API.
import json
# TC-12, TC-16 through TC-19, and TC-23 validate finite numbers and signal data.
import math
# TC-22 copies the environment before launching its isolated backend process.
import os
# TC-08 and TC-09 make their constrained-random inputs repeatable between runs.
import random
# TC-01 through TC-21 open TCP connections and read the gateway's wire protocol.
import socket
# TC-14 creates a known binary header; TC-16 and TC-17 decode binary fields.
import struct
# TC-22 and TC-24 invoke Node.js for backend/frontend checks.
import subprocess
# The main guard forwards command-line options such as pytest selectors.
import sys
# TC-14 runs a local delayed sender in a separate thread.
import threading
# Deadlines, pause measurements, and acquisition duration checks use monotonic time.
import time
# HTTP 4xx/5xx responses are returned as response objects by this helper.
import urllib.error
# TC-22 through TC-24 send HTTP requests to the mini-app backend.
import urllib.request
# ROOT makes paths to the backend and frontend independent of the launch directory.
from pathlib import Path

# Pytest supplies test discovery, fixtures, assertions, approximation helpers, and CLI.
import pytest


# Resolve repository paths relative to this test file (used in TC-22 and TC-24).
ROOT = Path(__file__).resolve().parent
# TC-01 through TC-21 and TC-22/24 use this configurable TCP host.
GATEWAY_HOST = os.environ.get("GW_HOST", "127.0.0.1")
# TC-01 through TC-21 and TC-22/24 use this configurable TCP port.
GATEWAY_PORT = int(os.environ.get("GW_PORT", "8020"))
# TC-22 through TC-24 use this configurable HTTP API host.
API_HOST = os.environ.get("API_HOST", "127.0.0.1")
# TC-22 through TC-24 use this configurable HTTP API port.
API_PORT = int(os.environ.get("API_PORT", "3100"))
# TC-22 starts a temporary backend and TC-24 runs a JavaScript DOM mock with Node.
NODE_EXECUTABLE = os.environ.get("NODE", "node")
# TC-17 applies the gateway's signed ADC full-scale count in its volts-to-g formula.
ADC_MAX = 8388607
# TC-17 uses the documented ten-volt ADC reference when converting samples.
ADC_REF_V = 10.0
# TC-17 uses 0.1 volts per g (100 mV/g) to convert counts into acceleration.
SENSITIVITY_V_PER_G = 0.1
# TC-16 and TC-19 use 1500 RPM as the documented nominal running speed.
NOMINAL_RPM = 1500.0


# TC-01 and every live gateway case share this primitive for opening a bounded TCP socket.
def connect_to_gateway(host=GATEWAY_HOST, port=GATEWAY_PORT, timeout=5):
    """Open a TCP connection to the gateway."""
    # Create and connect an IPv4/IPv6 socket while bounding connection establishment.
    client = socket.create_connection((host, port), timeout=timeout)
    # Also bound later reads and writes unless a helper temporarily adjusts the timeout.
    client.settimeout(timeout)
    # Return the connected socket so the test or fixture controls its lifetime.
    return client


# Most cases need a live D.U.T.; TC-14 is the intentional exception.
@pytest.fixture
def gateway():
    # Turn connection setup failures into a clear pytest setup failure.
    try:
        # Connect using GW_HOST and GW_PORT, which can be overridden by environment.
        client = connect_to_gateway()
    except OSError as error:
        # Fail explicitly instead of allowing a later socket operation to obscure the cause.
        pytest.fail(
            f"Could not connect to gateway at {GATEWAY_HOST}:{GATEWAY_PORT}: {error}"
        )
    # Yield the socket to the case, then always close it even after an assertion failure.
    try:
        yield client
    finally:
        # Close the per-test connection so one case cannot retain protocol state for another.
        client.close()


# TC-02 through TC-13 and TC-15 through TC-21 use this to send CR-terminated ASCII.
def send_command(client, command):
    # Encode protocol commands as ASCII and append the required carriage return byte.
    client.sendall(command.encode("ascii") + b"\r")


# TC-02 through TC-13 and TC-15 through TC-21 use this to read one CR-ended text reply.
def read_line(client, timeout=2.0):
    # Save the caller's timeout so changing it for one read does not leak to later reads.
    old_timeout = client.gettimeout()
    # Apply the requested response deadline for this line only.
    client.settimeout(timeout)
    # Accumulate bytes until the protocol's CR terminator arrives.
    response = bytearray()
    try:
        # Read one byte at a time so binary or following text bytes are not over-consumed.
        while not response.endswith(b"\r"):
            # A zero-length read means the peer closed before completing its reply.
            chunk = client.recv(1)
            if not chunk:
                raise ConnectionError("Gateway closed the connection before a reply")
            # Retain this byte, including the final CR, in the returned response.
            response.extend(chunk)
    finally:
        # Restore the previous timeout whether the read succeeded or raised an exception.
        client.settimeout(old_timeout)
    # Expose immutable bytes so callers can compare exact wire-format responses.
    return bytes(response)


# TC-02 and TC-07 allow silence as one valid outcome for commands under examination.
def try_read_line(client, timeout=0.25):
    # Reuse the normal CR-terminated reader with the test's shorter silence interval.
    try:
        return read_line(client, timeout)
    # A quiet peer is represented as None; other transport failures still propagate.
    except socket.timeout:
        return None


# TC-06, TC-08 through TC-10, TC-15, and TC-18 through TC-21 assert successful settings.
def expect_ok(client, command):
    # Transmit the setting or action using the protocol's required CR ending.
    send_command(client, command)
    # Wait for the corresponding text response before issuing another command.
    response = read_line(client)
    # Require the exact successful acknowledgement and show the command on failure.
    assert response == f"OK:{command}\r", f"{command!r} returned {response!r}"


# TC-06, TC-09 through TC-11, and TC-13 through TC-21 use this common setup sequence.
def configure(client, channel=1, sample_rate=20480, trace_length=4096):
    # Apply each setting separately so every expected OK response is consumed in order.
    for command in (
        # Select the channel whose subsequent BD? header and samples will be checked.
        f"CH {channel}",
        # Use unity gain so physical-signal checks are based on the configured scale.
        "GA 1",
        # Select the documented normal signal path.
        "SP 0",
        # Set the sampling frequency used by trace acquisition and frequency analysis.
        f"SR {sample_rate}",
        # Set the number of samples; each sample occupies four payload bytes.
        f"TL {trace_length}",
    ):
        # Fail immediately if any setting is rejected or has a malformed response.
        expect_ok(client, command)


# TC-06 and TC-09 through TC-11, TC-15 through TC-21, and TC-23 read size-known frames.
def receive_exact(client, length, timeout=5.0):
    """Read an entire binary frame under one total deadline, regardless of chunk gaps."""
    # Use a monotonic clock so wall-clock corrections cannot extend or shorten the limit.
    deadline = time.monotonic() + timeout
    # Accumulate payload chunks until the requested number of bytes is complete.
    output = bytearray()
    # Continue reading only while the frame has missing bytes.
    while len(output) < length:
        # Recompute the remaining total budget before every potentially blocking recv.
        remaining = deadline - time.monotonic()
        # Raise explicitly instead of returning a truncated binary frame.
        if remaining <= 0:
            raise TimeoutError(f"Received {len(output)} of {length} expected bytes")
        # Bound this recv by the total deadline, even when chunks arrive slowly.
        client.settimeout(remaining)
        # Ask only for the remaining frame bytes, never bytes from a following response.
        chunk = client.recv(length - len(output))
        # Treat an early peer close as an incomplete frame, not as success.
        if not chunk:
            raise ConnectionError(
                f"Gateway closed after {len(output)} of {length} binary bytes"
            )
        # Append this chunk and repeat until the exact requested length is reached.
        output.extend(chunk)
    # Return an immutable frame after all expected bytes have arrived.
    return bytes(output)


# TC-13 follows the documented 250 ms quiet-period framing rule for a BD? response.
def receive_until_idle(client, idle_timeout=0.25, total_timeout=5.0):
    """Collect a binary reply through a short quiet period, with an absolute limit."""
    # Keep an absolute deadline as protection from a stream that never becomes idle.
    deadline = time.monotonic() + total_timeout
    # Store every binary chunk observed before the quiet period or absolute limit.
    output = bytearray()
    # Read repeatedly until silence indicates the frame is complete.
    while True:
        # Calculate remaining total time on each iteration.
        remaining = deadline - time.monotonic()
        # Report a timeout instead of silently accepting a stream that never ends.
        if remaining <= 0:
            raise TimeoutError("Binary reply did not complete before the total timeout")
        # Use the shorter of the requested idle window and remaining absolute budget.
        client.settimeout(min(idle_timeout, remaining))
        try:
            # Binary framing is based on a quiet period, so read all currently available data.
            chunk = client.recv(65536)
        # A socket timeout after data collection is the specified end-of-frame signal.
        except socket.timeout:
            return bytes(output)
        # A closed connection is a transport error, not a clean idle boundary.
        if not chunk:
            raise ConnectionError("Gateway closed while sending a binary reply")
        # Keep the whole chunk and wait for more or for the next idle timeout.
        output.extend(chunk)


# TC-06 and TC-09 through TC-11, TC-15 through TC-21, and TC-23 acquire reusable frames.
def acquire_block(
    client, channel=1, sample_rate=20480, trace_length=4096, timeout=5.0
):
    # Set all device values first so the following AQ and BD? use the requested frame size.
    configure(client, channel, sample_rate, trace_length)
    # Trigger acquisition and consume its text acknowledgement before binary mode.
    expect_ok(client, "AQ")
    # Request a binary block; unlike text commands, BD? has no CR-delimited text reply.
    send_command(client, "BD?")
    # Read precisely the 16-byte header plus four bytes for each requested sample.
    return receive_exact(client, 16 + trace_length * 4, timeout)


# TC-06 and TC-09 through TC-21 parse header fields; TC-23 also compares them to JSON.
def decode_header(block):
    # Reject data too short to contain the documented 16-byte BD? header.
    assert len(block) >= 16, f"Binary block too short: {len(block)} bytes"
    # Return named fields, indexing bytes at the offsets specified in TestCases.docx.
    return {
        # Byte 3 is the unsigned device/status code.
        "status": block[3],
        # Byte 4 is the unsigned input range code.
        "range": block[4],
        # Byte 6 identifies the channel that produced this block.
        "channel": block[6],
        # Bytes 8 to 11 encode the sample count as unsigned big-endian uint32.
        "trace_length": struct.unpack_from(">I", block, 8)[0],
        # Bytes 12 to 15 encode running speed as big-endian IEEE-754 float32 RPM.
        "rpm": struct.unpack_from(">f", block, 12)[0],
    }


# TC-17 through TC-20 and TC-23 convert the signed binary samples to acceleration.
def decode_samples(block, count=None):
    # Read the header so the default decode count matches the frame's advertised length.
    header = decode_header(block)
    # Permit focused callers to request a prefix, otherwise decode every advertised sample.
    count = header["trace_length"] if count is None else count
    # Decode each four-byte big-endian signed integer and apply the documented g formula.
    return [
        # Interpret one int32, scale ADC counts by the 10 V reference, then divide by
        # ADC full scale and volts-per-g sensitivity to obtain acceleration in g.
        struct.unpack_from(">i", block, 16 + 4 * index)[0]
        * ADC_REF_V
        / (ADC_MAX * SENSITIVITY_V_PER_G)
        # Stop exactly at the selected count so only sample payload bytes are decoded.
        for index in range(count)
    ]


# TC-18 and TC-23 use common statistics to compare physical traces with API output.
def signal_stats(values):
    # Arithmetic mean detects a DC bias in the measured acceleration.
    mean = sum(values) / len(values)
    # Root-mean-square captures overall signal magnitude without cancelling polarity.
    rms = math.sqrt(sum(value * value for value in values) / len(values))
    # Return both metrics in the order expected by the call sites.
    return mean, rms


# TC-19 uses this standard-library FFT rather than requiring NumPy as a dependency.
def dominant_frequency(values, sample_rate):
    """Return the largest non-DC radix-2 FFT bin in Hz."""
    # The number of input samples determines FFT size and frequency-bin spacing.
    size = len(values)
    # Iterative radix-2 FFT requires at least two samples and a power-of-two length.
    assert size > 1 and size & (size - 1) == 0, "FFT length must be a power of two"
    # Remove the DC component so it cannot be selected as the dominant frequency.
    mean = sum(values) / size
    # Convert samples to complex values, initializing each imaginary part to zero.
    transformed = [complex(value - mean, 0.0) for value in values]

    # This index is updated to perform the FFT's in-place bit-reversal permutation.
    j = 0
    # Visit every element except index zero, whose reversed position is also zero.
    for i in range(1, size):
        # Start with the highest bit that can occur in an index of this FFT length.
        bit = size >> 1
        # Carry across set bits to compute the next bit-reversed index.
        while j & bit:
            # Clear the current set bit before carrying into a more significant bit.
            j ^= bit
            # Move the bit mask one position toward the most significant bit.
            bit >>= 1
        # Set the first bit that can be toggled to reach the next reversed index.
        j ^= bit
        # Swap once per pair so each sample moves to its bit-reversed location.
        if i < j:
            transformed[i], transformed[j] = transformed[j], transformed[i]

    # Begin the FFT butterfly passes with the smallest two-element groups.
    length = 2
    # Double the group size after each pass until the full trace is transformed.
    while length <= size:
        # Compute the negative rotation angle for this group size.
        angle = -2.0 * math.pi / length
        # Build the complex rotation root used by all butterflies in each group.
        root = complex(math.cos(angle), math.sin(angle))
        # Process non-overlapping groups of the current transform length.
        for start in range(0, size, length):
            # Each group's first butterfly uses a rotation factor of one.
            factor = 1.0 + 0.0j
            # Each butterfly combines one value from each half of its group.
            half = length // 2
            # Process every pair of values within the current group.
            for offset in range(half):
                # Read the even-side value before overwriting either destination.
                even = transformed[start + offset]
                # Rotate the odd-side value by the current Fourier factor.
                odd = transformed[start + offset + half] * factor
                # Store the sum at the even-side index.
                transformed[start + offset] = even + odd
                # Store the difference at the matching odd-side index.
                transformed[start + offset + half] = even - odd
                # Advance to the next complex rotation for the following butterfly.
                factor *= root
        # The next FFT pass combines twice as many samples per group.
        length *= 2

    # Ignore bin zero (DC) and bins at or above Nyquist; select the largest magnitude.
    peak_bin = max(range(1, size // 2), key=lambda index: abs(transformed[index]))
    # Convert the winning bin index to hertz using the configured sample rate.
    return peak_bin * sample_rate / size


# TC-22 through TC-24 share this helper for JSON success and HTTPError responses.
def http_json(url, timeout=8):
    try:
        # Make the request with a finite timeout so unreachable services fail promptly.
        response = urllib.request.urlopen(url, timeout=timeout)
    # urllib raises HTTPError for non-2xx statuses; retain it to inspect status and body.
    except urllib.error.HTTPError as error:
        response = error
    # Close both normal and HTTP-error responses after reading their content.
    with response:
        # Read the complete response body before decoding its JSON payload.
        body = response.read()
        # Return the HTTP status alongside the decoded object for explicit assertions.
        return response.status, json.loads(body.decode("utf-8"))


# TC-22 binds temporary services to an operating-system-assigned free local port.
def free_port():
    # Let the OS choose a currently available port on loopback.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        # Binding to port zero asks the OS to select the port.
        listener.bind(("127.0.0.1", 0))
        # Return that selected port; the temporary socket closes on leaving the block.
        return listener.getsockname()[1]


# TC-24 uses this HTMLParser subclass to collect all declared element IDs.
class PageIds(html.parser.HTMLParser):
    # Initialize the standard parser and start an empty set for unique IDs.
    def __init__(self):
        # Preserve HTMLParser's own initialization before accepting document text.
        super().__init__()
        # A set prevents duplicate ID attributes from inflating the result.
        self.ids = set()

    # The parser calls this once for each opening element tag in the frontend markup.
    def handle_starttag(self, _tag, attrs):
        # Inspect the attributes because the frontend's required contract is its element IDs.
        for name, value in attrs:
            # Keep only ID attributes; other attributes do not affect lookup by JavaScript.
            if name == "id":
                # Record the ID so TC-24 can assert all controls and canvases are present.
                self.ids.add(value)


# TC-01: confirm a live TCP connection is established at the configured gateway port.
def test_tc_01_gateway_connection_is_established(gateway):
    # A nonnegative descriptor proves the fixture yielded an open socket.
    assert gateway.fileno() >= 0
    # The remote port must match GW_PORT; DNS aliases may resolve to a different host string.
    assert gateway.getpeername()[1] == GATEWAY_PORT


# TC-02: compare a command without CR against a valid CR-terminated command.
def test_tc_02_commands_require_carriage_return(gateway):
    # Use a separate socket so the unterminated bytes cannot prefix the valid command.
    with connect_to_gateway() as no_terminator:
        # Send an ID? command without the protocol delimiter.
        no_terminator.sendall(b"ID?")
        # It must remain unanswered during the bounded observation window.
        assert try_read_line(no_terminator, 0.3) is None

    # Send the same query on the fixture socket, this time with CR.
    send_command(gateway, "ID?")
    # Read the response and require both a valid ID prefix and CR ending.
    reply = read_line(gateway)
    assert reply.startswith(b"ID=") and reply.endswith(b"\r")


# TC-03: verify each documented text command has a clean CR-terminated ASCII response.
def test_tc_03_text_replies_end_with_carriage_return(gateway):
    # Include the text commands listed in the protocol case, excluding binary BD?.
    commands = (
        "ID?",
        "CH 1",
        "GA 1",
        "SP 0",
        "SR 20480",
        "TL 4096",
        "HF",
        "BF",
        "AQ",
        "AP?",
    )
    # Send each command only after the previous reply has been consumed.
    for command in commands:
        # Transmit the command with its required CR delimiter.
        send_command(gateway, command)
        # Capture exactly one response line without consuming subsequent bytes.
        reply = read_line(gateway)
        # Require the protocol's CR terminator.
        assert reply.endswith(b"\r")
        # A line feed would violate the documented wire framing.
        assert b"\n" not in reply
        # Every response byte before CR must be valid ASCII.
        assert reply[:-1].isascii()


# TC-04: verify semicolon-separated settings and rapid CR-separated commands stay ordered.
def test_tc_04_joined_and_rapid_commands_preserve_order(gateway):
    # Send five commands in one protocol line, relying on semicolons between commands.
    gateway.sendall(b"CH 1; GA 1; SP 0; SR 20480; TL 4096\r")
    # Require one successful response for every setting, in the order received.
    assert [read_line(gateway) for _ in range(5)] == [b"OK\r"] * 5
    # Immediately queue identification, channel selection, and another identification.
    gateway.sendall(b"ID?\rCH 3\rID?\r")
    # The first response must correspond to the first ID? command.
    first = read_line(gateway)
    assert first.startswith(b"ID=") and first.endswith(b"\r")
    # The middle response must acknowledge CH 3 before the final identification.
    assert read_line(gateway) == b"OK\r"
    # The final reply must belong to the second ID? command.
    second = read_line(gateway)
    assert second.startswith(b"ID=") and second.endswith(b"\r")


# TC-05: validate that device identification is a nonempty ASCII protocol line.
def test_tc_05_device_identification_is_ascii(gateway):
    # Issue the identification query with the standard command helper.
    send_command(gateway, "ID?")
    # Read its complete CR-terminated response.
    reply = read_line(gateway)
    # Ensure the response identifies itself using the documented ID= prefix.
    assert reply.startswith(b"ID=")
    # Ensure a complete response line was sent.
    assert reply.endswith(b"\r")
    # Ensure its content can be represented as ASCII.
    assert reply[:-1].isascii()
    # Exclude an empty identifier consisting of only the prefix.
    assert len(reply) > 4


# TC-06: apply the documented multi-channel acquisition counts and verify every header.
def test_tc_06_valid_channels_survive_required_load(gateway):
    # Establish a small payload to keep the 21-round channel-load test efficient.
    configure(gateway, trace_length=128)
    # Track observed acquisitions independently for each supported channel.
    counts = {channel: 0 for channel in range(1, 5)}
    # Schedule six rounds on each of channels 1 through 3 and three on channel 4.
    rounds = [1, 2, 3] * 6 + [4, 4, 4]
    # Acquire one block for every scheduled channel without reconnecting.
    for channel in rounds:
        # Update the selected channel and keep the block short for this load case.
        configure(gateway, channel, trace_length=128)
        # Start acquisition and consume its text acknowledgement.
        expect_ok(gateway, "AQ")
        # Request the binary data block after acquisition is complete.
        send_command(gateway, "BD?")
        # Read the expected header and all 128 four-byte samples.
        block = receive_exact(gateway, 16 + 128 * 4)
        # Confirm the header reports the requested channel, not another channel's data.
        assert decode_header(block)["channel"] == channel
        # Count this successfully received and validated channel round.
        counts[channel] += 1
    # Confirm the total acquisition load meets the document's 20-plus-round requirement.
    assert len(rounds) >= 20
    # Confirm each of channels 1, 2, and 3 was exercised at least four times.
    assert all(counts[channel] >= 4 for channel in (1, 2, 3))
    # Confirm channel 4 received precisely the three documented rounds.
    assert counts[4] == 3


# Each TC label below ties its executable assertions to TestCases.docx.
# TC-07: verify invalid channel choices are rejected or leave a valid channel selected.
def test_tc_07_out_of_range_channels_do_not_corrupt_selection(gateway):
    # Exercise both values immediately below and above the supported 1 through 4 range.
    for invalid in (0, 5):
        # Send an invalid channel request directly so the test can tolerate rejection silence.
        send_command(gateway, f"CH {invalid}")
        # A reply may be omitted by a graceful implementation; a returned reply is checked.
        reply = try_read_line(gateway)
        # Permit either an explicit error or an explicit successful response from a device
        # that handles the command without failing; the selected channel is checked next.
        if reply is not None:
            assert reply.startswith((b"ERR=", b"OK\r"))
        # Query the device's actual selection after the invalid request.
        send_command(gateway, "CH?")
        selected = read_line(gateway)
        # Require a channel query response rather than a hang or connection failure.
        assert selected.startswith(b"CH:")
        # Do not allow the out-of-range value to become the active channel.
        assert int(selected[3:-1]) in range(1, 5), (
            f"Invalid CH {invalid} left the device on {selected!r}"
        )
    # Restore a known channel after both boundary probes.
    expect_ok(gateway, "CH 1")
    # Verify the gateway is still responsive after handling the invalid commands.
    send_command(gateway, "ID?")
    assert read_line(gateway).startswith(b"ID=")


# TC-08: test ten seeded valid gain values and both documented boundary violations.
def test_tc_08_gain_random_values_and_boundaries_are_safe(gateway):
    # A fixed seed makes all ten generated values reproducible across test runs.
    rng = random.Random(8020)
    # Generate and accept ten integer gains inside the documented inclusive range.
    for gain in [rng.randint(1, 100) for _ in range(10)]:
        expect_ok(gateway, f"GA {gain}")
    # Exercise zero and the first value above the supported range.
    for gain in (0, 101):
        # Send the boundary setting and capture its immediate response.
        send_command(gateway, f"GA {gain}")
        reply = read_line(gateway)
        # The device may explicitly reject it or safely acknowledge without corrupting state.
        assert reply == b"OK\r" or reply.startswith(b"ERR=")
        # Follow with a known query to ensure the boundary did not break command handling.
        send_command(gateway, "ID?")
        assert read_line(gateway).startswith(b"ID=")


# TC-09: set typical and seeded-random SP/SR/TL combinations and validate frame sizing.
def test_tc_09_signal_settings_match_binary_payload(gateway):
    # Seed constrained random selections so failures are repeatable.
    rng = random.Random(20480)
    # Include the specified common settings followed by two valid randomized combinations.
    settings = [
        # Explicit typical operating values from the test-case document.
        (0, 20480, 4096),
        # Randomize SP, SR, and TL only from the deliberately bounded test domains.
        (rng.randint(0, 3), rng.choice((8000, 16000, 20480, 25600)),
         rng.choice((512, 1024, 2048, 4096))),
        # Add a second randomized combination to exercise more than one selected value.
        (rng.randint(0, 3), rng.choice((8000, 16000, 20480, 25600)),
         rng.choice((512, 1024, 2048, 4096))),
    ]
    # Apply and acquire each configuration on the same connection.
    for signal_path, sample_rate, trace_length in settings:
        # Set the chosen signal path and require an OK reply.
        expect_ok(gateway, f"SP {signal_path}")
        # Set the selected sampling frequency and require an OK reply.
        expect_ok(gateway, f"SR {sample_rate}")
        # Set the selected sample count and require an OK reply.
        expect_ok(gateway, f"TL {trace_length}")
        # Start acquisition and consume its acknowledgement.
        expect_ok(gateway, "AQ")
        # Request the binary frame for the configured trace.
        send_command(gateway, "BD?")
        # Read exactly the configured number of four-byte samples after the 16-byte header.
        block = receive_exact(gateway, 16 + trace_length * 4)
        # Assert the received frame has the documented header-plus-payload byte count.
        assert len(block) == 16 + trace_length * 4
        # Independently confirm the header advertises the same requested trace length.
        assert decode_header(block)["trace_length"] == trace_length


# TC-10: confirm filter commands are accepted and acquisitions still return a valid block.
def test_tc_10_filters_leave_acquisition_operational(gateway):
    # Select a known trace length so the expected frame size is unambiguous.
    configure(gateway, trace_length=4096)
    # Enable the high-pass filter command and require the device's normal acknowledgement.
    expect_ok(gateway, "HF")
    # Enable the band-pass filter command and require its acknowledgement.
    expect_ok(gateway, "BF")
    # Verify both filter commands left the device able to acquire.
    expect_ok(gateway, "AQ")
    # Request the binary trace after the successful acquisition.
    send_command(gateway, "BD?")
    # Collect the expected 16-byte header and 4096 int32 samples.
    block = receive_exact(gateway, 16 + 4096 * 4)
    # Check exact frame length to detect truncation or stray protocol bytes.
    assert len(block) == 16 + 4096 * 4
    # Check that normal filter setup did not alter the selected default channel.
    assert decode_header(block)["channel"] == 1


# TC-11: send a second command during AQ and verify serial processing preserves the block.
def test_tc_11_command_during_acquisition_is_serialized_safely(gateway):
    # Configure the expected frame size before starting the longer acquisition.
    configure(gateway, trace_length=4096)
    # Queue ID? immediately after AQ, before the acquisition can finish.
    gateway.sendall(b"AQ\rID?\r")
    # The first response must acknowledge completion of AQ.
    assert read_line(gateway, 3.0) == b"OK\r"
    # The second response must then be the queued identification reply.
    identification = read_line(gateway)
    assert identification.startswith(b"ID=") and identification.endswith(b"\r")
    # Request the acquired binary data after processing the in-flight command.
    send_command(gateway, "BD?")
    # Verify the active acquisition buffer remains complete and has its configured length.
    block = receive_exact(gateway, 16 + 4096 * 4)
    assert decode_header(block)["trace_length"] == 4096


# TC-12: parse ten process-value replies and enforce the documented numeric 0 to 3 range.
def test_tc_12_process_values_are_in_expected_range(gateway):
    # Repeated reads catch sporadic malformed or out-of-range AP? values.
    for _ in range(10):
        # Request the process value using the standard CR-terminated command helper.
        send_command(gateway, "AP?")
        # Read exactly one response line.
        reply = read_line(gateway)
        # Verify the response uses the AP=<number> protocol shape.
        assert reply.startswith(b"AP=")
        # Parse only the numeric portion between AP= and the final CR.
        value = float(reply[3:-1])
        # Reject NaN/infinity and values outside the expected inclusive range.
        assert math.isfinite(value) and 0.0 <= value <= 3.0


# TC-13: use the documented 250 ms quiet period to check complete BD? framing.
def test_tc_13_binary_block_has_exact_framing(gateway):
    # Use a modest known trace size so exact expected bytes can be calculated.
    trace_length = 512
    # Configure channel, sample rate, and trace length before acquisition.
    configure(gateway, trace_length=trace_length)
    # Start acquisition and consume the text acknowledgement before binary data.
    expect_ok(gateway, "AQ")
    # Request the binary response without expecting a text prefix.
    send_command(gateway, "BD?")
    # Collect all bytes until a 250 ms quiet period identifies the block's end.
    block = receive_until_idle(gateway, idle_timeout=0.25)
    # Require exactly one header plus the configured count of four-byte samples.
    assert len(block) == 16 + trace_length * 4
    # Reject common text response prefixes that would contaminate the binary frame.
    assert not block.startswith((b"OK", b"ERR=", b"ID="))
    # Verify that the header itself confirms the configured sample count.
    assert decode_header(block)["trace_length"] == trace_length


# TC-14: emulate a >300 ms pause mid-frame and ensure exact-length reads do not truncate.
def test_tc_14_binary_receiver_handles_more_than_300ms_pause():
    # Reserve 16 bytes for a synthetic header matching the documented binary layout.
    header = bytearray(16)
    # Set byte 3 to the successful status code.
    header[3] = 0
    # Set byte 4 to a valid range code.
    header[4] = 1
    # Set byte 6 to channel 1.
    header[6] = 1
    # Store a four-sample trace length as unsigned big-endian uint32 at byte offset 8.
    struct.pack_into(">I", header, 8, 4)
    # Store nominal speed as big-endian float32 at byte offset 12.
    struct.pack_into(">f", header, 12, NOMINAL_RPM)
    # Append four known big-endian signed samples to form the complete synthetic frame.
    frame = bytes(header) + struct.pack(">4i", 1, -2, 3, -4)
    # Coordinate readiness of the local test server with the connecting client thread.
    ready = threading.Event()
    # Create an isolated IPv4 listener so this check does not need the actual gateway.
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # Let the operating system select a free local port for this one test.
    listener.bind(("127.0.0.1", 0))
    # Accept a single connection that will receive the synthetic delayed frame.
    listener.listen(1)

    # The sender splits the frame to simulate a quiet interval within one BD? response.
    def delayed_sender():
        # Ensure the listener is closed even if accepting or sending raises an exception.
        try:
            # Signal that the listener is ready before the client attempts connection.
            ready.set()
            # Accept the test client and close the accepted socket after sending.
            connection, _ = listener.accept()
            with connection:
                # Split at the midpoint so the receiver must handle a partial frame first.
                midpoint = len(frame) // 2
                # Send only the first half, leaving the client waiting for the remainder.
                connection.sendall(frame[:midpoint])
                # Pause longer than the documented 300 ms threshold.
                time.sleep(0.35)
                # Send the remaining bytes after the intentional delay.
                connection.sendall(frame[midpoint:])
        finally:
            # Release the local listening socket after the one simulated exchange.
            listener.close()

    # Run the blocking accept/send operations away from the test's receive thread.
    thread = threading.Thread(target=delayed_sender, daemon=True)
    # Start the simulated delayed peer.
    thread.start()
    # Fail clearly if the local sender did not reach its listening state.
    assert ready.wait(1.0)
    # Start timing before connecting so the measured case includes the pause.
    started = time.monotonic()
    # Connect to the local delayed peer and close it automatically after reception.
    with socket.create_connection(listener.getsockname(), timeout=2.0) as slow_peer:
        # Read the full known frame using one total deadline rather than a short idle timeout.
        received = receive_exact(slow_peer, len(frame), timeout=1.5)
    # Measure elapsed time to prove the receiver experienced the deliberate long pause.
    elapsed = time.monotonic() - started
    # Wait for the sender to finish and ensure its thread did not hang.
    thread.join(timeout=2.0)
    assert not thread.is_alive()
    # Confirm the test actually exercised a pause longer than 300 ms.
    assert elapsed >= 0.3
    # Require byte-for-byte equality so partial, reordered, or altered frames fail.
    assert received == frame


# TC-15: validate status, range, and channel fields in blocks from all four channels.
def test_tc_15_header_status_range_and_channel_are_valid(gateway):
    # Loop through the complete supported channel range, including channel 4.
    for channel in range(1, 5):
        # Acquire a compact 256-sample block from the current channel.
        block = acquire_block(gateway, channel, trace_length=256)
        # Decode the fixed-position header fields once for the assertions below.
        header = decode_header(block)
        # Status byte 3 must be one of the four documented status codes.
        assert header["status"] in (0, 1, 2, 3)
        # Range byte 4 must fit the documented inclusive 0 to 100 range.
        assert 0 <= header["range"] <= 100
        # Header channel byte 6 must match the channel just requested.
        assert header["channel"] == channel


# TC-16: check that trace length and running speed are correctly encoded in the header.
def test_tc_16_header_trace_length_and_speed_are_correct(gateway):
    # Record the exact sample rate and trace size used by the acquisition.
    sample_rate, trace_length = 20480, 4096
    # Acquire one block with those settings, including both configuration acknowledgements.
    block = acquire_block(gateway, sample_rate=sample_rate, trace_length=trace_length)
    # Decode the 16-byte binary header for the checks.
    header = decode_header(block)
    # Require the uint32 field at bytes 8 to 11 to match the requested TL.
    assert header["trace_length"] == trace_length
    # The float32 speed must be finite and physically positive.
    assert math.isfinite(header["rpm"]) and header["rpm"] > 0
    # The document specifies nominal 1500 RPM with a five-percent tolerance here.
    assert abs(header["rpm"] - NOMINAL_RPM) <= NOMINAL_RPM * 0.05


# TC-17: decode signed big-endian int32 payload values and check their physical bounds.
def test_tc_17_int32_samples_decode_to_finite_g_values(gateway):
    # Acquire a trace large enough to validate a representative set of samples.
    block = acquire_block(gateway, trace_length=2048)
    # Apply the documented int32-to-g conversion to every sample in the frame.
    values = decode_samples(block)
    # Ensure no samples are lost or added during decoding.
    assert len(values) == 2048
    # Require finite values and enforce the documented +/-100 g full-scale bound.
    assert all(math.isfinite(value) and abs(value) <= 100 for value in values)


# TC-18: check mean bias, RMS magnitude, and repeat-read stability on channels 1 through 3.
def test_tc_18_mean_rms_are_plausible_across_channels_and_rounds(gateway):
    # Use 4096 samples so each nominal-speed trace spans five full 25 Hz periods.
    trace_length = 4096
    # Accumulate RMS observations separately so channel stability is measured per input.
    by_channel = {channel: [] for channel in (1, 2, 3)}
    # Seven rounds across three channels produce 21 acquisitions, exceeding the requirement.
    for _ in range(7):
        # Visit all three measured channels during each round.
        for channel in (1, 2, 3):
            # Acquire and decode one full trace for this channel.
            block = acquire_block(gateway, channel, trace_length=trace_length)
            # Compute the two metrics named in the test-case description.
            mean, rms = signal_stats(decode_samples(block))
            # A large absolute mean indicates an unexpected DC offset.
            assert abs(mean) < 0.15, f"CH{channel} has DC mean {mean:.4f} g"
            # Reject silent sensors and physically implausible magnitudes.
            assert 0.001 < rms < 5.0, f"CH{channel} has implausible RMS {rms:.4f} g"
            # Retain this round's RMS so the variation can be checked after all reads.
            by_channel[channel].append(rms)
    # Verify the executed observations total at least the documented 20 acquisitions.
    assert sum(map(len, by_channel.values())) >= 20
    # Compare each channel's spread against its own average RMS.
    for channel, values in by_channel.items():
        # Compute average signal energy for the current channel.
        average = sum(values) / len(values)
        # Limit the maximum-to-minimum spread to 40% of that channel's average.
        assert max(values) - min(values) < average * 0.4, (
            f"CH{channel} RMS is unstable across reads: {values!r}"
        )


# TC-19: find the dominant FFT bin and compare its frequency with running speed / 60.
def test_tc_19_fft_peak_tracks_running_speed(gateway):
    # Choose SR 16000 and TL 4096 so the resulting bin resolution is explicit.
    sample_rate, trace_length = 16000, 4096
    # Acquire a trace using the same sample rate supplied to the FFT conversion.
    block = acquire_block(
        gateway, sample_rate=sample_rate, trace_length=trace_length
    )
    # Read RPM from this block rather than assuming the device uses the nominal speed.
    header = decode_header(block)
    # Remove DC and calculate the largest non-DC FFT frequency using the helper above.
    peak_hz = dominant_frequency(decode_samples(block), sample_rate)
    # One-times rotational frequency is RPM converted from minutes to seconds.
    expected_hz = header["rpm"] / 60.0
    # Permit the one-bin spectral resolution specified by SR divided by TL.
    assert abs(peak_hz - expected_hz) <= sample_rate / trace_length


# TC-20: detect all-zero blocks, unchanged blocks, and long runs of identical samples.
def test_tc_20_samples_are_not_stuck_or_dead(gateway):
    # Use full-size traces so dead or frozen sensors are easy to detect.
    trace_length = 4096
    # Exercise each of the three primary channels in turn.
    for channel in (1, 2, 3):
        # Keep hashes only for this channel so cross-channel isolation is not confused here.
        block_hashes = set()
        # Four reads expose repeat-after-several-acquisitions behavior.
        for _ in range(4):
            # Acquire one trace from the channel under examination.
            block = acquire_block(gateway, channel, trace_length=trace_length)
            # Convert the raw payload into physical units for zero/flatline checks.
            values = decode_samples(block)
            # A dead sensor must not report a wholly zero block.
            assert any(value != 0 for value in values), f"CH{channel} is all zero"
            # Hash only sample bytes, excluding headers that may legitimately change.
            assert hashlib.sha256(block[16:]).digest() not in block_hashes, (
                f"CH{channel} repeated an identical sample block"
            )
            # Save this payload digest for comparison with the next read.
            block_hashes.add(hashlib.sha256(block[16:]).digest())
            # Start the longest-run and current-run counters at the first sample.
            longest_run = run_length = 1
            # Compare neighbors to find the longest sequence with identical values.
            for previous, current in zip(values, values[1:]):
                # Extend a run on equality; otherwise start a new run at length one.
                run_length = run_length + 1 if current == previous else 1
                # Retain the longest flat stretch seen in this block.
                longest_run = max(longest_run, run_length)
            # Reject long flat segments that indicate stuck samples or hard dropouts.
            assert longest_run < 64, (
                f"CH{channel} has a {longest_run}-sample flatline"
            )


# TC-21: compare channel isolation, buffer freshness, RMS, and timing under repeated load.
def test_tc_21_channels_are_isolated_and_repeatable_under_load(gateway):
    # Use full traces so channel RMS values are comparable over complete signal cycles.
    trace_length = 4096
    # Store distinct payload digests independently per channel.
    hashes = {channel: set() for channel in range(1, 5)}
    # Collect per-channel RMS observations for cross-channel consistency.
    rms_values = {channel: [] for channel in range(1, 5)}
    # Store end-to-end configure/acquire/read times for a coarse timing bound.
    timings = []
    # Count completed blocks per channel to verify the required test load.
    counts = {channel: 0 for channel in range(1, 5)}

    # Schedule seven reads per primary channel and the three documented channel-4 rounds.
    rounds = [1, 2, 3] * 7 + [4, 4, 4]
    # Keep one connection open across all rounds to exercise channel switching.
    for channel in rounds:
        # Start timing before configuration so the measure covers the whole acquisition.
        started = time.monotonic()
        # Select this channel and obtain its complete binary block.
        block = acquire_block(gateway, channel, trace_length=trace_length)
        # Save elapsed wall-independent time for stability checks after the loop.
        timings.append(time.monotonic() - started)
        # Parse the response header before using any sample fields.
        header = decode_header(block)
        # Reject cross-channel headers that would associate data with the wrong input.
        assert header["channel"] == channel
        # Require a meaningful running-speed field on every acquired block.
        assert header["rpm"] > 0
        # Exclude the header so the digest compares waveform payloads only.
        samples = block[16:]
        # Hash the payload so a stale duplicate on the same channel is detectable.
        digest = hashlib.sha256(samples).digest()
        # Fail if the exact same payload has already appeared for this channel.
        assert digest not in hashes[channel], f"CH{channel} reused a stale buffer"
        # Retain this channel's digest for following repeated rounds.
        hashes[channel].add(digest)
        # Decode samples and record RMS for this channel's cross-channel comparison.
        rms_values[channel].append(signal_stats(decode_samples(block))[1])
        # Count this completed and validated acquisition.
        counts[channel] += 1

    # Confirm the complete load run contained at least 20 rounds.
    assert sum(counts.values()) >= 20
    # Confirm channels 1 through 3 each met the minimum four-read coverage.
    assert all(counts[channel] >= 4 for channel in (1, 2, 3))
    # Confirm channel 4 was tested exactly three times as specified.
    assert counts[4] == 3
    # Average each channel's RMS before comparing channels against one another.
    channel_rms = [sum(values) / len(values) for values in rms_values.values()]
    # A twofold or larger mismatch signals an amplitude/scale discrepancy.
    assert max(channel_rms) / min(channel_rms) < 1.5
    # No individual acquisition may hang or take longer than the three-second bound.
    assert max(timings) < 3.0


# TC-22: validate normal API responses, 404 handling, and a backend with no gateway.
@pytest.mark.usefixtures("gateway")
def test_tc_22_backend_api_contract_and_unreachable_gateway():
    # Build the configured backend base URL for all normal-operation requests.
    base_url = f"http://{API_HOST}:{API_PORT}"
    # Request the health endpoint and decode its status and JSON body.
    status, health = http_json(f"{base_url}/api/health")
    # Health must return HTTP 200 and a true service-health indicator.
    assert status == 200 and health["ok"] is True
    # The connected field must be represented as a JSON boolean.
    assert isinstance(health["connected"], bool)

    # Request one real channel read to validate the backend success response shape.
    status, result = http_json(f"{base_url}/api/channels/1/read")
    # A valid read must return HTTP 200.
    assert status == 200
    # The response must label the channel selected in the request.
    assert result["channel"] == 1
    # Statistics must be represented as a JSON object.
    assert isinstance(result["stats"], dict)
    # The API contract must include its waveform as an array.
    assert isinstance(result["waveform"], list)
    # The mini-app contract returns a 1024-sample display waveform.
    assert len(result["waveform"]) == 1024
    # Request an unknown route to validate the backend's not-found handling.
    status, missing = http_json(f"{base_url}/not-a-route")
    # Require a 404 with a JSON error field rather than an unhandled server failure.
    assert status == 404 and "error" in missing

    # Reserve an unused gateway port so the isolated backend will receive connection refusal.
    unreachable_gateway_port = free_port()
    # Reserve a different port for the temporary HTTP backend process.
    isolated_api_port = free_port()
    # Avoid accidental port equality, which would invalidate the unreachable-gateway setup.
    while isolated_api_port == unreachable_gateway_port:
        isolated_api_port = free_port()
    # Locate the same backend implementation used by the normal API checks.
    backend = ROOT / "mini-app" / "backend" / "server.js"
    # Inherit the environment but override the gateway and API ports for isolation.
    environment = os.environ.copy()
    # Point gateway connection attempts at the unbound port and serve HTTP on the other port.
    environment.update(
        {
            "GW_HOST": "127.0.0.1",
            "GW_PORT": str(unreachable_gateway_port),
            "PORT": str(isolated_api_port),
        }
    )
    # Start a second backend without shell interpolation and suppress routine process output.
    process = subprocess.Popen(
        [NODE_EXECUTABLE, str(backend)],
        cwd=str(ROOT),
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    # Build the loopback URL used to probe the isolated backend.
    isolated_url = f"http://127.0.0.1:{isolated_api_port}"
    try:
        # Give the process a finite five-second startup window.
        startup_deadline = time.monotonic() + 5.0
        # Repeatedly check service readiness until healthy or the deadline expires.
        while True:
            # Detect early process exit instead of waiting for an HTTP timeout.
            if process.poll() is not None:
                pytest.fail("Isolated backend exited before becoming ready")
            try:
                # A successful health response confirms the temporary HTTP listener is ready.
                status, _ = http_json(f"{isolated_url}/api/health", timeout=0.3)
                # Leave the loop as soon as the endpoint responds successfully.
                if status == 200:
                    break
            # Connection errors and invalid startup responses are retried until the deadline.
            except (OSError, ValueError):
                # Fail explicitly if the temporary backend never becomes reachable.
                if time.monotonic() >= startup_deadline:
                    pytest.fail("Isolated backend did not start within 5 seconds")
                # Avoid busy-spinning while Node initializes its HTTP server.
                time.sleep(0.05)

        # Request a real channel read against the intentionally unreachable gateway.
        status, failure = http_json(f"{isolated_url}/api/channels/1/read")
        # Require a documented gateway-error status and JSON error detail.
        assert status == 502 and "error" in failure
        # Ensure handling the gateway failure did not crash the backend process.
        assert process.poll() is None, "Backend crashed after gateway connection failure"
        # Confirm the same temporary backend still serves a health check afterward.
        status, health = http_json(f"{isolated_url}/api/health")
        assert status == 200 and health["ok"] is True
    finally:
        # Always stop the temporary process, even if one of its assertions fails.
        process.terminate()
        try:
            # Wait briefly for a normal process exit after terminate().
            process.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            # Force-stop only this specific child if graceful shutdown timed out.
            process.kill()
            # Reap the child so the test leaves no backend process behind.
            process.wait(timeout=3.0)


# TC-23: compare raw gateway measurements against the backend's JSON response.
def test_tc_23_backend_data_matches_raw_gateway_read(gateway):
    # Channel 2 is selected so the response label and per-channel data can be compared.
    channel = 2
    # Acquire raw gateway bytes directly before asking the backend for another read.
    raw_block = acquire_block(gateway, channel, trace_length=4096)
    # Decode the raw header to compare identity, status, and RPM with the API result.
    raw_header = decode_header(raw_block)
    # Compute raw trace mean and RMS using the same conversion formula as the API.
    raw_mean, raw_rms = signal_stats(decode_samples(raw_block))

    # Read the same channel through the backend's JSON endpoint.
    status, result = http_json(
        f"http://{API_HOST}:{API_PORT}/api/channels/{channel}/read"
    )
    # The backend must report a successful HTTP response.
    assert status == 200
    # Its top-level channel label must match the request.
    assert result["channel"] == channel
    # The nested binary-header channel must also identify the requested channel.
    assert result["header"]["channel"] == channel
    # The status byte should not change between the raw and backend acquisition.
    assert result["header"]["status"] == raw_header["status"]
    # The RPM parsed by the backend should match the raw float32 header value.
    assert result["header"]["rpm"] == pytest.approx(raw_header["rpm"], rel=1e-5)
    # Confirm the backend reports the documented configured sample rate.
    assert result["sampleRate"] == 20480
    # Random noise may differ between reads, so compare mean with a fixed tolerance.
    assert result["stats"]["mean"] == pytest.approx(raw_mean, abs=0.05)
    # Compare RMS with relative and absolute tolerances for independent acquisitions.
    assert result["stats"]["rms"] == pytest.approx(raw_rms, rel=0.35, abs=0.02)
    # The API waveform field must contain the documented 1024 display samples.
    assert len(result["waveform"]) == 1024
    # Reject NaN or infinity in values the frontend will plot.
    assert all(math.isfinite(value) for value in result["waveform"])


# TC-24: inspect required frontend elements and exercise its script in a mocked browser.
@pytest.mark.usefixtures("gateway")
def test_tc_24_frontend_ui_structure_and_script_integrity():
    # Locate the real mini-app page relative to the repository root.
    frontend = ROOT / "mini-app" / "frontend" / "index.html"
    # Read the page as UTF-8 so markup and its inline JavaScript can be inspected.
    source = frontend.read_text(encoding="utf-8")
    # Parse HTML tags rather than relying on a fragile string search for IDs.
    parser = PageIds()
    # Feed the complete document to the standard-library HTML parser.
    parser.feed(source)
    # These IDs are referenced by the script for controls, status, table, and plots.
    required_ids = {"api", "ch", "read", "auto", "err", "stats", "wf", "sp"}
    # Fail if any element the UI script expects is missing from the page.
    assert required_ids <= parser.ids
    # Ensure the page wires a click handler for manual reads.
    assert "addEventListener" in source or ".onclick" in source
    # Ensure the auto-refresh UI has a periodic timer implementation.
    assert "setInterval" in source
    # Ensure asynchronous fetch errors have a visible catch path.
    assert "catch" in source

    # Extract inline JavaScript blocks while excluding external script tags.
    script_blocks = [
        # Keep the content before the corresponding closing script tag.
        block.split("</script>", 1)[0]
        # Start scanning after each inline script opening tag.
        for block in source.split("<script>")[1:]
        # Ignore fragments that do not contain a complete script block.
        if "</script>" in block
    ]
    # A missing inline application script means the UI cannot perform its behavior.
    assert script_blocks, "Frontend does not contain its application script"
    # Join extracted blocks so they can be parsed as one JavaScript unit.
    script = "\n".join(script_blocks)
    # Ask Node's Function parser to validate syntax without executing page code.
    syntax_check = subprocess.run(
        [NODE_EXECUTABLE, "-e", "new Function(process.argv[1]);", script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=5,
    )
    # Surface Node's syntax diagnostic if parsing the frontend script failed.
    assert syntax_check.returncode == 0, syntax_check.stderr

    # This Node harness supplies the small DOM/canvas/fetch surface used by the UI.
    browser_harness = r"""
// Use Node's assertion module to fail the subprocess on any UI behavior mismatch.
const assert = require("assert");
// Execute the real inline frontend code in an isolated JavaScript context.
const vm = require("vm");
// Node passes the frontend source after the -e harness as the first argument.
const source = process.argv[1];
// Record canvas clears so the test can verify that both plots were drawn.
const draws = [];
// Flip this flag to simulate a backend network failure during a manual read.
let failFetch = false;
// Store the callback and cadence registered for frontend auto-refresh.
let interval = null;
// Count requests to verify manual and timed reads reach fetch.
let requestCount = 0;
// Provide the 2D canvas methods called by the production plot() function.
const context2d = {
  // Record plot clearing to prove the canvas update path ran.
  clearRect: () => draws.push("clear"),
  // Accept path initialization used by the production chart routine.
  beginPath: () => {},
  // Accept line drawing calls made for waveform and spectrum samples.
  lineTo: () => {},
  // Accept the first point in each plotted line.
  moveTo: () => {},
  // Accept the completed path stroke.
  stroke: () => {},
  // Record labels drawn onto the two canvases.
  fillText: () => draws.push("text"),
};
// Model the elements used by the frontend by their actual HTML IDs.
const elements = {
  // Provide a valid backend base URL for the URL assembled by read().
  api: { value: "http://localhost:3100" },
  // Select channel 2 so the generated request and table label can be checked.
  ch: { value: "2" },
  // The script assigns its manual-read click callback to this element.
  read: {},
  // Model the auto-refresh checkbox, initially unchecked.
  auto: { checked: false },
  // Capture status and error text written by the frontend.
  err: { textContent: "" },
  // Capture the statistics table markup generated by a successful read.
  stats: { innerHTML: "" },
  // Model the waveform canvas dimensions and drawing context.
  wf: { width: 860, height: 180, getContext: () => context2d },
  // Model the spectrum canvas dimensions and drawing context.
  sp: { width: 860, height: 180, getContext: () => context2d },
};
// Build a valid backend payload with fields consumed by rendering and plot code.
const payload = {
  // Supply a stable timestamp used in the statistics table.
  timestamp: "2026-01-01T00:00:00.000Z",
  // Match the backend's configured sampling frequency.
  sampleRate: 20480,
  // Supply the header fields displayed by the status row.
  header: { rpm: 1500, status: 0 },
  // Supply the statistics values formatted into the table.
  stats: { rms: 0.05, mean: 0, peakFreqHz: 25 },
  // Supply the 1024 points consumed by the waveform plot.
  waveform: Array(1024).fill(0.1),
  // Supply the spectrum values consumed by the spectrum plot.
  spectrum: { values: Array(400).fill(0.01) },
};
// Expose browser-like globals that the page script calls.
const sandbox = {
  // Resolve frontend selectors to the mocked elements above.
  document: { getElementById: (id) => elements[id] },
  // Mock fetch so UI states can be exercised without changing the real backend.
  fetch: async (url) => {
    // Track every manual or automatic API request.
    requestCount++;
    // Ensure the page asks for the selected channel at the expected API path.
    assert(url === "http://localhost:3100/api/channels/2/read");
    // Reject on demand to exercise the page's visible error handling.
    if (failFetch) throw new Error("mock backend failure");
    // Return the valid API-shaped payload through the Response-like methods used by read().
    return { ok: true, json: async () => payload };
  },
  // Capture the timer callback and delay without waiting three real seconds.
  setInterval: (callback, ms) => {
    // Save both parts so the test can assert the configured 3000 ms cadence.
    interval = { callback, ms };
    // Return a timer handle as browsers do.
    return 1;
  },
  // Clearing an auto-refresh timer removes the captured timer record.
  clearInterval: () => { interval = null; },
};
// Run asynchronous UI interactions and convert any uncaught mismatch into process failure.
(async () => {
  // Execute the actual frontend script against the mocked browser globals.
  vm.runInNewContext(source, sandbox);
  // Simulate clicking Read and await the fetch/render completion.
  await elements.read.onclick();
  // A successful request should leave the error area empty.
  assert(elements.err.textContent === "");
  // The page should render a table with its RMS statistic.
  assert(elements.stats.innerHTML.includes("RMS"));
  // The page should include the fetched 25 Hz peak frequency.
  assert(elements.stats.innerHTML.includes("25.0 Hz"));
  // Both waveform and spectrum plots must clear their canvases once.
  assert(draws.filter((item) => item === "clear").length === 2);

  // Turn on the auto-refresh checkbox in the mock DOM.
  elements.auto.checked = true;
  // Invoke the frontend's actual change handler with the changed checkbox.
  elements.auto.onchange({ target: elements.auto });
  // Verify a repeating read was scheduled using the documented 3-second interval.
  assert(interval && interval.ms === 3000);
  // Invoke the stored timer callback directly instead of waiting in real time.
  await interval.callback();
  // Confirm the timer performed a second API request.
  assert(requestCount === 2);

  // Make the next fetch fail so the page's error state can be checked.
  failFetch = true;
  // Trigger a manual read and await the frontend's own catch handler.
  await elements.read.onclick();
  // The UI should display the caught network error instead of leaving stale status hidden.
  assert(elements.err.textContent === "Error: mock backend failure");
  // Restore successful responses for the recovery check.
  failFetch = false;
  // Trigger another read to ensure a successful refresh clears the prior error.
  await elements.read.onclick();
  assert(elements.err.textContent === "");
// Catch unexpected harness errors, print them, and make Node return a failing exit status.
})().catch((error) => {
  // Preserve the assertion or runtime stack for pytest's captured stderr.
  console.error(error.stack || error);
  // Signal failure to the Python test without swallowing the error.
  process.exitCode = 1;
});
"""
    # Run the frontend script and mock interactions in Node; capture errors for pytest.
    browser_check = subprocess.run(
        [NODE_EXECUTABLE, "-e", browser_harness, script],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=8,
    )
    # Any JavaScript exception or failed UI assertion fails TC-24 with Node's diagnostic.
    assert browser_check.returncode == 0, browser_check.stderr

    # Finish TC-24 with a live API request, exercising data refresh beyond the mock DOM.
    status, result = http_json(
        f"http://{API_HOST}:{API_PORT}/api/channels/3/read"
    )
    # Require the channel read to succeed for the selected channel.
    assert status == 200
    # Confirm both response labels identify channel 3.
    assert result["channel"] == 3
    # Require a meaningful running-speed header field.
    assert result["header"]["rpm"] > 0
    # Require nonzero measured signal energy in the displayed statistics.
    assert result["stats"]["rms"] > 0
    # Peak frequency is nonnegative, including a possible DC-dominant trace.
    assert result["stats"]["peakFreqHz"] >= 0
    # The live endpoint must continue returning the UI's fixed-size waveform.
    assert len(result["waveform"]) == 1024


# Allow the test file to be run as a script while preserving pytest CLI arguments.
if __name__ == "__main__":
    # Run this module's test cases and forward selectors/options such as -q or -k.
    raise SystemExit(pytest.main([__file__, *sys.argv[1:]]))
