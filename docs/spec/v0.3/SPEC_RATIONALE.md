# Rationale and clause audit

0.3.0 changes what a HackyLens architecture claim establishes. The previous
[v0.1 candidate](../v0.1/README.md) used a native-only Core and an optional
Shared Script profile. The [v0.2 draft](../v0.2/README.md) amended four areas
without changing that center of gravity. The new major design boundary within
the experimental 0.x series warrants a new minor specification revision.
It changes neither the firmware version nor the concrete API version lines.

## Why each requirement exists

The **fundamental** requirements distinguish Progressive Programming
Architecture from a native runtime with an unrelated scripting facility.
The **supporting** requirements make the development routes practical on a
bounded device. An **extension** applies only to an explicit claim. A
**reference choice** belongs to the concrete SDK, firmware or board.
**Removed** identifies a constraint that need not hold to deliver the
architecture or its supporting behavior. Each decision below records the
outcome that is worth retaining and what evidence could assess it.

| Requirement | Class | Need and observable discriminator |
| --- | --- | --- |
| PPA-01 | Fundamental | A prototype must be editable and runnable on the installed target where its native port can also execute. Independent language demos or separately configured images cannot establish the workflow. |
| PPA-02 | Fundamental | A common surface meaningful to a workload turns service reuse into an observable property. A clock alone could let two unrelated app systems appear shared. |
| PPA-03 | Fundamental | Ported logic depends on the meaning of requests, results and effects. Domain declarations and normalized observations allow a different API syntax and execution style. |
| PPA-04 | Fundamental | Clients using one common implementation avoid duplicate hardware or software subsystems. Inspect routing and exercise competing claims so equivalent-looking wrappers cannot establish reuse on their own. |
| PPA-05 | Fundamental | A concrete pair separates transfer of task logic from rewriting drivers or building a second feature stack. Review the operations reused and the logic retained. |
| PPA-06 | Fundamental | An independent task oracle detects even two implementations that agree on an incorrect result. A declared fixture identifies what the transition preserves and what may vary. |
| PPA-07 | Fundamental | The shared layer stays reusable when board wiring, kernel, runtime adapters or physical devices change. Inspect source and linked dependency paths. |
| PPA-08 | Supporting | Each portability claim needs evidence at the same scope. A source build and run on two K210 boards speaks to that source and those boards. An independently realized target speaks to architectural portability. |
| PPA-09 | Supporting | Both routes compete for finite memory and work slots. Limits, overflow outcomes and recovery after release are observable without prescribing preallocation. |
| PPA-10 | Supporting | Independent clients must know when they may act on a resource. Conflict checks, live borrow tests and peer-scope controls distinguish enforcement from mere documentation. |
| PPA-11 | Supporting | Run transitions and shared buffers create opportunities for stale effects and unsafe reuse. A delayed completion or held producer reveals them regardless of handle design. |
| PPA-12 | Supporting | A portable application needs progress, effective budgets and usable failure information. Observe the original allowance and terminal result across retries and injected stalls. |
| PPA-13 | Supporting | Editing and rerunning a prototype and switching to a native app depend on well-defined admission and retirement. Exercise partial startup, stop, expiry and uncooperative work. |
| PPA-14 | Supporting | Reproducible claims require exact version, configuration and admission semantics. Compare them with actual build selections, operation availability and persistent identifiers. |
| PPA-15 | Extension | Independent escalation is valuable where unattended recovery is promised. A target fault experiment distinguishes actual recovery from reporting a cooperative exit. |
| PPA-16 | Extension | When a launcher promises pinning, a successful pin has a user-visible result. Reachability at capacity and after reload is measurable independently of the registry. |

## v0.1 architecture clauses

Source and test references below describe K210 at `0a5d881` unless marked
historical. A scoped observation is evidence for that path. It supplies no
architecture-wide PASS. See the [implementation mapping](../../implementation/K210_SPEC_MAPPING.md)
for current gaps, exact code paths and research scope.

