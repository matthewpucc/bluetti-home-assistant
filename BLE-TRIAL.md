# BLE trial diagnostics

This diagnostic branch records BLE setup and polls automatically. It keeps the
existing decoder cache changes and the key handling from upstream #220. Check
the reader fingerprint before comparing builds. No global debug setting is
needed. The instrumentation does not send extra commands or request new keys.

## Capture

1. Save the current integration files and note the selected devices, transport,
   polling settings and HA version. Preserve downloads/proto and the native
   libraries. Overwrite only the supplied source files in custom_components/bluetti.
   A running HA process can retain old Python modules after an entry reload.
   Use a supervised Core restart when updating the code.
2. Verify the device in the HA registry and BLUETTI app. Confirm its serial
   suffix before selecting it for BLE. A room can contain more than one station.
   Leave the other stations and AC controls alone.
3. Record the start time, a simultaneous display reading and a few polls. From
   File Editor, download bluetti-ble.jsonl in the HA configuration directory
   (usually /config/bluetti-ble.jsonl). Save a copy before a second trial.
   Do not export HA storage, credentials, downloaded decoder binaries or raw
   global debug logs. Treat the diagnostic file as private household telemetry.
4. Restore the previous mode after the trial if readings are missing or stale.
   Restore the saved code to remove this diagnostic build. Remove the diagnostic
   file after collecting it if desired.

## Read a capture

Each JSON line contains a UTC timestamp, process session, last four serial
digits, run ID and poll number, except for build headers. Multiple devices can
share the file. Poll 0 covers setup. Milliseconds are monotonic from run creation
or the latest poll start. Background decoder preparation and metadata requests
can overlap polls. Correlate metadata.http by session, suffix and UTC time.
A build header records short SHA-256 fingerprints of the local Python files.

- Follow selection, metadata HTTP status, vendor code, key presence and URL
  shape. A changed key in decoder metadata does not imply adoption of that key.
- Check library.end and decoder.hit or decoder.saved. The first refresh can
  precede decoder.schedule. Repeated poll.no_decoder means the read path stops
  before the reader. A nonempty file alone does not establish a valid decode.
- Check init, advertisement, connect, notify and handshake in order. Source is
  a session-specific digest of the advertising adapter, which may differ from
  the connection route. A notification with waiting=false can indicate a lost
  greeting or an innocuous late response. Check its order against wait.armed,
  native.handshake, handshake.status and key.verdict before diagnosing expiry.
- Compare command.write size, command.result, poll.end and publish. Only decoded
  numeric values from that response appear. Zero is a value. Missing fields stay
  absent. Age fields are seconds since the last successful poll containing that
  field, even if the value was unchanged. A connection alone does not imply data.

The writer uses one private file, a bounded queue and HA's executor. Before a
record would exceed 10,000,000 bytes the file is truncated and a new build header
is written. There are no backup files. A dropped count indicates lost records.
Disk errors back off for 30 seconds. Data is best effort during process shutdown.
The trace excludes raw packets, full serials, MACs, request URLs, keys, tokens
and exception messages. Other integration logging remains separate.

Run offline tests with Python 3.12 or newer from the repository root.

    python3 -Werror -m unittest discover -s tests -v
