# K210 Lights overhead

The experiment alternates the Maix Cube's white illumination LED between
10% and off. All four paths reach the same production PWM driver. The
diagnostic image uses its own build flag and version suffix.

| Path | Timed operations |
| --- | --- |
| Raw | Direct `lights_illum_set` calls on core 0 |
| Provider | K210 Lights binding calls with a finite deadline on core 0 |
| Owned | Public `hk_lights_set_level` calls with the same deadline and a valid claim on core 0 |
| Script | MicroPython `hackylens.led` calls on core 1, synchronous handoff to core 0, and the public Lights operation |

The native paths all obtain an exclusive illumination claim before warming
up. The script acquires its claim through the production bridge during
warm-up. Each trial warms up with 32 writes and times 128 writes. The
collector permutes the four paths per round using a recorded seed. The
clocks measure elapsed time around each batch. UART traffic is outside
the timed windows.

## Maix Cube results

Twelve trials per path completed on a physical Maix Cube with the image
loaded into SRAM. The table shows medians over batches. MAD is the median
absolute deviation of the batch averages.

| Path | µs per operation | MAD, µs | Operations/s | Cleanup, µs |
| --- | ---: | ---: | ---: | ---: |
| Raw | 6.23 | 0 | 160,602 | 22 |
| Provider | 9.41 | 0 | 106,312 | 21 |
| Owned | 9.89 | 0.008 | 101,106 | 21 |
| Script | 20,480.14 | 8.63 | 48.83 | 37 |

Native cleanup covers retirement of the claim and restoration of the persisted
light state. Script cleanup covers the production capability bridge cleanup
on core 0. Script batch time includes VM execution and scheduler handoff
and wait. Script heap allocation snapshots had medians of 992 bytes after
warm-up and 1,056 bytes after the batch and its subsequent collection.
The raw intervals describe batch averages. The heap data describe sampled
endpoints.

The diagnostic image adds 960 bytes compared with the ordinary image
compiled for the same board, including 752 bytes of `.text` and 208 bytes
of `.rodata`. The ELF reports the same `.data` and `.bss` section sizes
for both builds. These deltas measure the experiment instrumentation.
See the [trial records](evidence/cube-lights-0.9.0/trials.jsonl),
[summaries](evidence/cube-lights-0.9.0/summary.json),
[build sizes](evidence/cube-lights-0.9.0/footprint.json), and
[setup, source hashes, and restoration evidence](evidence/cube-lights-0.9.0/setup.json).

The [selected ELF symbols](evidence/cube-lights-0.9.0/symbols.json) account
for 104 bytes in the driver entry, 118 bytes in the typed binding entry,
212 bytes in the public ownership check and 1,722 bytes in the script
binding and shared dispatch entries. The four measured script storage
symbols reserve 216,912 bytes, including the 128 KiB VM heap and a
16,128-byte bridge control object. Shared transport code serves more than
illumination. These figures describe the listed symbols, with shared
call dependencies and alignment outside their scope.

## Admission at capacity on Maix Cube

The pressure fixture alternates the same LED levels. In both modes, a
MicroPython script submits 32 synchronous Lights requests. In each of 12
paired rounds, the collector randomizes the order of a control run and a
full run. The full mode submits eight synthetic calls through the actual
bridge admission function while each original request is pending. The
probe runs on core 0 immediately before it accepts the original ticket.
The experiment exercises one occupied slot with controlled admission
attempts from the dispatcher, with one script running on core 1.

All 768 original requests completed. The full runs returned `BUSY` on all
3,072 additional calls, preserving the pending ticket and payload on
every observed attempt. The median rejection time was 0.852 µs per call
using batch averages. The median paired change in script time was +0.25
µs per request; the median absolute deviation was 47.95 µs and the paired
range was −633.22 to +1,266.72 µs. This experimental resolution limits
the interpretation of the end-to-end difference. The recorder checked the
original firmware version, user-file digests and startup flags after reboot.

See the [image and fixture manifest](evidence/cube-lights-pressure-0.9.0/manifest.json),
[trial records](evidence/cube-lights-pressure-0.9.0/trials.jsonl),
[summary](evidence/cube-lights-pressure-0.9.0/summary.json), and
[restoration record](evidence/cube-lights-pressure-0.9.0/restoration.json).

## Reproduce

From the repository root with the K210 dependencies configured:

```text
python tools/build_firmware.py full --board sipeed-maix-cube --lights-ablation
python tools/lights_ablation.py summarize conformance/benchmarks/evidence/cube-lights-0.9.0/trials.jsonl
```

To capture new trials on a Cube with the diagnostic image running, use its
confirmed runtime port. The collector checks the board and version via
HMPY, installs a temporary content-addressed script and removes it when
finished. `tools/uart_logger_fixture.py` exposes the existing Cube SRAM
loader as `load_cube(port, image)`. This experiment used that loader and
rebooted to the installed firmware after measuring. A read-only
HMPY snapshot verified that the original version and SHA-256 digests of
all three user files matched after reboot.

```text
python tools/lights_ablation.py record --board sipeed-maix-cube --port COM5 --image build/sipeed-maix-cube/hackylens-full-lightsablation.bin --output build/lights-ablation/cube
python tools/lights_ablation.py footprint --baseline-image <normal.bin> --baseline-elf <normal.elf> --image <diagnostic.bin> --elf <diagnostic.elf>
python -m conformance.benchmarks.lights_symbols <diagnostic.elf> --output build/lights-ablation/symbols.json
```

Use the checkout carrying the pressure fixture for the following experiment.
The `record` command loads the diagnostic image into SRAM, runs both modes,
and reboots to the installed firmware. Use a fresh output directory.

```text
python tools/build_firmware.py full --board sipeed-maix-cube --lights-ablation
python tools/lights_pressure.py record --port COM5 --image build/sipeed-maix-cube/hackylens-full-lightsablation.bin --output build/lights-ablation/cube-pressure
python tools/lights_pressure.py summarize conformance/benchmarks/evidence/cube-lights-pressure-0.9.0/trials.jsonl
```