| Prior clause | Decision and reason | K210 status and how to check |
| --- | --- | --- |
| ARC-01 | **Supporting → PPA-14.** Preserve revision, configuration, enabled features, versions, capacities and timing/recovery policy. Declare both routes, the shared domain and a migration pair in place of the former Core/Shared Script split. A manifest or equivalent inspectable declaration works. | Board/build attestations and app descriptors supply some fields. The old declaration audit covered its own fields. Review a 0.3.0 claim against the exact built configurations and paired traces. |
| ARC-02 | **Fundamental → PPA-04, PPA-07.** Keep typed public calls, private hardware/transport and no app or language policy in providers. A typed queue and direct calls both qualify. | The bridge uses the new typed Display overlay API and a separate transport. Other firmware-private service calls, layout assumptions and shell coupling still need the boundary analysis in the mapping. Inspect source, symbol and build graphs. |
| ARC-03 | **Supporting → PPA-09.** Finite state, buffers, sessions, outstanding work, heap and explicit exhaustion serve embedded execution. **Reference choice** for preallocated storage. Bounded allocation, quotas and real fallback also preserve the goal. | Fixed app state, a 128 KiB VM heap and single RPC slot are observable in code. Exhaust each pool and check release/reuse. A launcher presentation limit is considered separately under PPA-16. |
| ARC-04 | **Fundamental → PPA-04, PPA-10.** Keep one authority and a serialization rule over the shared resource, including diagnostic paths. Keep ISA, core count, execution environment, IPC and placement as choices. | Native and script camera clients converge on one service. Console guards changed since the historical fault. Inspect the call paths and exercise conflicting and compatible operations on each claimed board. |
| CMP-01 | **Supporting → PPA-14** for stable identity, dependencies and auditable limits. **Reference choice** for an immutable static registry, C entry fields and build-time composition. Runtime admission with equivalent requirements is viable. | K210 statically links the generated registry. Host and linked image checks inspect order-independent lookup and descriptors. |
| CMP-02 | **Supporting → PPA-03, PPA-14.** Reject duplicate and invalid identity, block work against missing mandatory operations and expose optional absence/fallback. **Reference choice** for excluding an app or failing a build versus rejecting install or launch. A declaration itself acquires no resource. | Manifest validation and required-app builds implement this policy. Exercise duplicate, required, optional and absent cases. |
| CMP-03 | **Supporting → PPA-14** for preservation of persisted identity across reorder and disablement. **Reference choice** for exact generated composition, TOML, symbols and tooling. Semantic admission can be deterministic without byte-identical registries. | Composition and registry harnesses exercise reordered inputs and disabled persisted IDs. Check stored identity separately from descriptor byte order. |
| LIF-01 | **Supporting → PPA-10, PPA-11, PPA-13.** Validate admission, isolate new state, track partial acquisitions and prevent old authority reaching the next instance. **Reference choice** for descriptor layout, zeroing as the mechanism, one foreground slot and stop-before-switch order. Separate initialized slots and conflict checks preserve the same outcomes. | K210 uses a single slot, validates, clears and prepares before start. Test failed preparation, competing launch and stale access against a successor. |
| LIF-02 | **Supporting → PPA-09, PPA-12, PPA-13.** Keep bounded work and no ordinary delivery after accepted stop. **Reference choice** for the callback list, synchronous serial callbacks and terminal callback results. A tracked asynchronous executor with bounded admission/retirement is admissible. | The App Runtime uses synchronous callbacks. Recorder's bounded cancel has host fault coverage after the historical hang. Inspect operations reachable from callbacks when claiming a bound. |
| LIF-03 | **Supporting → PPA-09, PPA-13** for bounded event work and reliable closure. **Reference choice** for timer/close events, sequence/timestamps, Back, and exact request/delivery order. An implementation that promises ordered input or timestamps must check its declared contract. | K210 dispatch tests observe monotonic timestamps, event sequence exhaustion, Back and close during start. These validate the K210 mechanism. |
| LIF-04 | **Supporting → PPA-12** for time, fault handling and progress when scheduling is promised. **Reference choice** for cadence versus callback budget, scheduled/observed fields, reschedule-from-start and no catch-up. Explicit skip, coalescing or another documented bounded policy is possible. | Timer/clock probes cover the K210 policy. Target timer behavior and a declared bound remain different observations. |
| LIF-05 | **Supporting → PPA-11, PPA-12** for retained failure and retirement on normal or error exits. **Reference choice** for exactly one terminal notification, its ordering and exclusion of non-running instances. A terminal result plus safe release can serve the architecture. | Runtime tests cover counts, order and failure of the notification under the SDK contract. |
| LIF-06 | **Supporting → PPA-11, PPA-13** for correct cleanup of resources acquired before startup failure. **Reference choice** for which phases call `stop` and exact counts. **Removed** as a universal rule for calling every stop implementation twice. Retrying an advertised cleanup path must still be safe. | Runtime/retirement tests cover partial preparation and repeated paths. Observe live authority, hardware and stale identity rather than a private generation difference alone. |
| LIF-07 | **Supporting → PPA-11, PPA-12, PPA-13.** Preserve finite allowance across retirement and retries, no new ordinary acquisitions after stop, and provide safe handling of invalid time. **Reference choice** for one runtime-owned absolute timestamp, a positive teardown budget and an expired sentinel. Equivalent budgets across aligned clocks can qualify. | Recorder now threads the deadline to DMA and codec. Runtime and DMA fixtures observe clock failure and no fresh waits. End-to-end tests are needed per claimed path. |
| LIF-08 | **Supporting → PPA-10..13.** Keep all retirement obligations, effective revocation, safety before reuse, local fault isolation and non-aliasing at exhaustion. **Removed** exact internal ordering of token, ledger and context invalidations. An implementation may revoke early if it retains authoritative cleanup information. | The v0.2 retirement probe checks rejection during teardown and after reopen, held retirement and local quarantine. It does not close physical quiescence gaps. |
| LIF-09 | **Supporting → PPA-11.** Wrong or stale deferred work must have no effects. **Reference choice** for counter or pair layout and generation exhaustion mechanism. Dedicated storage or provider tokens can reject stale work without generation numbers. | Native wakeup and surface tests inject stale inputs across reopen and exercise exhaustion. Script IDs wrap, so observation of old requests through reuse is still needed. |
| OWN-01 | **Supporting → PPA-03, PPA-04, PPA-10.** Retain explicit policy, atomic rejection, relevant compatible operations and shareable immutable access. Locking strategy and resource granularity are declared choices. | Light and camera probes exercise conflicts. Inspect policy and repeat allowed, competing and diagnostic operations. |
| OWN-02 | **Supporting → PPA-03, PPA-11.** Copying representation must not create unauthorized authority. **Reference choice** for stable-address sessions, callback-only surfaces and tokens. Explicit transfer under an authority can be valid. | K210 surface tokens and provider sessions reject stale copies. Exercise copies and reuse before effects, not the memory address alone. |
| OWN-03 | **Supporting → PPA-11.** Keep borrow capacity, access, lifetime and layout where relevant. Prevent DMA/worker access to a reused buffer after cancel. Owned staging is one valid implementation. | External Link fault injection now exercises retained staging. Camera DVP and other physical peripheral quiescence checks retain separate scope. |
| OWN-04 | **Supporting → PPA-11.** Revocation, a documented safe retry or tracked quarantine are required outcomes as applicable. A failed ordinary close can retain a live retryable owner. | External Link and Lights have targeted retry/quarantine tests. Independent providers must remain available. |
| OWN-05 | **Supporting → PPA-10, PPA-11.** Separate valid persistent, script and native scopes and preserve authoritative cleanup state. A ledger or provider itself can be authoritative. | Current camera integration avoids revoking a script lease on unrelated native launch. Test both launch directions and which scope owns worker retirement on every shared path. |
| TIM-01 | **Supporting → PPA-12.** Preserve documented monotonicity and usable failure for invalid time or overflow where used. **Reference choice** for a single boot-local backend and special deadline encodings. Equivalent transformed clock domains may preserve the allowance. | K210 uses one typed service, and its conversion and frozen-clock tests cover the corrected paths. Cross-core progress and other consumers need their own evidence. |
| TIM-02 | **Supporting → PPA-03, PPA-12.** Keep effective deadline across handoff, retries and cleanup, document check bounds and cancellation precedence, report partial effects. **Reference choice** for carrying a literal absolute number. | Files/FAT/SD and Recorder have specific traces. Whole-provider claims need additional checks including under expiry. |
| TIM-03 | **Supporting → PPA-09, PPA-11, PPA-12.** Keep bounded progress or safe terminal recovery and no new ordinary effects after expiry. Permit bounded safety quiescence. Any blocking, polling or task mechanism that preserves the contract qualifies. | Frozen-clock Recorder, SD and SPI fixtures exercise selected waits. Sampled latency is not a bound across other paths. |
| ERR-01 | **Supporting → PPA-03, PPA-14.** Preserve distinctions that change client action, including availability, conflict, deadline and cancellation where relevant, and validation before effects. **Reference choice** for the C result enum and operation-specific version encoding. | SEN Power distinguishes absent from unsupported now. Some Python bridge mappings combine categories, documented as a 0.3.0 gap. Inject each matched outcome and verify differences that affect client action. |
| ERR-02 | **Supporting → PPA-11, PPA-12.** Preserve the initiating failure, keep later cleanup possible and specify output validity. Fault streams may report later errors separately. | Recorder now propagates cancel failure, and HMPY retains output under drop reporting. Tests cover these paths, not all failure combinations. |
| SCR-01 | **Fundamental → PPA-01..06.** Promote both routes, common providers, documented conversions and manual migration into the base. CPU latency, rendering mechanism and automated translation remain choices. | Common providers are visible in code. Lights has cross-binding traces, and paired workload cores have host and earlier device evidence. A full exact-image migration qualification is still open. |
| SCR-02 | **Supporting → PPA-07, PPA-09, PPA-11, PPA-13.** Preserve finite run resources, separate authority, explicit outcomes and typed access. **Reference choice** for a run counter and state-encoding format. | VM heap, source size, pending slot and run state are explicit. Exercise pressure and inherited/stale state after reuse. |
| SCR-03 | **Supporting → PPA-09, PPA-11, PPA-12.** Preserve synchronized ownership, result publication and storage lifetime. **Reference choice** for any mailbox, uncached address or core split. Direct serialized calls are also viable. | Controlled scheduler exercises the typed transport, one in-flight request and terminal handoff. Physical memory ordering requires appropriate evidence. |
| SCR-04 | **Supporting → PPA-11..13.** Preserve stop and a finite interpreted mode, distinguish acknowledgment from retirement and block ordinary work after accepted stop. Local until-stopped remains optional. | VM runs have cooperative stop, a finite mode and executor handoff. Delayed-acknowledgment fixtures exercise stale work and blocked reuse. |
| SCR-05 | **Supporting → PPA-10..13.** Normal exit, exception, stop and expiry must reach safe retirement or a declared non-reusable fault/recovery. Launcher closure cannot steal resources from a worker. **Reference choice** for how phases converge. | K210 separates the VM worker and HMPY/launcher scopes. Check cancellation, delayed completion and independent scope survival with declared fault bounds. |
| REC-01 | **Extension → PPA-15.** Retain independent escalation, finite grace, trigger, mechanism, scope and causal evidence when recovery is claimed. A fail-closed non-reusable state satisfies the base without this extension. | Earlier WDT1 injection records demonstrate a path on Cube. No 1.0.0 fault-injection campaign is claimed. |
| REC-02 | **Extension → PPA-15.** Preserve declared committed artifacts, reported cause and repeat-fault suppression under the tested failure model. No general power-cut guarantee follows from a reset test. | Older physical evidence records cause, autostart suppression and artifact integrity. Repeat for an exact new claim. |

