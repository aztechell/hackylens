# Focused conformance plan for v0.2 amendments

Use the [v0.1 evidence protocol](../v0.1/CONFORMANCE.md) with the changes
below. Record the full specification and implementation revisions, profile,
feature applicability, and observed operations, results and effects. Treat
missing observations as `NOT RUN`. Case results describe the exercised path.
A passing case alone cannot qualify a requirement across other applicable paths.

| Case | Requirement or feature | Observations and controls |
| --- | --- | --- |
| CT-01 / CT-20 capacity | ARC-03 | Declare capacity and the behavior at capacity for each in-scope pool. Fill each pool to its limit, attempt overflow and repeat after release. An accepted fallback preserves its promised effect. Record the capacity, explicit result, retained state and reuse. Run outside-claim presentation checks under their feature contracts. |
| Launcher pinning | Optional launcher | At capacity, a successful pin is reachable through a documented launcher entry, page or overflow list. An explicit rejection preserves existing pins. If persistence is promised, verify reachability after reload. Include a control with a free slot. |
| CT-05 repeat stop | LIF-06 | Record dispatcher callback counts for invalid input, partial prepare, failed start and normal stop. Separately exercise the stop implementation twice in one valid context, after complete cleanup and with first-pass cleanup still pending. Observe releases, authority, outstanding work, stale-result rejection and affected peer/next instance. A private generation difference alone is insufficient evidence of an unsafe repeat. |
| CT-06 / CT-20 retirement | LIF-08 | Register valid deferred work before teardown. Try ordinary delivery during terminal notification, stop, provider retirement, and after reopen. Verify no dispatch or mutation. Exercise successful and failed stop, verify unchanged deadline and all held retirement attempts. Inject work that can still access a resource and reject unsafe reuse while an unrelated provider stays usable. Check context invalidation before state release and reject stale identities after reuse. Temporary internal bookkeeping order is immaterial when these invariants hold. |
| CT-08 claim and control conflicts | OWN-01 | Require a declared conflict policy for tested operations. For each exclusive overlap or conflicting mutation, test against a live claim and observe rejected result, no partial acquisition and no targeted hardware effect. Positive control runs after release. For a declared compatible camera operation, verify lease validity and frame contents, and where stated inspect future capture. Verify routes converge on the same arbitration rule. |

For camera, run separate cases for a competing client open, a diagnostic
read or control operation declared conflicting while a frame is held, and a
declared compatible operation if the binding provides one. A provider that
documents no rule for an enabled in-scope control operation fails the policy
declaration check. A trace showing a sensor write while a frame is held can
be scored as a conflict failure only when the expected binding policy is
established. It is still relevant to the independent ARC-04 authority check.

### Proposed K210 camera policy for this evaluation

Use one authority for native, script and console access to the same sensor
and capture stream. A second native or script client attempting to open an
already owned camera receives `BUSY` with no partial claim. While a snapshot
or stream frame is borrowed, a probe or synchronous mode change that suspends,
pauses or reconfigures capture, including a synchronous colorbar toggle,
receives `BUSY` before touching the bus, changing sensor settings or restarting
capture. After the blocking borrow is released the authority may admit the
operation. A binding may document a deferred configuration operation whose
request is recorded without touching active capture. That operation requires
its own held-frame and application-at-safe-boundary tests.

This proposed policy extends the existing probe guard to other synchronous
capture mutations. Score it separately from prior evidence in which the
colorbar conflict rule was unspecified.

### Running the focused tests

The focused oracles may use the same host adapters and traces as v0.1 when
they contain the required observations. Simulated device faults establish
the exercised failure path at the modeled boundary. Record physical
quiescence and retained-frame contents as separate evidence where required.

Run the focused oracle and App Runtime host probe from the repository root.
The runtime probe covers successful stop and an injected combined stop and
provider fault. It also detects delivery during teardown, missing retirement,
and premature reuse in negative controls.

```text
python -B -m unittest discover -s tests -p test_spec_v02.py -v
```
