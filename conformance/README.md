# HackyLens conformance observations

The [0.3.0 plan](../docs/spec/v0.3/CONFORMANCE.md) evaluates Progressive
Programming Architecture. Its matrix covers dual execution, shared typed
services and authority, migration, portability and bounded resource use.
Evidence is evaluated by scope. A host parser comparison can pass while a
whole-device migration requirement remains `NOT RUN`.

## Progressive host observations

Run in the repository root with Python 3.11 or newer and a GCC-compatible
host C compiler. Set `CC` to select the compiler. Use a fresh bundle directory.

```text
python -m conformance.runner.progressive --check-matrix
python -m conformance.adapters.k210.progressive build/conformance/ppa-0.3-host
python -m conformance.runner.progressive build/conformance/ppa-0.3-host
```

The adapter reuses the controlled K210 Lights collector and runs the original
Python UART Logger parser under host Python and the C core under a native host
harness. Both parsers consume the same [fixed byte stream](fixtures/uart_logger_migration.json)
with sequence wrap, stale packets, CRC failure, a gap and partial trailing
input. The independent scorer checks each path against the predetermined
accepted CSV rows and counters. The underlying Lights fixtures observe
normalization, validation effects and exclusive conflicts in both directions.
These scenarios exercise host binding components and workload cores.

The adapter writes `progressive-manifest.json` beside the raw JSONL traces
and the legacy implementation manifest. The new manifest identifies the
revision, configuration, environment, fixture/source hashes and trace
hashes. The scorer accepts the same fixture observations from another
implementation without executing that implementation. It writes
`progressive-report.json` with separate observation and requirement
verdicts. Exit code 0 indicates all applicable requirements passed.
Code 1 indicates a contradiction. Code 2 indicates missing
coverage for an architecture claim. The reference host bundle is expected
to return 2 when all its observations pass. Target execution, shared
boundary completeness, actual migration of the full applications and an
independent portable implementation remain separate checks.

Another collector can supply the same observation types. Use
`schema_version: 1`, `specification: "0.3.0"`, implementation and exact
revision, configuration and environment in the manifest. Key
`fixtures_sha256` by `shared_script` and `uart_logger_migration`, and
`traces_sha256` by fixture observation ID. Text hashes normalize CRLF to
LF. Lights traces use the existing [shared service event fixture](fixtures/shared_script.json).
The UART trace contains one `migration` event per `prototype` and `native`
route with the SHA-256 of the actual bytes fed to it, accepted `rows` and
observed `counters`. Define the role, actual execution engine and device or
host boundary in the manifest. The K210 adapter additionally links the legacy
manifest and fingerprints both implementations and the native harness.

### K210 launcher persistence on hardware

`conformance.adapters.k210.launcher_probe` extends a host bundle with PN-09
for one physical board. Supply a records directory with the full build's
`image.json` (board, revision, firmware source diff SHA-256, raw image path and
SHA-256, and staged ELF path), its `composition.json`, and a successful
`flash.log` for the raw image. Build the diagnostic while the K210 SDK staging
tree for that image is available. It checks the staged release binary against
the recorded hash and preserves the release binary and ELF.

```text
python -m conformance.adapters.k210.launcher_probe <records>
python -m conformance.adapters.k210.launcher_probe <records> --bundle <host-bundle> --port <port>
python -m conformance.runner.progressive <host-bundle>
```

The RAM diagnostic adds a UART observation point and starts from the menu.
It keeps the release app set and exercises the firmware's normal pin storage,
menu and shortcut launch paths through eight persisted pins and one rejected
extra pin. On the full SEN0305 and Maix Cube configurations the maximum
reachable menus have 23 and 26 items respectively. Each fits the 28-slot menu.
The probe remounts USERFS, observes every saved pin in the menu, and launches
each newly accepted test script. It removes test files, reboots into the
installed image, and compares the existing USERFS contents and HMPY startup
selection with the initial snapshot. The target manifest records the installed
and RAM diagnostic image hashes and the board's declared capacities.

### K210 Sky Glide migration without a camera