## v0.1 service clauses

The service contracts remain useful recipes for versioned, optional surfaces.
Generic authority, lifetime and parity rules carry into 0.3.0. These old
particular semantics do not silently attach to every new service with the
same name. Claiming a specific service version still requires its contract.

| Prior clause | Decision and rationale | K210 status and how to check |
| --- | --- | --- |
| S-TIME-01 | **Supporting → PPA-12** for monotonic progress and bounded failure. **Reference choice / versioned service** for microseconds, interval cap, separate wake/expiry and exact target/cancel/expiry precedence. | The Time provider tests rollover, freeze, limit and precedence. Compare mappings for the Python time/sleep domain separately. |
| S-INPUT-01 | **Extension.** A common sampler, stable state and meaningful edges benefit input-driven ports. Masks, timestamps, sequence and pulse profile belong to a declared Input contract under PPA-03/04. | Native event masks and Python state reads share a sampler. Test held input, Cube pulse buttons and an observed native transition under the matched subset. |
| S-INPUT-02 | **Extension.** Independent cursors, exact lost count, resync, no blocking and no replay are useful when an event stream is offered. Simple input-state APIs do not require cursors. | The native Input fixture covers independent readers and overflow. MicroPython state reads do not expose that cursor API. |
| S-LIGHT-01 | **Extension.** Keep shared conflict semantics under PPA-03/04/10. Atomic overlap rejection, exact channel mask and 0..1000 domain are versioned service choices. | Native level 630 and Python 63% normalize in the shared trace. Test boundaries and the supported RGB mapping separately. |
| S-LIGHT-02 | **Extension.** Safe-off, close retry, retirement of all channels with unchanged allowance and local quarantine serve this provider contract. PPA-11/12 retain safety across alternative output policies. | Lights harness injects safe-off failure and tests peer independence. A host fixture cannot measure electrical turn-off. |
| S-DISP-01 | **Extension.** Coordinates, dimensions, clipping, stride, zero-area behavior, byte order, bounds and plane claims are observable when declared by Display. No mandatory framebuffer or plane model. | Display harness tests clipping, stride and layout on a modeled backend. Native BASE and Python OVERLAY have different domains, so compare only the promised operations. |
| S-DISP-02 | **Extension.** Preserve validation atomicity and safe borrow retirement under PPA-03/11. Begin/present/abort and exclusivity of writable surfaces with command batches belong to the display contract. | Host tests exercise typed Display and overlay transactions. Exact rendered effects require a display observation. |
| S-RENDER-01 | **Reference choice** for callback-only surfaces and runtime-owned transactions, present, abort, busy invalidation and callback budget behavior. **Supporting → PPA-11/12** for invalid/stale writes and bounded failure. | Surface-token and display transaction tests cover the native render contract. Another runtime may publish via a different valid transaction. |
| S-RENDER-02 | **Reference choice** for invalidation coalescing, initial redraw, in-render follow-up, null render and when requests are admitted. **Supporting → PPA-09/12** for bounded scheduling where declared. | Host app runtime tests exercise K210 invalidation. A polling UI with declared progress can support the architecture. |
| S-LINK-01 | **Extension.** Connector-mode ownership, supported subsets, validation before configuration and quiescent mode switches are useful for shared-link apps. Naming UART 8N1 and 7-bit I2C is a service choice. | Common External Link provider and board capabilities advertise modes. Simulated and hardware peer tests answer different questions. |
| S-LINK-02 | **Extension.** Incremental operations, partial results, retry, cancellation and deadlines are specific to this surface. PPA-11/12 retain protection against stale DMA and reuse. | K210 DMA retirement tests cover UART RX and I2C target fault paths in a model. Apply hardware evidence only to the exercised modes. |
| S-POWER-01 | **Extension.** Off/restart are independently declared. Safe preparation, stop/flush order as promised, deadline and restore-on-error serve device power control. | SEN has restart and Cube has both. Host Power tests separate unsupported action and preparation/failure. Power is not a mandatory shared interface. |
| S-ACCEL-01 | **Extension.** Signed axes, milli-g, gravity, output-on-success, pending init and optional motion semantics give a versioned sensor contract. No accelerometer is required to implement Progressive. | Cube provider and SDK/Python bindings expose acceleration. Test orientation, missing service, settling and I/O under the claimed version. |

