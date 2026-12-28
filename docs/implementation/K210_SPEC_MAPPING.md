# K210 implementation mapping

This is the reference implementation record for [Progressive Programming
Architecture 0.3.0](../spec/v0.3/README.md). The source survey uses firmware
1.0.0 at `0a5d881`. The tagged image tests and earlier experiments have
their own revisions and configurations. This mapping records observations,
implementations and gaps. A conformance verdict requires the specified
[evidence](../spec/v0.3/CONFORMANCE.md).

The current target tests collect image-specific evidence for the full SEN0305
and Maix Cube configurations. Their qualification bundles include
[dual Camera execution](../../conformance/README.md#k210-dual-camera-execution-on-hardware),
[Object Gate frame comparisons](../../conformance/README.md#k210-object-gate-migration),
[Object Gate source portability](../../conformance/README.md#object-gate-source-portability-across-k210-boards),
[configuration admission](../../conformance/README.md#k210-configuration-admission-and-persisted-identity),
[WDT1 recovery](../../conformance/README.md#k210-wdt1-recovery-on-hardware) and
[launcher persistence](../../conformance/README.md#k210-launcher-persistence-on-hardware).

## How K210 realizes the architecture

The [Sky Glide correspondence and authority checks](../../conformance/README.md#matched-sky-glide-operations-and-authority)
evaluate PPA-03 and PPA-04 over the matched service domain recorded in the
paired target declaration. Results are limited to the five Display and Time
operations used by the burst replay. Work on other services in the table
below remains separate. The host claim tests use the production providers
with a simulated LCD and clock. The release images and physical panel and
time captures are checked separately.

| Requirement | Observed implementation and evidence | Scope or remaining work |
| --- | --- | --- |
| PPA-01 | [MicroPython runtime](../../firmware/src/services/micropython_runtime.c) runs programs submitted by [HMPY](../../firmware/src/services/hmpy_session.c) or selected in the MICRO-PYTHON app. [App Runtime](../../firmware/src/app_runtime/runtime.c), the App SDK and the generated registry run native C/C++ entries. [SEN0305 1.0.0 hardware checks](../releases/v1.0.0.md#verification) exercised both routes. | A full K210 build contains both routes. A build with MicroPython removed tests native independence. PN-01 also calls for an observed edit/rerun and matched native-service launch on the same identified configuration. |
| PPA-02 | The [migration guide](../PYTHON_TO_C.md#shared-camera-domain-on-k210) declares the common camera domain, units, result mappings and lease rules. The [Camera correspondence fixture](../../conformance/fixtures/camera_correspondence.json) names the compared operations, including model loading and inference. | Bind the complete supported subset and paired workloads to the exact configuration. |
| PPA-03 | The [Lights fixture](../../conformance/README.md#k210-lights-correspondence-and-authority) checks endpoint values, rounding and rejected writes in the physical PWM registers on both boards. The [Camera diagnostic](../../conformance/fixtures/camera_correspondence.json) on SEN0305 exercised both public entry points, including incompatible manifests, inference, timeout, quarantine and release of a previously acquired frame. The [Display fixture](../../conformance/README.md#k210-display-correspondence-and-overlay-cleanup) compares native and MicroPython RGB565 transfers, clipping, staging and rejection of invalid batches. | Repeat the clock shutdown trial on Cube with a working camera and verify the remaining claimed service operations. |
| PPA-04 | Typed bindings, camera and storage paths below converge before hardware or shared mutable state. The [Lights fixture](../../conformance/README.md#k210-lights-correspondence-and-authority) exercises contention in both directions and verifies unchanged PWM registers and write counts. The [camera session](../../firmware/src/services/camera_session.c) blocks native camera entry, sensor configuration and diagnostics that pause capture while a client owns Camera or a frame lease remains outstanding. | Inspect each claimed service route and its diagnostics. The capture, detector and storage paths have different physical boundaries. |
| PPA-05 | The repository contains three [paired workload studies](#paired-workloads) with Python prototypes, C ports and public service dependencies. The migration guide also provides the color tracker example. | Studies use earlier or opt-in builds when stated. Require the paired application, firmware identity, hardware assumptions and observed operation paths for any versioned claim. |
| PPA-06 | The paired host fixtures exercise parser/state logic, and earlier board studies compare matching task outputs. Same-input checks include boundaries such as CRC rejection and sequence wrap, excluded detections and gate re-entry, collision and restart. | Host CPython plus C core comparisons do not exercise either complete K210 app route. Digests are bounded to their named fields. Repeat complete pairs on the configuration claimed, using the specified effect-level oracle. |
| PPA-07 | Bundled apps use the SDK and permitted portable firmware interfaces. [Board descriptors](../../boards/) supply routes. [K210 providers](../../platforms/k210/capabilities/) and the [HAL](../../platforms/k210/hal/) own hardware interaction. [The bridge transport](../../firmware/src/services/micropython_binding_transport.c) contains the uncached alias and fences. The MicroPython bridge reads drawing bounds via the public Display session. | The bridge still references firmware-private camera/SD/audio services, shell state and bundled font metrics. For a shared-operation claim, document the stable typed boundary or record where it is missing. PN-05 also requires inspection of the linked execution routes. |
| PPA-08 | The paired studies exercised both routes on SEN0305 and Maix Cube, which have different I/O routes/display geometries and both use K210. The UART Logger and Object Gate archives record matching script hashes across boards and identify the native test images. Earlier NodeMCU evidence in the separate workspace covers the portable native lifecycle. | A script hash does not fingerprint the native build input. A native source-portability claim needs its own unchanged source and build evidence. The NodeMCU run covers a single execution route. Full Progressive architecture portability remains unqualified. |
| PPA-09 | The [pressure trial](../../conformance/README.md#k210-resource-limits-under-concurrent-load) checks two cycles of native state, stack, output, RPC, input and frame reuse with an active native peer. Earlier physical evidence includes the [128 KiB heap](../../conformance/README.md#k210-micropython-heap-and-executor-pressure), [65,535-byte source](../../conformance/README.md#k210-micropython-source-and-run-limits), [eight wakeups](../../conformance/README.md#k210-native-deferred-wakeup-slots) and [Display limits](../../conformance/README.md#k210-display-command-and-text-limits). | The staged file service uses RAM-backed flash on a PC for maximum-size writes. The host LCD tests dirty rectangles and view capacity. Physical K210 measurements cover the shared frame arena without operating a camera or DMA. |
| PPA-10 | The [ownership profile](K210_OWNERSHIP.md) identifies the authority and lifetime of each tested resource. The [PN-03 and PN-07 checks](../../conformance/README.md#k210-resource-ownership) combine release call sites, both claim orders, PWM write counts, live workspace contents, fault recovery and device retirement. | The full claim requires the matched image and board controls. SEN0305 supplies camera, DVP and KPU evidence. Cube supplies PCM playback and DMA3 evidence. The camera lighting probe on Cube covers only the lighting service. |
| PPA-11 | The [borrow contract](K210_BORROWS.md) and [PN-07 procedure](../../conformance/README.md#k210-safe-completion-and-reuse) cover failure, expiry, stale dispatch, ownership and physical retirement. Both boards kept UART and I²C target staging isolated during delayed DMA abort. The release-specific controls require DVP and DMA5 on SEN0305 and DMA3 playback and DMA0 display on Cube. | Cube live capture, microphone and SD-dependent work remain outside this profile. |
| PPA-12 | The [Time fixture](../../conformance/README.md#k210-time-correspondence-and-interruptible-waits) checks monotonic conversion, absolute deadlines, STOP and stalled-clock detection on both boards. The MicroPython mailbox publishes the earlier of the request deadline and the run deadline. Host tests check that UART, I²C and Display receive this limit, that I²C keeps its shorter wire limit, and that SD carries the same limit through single-sector writes and final directory publication. The shared Camera vision service checks the inference deadline before polling and again before publishing a result. A host clock fault test preserves the reported error and continues retirement without resuming UART output. [Model retirement](../../firmware/src/services/ai_model_runtime.c) preserves the earliest supplied deadline. [Cube Audio retirement](../../conformance/README.md#cube-audio-dma-retirement) checks the original deadline through the native and MicroPython routes, and the HAL bounds the safety wait for an active channel separately. | The [SEN0305 SD trial](../../conformance/README.md#sen0305-camera-save-deadlines-on-sd) verified same-budget retries across a partially scanned FAT, expiry between two BMP sectors, expiry before directory publication and successful reuse. Open cases include the card mount, FAT metadata writes, expiry during an active sector transfer and the Cube camera path. Complete the remaining producers' physical budget and retirement checks. Native callback bounds rely on the cooperative runtime contract. |
| PPA-13 | The [admission and stop trial](../../conformance/README.md#k210-application-admission-stop-and-failure) checks both routes on SEN0305 and Cube. A failed native start, a refused worker submission, a callback failure, a held request and a delayed executor acknowledgement all allowed subsequent reuse. The other route retained its state and deferred work. | The result covers the cooperative native runtime and the MicroPython executor with WDT1 recovery. Each board also needs its own hardware retirement records. Request budget propagation is checked separately under PPA-12. |
| PPA-14 | [App composition](../../tools/app_composition.py) and the [board port contract](../spec/BOARD_PORT.md) constrain enabled services and persisted IDs. Build attestations identify image and capabilities. | A complete Progressive declaration still needs matched operation domains, capacities and policies aligned with exact paired workloads and target evidence. |
| PPA-15 | [Watchdog evidence](../WDT_HARDWARE_ACCEPTANCE.md) covers earlier diagnostic builds, suppression and retained data for the tested reset. | Optional. Scope reset behavior to the identified fault model. A full 1.0.0 recovery claim needs its own target evidence. |
| PPA-16 | [Launcher code](../../firmware/src/core/hk_menu.c) caps displayed entries at 24 and [userfs](../../firmware/src/storage/userfs.c) can accept eight pins independently. The older Cube case used 18 native entries and hid two accepted pins. | Optional. The independent limits remain in current code. A full-menu pin and remount check is needed before claiming reachability. This is separate from runtime admission. |

## Open implementation findings

1. **Error correspondence.** Establish the precise public domains and
   observe each outcome that leads to a distinct client action. The Camera
   fixture checks when to correct arguments, wait for a frame, replace a
   stale lease or select a supported detector source.
2. **Boundary dependencies.** The bridge reads display geometry through the
   typed Display session and still uses firmware shell state in admission
   paths. The K210 native shell opens BASE at app start. Inspect the resulting
   linked routes before claiming the general public boundary.
3. **Launcher reachability.** The current full Cube configuration selects
   18 visible native apps. The current pin API can accept eight scripts and
   has a check for pin storage only. Menu presentation truncates the total
   at 24. From the implementation, two of eight successful pins have no
   entry when the full set is present. The older Cube experiment observed
   the loss after remount. Reproduce it on an exact new build when evaluating
   the optional PPA-16 claim.
4. **KPU timeout.** Older DMA5 trials on both boards read `0x07` after
   writing the expected `0x1a` FIFO threshold during reset. In a separate
   SEN0305 trial the first KPU write after a reset pulse stalled. Holding
   reset asserted instead coincided with an illegal instruction trap on
   core 1 during MicroPython execution.

   The [K210 HAL](../../platforms/k210/hal/hal_kpu.c) now disables the AI
   clock once DMA5 is idle and keeps the slot and model quarantined until
   reboot. A RAM diagnostic on SEN0305 confirmed one clock stop, zero
   reset attempts and zero releases of the affected model on both routes.
   After a successful inference the diagnostic suppressed the next
   completion notification. Both callers saw a timeout, then busy, then
   an I/O error. Each could still read a pixel and release its frame.
   A separate run with DMA5 physically active confirmed that the channel
   stopped before the clock was disabled. The Cube camera did not respond
   during the current trials, so this result is specific to SEN0305.

## Direct DVP capture on SEN0305

The [planar input service](../../firmware/src/services/camera_ai_input.c)
holds the RGB888 slot until the camera stream delivers the finish callback for
that conversion. Cancelling or releasing the software owner stops new writes
from being scheduled for that owner. The in-flight conversion can finish and
its image is discarded. The RGB addresses are set as part of starting a new
direct conversion.

In two SEN0305 RAM trials the DVP stayed active after the owner released the
slot. One trial left preview running and the other closed the camera first.
Both denied a second claim until hardware completion and observed changes in
all 16 sampled bytes of each plane during that interval. After completion the
successor acquired the slot, observed that later preview frames left the
cleared samples intact and obtained a new direct capture. The separate RGB565
frame-buffer check also passed on SEN0305 and Maix Cube.

## Camera ownership and preview

Native SDK and MicroPython camera sessions use the same
[Camera client](../../firmware/src/services/camera_client.c). Diagnostics that
can reconfigure or pause capture use the same control check as native camera
launch. This includes sensor probe, register reads that select a sensor bank,
colorbar control and the raw UART snapshot. A live camera claim blocks those
commands even between frame leases.

HMPY's smaller read-only camera preview borrows a separate ready frame and
releases it after copying pixels into its transfer buffer. With only one ready
slot left, the capture interrupt keeps that frame available to the reader
until a slot becomes free. This prevents a continuous stream from taking the
only readable frame back before a compatible request can borrow it.

## External Link ownership

Native UART Logger and hosted MicroPython claim the same
[External Link service](../../firmware/src/services/external_link_service.c).
On SEN0305 and Maix Cube, each route received `BUSY` when trying to open the
connector held by the other. Mode and baud diagnostics and the I²C scan also
returned `BUSY`. On Cube the connector-selection diagnostics did the same.
The active mode, saved defaults in memory and settings dirty count stayed
stable in both orders. After release the default mode resumed, a new native
claim succeeded and the baud diagnostic could update the setting.

The RAM diagnostic logged provider state and suppressed settings writes to
flash. A reboot restored the original link settings, and the USERFS inventory
and file digests matched their initial values. The connector had no external
peer, so the trial covers arbitration and configuration changes and leaves
peer I/O behavior to a separate test.

## Shared operations and legal differences

| Service | Observed paths to shared implementation | Scope of comparison |
| --- | --- | --- |
| Time and Input | Native context/runtime uses `hk_time_service` and `hk_input_service`. Python bindings use the typed Time calls and the bridge reads the same debounced Input state. | Compare monotonic time over a declared domain and corresponding logical input states. Timer callbacks, event cursors and Python polling have separate contracts. |
| Lights | Native `hk_app_context_lights` and script claims call `hk_lights_open` and typed operations on the same provider and channel authority. | Python percent maps to permille. The trace's 63% fixture is 630 permille. Apply composed RGB conversion and on/off support within the advertised range. |
| Display | [Native runtime integration](../../firmware/src/runtime/app_runtime_integration.c) and the Python overlay API use the same K210 Display service. Native owns BASE transactions and Python uses OVERLAY edits. | Compare declared colors, logical placement and effects of explicit presentation. Plane ownership, clipping subset, retained batches and timing may differ. |
| External Link | The App SDK and Python bridge call the typed External Link provider with board-selected transport. UART Logger uses this shared implementation and the common SD writer. | Compare UART modes, bytes, partial progress and flow control where available. A simulated DMA trace and a physical external peer verify different effects. |
| Camera and vision | [Native camera SDK](../../firmware/src/runtime/camera_sdk.c) and the bridge use `camera_client_open` and the same frame authority. Leased vision routes share camera/decoder/model services. Published detector snapshots reach both through `hk_vision_read`. | Python `None` and native `HK_PENDING` can represent frame progress. Compare logical rotated coordinates and lease behavior. KPU/decoder input handling per workload remains explicit. |
| Data and audio | [Native data SDK](../../firmware/src/runtime/data_sdk.c) and the bridge share `script_sd_store`. Audio entry points use the common owner/service on supported Cube builds. | Compare consumed bytes and committed files in the declared failure model, or PCM format and buffer ownership. Neither discloses raw native pointers to script code. |

## Paired workloads

| Workload | Transfer and evidence | Interpretation |
| --- | --- | --- |
| [UART Logger](../UART_LOGGER_STUDY.md) | The [Python prototype](../../examples/uart_logger.py) and [C parser/history](../../firmware/src/apps/uart_logger/uart_logger_core.c) retain CRC/framing, sequence rules, history and CSV rows. The host parity test includes malformed frames and wrap. Earlier peer and SD runs record matched parser replay digest `1974799667` and distinguish sampled/recorded effects from display updates. | Live workloads vary in misses and delay. A CRC digest or sampled plot alone cannot establish equality of all recorded outputs. |
| [Object Gate](../OBJECT_GATE_STUDY.md) | The [Python prototype](../../examples/object_gate.py) and [C gate core](../../firmware/src/apps/object_gate/object_gate_core.c) carry class threshold, normalized coordinates, occupancy/debounce and entries. On-board replay uses the shared model/detector rather than a reimplementation. Raw runs compare digests and observed two entries within each board. | The digest includes logical canvas and detections, so values can differ across board orientations. Gate and model timing measure different parts of the workload. |
| [Sky Glide](../SKY_GLIDE_STUDY.md) | The [Python prototype](../../examples/sky_glide_py.py) and [C game core](../../firmware/src/apps/sky_glide/sky_glide_game.c) transfer fixed-step game state, scoring, collision and draw geometry. Host checks compare states and rectangles, and older board replay reports digest `1f4800`. | BASE/OVERLAY and batching affect frame cadence, input latency and memory. Logic replay agreement does not quantify interactivity or establish a universal native speedup. |

The empirical question is whether valid application behavior can be carried over
while reusing device services and meeting a concrete resource envelope.
Attribute measured time and memory to the actual path and configuration.
These three K210 workloads delimit the evidence. They do not establish that
one language or implementation strategy always performs better. Use the
[raw study records](../research/) and [Lights overhead study](../../conformance/benchmarks/README.md)
to keep application logic, binding cost and provider effects separate.

- The UART archives contain five successful parser replays per route and
  board, all with the same digest. The live UART/SD experiments instead
  measure completed updates, partial appends and presentation timing.
- All 20 Object Gate replays observed two entries. The digest was constant
  within each board and differed by board orientation. On Cube the reported
  shared model interval was approximately 12.69 ms per frame for both routes,
  while gate and display costs differed. This separates reused model execution
  from the cost of the chosen app bindings.
- All 30 Sky Glide fixed-step runs observed the same digest. The frame replay
  and memory runs vary the number of display calls and distinguish native
  image/static memory from interpreter heap samples. These measures address
  different resource costs and carry their own units and scope.
