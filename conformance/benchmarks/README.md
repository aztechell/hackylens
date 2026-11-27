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

The script issues synchronous calls one at a time. Saturation is exercised
by the controlled scheduler in the
[Shared Script host checks](../README.md#current-evidence). A separate
board experiment is needed to measure latency under contention. The current
hardware data cover Maix Cube.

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