The v0.1 conformance rule that adapters translate observations without
implementing the task is retained in the [evidence protocol](CONFORMANCE.md).
Recorded timing endpoints and limits remain distinct from sample distributions.
A physical connector and independent recovery retain their own target evidence.
Camera, vision, data and audio still use explicitly versioned firmware service
contracts at the boundary. Their complete portable schemas were outside v0.1
and are not standardized by this revision.

## v0.2 amended clauses

| Amendment | Audited clauses and disposition | K210 status and test |
| --- | --- | --- |
| ARC-03 capacity | **Supporting → PPA-09** for all declared finite pools, explicit exhaustion, bounded fallback and retained effects. **Reference choice** for preallocated bookkeeping and separately sized workspaces. **Extension → PPA-16** for every accepted pin being reachable after creation and reload, explicit failure to represent it, and preserved identity after reduced capacity. Alternative pagination and rejection remain possible. | Inspect the pool admissions and measure reuse. `userfs` pin storage and launcher drawing have separate limits. Run a full menu/reload pressure case on each claimed board. |
| LIF-06 cleanup and retry | **Supporting → PPA-11/13** for no cleanup of a resource never acquired, retirement of partially acquired state, and safe retry when documented. **Reference choice** for pre-start/entered-start dispatch counts. **Removed** universal repeated-stop call. Completed cleanup must never confer new authority or allow stale effects. | Use partial and failed start fixtures. For a declared retry, compare hardware, pending work, peer ownership and reference validity. A generation change is relevant only through those effects. |
| LIF-08 early and failed retirement | **Supporting → PPA-10..13** for blocking ordinary delivery and claims, attempting all applicable retirements under failures and retaining authority to finish/quarantine. Ensure context authority expires before release, reachable storage cannot be reused, isolated providers remain usable and identifiers never alias usable stale work. Provider revocation inside or before retirement is allowed. **Reference choice** for named terminal notification and stop, and whether a context is rejected earlier than required. | The v0.2 live, fault and negative controls support these outcomes in the host runtime. Structural and physical provider checks remain separate. |
| OWN-01 camera and diagnostics | **Supporting → PPA-03/04/10** for declared granularity, contexts, outcomes and one authority including maintenance routes. Reject overlap atomically. For camera, separately specify frame borrow and capture control, compatible changes preserving frames, and when effects become visible. **Reference choice** for rejecting synchronous colorbar/probe on this camera. Deferred change is valid if it preserves the active lease. | Current K210 colorbar and native entry check camera ownership. Probe checks include held-frame rejection and retry. Exercise documented compatible operations independently. |