Use the two full build records and their own existing target bundles. Each
bundle retains its original installation, PN-01 and recovery evidence.
The [Sky Glide contract](../docs/SKY_GLIDE_STUDY.md#ppa-030-migration-contract)
is an alternative PN-04 pair for Display and Time. It does not exercise
Camera, SD storage, Object Gate or a different processor. Collect the Display
correspondence, Display limits and Time traces for both images first.

```text
python -m conformance.adapters.k210.sky_glide_migration <records>
python -m conformance.adapters.k210.sky_glide_migration <records> --bundle <bundle> --port <port>
python -m conformance.adapters.k210.target_declaration <records> <bundle> --workload sky-glide
python -m conformance.adapters.k210.public_boundary <records> <bundle>
python -m conformance.adapters.k210.sky_glide_portability <sen-bundle> <cube-bundle>
python -m conformance.runner.progressive <bundle>
```

Run the first four commands for each board. Before the public boundary
check, rebuild the original CMake target after diagnostic staging so that
the object files used for comparison come from the release sources. The
collector requires the original ELF, its binary and the native-only control.
The scorer checks raw LCD captures in both orders and checks each device's
own evidence again during the source-portability comparison. The final
command scores one bundle offline. See `completed_by` for each accepted
scenario and `missing_case_groups` for remaining evidence. An empty set
of groups means the scorer has no complete rule for that scenario.

### Matched Sky Glide operations and authority

PN-02 and PN-03 use the five operations in the original
[`matched_service_domain`](fixtures/sky_glide_configuration.json) declaration.
They cover dimensions, an opaque RGB565 background, ordered filled rectangles,
presentation and monotonic microseconds in burst mode. The verdict names
this domain explicitly. It provides no correspondence or authority verdict
for Camera, storage, audio or the entire public SDK.

The [PN-02 check](oracle/sky_glide_semantics.py) independently computes the
expected CRC32 of every complete panel transfer. The input is row-major RGB565
in big-endian order, including the horizontal margins on the wider board.
Matching errors on both paths fail this check. It also checks that the four
clock intervals are ordered and both prototype intervals fit inside their
respective runtime records. The separate Display and Time fixtures supply the
pixel samples, endpoint and failure checks, resource limits, overlay cleanup
and clock faults. A successful game replay alone is insufficient.

For PN-03 use the corresponding release ELF, raw binary and retained SDK
source directory for each board. Run this on a copy of the target bundle
after the public boundary and Sky Glide captures.

```text
python -m conformance.adapters.k210.plane_claims <records> <bundle>
python -m conformance.runner.progressive <bundle>
```

The collector adds one JSONL record and the full release binary to the bundle.
The [oracle](oracle/plane_claims.py) checks ELF symbol ranges against the raw
instructions and reads the Display and Time service tables from that binary.
It also checks a host run of the staged K210 providers with a simulated LCD
and clock. The two independent planes compete for staging in both orders.
The trial checks duplicate claims, copied and retired handles, an unrelated
abort, the screenshot reader, a live borrowed surface and successful retries.
A clock fault observed through a second lookup must affect the original
lookup. The host trial supplements the recorded physical observations.
It cannot qualify a target on its own.

### K210 Object Gate migration

Use the records directory and the board-specific bundle established above.
The full build must include `object-gate` and `micropython`, and the board must
have the `object20` package installed on its SD card. The RAM diagnostic adds
deterministic KPU inputs and frame observations while retaining the full build's
app set. Each test reopens the original image and compares USERFS with its
initial snapshot.

```text
python -m conformance.adapters.k210.object_gate_probe <records>
python -m conformance.adapters.k210.object_gate_probe <records> --bundle <host-bundle> --port <port>
python -m conformance.adapters.k210.object_gate_boundaries <host-bundle>
python -m conformance.runner.progressive <host-bundle>
```

The [target fixture](fixtures/object_gate_migration.json) declares two
person entries with three-hit confirmation and three-miss rearming. The test
runs two pairs in reverse order. Each route starts with a fresh gate state,
processes the same 28 input tensors, and records the model CRC, logical frame
sequence, detections, overlay, occupancy, entries, presentation, and release.
The scorer enforces the expected transitions and compares each pair's effects
for every frame, including warmup. Sensor sequence numbers are checked within
each run. Latency and frame cadence may differ across routes.

On Cube, pass `--userfs-model` at both build and collection to supply the same
`object20` package from temporary USERFS files in the RAM diagnostic. The
scorer checks the model CRC and a fresh model load in each of the four runs.
The fixture still exercises the Camera bindings, physical KPU, leased frames
and preview presentation. The collector removes temporary files on return to
the installed image. Use the regular SD fixture to verify the SD-loading path.

The [decoded-input fixture](fixtures/object_gate_boundaries.json) checks a
below-threshold candidate, an out-of-zone candidate, malformed bounds, competing
candidates, occupancy across a brief miss, and re-entry against fixed expected
outputs. It runs the Python and C cores on the host. PN-04 uses those results
with the complete application runs on the named target.

### K210 WDT1 recovery on hardware

Use the full image's records and board-specific bundle. The diagnostic RAM
build enables the existing non-cooperation hook, prints the elapsed time at
the watchdog arm point, and provides commands to select and restore the test
boot shortcut. The normal firmware remains in flash throughout the trial.

```text
python -m conformance.adapters.k210.watchdog_probe <records>
python -m conformance.adapters.k210.watchdog_probe <records> --bundle <host-bundle> --port <port> --trigger stop
python -m conformance.adapters.k210.watchdog_probe <records> --bundle <host-bundle> --port <port> --trigger deadline
python -m conformance.runner.progressive <host-bundle>
```

Each trial temporarily pins and selects the same script it runs. After the
trigger, collection closes the framed HMPY session while keeping the UART
connection open. It observes the watchdog arm and normal image boot without
resetting the device from the host. The scorer checks both documented grace
periods, the reported WDT1 cause, the absence of any automatically restarted
run, and the USERFS hashes. The collector restores the original boot shortcut,
autostart mode and file set between trials. Raw UART captures and the original
settings are saved in the records directory for each attempt.

### K210 dual Camera execution on hardware

Build the native-only control from the same source revision and firmware
diff as the installed full image. Its ELF must retain Color Tracker and
Camera SDK symbols with no interpreter, HMPY or USERFS symbols. Use the
full image's linked registry report and the board-specific bundle.

```text
python -m conformance.adapters.k210.native_only <records>
python -m conformance.adapters.k210.native_only <records> --port <port>
python -m conformance.adapters.k210.dual_execution <records> <host-bundle> --port <port>
python -m conformance.runner.progressive <host-bundle>
```

The [PN-01 fixture](fixtures/dual_execution.json) edits the same MicroPython
script on the full installed image and checks the change to a live Camera
operation. It finds the full RGB565 range in first a 1×1 region and then a
2×2 region, presents the preview and releases the frame each time. Color
Tracker launches through the normal app entry in the installed image, and
again in the native-only RAM control. The scorer checks capture sequence
progress, board orientation, linked entry points, the native SDK header,
the running MicroPython version, and the HMPY version and Camera capability.
The collector removes the temporary script. Both checks verify USERFS restoration.

### K210 Camera operation correspondence

The [Camera correspondence fixture](fixtures/camera_correspondence.json)
compares native App SDK callbacks with the production MicroPython module. The
Camera's last logical pixel and the full RGB565 range yield one matched pixel
regardless of the scene. Raising the minimum to two yields an empty result.
The cases also exercise invalid regions and thresholds, unsupported detector
selection, a second acquisition while holding a lease and stale use after
release. A new frame must still be usable after rejecting its predecessor's
lease. The collector records how often each route waited for a frame.

Both routes also reject a malformed package name and a missing package, then
load `object20` and run KPU inference on the held frame. The result must carry
that frame's sequence and logical dimensions. The native route also attempts
to change the package during loading and release the frame before inference
completes. Both requests must return `HK_ERR_BUSY` and preserve the original
operation's ownership.

For each route, the diagnostic alters the `object20` manifest version in RAM
after reading it from SD. The normal manifest parser must reject it. The next
load and inference must produce a result for the held frame. The diagnostic
then withholds the following KPU completion notification at the HAL callback.
The collector checks that inference times out and a model open reports busy
during retirement. A confirmed reset must precede unloading and allow a new
inference for the original camera lease. If the reset fails, the accelerator
must reject reuse and retain the model, while the same Camera lease remains
usable and can be released. Each route starts from a fresh RAM boot.

On K210 the first access to an accelerator register after an AI reset
pulse can stall indefinitely. The current HAL stops DMA5, disables the AI
clock through SYSCTL and retains the slot until reboot. The diagnostic
reads the clock enable bit in SYSCTL. A seventh counter records a confirmed
clock stop for the affected slot. This path requires one clock stop, zero
reset attempts and zero unloads. Reopening the model after retirement
must return an I/O error. The caller must still be able to look up a pixel
in the leased camera frame and release it.

```text
python -m conformance.adapters.k210.camera_correspondence <records>
python -m conformance.adapters.k210.camera_correspondence <records> --port <port>
```

Use a board-specific records directory with the full image and ELF. The probe
runs as a diagnostic variant loaded in RAM. Its report records the reference
and diagnostic hashes, the native and script results and USERFS restoration.
The result covers an incompatible manifest version and a lost KPU completion
notification. A transfer held physically active through cancellation needs a
separate PN-07 trial.

The host observation window allows the initial SD reads of `object20` and
the retry after a confirmed reset. The Camera inference deadline and the KPU
retirement deadline remain in effect.

### SEN0305 Camera save deadlines on SD

The [RAM diagnostic](adapters/k210/sd_camera_deadline.py) uses the public
MicroPython Camera API, a real lease and the production FAT32 and SPI paths.
It feeds a solid red 16 × 16 image to the encoder to avoid storing camera
pixels on the card. The resulting BMP24 file spans two 512-byte sectors.
The card must support CMD25 and have at least two sectors per cluster.
The probe refuses to start if either `/PYDATA/Q3SDTEST.BMP` or the matching
`.TMP` name is in use.

```sh
python -m conformance.adapters.k210.sd_camera_deadline <records>
python -m conformance.adapters.k210.sd_camera_deadline <records> --port <port>
```

The first save starts at cluster 2 on a mounted volume. It has a 1,800 ms
script limit and no artificial delay or prior free-space search. After
a timeout during the search the host starts the same script again, up
to six attempts. The trace checks that a new attempt starts at the first
unread FAT sector on the same mount. The RAM hint resets on remount.
The report sets `resume_verified` only if a retry actually occurred.

During a timed BMP save, one dispatch searches at most 32 FAT sectors.
After 40 ms it yields before starting another sector. This threshold
applies between reads. A read already in progress uses the absolute
request deadline and the SD driver's transfer limits. The diagnostic
counts successful reads and rejects a gap or an incorrect read deadline.
Untimed append, audio prefetch and single-sector writes keep their
one-sector search steps.

Two more runs expire after encoding sector two and just before directory
publication. Both must report a script timeout, complete the CMD25 stop
sequence, issue no publication command, and leave the test names and
cluster free. A final run must publish the same name. Each successful
save is checked against the header and every pixel before the probe
removes its own verified file. The host checks the original USERFS
inventory after reboot.

These PN-07 observations exclude the card mount and interruption during
a sector transfer. A sector already accepted by a card can remain modified
after a timeout.

### K210 Display correspondence and overlay cleanup

The Buttons render callback and the MicroPython Display binding draw the
same RGB565 scene through the production display service. The diagnostic
records a CRC32 over the row-major, big-endian RGB565 bytes sent during a
completed full-screen ST7789 transfer, together with selected pixels and a
write count. The scorer calculates the expected result for each panel size.

The shared scene uses coordinates within the panel and clips a filled
rectangle at the right and bottom edges. The native SDK treats empty and
fully clipped rectangles as no-ops. Python rejects invalid geometry and
rejects the entire batch when any packed record is invalid. The test checks
that staging leaves the base visible, both presentation routes produce the
expected scene, and a rejected batch preserves the previously staged frame.
An uncaught script exception must remove the overlay and reveal the still
active native base without ending that native application.

```sh
python -m conformance.adapters.k210.display_correspondence <records>
python -m conformance.adapters.k210.display_correspondence <records> --bundle <target-bundle> --port <port>
```

### K210 Display command and text limits

The native Buttons render callback fills the 256-command pool and separately
fills the 1,024-byte text pool. Both native cases attempt one more command or
byte before presenting the retained drawing. The MicroPython overlay tests a
two-rectangle batch with one slot free, a single rectangle at full capacity
and a text write that would overflow after drawing its background. The scorer
checks the staged counters and the completed ST7789 transfer before and after
each rejection. It also checks presentation of both accepted frames and
restoration of the native base after script exit.

```sh
python -m conformance.adapters.k210.display_limits <records>
python -m conformance.adapters.k210.display_limits <records> --bundle <target-bundle> --port <port>
```

### K210 Lights correspondence and authority

The native Buttons callback and MicroPython use the shared Lights service to
set illumination and RGB. The RAM diagnostic reads the selected K210 timer
registers and counts writes to each PWM channel. The scorer checks the legal
endpoints, intermediate rounding and validation while accounting for native
permille, Python percentages and Python RGB bytes. It also accounts for the
active-low channel wiring on Maix Cube.

The fixture holds both channels through each route in turn and attempts to
claim them through the other. A conflict must leave the configured outputs
and write counts unchanged. Releases restore the regular settings so the
other route can retry. The observation measures PWM configuration.

```sh
python -m conformance.adapters.k210.lights_correspondence <records>
python -m conformance.adapters.k210.lights_correspondence <records> --bundle <target-bundle> --port <port>
```

### K210 Time correspondence and interruptible waits

The Buttons callback and MicroPython read the same hardware clock. The
collector brackets all script runs with native reads and records pairs of
microsecond readings around each millisecond reading. The scorer checks
truncation, zero and invalid intervals, minimum elapsed time, and the
inclusive 300-second limit.

The native callback also checks wake, cancellation and absolute deadline
ordering. Two script runs request a 300-second wait. The collector sends
HMPY STOP to the first and observes the second reach its original execution
deadline. It records the acknowledged command, the wait result, and the
terminal state separately. A fresh finite run checks re-admission. The final
RAM-only fault test freezes the readings inside the HAL wait loop and checks
bounded exit and Time fault retention using two live HAL samples taken outside
the frozen wait loop.

```sh
python -m conformance.adapters.k210.time_correspondence <records>
python -m conformance.adapters.k210.time_correspondence <records> --bundle <target-bundle> --port <port>
```

### K210 MicroPython heap and executor pressure

Use the board's full-image records and target bundle. The collector boots the
exact full binary from RAM and uses HMPY to run the fixture. It records raw
output and terminal state for seven runs, then reboots the installed firmware
and checks the USERFS inventory and file digests.

```text
python -m conformance.adapters.k210.micropython_pressure <records> <target-bundle> --port <port>
python -m conformance.runner.progressive <target-bundle>
```

The fixture keeps 2 KiB buffers live until allocation raises `MemoryError`,
records heap accounting and samples edge bytes of the held buffers. It measures
reclamation by GC and repeat allocation capacity after an uncaught allocation
failure, an explicit STOP and an expired deadline. A competing RUN while the
heap is full must return `BUSY` and preserve the running job's identity and
deadline. This PN-06 observation covers the interpreter heap, script admission
and cooperative execution. The other finite pools and stall cases need their
own observations to qualify PN-06.

### K210 MicroPython source and run limits

Use the full installed image's records and board-specific bundle. HMPY stores
the fixture programs in USERFS, verifies their lengths and digests, and runs
the 65,535-byte program at the 300,000 ms limit. Its final line produces the
completion marker. The target must reject an empty program, a 65,536-byte
program and a 300,001 ms request before changing the previous run or producing
script output. A second maximum-length run checks that admission still works.
The collector records HMPY diagnostics separately from the script's stdout.

```text
python -m conformance.adapters.k210.micropython_source_limits <records> <target-bundle> --port <port>
```

After deleting only the test programs, the collector compares USERFS against
its initial inventory. This PN-06 observation covers the executable source
buffer and the HMPY duration gate.

### K210 native deferred wakeup slots

The RAM diagnostic drives the public wakeup SDK from native Buttons callbacks.
It fills the eight slots, checks that `BUSY` leaves the ninth destination token
untouched and completes one token. It fills the freed slot again, cancels a
different token and checks both stale cases. Finally it reopens Buttons and
dispatches a token retained from the previous run and a token from the current
run through the production switcher. The trace records which wakeup callback
was reached and whether USERFS was preserved.

```text
python -m conformance.adapters.k210.native_wakeups <records>
python -m conformance.adapters.k210.native_wakeups <records> --bundle <target-bundle> --port <port>
```

### K210 External Link authority

The RAM diagnostic holds the board's External Link connector first through
native UART Logger and then through the MicroPython I²C binding. In both
directions it checks that the competing app, mode and baud commands, and
I²C scan receive `BUSY`. On Maix Cube it also checks the connector commands.
The observed mode and settings stay stable until release. The default mode
then resumes, the native route can reopen the connector, and a diagnostic
can change the baud. The observed settings changes stay in RAM. The collector
reboots the installed image and checks USERFS and the original link settings.

```text
python -m conformance.adapters.k210.external_link_authority <records>
python -m conformance.adapters.k210.external_link_authority <records> --bundle <target-bundle> --port <port>
```

This PN-03 observation covers ownership and diagnostics on the connector.
Testing bytes transferred over UART or I²C needs a wired peer.

### K210 physical DVP retirement

The RAM probe waits for a real RGB565 conversion, then closes Camera with
the transfer still active. It samples the destination and checks that the
camera lease and frame workspace cannot be acquired before `FRAME_FINISH`.
After completion a successor acquires the workspace, observes that the
sampled memory stays stable through more sensor frame edges, and can then
obtain a fresh frame lease. SEN0305 also exercises direct RGB888 capture,
releasing its owner during a transfer with preview both active and closed.
The probe measures writes in all three planes before reuse and checks the
successor's capture. It releases the preview frame before requesting another
conversion. The two-slot stream can hold a leased preview and one ready frame
at the same time, and keeps the ready frame available until a slot is free.
The collector verifies the original USERFS inventory.

```text
python -m conformance.adapters.k210.dvp_retirement <records>
python -m conformance.adapters.k210.dvp_retirement <records> --bundle <target-bundle> --port <port>
```

This PN-07 observation covers the DVP camera buffers. KPU and its DMA
channel have independent retirement paths.

### K210 physical DMA5 retirement

The RAM diagnostic withholds one KPU completion notification and verifies
that DMA5 stays active until the normal inference deadline triggers retirement.
The HAL must stop DMA5 before disabling the AI clock. Diagnostics built
for this policy record `Q03CLOCK ai=0` after reading SYSCTL. The oracle
checks older pulse-based diagnostics against the original mask, FIFO and
interrupt status readback. Both paths must keep the model and slot
quarantined, reject a new inference claim and preserve the caller's
unrelated Camera lease. The probe needs a readable SD card with
`/hackylens.kmodels/object20`.

```sh
python -m conformance.adapters.k210.kpu_retirement <records>
python -m conformance.adapters.k210.kpu_retirement <records> --bundle <target-bundle> --port <port>
```

The Maix Cube variant supplies the same model, manifest and labels from
temporary USERFS files when the board cannot mount the SD card. It substitutes
the package reads in the RAM image. Model validation, inference, physical DMA5
retirement and both Camera lease operations still run on the target. The
collector removes the fixture files and checks the original USERFS file digests
after restarting the installed image. This variant covers DMA5 and KPU
retirement with the USERFS fixture input. The SD-path trial has its own verdict.

```sh
python -m conformance.adapters.k210.kpu_userfs_source <records>
python -m conformance.adapters.k210.kpu_userfs_source <records> --port <port>
python -m conformance.adapters.k210.kpu_userfs_evidence <records> <target-bundle>
```

### Cube audio DMA retirement

The Cube RAM diagnostic plays silence and observes the physical DMA3 channel
at native application close, HMPY STOP and MicroPython run expiry. It records
the original deadline delivered to the HAL, DMA idleness before and after
the production stop routine, terminal status and a fresh successful playback.
The diagnostic uses the Recorder callback budget for its Buttons fixture.
It verifies the original USERFS files after restoring the installed image.

The HAL allows the DMA abort to finish after the caller's deadline. This
safety action is limited to 3 milliseconds and 32,768 polls. The firmware
keeps I²S clocked while DMA remains active and denies new playback or
recording until the channel becomes idle. DMA uses provider-owned staging
storage, and a timed-out call publishes no result buffer.

```sh
python -m conformance.adapters.k210.audio_retirement <records>
python -m conformance.adapters.k210.audio_retirement <records> --port <port>
python -m conformance.oracle.audio_retirement <records>
python -m conformance.adapters.k210.audio_retirement_evidence <records> <target-bundle>
```

### K210 shared Camera authority

The RAM diagnostic holds a real frame in turn through the native SDK and
MicroPython. It exercises conflicts from the other route and camera diagnostics,
compares the leased frame CRC before and after a compatible HMPY preview, and
checks that the script can retain its Camera claim after releasing its frame.
A second observation injects a native startup error after opening Camera and a
distinct error in `stop`. The runtime must preserve the startup error and retire
the camera so the next startup can acquire a frame. The probe verifies that the
board returns to the installed image with the original USERFS files.

```sh
python -m conformance.adapters.k210.camera_authority <records>
python -m conformance.adapters.k210.camera_authority <records> --bundle <target-bundle> --port <port>
```

### K210 MicroPython dispatch after stop or expiry

Use a board-specific records directory that already contains the full firmware
image and ELF. This RAM diagnostic suspends the MicroPython worker after it
publishes a light request. The service core sees the queued request only after
an acknowledged STOP, the program deadline, or the request deadline.

```text
python -m conformance.adapters.k210.micropython_dispatch_probe <records>
python -m conformance.adapters.k210.micropython_dispatch_probe <records> --port <port>
python -m conformance.adapters.k210.micropython_dispatch_probe <records> --bundle <target-bundle>
```

The probe records the published request deadline and whether the dispatcher
accepted the request, entered the LED operation or acknowledged cancellation.
The run-expiry case gives the script a shorter limit than the LED operation
and checks that the mailbox carries the script's deadline. The script
distinguishes a stopped or expired run from a request timeout during an active
run. A fresh run exercises
normal LED dispatch. The collector reboots the installed firmware, compares
USERFS with its initial contents and saves observations in
`dispatch-observations.json`. The Progressive runner scores the recorded
dispatcher fields as a scoped PN-07 observation.

### K210 resource limits under concurrent load

The [PN-06 pressure fixture](fixtures/resource_budgets.json) covers the
versioned K210 limits, execution slots and the additional input, display,
mailbox and frame arena capacities exercised by the trial. Use a fresh copy
of the target bundle including its admission and recovery records. Copy the
corresponding image.json to a new records directory for each board.

```text
python -m conformance.adapters.k210.resource_probe <records>
python -m conformance.adapters.k210.resource_collect <records> <bundle> <port> <attempt>
python -m conformance.adapters.k210.resource_host <records> <bundle>
python -m conformance.runner.progressive <bundle>
```

Each run of the diagnostic uses RAM. Buttons occupies the foreground while
MicroPython tests its stack guard, output ring and single mailbox. The RPC
producer cancels a full request before peripheral dispatch. A second producer
attempts admission at that boundary. The script draws before pressure, while
the frame arena is occupied, and immediately after release. The three layouts
are scratch plus PNG, two QVGA slots plus the model tail, and two VGA slots.
No image sensor, inference or DMA operation is required for these allocation
tests. A busy overlay is expected only while the shared workspace is occupied.
The [oracle](oracle/resource_budgets.py) recomputes the full retained byte
patterns, checks output loss, verifies the active native state across script
failures and checks another full cycle after retirement.

The target rejects the oversized file before opening an upload. A host trial
compiles the same staged USERFS and LittleFS sources with RAM-backed flash
for accepted 256 KiB files, busy and oversize requests, abort and readback.
A simulated panel tests the staged K210 dirty list and borrowed view. The
physical launcher reaches the maximum possible visible entries for that
configuration, including all eight pins. The runner separately requires
the previous pressure, admission, time, recovery, launcher and display cases.
These results cover resource budgets. Device quiescence and propagation of
the earliest deadline are assessed under PPA-11 and PPA-12.

### K210 application admission, stop and failure

The [PPA-13 trial](fixtures/admission_stop.json) starts Buttons through
the menu and runs MicroPython from RAM. Direct native admission while the
menu still owns BASE is a separate conflict test. The diagnostic injects
a failed application start, an event error followed by a stop error, an
executor submission failure after OVERLAY acquisition and a delayed worker
return after a Python exception. An LED request remains queued across STOP,
run expiry or request timeout. A competing start checks the two handoffs.
Replaying a native wakeup before and after restart checks its generation.

Use a fresh copy of the existing target bundle. Under the original
qualification directory, create a trial directory with one records directory
per board. Copy that board's image.json into its records directory. Keep
the original board-specific registry-elf.json and the release build in place.
Use a new attempt name and an idle board for each physical capture.

```text
python -m conformance.adapters.k210.admission_probe <records>
python -m conformance.adapters.k210.admission_collect <records> <bundle> <port> <attempt>
python -m conformance.adapters.k210.admission_bundle <records> <bundle>
python -m conformance.runner.progressive <bundle>
```

The [oracle](oracle/admission_stop.py) checks the release and diagnostic
identities, all 39 steps, both USERFS inventories and the return to stock
firmware. The runner also replays 17 controlled host fault cases and requires
the physical pressure, wakeup, Time, recovery and board-specific retirement
evidence. Native callbacks must return to the cooperative dispatcher.
MicroPython recovery uses the recorded WDT1 trials. The published request
deadline has its own PPA-12 verdict even when cancellation prevents a write.
The overall runner returns 1 if any requirement fails.

### K210 operation deadlines and terminal results

PPA-12 covers the [declared operations](fixtures/progress_bounds.json) in
the Sky Glide profile. Run the collector with the release checkout and its
matching host harness after the physical resource, admission and dispatch
trials. The first argument points to the source tree of the measured image.

```text
python -m conformance.adapters.k210.progress_bounds <release-source> <bundle>
python -m conformance.runner.progressive <bundle>
```

The [oracle](oracle/progress_bounds.py) compares the source fingerprints
with the public service boundary and checks the configured limits separately
from the measured times. PN-06 requires the pressure and reuse trials, a
bounded 5 ms Time slice, cancellation, and fault retention after a stalled
or regressing clock. PN-07 checks the absolute deadline at handoff and after
a 300 ms queue delay. Reaching the limit prevents a new Lights write. A
partial UART write must preserve the first byte and the original error.
The next request can write only after acknowledgement. Teardown has one
separate 500 ms safety budget across the script providers and a 100 ms
native budget. It cannot restart ordinary work. The scorer requires physical
DVP and KPU retirement on SEN0305 or audio DMA retirement on Cube in addition
to the host fault cases, independent Lights trials and watchdog recovery.

This profile does not cover every SDK operation. SD card metadata, all
possible active-sector failures, capture on a broken camera and arbitrary
third-party callbacks are outside the claim. A missing observation leaves
the corresponding requirement incomplete. A contradictory observation fails it.

### K210 resource ownership

The [PPA-10 profile](../docs/implementation/K210_OWNERSHIP.md) combines
PN-03 exclusion with PN-07 lifetime and fault checks. Use a separate records
directory for each full image. Build the diagnostic against its release
ELF. Collect a RAM trial before installing the candidate and repeat it after
the verified installation. The collector temporarily uploads fixture scripts
and compares the original and restored USERFS inventories.

```text
python -m conformance.adapters.k210.ownership_build <records>
python -m conformance.adapters.k210.ownership_collect <records> <port> ram
```

After installation, record the board-specific boot payload and readback.
Run the remaining board trials, including progress bounds, before attaching
the two ownership observations.

```text
python -m conformance.adapters.k210.ownership_collect <records> <port> installed
python -m conformance.adapters.k210.ownership_evidence <records> <installation> <bundle>
python -m conformance.runner.progressive <bundle>
```

The [oracle](oracle/resource_ownership.py) checks release call sites and
service tables against the installed bytes. It checks the native and camera
lighting paths separately. A failed mixed claim must produce zero PWM writes,
even if a later write would restore the same duty cycle. The workspace
probes compare seeded data across launch, stop, exception and expiry. The
board controls require live DVP and KPU traces on SEN0305 and live PCM and
DMA3 traces on Cube. The lighting probe never starts a camera sensor.

### K210 Display and Time dual execution

For a Sky Glide pair, use the following PN-01 route in a fresh bundle. The
native-only build must already exist. The board must be idle.

```text
python -m conformance.adapters.k210.display_dual_execution <records> <bundle> --port <port>
```

The collector edits one script in place, checks both readbacks and records
the run IDs, dimensions, clock and interpreter version. It then launches
Sky Glide in the installed image and a native-only RAM control. The scorer
checks the UART screenshot CRC and twelve RGB565 points in each LCD shadow
frame, plus the linked SDK entry points, original boot state and USERFS.
The paired Sky Glide replay, Display and Time traces and
[configuration](fixtures/sky_glide_display_configuration.json) are mandatory.
The Camera route keeps its own fixture and cannot be combined with this one.

### K210 configuration admission and persisted identity

Build and collect with the board's existing full-image records and bundle.
Build the two boards sequentially because the K210 build tool generates one
shared MicroPython embed package. The two diagnostic images run from RAM.

```text
python -m conformance.adapters.k210.configuration_probe <records>
python -m conformance.adapters.k210.configuration_probe <records> --bundle <host-bundle> --port <port>
python -m conformance.adapters.k210.target_declaration <records> <host-bundle>
python -m conformance.runner.progressive <host-bundle>
```

The [admission fixture](fixtures/configuration_admission.json) requires Color
Tracker with Display disabled and observes rejection before build writes or
tool launches. On each board the probe encodes a reordered menu and PONG
autostart ID through the firmware's settings codec. It saves that test payload
as a temporary USERFS file. The collector boots the installed image and
verifies the saved payload before loading the second RAM image. The second
build disables PONG and excludes the
accelerometer. It reads and applies the same bytes through the production codec
and retains the reserved PONG ID. AprilTag keeps its identity and computes the
expected optical range from a fixed decoded detection while acquiring live
previews. The payload is applied in RAM. The collector deletes the test file
and confirms the original USERFS contents after booting the installed image.

The [declaration fixture](fixtures/versioned_configuration.json) checks the
actual image and native descriptors against the build attestation, binding
versions, configured limits, execution policy, running HMPY observations, and
paired workload trace hashes for the same target.

Use `--registry <registry-elf.json>` with `target_declaration` to reuse the
recorded registry inspection and its companion `configuration-declared-build.json`.
The collector checks both against the exact ELF, attestation and target build
declaration before attaching the running evidence.

For the optional accelerometer fallback only, the reduced RAM build can
use `--calibration-field` at build time. Its
[RGB565 input](adapters/k210/configuration_frame.c) replaces the absent
camera at the preview boundary. The original AprilTag controller and
renderer still present the preview and perform the calibrated measurement.
The scorer checks the source fingerprints, both field endpoints, presentation
count and release of every input. This is evidence of configuration fallback
only. It cannot establish sensor, DVP or Camera service functionality.

### Object Gate source portability across K210 boards

After collecting the Object Gate traces on both boards, attach the paired
source and runtime evidence to their bundles.

```text
python -m conformance.adapters.k210.portability <records-base> <sen-bundle> <cube-bundle>
python -m conformance.runner.progressive <sen-bundle>
python -m conformance.runner.progressive <cube-bundle>
```

The [portability fixture](fixtures/k210_portability.json) declares task-level
semantic compatibility and source portability of Object Gate between SEN0305
and Maix Cube. The scorer independently evaluates the original per-board
traces and compares the gate's occupancy, entry count and overlay color on
each input. Each board uses its logical frame coordinates. The report records
source fingerprints and installed-image identities for both boards.
Architecture portability remains unqualified.

## Historical v0.1 and v0.2 evidence

The [v0.1 conformance plan](../docs/spec/v0.1/CONFORMANCE.md) defines 20 scenarios.
Its runner scores host observations for CT-02, CT-03, CT-04, CT-05,
CT-06, CT-07, CT-08, CT-09, CT-11, CT-14, CT-17, CT-18 and CT-20.
The [requirement matrix](../docs/spec/v0.1/requirements.csv) determines which
requirements appear in each report. Current reports can expose violations and
record partial coverage. Full Core qualification requires additional cases,
structural evidence and target observations.

### Reproduce the v0.1 host observations

Run from the repository root with Python 3.11 or newer and a host C compiler.
Set `CC` to select a compiler compatible with GCC-style options. Give collection
a new output directory for each run.

```text
python -m conformance.runner.run --check-matrix
python -m conformance.adapters.k210.collect build/conformance/k210-host
python -m conformance.runner.run build/conformance/k210-host
python -m conformance.mutations.time build/conformance/time-mutations
python -m conformance.mutations.lifecycle build/conformance/lifecycle-mutations
python -m conformance.mutations.external_link build/conformance/external-link-mutations
python -m conformance.mutations.shared_script build/conformance/shared-script-mutations
```

The collector compiles the K210 Time provider against a controlled clock and
wait interface. It compiles the production native runtime with test providers
and hooks for scope preparation and cleanup. Lights uses the K210 binding
with observable driver effects. Composition runs the production manifest
loader and service selection against controlled inputs. It compiles the
resulting registry and observes runtime lookup of persisted identities. The
connector fixture runs the production provider against a simulated peripheral
that holds caller receive storage until completion or driver stop. Shared
Script uses the production capability bridge and the same Lights provider as
native code. A controlled scheduler exercises admission, cancellation and
cleanup. A separate runtime fixture supplies a VM stub and delays the
executor's acknowledgement independently of worker exit. The adapters emit JSONL events
with arguments, clock samples, observed effects and result categories. The
Python runner consumes the bundle by itself. It never invokes the firmware,
imports the collector or interprets a firmware test banner as an outcome.

Exit code 0 means the observations in the requested bundle passed. Code 1
means a check identified a violation. Code 2 means required input did not
support a verdict. Reports retain separate requirement and observation
statuses. A requirement can remain `NOT RUN` when an observation passes.

### Legacy bundle format

- [Manifest schema](schema/implementation_manifest.schema.json) describes the
  implementation, revision, source variant, environment, evaluated scopes and
  limits. `changed_inputs` lists fingerprinted inputs that differ from `HEAD`.
- `traces/<fixture-id>.jsonl` contains the JSON objects observed in the fixture.
  Each trace carries observations for one invocation with fresh test state.
- [Result schema](schema/result.schema.json) describes requirement results,
  independent check verdicts and SHA-256 evidence references. Both JSON and
  a Markdown view are written into the bundle.

Text fingerprints use LF line endings. Fixture and runner hashes distinguish
the suite revision from the build inputs. The [Time fixtures](fixtures/time.json)
specify clock stimuli, requests and independent outcomes. The
[composition fixtures](fixtures/composition.json) prescribe build inputs and
expected registry and admission observations. The
[lifecycle fixtures](fixtures/lifecycle.json), [Lights fixtures](fixtures/lights.json),
[External Link fixtures](fixtures/external_link.json), [Shared Script fixtures](fixtures/shared_script.json)
and [script runtime fixtures](fixtures/script_runtime.json) list actions and
required external observations. The K210 collector also opts into the
[lifecycle fault fixtures](fixtures/lifecycle_faults.json). They exercise
timer clock faults, cadence overflow, and render and presentation errors.
The extended timer-overrun case also checks the runtime's retained error.
Archived bundles select their fixtures by the manifest fingerprints.

The [dispatch fixtures](fixtures/lifecycle_dispatch.json) probe a competing
runtime and reentrant calls from start and event callbacks. They score both
the nested request result and the live instance's subsequent dispatch and
retirement.

The [scope fixtures](fixtures/lifecycle_scope.json) observe one teardown
deadline at `stop`, each held typed provider and the cleanup hook. They
also probe claims during runtime-close and stop, partial preparation,
local provider failure and reuse. The K210 host collector uses the GNU
linker's `--wrap` option to record calls at these provider boundaries.
Lights and Display use their portable implementations with controlled
backends. External Link uses a test backend for this lifecycle fixture.

The [wakeup fixtures](fixtures/lifecycle_wakeup.json) try a changed value,
foreign instance fields, duplicate delivery, same-value reissue and direct
runtime dispatch. Rejected completions must leave event sequencing intact.
The normative runtime harness separately checks cancellation, capacity,
identity exhaustion and reinitialized runtimes.

The repeated Shared Script case checks that
one pending request blocks another and that both script-owned light channels
can be reclaimed after each of 32 cycles. An adapter for
another implementation can emit the same events and use the scorer with its
own manifest and limits.

Time, lifecycle, connector and Shared Script mutations are compiled from temporary source
copies. Each experiment scores the unmodified build before measuring
detection. The summary
records expected failures, observed failures and the source fingerprint for
each mutation. The output also contains the control, verdicts and raw traces.

### Historical reports

The [K210 baseline report](reports/k210-0.9.0-host-baseline/report.md) records a
runtime-close event timestamp of zero after an earlier event in the same
instance, violating `LIF-03`. It also records a rejected script start replacing
a prior exception with `busy` before executor acknowledgement, violating
`ERR-02`. The
[working-tree candidate report](reports/k210-0.9.0-host-timestamp-candidate/report.md)
repeats the same observations after both fixes. The host tests use simulated
peripherals and controlled scheduling. Physical recovery and board behavior
still require target observations.

The [K210 target build record](reports/k210-0.9.0-target-builds.json) identifies
the SEN0305 and Maix Cube images by SHA-256. It records the base revision,
four staged source overrides, the toolchain, declared limits, selected
bindings and per-app descriptor limits. Generate it from the checkout used
for the cross-builds after building both targets.

```text
python -m conformance.adapters.k210.describe_build <checkout> <output.json>
```

Inspect the linked native registry for each full K210 image with an ELF-aware
GNU `objdump` on `PATH`. The check reads the actual table pointers and count
and verifies that the table and all attested descriptors occupy allocated
read-only sections. To compare embedded IDs, lifecycle entry pointers,
state capacities and scheduling limits with the build declaration and raw
manifests, pass the matching cross-build record and manifest directory.

```text
python -m conformance.adapters.k210.registry_elf <image.elf> <image.attestation.json> <output.json>
python -m conformance.adapters.k210.registry_elf <image.elf> <image.attestation.json> <output.json> --build-record <cross-build.json> --app-manifests <checkout>/firmware/src/apps
```

The [Lights overhead experiment](benchmarks/README.md) records separate
Maix Cube measurements for the raw, provider, owned and MicroPython paths.

The [Maix Cube WDT1 repeat](reports/k210-0.9.0-cube-wdt1/report.md) records
the physical STOP branch of CT-19, including reset cause, file survival
and restoration.

## K210 safe completion and reuse

The [borrow contract](../docs/implementation/K210_BORROWS.md) lists capacities,
access, layout and return points. PPA-11 requires the PN-07 lifecycle and
ownership observations, the matching board's physical retirement evidence,
two RAM boots and a controlled mailbox collision. The RAM probe delays
the abort command while reading the real channel enable, busy and destination
registers. One boot exercises UART and one exercises I²C target reception.
Each covers retry and forced retirement. Only reset clears quarantine.

Use `safe_reuse_build.build(records)` on the verified release, then
`safe_reuse_collect.collect(records, port, mode, attempt)` for modes
`uart` and `target`. Use a fresh copy of the previous bundle for the same
image. Call `safe_reuse_evidence.attach(records, bundle, attempt, safe_reuse_evidence.capture(source))`
and run `python -m conformance.runner.progressive <bundle>`. The runner
checks raw observations and their source and image identities. An older
bundle without these additional observations cannot receive PPA-11 credit.
