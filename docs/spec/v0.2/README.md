# HackyLens Architecture Specification v0.2 candidate amendments

This draft replaces four clauses in [Architecture Specification v0.1.0](../v0.1/README.md).
The other clauses and existing service contracts are inherited from v0.1.0.
The optional launcher contract below applies when the implementation claims
launcher pinning. No firmware version, API version, or storage format is
changed by this draft. Evaluate these amendments separately from v0.1.0
because they change the criteria for conformance.

## ARC-03 — Finite capacities

Runtime bookkeeping MUST use bounded preallocated storage. Runtime state,
buffers, sessions, outstanding operations and script memory in the declared
claim MUST have finite declared limits. Separately budgeted script heaps and
provider workspaces are permitted. An operation that cannot honor its contract
because its capacity is exhausted MUST report that outcome. A declared bounded
fallback may succeed when it still honors the operation contract, such as
coalescing redraw regions into one full redraw.

A launcher presentation or pin list is outside Core unless it is used as
runtime bookkeeping, for example as the authoritative registry for admission.
An implementation that claims the optional launcher pinning contract MUST
make every successfully pinned item reachable from the launcher, including
after reload when persistence is promised. A pin that cannot be represented
MUST get an explicit outcome. Pagination or a reachable overflow list may
preserve successful pins. Persistent entries retain their declared meaning
when reported capacity is reduced.

## LIF-06 — Partial startup and repeat stop

Before scope preparation, the runtime MUST invoke neither stop nor live
cleanup. If preparation begins but start is never entered, the runtime MUST
retire the acquired scope without calling stop. Once start is entered, the
runtime MUST call stop exactly once, including after a failed start, and then
retire the scope.

Within the same valid stopping context and deadline, a repeated call to the
stop implementation MUST be safe. It may continue unfinished cleanup within
the original deadline and documented safety bounds. After cleanup has
completed, a repeat MUST have no additional effects on device state, resource
ownership, pending work, other instances, or the validity of issued references.
Changes to diagnostic counters or private generations are allowed when they
preserve those effects and the declared bounds, including identity exhaustion
and non-aliasing. Dispatcher call count and stop repeat safety are separate
properties.

## LIF-08 — Closing a scope and safe reuse

On accepting teardown, the runtime MUST block ordinary callback delivery and
new scoped acquisitions. It MUST deliver the terminal notification required
by LIF-05 and call stop when required by LIF-06. It MUST attempt retirement of
every acquired scoped resource even if stop fails or the deadline expires.
Each provider MAY revoke its own handles and tokens during or before its
retirement. The runtime MUST retain the authoritative metadata necessary to
complete cleanup or transfer it to a tracked quarantine record.

The runtime MUST invalidate the callback context before clearing or releasing
its state. Earlier rejection of ordinary client use is allowed and is distinct
from discarding cleanup records. The runtime and providers MUST prevent reuse
of any resource or storage still reachable by old work, using quarantine where
necessary, until a documented safe boundary. A provider-local failure MUST NOT
by itself poison unrelated providers. Previously issued identities MUST NOT
alias usable authority after reuse. Identity exhaustion prevents reuse when
non-aliasing cannot be preserved.

## OWN-01 — Conflict policy for claims and control operations

Each service in the claim MUST document ownership, acquisition, conflict
granularity, valid contexts, lifetimes, conflicting operations and outcomes.
The authoritative provider MUST arbitrate all operations over the same
resources, including diagnostic and maintenance routes that affect them.
Overlapping exclusive claims and declared conflicting operations MUST be
rejected before partial acquisition or effects on the protected resources.
Independent operations may proceed under the declared policy. Immutable
read-only bindings require no per-call lease.

When camera is in scope, its binding MUST distinguish the lifetime of a
frame buffer from control of capture and sensor configuration. A control
operation that is declared compatible with an outstanding frame MUST preserve
the frame's lease and declared contents. The binding documents whether changes
apply to current capture, subsequent capture, or both. A service need not
classify every change to a future frame as conflicting with an existing lease.

## Compatibility and conformance

The [focused conformance plan](CONFORMANCE.md) defines changed observations.
A previous verdict cannot be transferred by requirement ID alone. The same
captured behavior may be scored against both versions if it contains the
observations each version requires. This draft grants no new permission to
reuse reachable storage, bypass resource arbitration, or renew deadlines.
