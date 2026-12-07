# K210 implementation mapping

This is the reference implementation record for [Progressive Programming
Architecture 0.3.0](../spec/v0.3/README.md). The source survey uses firmware
1.0.0 at `0a5d881`. The tagged image tests and earlier experiments have
their own revisions and configurations. This mapping records observations,
implementations and gaps. A conformance verdict requires the specified
[evidence](../spec/v0.3/CONFORMANCE.md).

## How K210 realizes the architecture

| Requirement | Observed implementation and evidence | Scope or remaining work |
| --- | --- | --- |
| PPA-01 | [MicroPython runtime](../../firmware/src/services/micropython_runtime.c) runs programs submitted by [HMPY](../../firmware/src/services/hmpy_session.c) or selected in the MICRO-PYTHON app. [App Runtime](../../firmware/src/app_runtime/runtime.c), the App SDK and the generated registry run native C/C++ entries. [SEN0305 1.0.0 hardware checks](../releases/v1.0.0.md#verification) exercised both routes. | A full K210 build contains both routes. A build with MicroPython removed tests native independence. PN-01 also calls for an observed edit/rerun and matched native-service launch on the same identified configuration. |
| PPA-02 | The [MicroPython API](../MICROPYTHON_API.md), [native App SDK](../spec/APP_SDK.md) and [migration guide](../PYTHON_TO_C.md) identify shared operations and board availability. | A 0.3.0 claim needs an explicit supported subset and a paired workload bound to the exact configuration. The API lists are wider than any observed pairing. |
| PPA-03 | The bridge maps units and statuses, for example illumination percent to permille. Cross-binding host traces observe the same value, relevant validation and resulting effects on Lights. Some progress and errors map to Python return values or exceptions. | Display and External Link collapse `HK_ERR_FEATURE_UNAVAILABLE` and invalid parameters in some branches of the [bridge](../../firmware/src/adapters/micropython/micropython_capability_bridge.c). A claim needs a declared overlap, tests for relevant categories and visible feature availability. Equivalent signaled results cannot be assumed across every operation. |
| PPA-04 | Typed bindings, camera and storage paths below converge before hardware or shared mutable state. Lights host contention exercises both directions. The [camera session](../../firmware/src/services/camera_session.c) and [session state](../../firmware/src/services/camera_session_state.c) guard native camera entry and synchronous colorbar against an outstanding lease. | Route inspection is required for each claimed service, including diagnostics. 1.0.0 SEN held-frame evidence covers one case. The capture, detector and storage paths have different physical boundaries. |
| PPA-05 | The repository contains three [paired workload studies](#paired-workloads) with Python prototypes, C ports and public service dependencies. The migration guide also provides the color tracker example. | Studies use earlier or opt-in builds when stated. Require the paired application, firmware identity, hardware assumptions and observed operation paths for any versioned claim. |
| PPA-06 | The paired host fixtures exercise parser/state logic, and earlier board studies compare matching task outputs. Same-input checks include boundaries such as CRC rejection and sequence wrap, excluded detections and gate re-entry, collision and restart. | Host CPython plus C core comparisons do not exercise either complete K210 app route. Digests are bounded to their named fields. Repeat complete pairs on the configuration claimed, using the specified effect-level oracle. |
| PPA-07 | Bundled apps use the SDK and permitted portable firmware interfaces. [Board descriptors](../../boards/) supply routes. [K210 providers](../../platforms/k210/capabilities/) and the [HAL](../../platforms/k210/hal/) own hardware interaction. [The bridge transport](../../firmware/src/services/micropython_binding_transport.c) contains the uncached alias and fences. | The production bridge still references firmware-private camera/SD/audio services, shell state and build-configured display geometry. For a shared-operation claim, document the stable typed boundary or record where it is missing. A successful layer guard alone cannot establish the full portable boundary. |
| PPA-08 | The paired studies exercised both routes on SEN0305 and Maix Cube, which have different I/O routes/display geometries and both use K210. The UART Logger and Object Gate archives record matching script hashes across boards and identify the native test images. Earlier NodeMCU evidence in the separate workspace covers the portable native lifecycle. | A script hash does not fingerprint the native build input. A native source-portability claim needs its own unchanged source and build evidence. The NodeMCU run covers a single execution route. Full Progressive architecture portability remains unqualified. |
| PPA-09 | K210 uses declared static provider and app-state pools, a 128 KiB GC heap and one RPC mailbox slot. Resource architecture tests and Shared Script pressure traces exercise selected admission/reuse rules. | The target declaration must cover every pool in scope. Track exhaustion, stable retained allocations and concurrent plane/media workspace pressure. |
| PPA-10 | Light claims, Display planes, camera leases and External Link mode share provider arbitration. [Firmware startup](../../firmware/src/runtime/firmware_startup.c) checks camera-dependent launches without releasing an unrelated script claim. | Observe conflicts and positive controls in each claimed direction and through diagnostic paths. Treat BASE and OVERLAY as distinct Display claims rather than pretending they contend for one plane. |
| PPA-11 | The SDK retires scoped providers and rejects old deferred work and render tokens. Physical peer failures can require quarantine. External Link tests hold modeled DMA past cancel and check staging and retry/retirement. | Record which actor may still access storage at cancellation, stop and terminal handoff. Hardware DVP, DMA and other borrow paths need separately scoped quiescence evidence. |
| PPA-12 | [Time conversion and bounded wait](../../platforms/k210/hal/hal_time.c), [Recorder retirement](../../firmware/src/runtime/recorder_sdk.c) and Files/FAT/SD paths have targeted tests. Absolute microsecond deadlines are the K210 mechanism. | These tests establish the exercised fault paths and retained outcomes. A cooperative runtime cannot preempt arbitrary C, and a latency sample cannot bound the longest operation. |
| PPA-13 | K210 uses one foreground native slot and start/event/render/stop. MicroPython supports finite runs and explicit STOP. The core-1 executor retains responsibility until terminal handoff, with the watchdog available on configured paths. | Full qualification needs normal and failing admission, exception, stop, expiry and withheld acknowledgements traced on each declared route. App image assembly and callback order are K210 choices. |
| PPA-14 | [App composition](../../tools/app_composition.py) and the [board port contract](../spec/BOARD_PORT.md) constrain enabled services and persisted IDs. Build attestations identify image and capabilities. | A complete Progressive declaration still needs matched operation domains, capacities and policies aligned with exact paired workloads and target evidence. |
| PPA-15 | [Watchdog evidence](../WDT_HARDWARE_ACCEPTANCE.md) covers earlier diagnostic builds, suppression and retained data for the tested reset. | Optional. Scope reset behavior to the identified fault model. A full 1.0.0 recovery claim needs its own target evidence. |
| PPA-16 | [Launcher code](../../firmware/src/core/hk_menu.c) caps displayed entries at 24 and [userfs](../../firmware/src/storage/userfs.c) can accept eight pins independently. The older Cube case used 18 native entries and hid two accepted pins. | Optional. The independent limits remain in current code. A full-menu pin and remount check is needed before claiming reachability. This is separate from runtime admission. |

## Open implementation findings

1. **Error correspondence.** `binding_display_result` and
   `binding_external_result` map unsupported feature and invalid argument to
   the same Python binding result. Where a matched operation exposes both,
   a client cannot tell whether to correct the argument or choose a fallback
   from that result alone. Establish the precise public domains and test both
   actions before claiming PPA-03 for them.
2. **Boundary dependencies.** The bridge validates some Display arguments
   against `HK_DISPLAY_REQUIRED_WIDTH` and `HK_DISPLAY_REQUIRED_HEIGHT` from
   [build geometry](../../firmware/src/config/display_config.h) and uses
   firmware shell state in some admission paths. The K210 native shell also
   opens BASE at startup of each app. These are constraints to expose in a
   port description. A general public-boundary or headless claim needs
   evidence beyond the K210 layer guard.
3. **Launcher reachability.** The current full Cube configuration selects
   18 visible native apps. The current pin API can accept eight scripts and
   has a check for pin storage only. Menu presentation truncates the total
   at 24. From the implementation, two of eight successful pins have no
   entry when the full set is present. The older Cube experiment observed
   the loss after remount. Reproduce it on an exact new build when evaluating
   the optional PPA-16 claim.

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