## Historical v0.1 failures

This crosswalk keeps the **9 PASS / 18 FAIL** qualification of the older
`ab61b42` images distinct from the checked-in v0.1 host bundles and later
1.0.0 evidence. Class labels identify the primary cause of the old finding.
More than one cause can affect how a finding is interpreted. Neither a
specification revision nor a fixed path changes an old verdict.

| Historical FAIL | Classification and rationale | Subsequent evidence or remaining gap |
| --- | --- | --- |
| ARC-02 | Implementation. The scripting bridge directly depended on private Display and uncached mailbox mapping. | Display now has a typed overlay interface and the mapping lives in the transport. PPA-07 still calls for source/linked boundary review of firmware-private dependencies. |
| ARC-03 | Method. The qualification counted launcher presentation as Core runtime bookkeeping. Accepted pins hidden by Cube capacity are an implementation defect if launcher reachability is claimed. | The PPA-16 check is distinct. Current source still has separately bounded pins and presentation. An exact-image full-capacity run is pending. |
| ARC-04 | Implementation. A diagnostic camera mutation bypassed the shared authority. | Colorbar now checks control availability. Hardware 1.0.0 evidence covers mutation rejection while a frame is held on SEN0305. |
| LIF-02 | Implementation. Recorder could wait indefinitely on stalled DMA and a frozen clock. | Audio HAL now has a finite abort loop, verified in the modeled path. |
| LIF-06 | Method. The negative verdict followed a private generation increment without a demonstrated repeat effect. The v0.1 wording also left the observable scope of idempotence ambiguous. | Use the amended observable repeat test for any claimed retry path. A delivered stale result or a changed resource effect remains a real failure. |
| LIF-07 | Implementation. Recorder started a fresh DMA wait after expiry instead of using the stop deadline. | Recorder threads the deadline through player and recording cleanup and the codec bus. |
| LIF-08 | Specification. The method correctly observed the prescribed private bookkeeping order. The observation alone did not prove early reuse or abandoned retirement. | The v0.2 probe observes actual admission, retirement and bound. Maintain the physical reuse tests. |
| OWN-01 | Specification. The general conflict rule was valid, but colorbar's held-frame conflict policy was unspecified in the evaluated binding. The unarbitrated route is independently an ARC-04 implementation defect. | Scope conflict scoring to a documented policy. Source now guards synchronous colorbar. |
| OWN-02 | Implementation. An issued render authority survived callback return and could alias a later transaction. | Value-token host cases exercise immediately after return, later callback and reopen. |
| OWN-03 | Implementation. DMA could still reach buffers cleared by the connector after abort failed. | Modeled UART RX and I2C target fault cases now retain staging. Physical retirement of all claimed resources remains open. |
| OWN-04 | Implementation. Failed forced retirement reported success and admitted a new claim. | Regression injects failure and exercises quarantine and ordinary close retry. |
| OWN-05 | Implementation. A native launch withdrew an unrelated script camera lease. | New admission checks and hardware SEN0305 1.0.0 held-lease launch evidence cover the observed scenario. |
| TIM-01 | Implementation. Counter conversion overflow and frozen wait broke the declared clock behavior. | The corrected conversion and finite stall detection have HAL host cases. |
| TIM-02 | Implementation. Recorder extended the caller's budget below the application. | Fault tests observe the original deadline across both retirements and codec writes. |
| TIM-03 | Implementation. Recorder's DMA wait lacked a terminating fallback under the modeled stall. | Finite poll ceiling now applies independently of time progress. |
| ERR-01 | Implementation. SEN Power used the same result for unavailable off and an absent binding. | Power host tests assert the two categories. Broader cross-binding outcome checks remain open. |
| ERR-02 | Implementation. Recorder lost a DMA error and HMPY drop reporting overwrote retained output. | Isolated Recorder and HMPY tests preserve the first failure and retained bytes. |
| S-TIME-01 | Implementation. The same broken clock conversion and wait invalidated the specific Time contract. | HAL fault and public Time tests exercise separate wake/expiry and forward progress after the fix. |

The earlier checked-in host baseline also recorded a zero terminal-event
timestamp and a rejected script start replacing a prior exit. Those are
implementation findings independent of the table above. The checked-in
timestamp candidate records later evidence for the tested paths, while
synthetic mutation failures measure detection rather than release defects.
See [legacy report notes](../../../conformance/README.md#historical-v01-and-v02-evidence).
