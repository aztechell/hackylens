# Conformance plan for Progressive Programming Architecture

This plan applies to [Architecture Specification 0.3.0](README.md). Match each
requirement to the [matrix](requirements.csv). A claim covers an exact target
configuration. Evidence from a simulated peripheral, host build, partial SDK
bridge or earlier firmware covers only its observed components and paths.
Records for [v0.1](../v0.1/CONFORMANCE.md) and [v0.2](../v0.2/CONFORMANCE.md)
retain their original verdicts.

## Required scenarios

| Scenario | Requirements | Observations needed |
| --- | --- | --- |
| PN-01 | PPA-01, PPA-02, PPA-14 | On the same identified installed configuration, submit or select an interpreted program, exercise a matched service, modify and rerun it, and launch the native application using the same service. Verify the documented entry points and binding versions against the actual build. An independently testable native-only build supplies supporting structural evidence. |
| PN-02 | PPA-02, PPA-03 | Select each shared operation in the claim. Exercise unit conversion and rounding, valid endpoints, invalid arguments, unsupported features, relevant progress and failure categories, output validity and absence of unauthorized effects. Compare equivalent stimuli and normalized outcomes from both routes against the versioned contract. Explicitly bound the overlap when the native API offers a wider domain. |
| PN-03 | PPA-04, PPA-10 | Trace both production paths to the same implementation and resource state. Hold one exclusive claim and attempt the other route and targeted diagnostic operations. Observe no partial or unauthorized effects, then retry after release. Reverse the direction. When applicable, observe a compatible operation while checking that borrowed data and its lease survive. |
| PN-04 | PPA-05, PPA-06 | Review a documented prototype and its native port, their shared service inventory and the logic transferred. Run both against the same inputs from equivalent initial state. Check each route against independent task expectations, then compare normalized behavior. Cover ordinary operation and relevant boundary or failure work. Repeat on the claimed target for workload effects that require real services. |
| PN-05 | PPA-07, PPA-08 | Inspect imports, includes, provider dependencies and the linked execution routes. Check public operation use and the absence of app/binding policy below the provider. For each portability claim, compare the declared unchanged source or run equivalent contract fixtures on the claimed configurations. Verify architecture portability on a different design or hardware platform. |
| PN-06 | PPA-09, PPA-12, PPA-13 | Exercise every in-scope finite resource at its limit and after release, including interpreter memory and in-flight work. Repeat runs and observe retained ownership and allocation bounds. Inject timeout, cancellation, clock or worker stalls and distinguish safe completion, non-reusable fault and any recovery. Inspect configured progress bounds independently of latency samples. |
| PN-07 | PPA-10, PPA-11, PPA-12, PPA-13 | Exercise normal stop, partially acquired startup, operation failure, interpreted exception and expiry. Hold a buffer or deferred completion past cancellation and attempt reuse, stale dispatch and a new claim. Observe effective deadlines, origin error, attempted retirement and independently usable peer scopes. Confirm physical quiescence when a device can still access the buffer. |
| PN-08 | PPA-15 | For declared recovery only, inject non-cooperation on the target. Observe the trigger, grace, independent action, reset scope and cause. Verify repeat fault prevention and the declared retained artifacts. Use an isolated diagnostic build and identify its changes. |
| PN-09 | PPA-16 | For declared launcher pinning only, fill storage and presentation capacity, add an entry, and reload if persistent. A successful entry is reachable. Explicit rejection leaves existing entries reachable. |
| PN-10 | PPA-14 | Exercise missing required and optional operations and changes in configuration or menu order. Check rejection before dependent work and stable persistent identity. Compare the running configuration, declarations and evidence identifiers. |

## Evidence and comparison

Record the specification and suite revisions, exact software revision or
image hash, board or model, enabled extensions, binding domains, limits,
fixture revision, expected values, observation point, and raw observations.
Record changes to a diagnostic build. Use an equivalent initial state and
input stream for each route. Identify the component actually executed, such as
a parser, a VM plus binding, or a full device application.

Fixture authors define the result and equality rule in advance. Normalization
may change units, result representation or event grouping. It may not remove
required effects, mask a loss or widen the allowed tolerance after observation.
Check an independent expected result, including an error or boundary outcome,
before concluding that agreement is functional equivalence. If using a digest,
define precisely the values it covers and check the original values for selected
boundary cases.

Adapters collect and translate observations. They MUST NOT implement the task,
own the resource under test or replace the result. The scorer consumes evidence
without invoking either application or trusting an application verdict.
An uninstrumented product test and an isolated fault fixture can complement
each other. A controlled scheduler can establish ordering in the model.
Physical claims such as DMA write quiescence require an appropriate target
observation or independently established device guarantee. A fake backend
does not establish architecture portability.

| Verdict | Meaning |
| --- | --- |
| PASS | All applicable observations at the stated scope satisfy the requirement or case. |
| FAIL | An observed result contradicts an applicable requirement or case. Identify the first concrete mismatch. |
| NOT RUN | Required evidence is missing, incomplete or invalid for the scope. A missing mandatory observation prevents a Progressive claim. |
| NOT APPLICABLE | A documented optional behavior is outside the claim and the reported target does not rely on it. |

Report observation verdicts separately from requirements. Reused raw observations
may satisfy a new case when their revision, stimulus and observation boundary
match. An older verdict alone cannot establish any 0.3.0 result.

## Reference migration cases

| Workload | Compare under matched inputs | Distinguish from the functional result |
| --- | --- | --- |
| [UART Logger](../../UART_LOGGER_STUDY.md) | Feed the same sampled bytes, including malformed CRC, gaps, duplicate or stale sequences and wrap. Compare emitted samples, ordering, counters, graph data and recorded CSV when claimed. Exercise storage progress and errors separately if entries are persisted. | Transport and queue load, missed presentation slots and the latency of a frame or an SD write. |
| [Object Gate](../../OBJECT_GATE_STUDY.md) | Hold the model/package and image or decoded detections fixed. Compare gate decisions, bounds, debounce and entry count, including an excluded detection and re-entry. For a full application run, observe the common detector and lease handling separately from gate logic. | Model-load time, inference, Python object construction and drawing cost. A detection digest does not contain all gate effects. |
| [Sky Glide](../../SKY_GLIDE_STUDY.md) | Apply the same logical input sequence and fixed steps. Compare score, collision, restart and selected draw primitives. Declare which game steps or frame outputs are observed. | Frame cadence, transfer cost and presentation misses. A matching logic digest does not establish equal timing or responsiveness. |

The [runner instructions](../../../conformance/README.md) identify executable
cases, archived studies and required checks still lacking observations.
