# HackyLens Architecture Specification

Architecture candidate **0.3.0**. See the [requirements matrix](requirements.csv),
[design rationale and previous-clause audit](SPEC_RATIONALE.md), and
[conformance plan](CONFORMANCE.md).

## Purpose

HackyLens specifies a Progressive Programming Architecture for resource-constrained
embedded devices. A developer prototypes a device application in an interpreted
environment, tests it against real device services, and moves the validated
application logic into a native application when deployment needs warrant it.
The installed implementation supplies both development routes and reuses its
device services across them.

MicroPython and C/C++ are the reference interfaces. Other languages are eligible
when their execution, service access and migration meet the requirements below.
The architecture accommodates robotics and other embedded applications. It
underwrites neither actuator safety nor hard real-time or memory isolation claims.

```mermaid
flowchart LR
    Prototype["Interpreted prototype"]
    Native["Native application"]
    Prototype --> Script["Interpreted interface and runner"]
    Native --> SDK["Native interface and runner"]
    Script --> Service["Shared typed service and resource authority"]
    SDK --> Service
    Service --> Platform["Private board and device implementation"]
    Prototype -.->|Port application logic and replay the same fixtures| Native
```

## Terms and claims

- An **execution route** comprises a developer-facing interface, an admission
  path and the means to execute and retire an application instance on the device.
- A **service contract** defines operations, types, units, observable outcomes
  and effects, ownership, limits and applicability independently of language.
- A **shared service** implements the matched operations with the same
  authoritative production component and, where relevant, resource state.
- A **migration pair** is an interpreted prototype and a native implementation
  of a declared workload. Its fixture fixes the behavior that the pair preserves.
- A **target configuration** identifies the built software, board, enabled
  services and operating policies used by the claim.

There is one base architecture claim, **Progressive**. Enabled extensions add
specific, named behavior to that claim. A native-only build can implement
individual compatible contracts and can demonstrate native independence from
the interpreter. It does not qualify for Progressive. A source tree capable of
building two mutually exclusive images also does not qualify. Both routes are
available in the same target configuration. They can execute sequentially.
A native build may link the port into a new image. Use an identified image
that contains the paired native app and the interpreted route for the paired
qualification runs.

`MUST` expresses a requirement, `SHOULD` permits a documented justification,
and `MAY` permits a choice. The tagged requirements below define this revision.
Firmware, language APIs, wire protocols and storage formats have independent
versions. The [K210 mapping](../../implementation/K210_SPEC_MAPPING.md) is
informative. The [conformance plan](CONFORMANCE.md) defines the evidence used to
evaluate a claim.

## Dual execution and shared services

### PPA-01. Two usable execution routes

A Progressive implementation MUST let a developer submit or select and run
an interpreted application and build or install and run a native application
on the same target configuration. Both routes MUST execute application logic
against device services. The interpreted route MUST allow a prototype change
to be run without rebuilding the native firmware. Invoking one route MAY
suspend or exclude the other under a declared admission policy.

### PPA-02. A usable shared service surface

The implementation MUST document the matched public operations accessible
from both routes and demonstrate at least one task-relevant device or software
service beyond a clock or console in the migration pair. The pair MUST use
the matched surface for its shared service dependencies. A binding MAY
expose additional operations or services. Its shared subset and unsupported
or optional features MUST be discoverable through documentation, build
declarations or runtime queries.

### PPA-03. Semantic correspondence

Matched operations MUST preserve the declared types and meaning of inputs,
units and rounding, results and progress, effect boundaries, authority,
lifetimes and relevant failures. A conversion MUST document its supported
domain and any loss of resolution. Bindings MUST preserve the distinction
between observable outcomes that require different client actions. They MAY
use exceptions or result values, polling or blocking, different batching,
or different syntax when the shared effects and contract are preserved.
An operation is matched only over the declared common domain. Invalid,
unauthorized and incompatible calls MUST fail before effects on the resource.

### PPA-04. Reuse the production authority

Both routes MUST reach the same authoritative production implementation of
the service for matched operations. A shared physical or logical resource
MUST arbitrate through the same state and conflict rules across both routes.
An adapter MAY convert units and reconcile execution styles. An adapter
MUST NOT substitute a second driver, competing owner or private copy of the
authoritative service state. Mutating maintenance and diagnostic routes
MUST obey the same arbitration.

## Progressive application development

### PPA-05. Migration contract

The implementation MUST demonstrate a migration pair on the target
configuration and record the task, shared service operations and declared
inputs, the application logic carried across, and language- or runtime-specific
code that changes. The pair MUST reuse the production services and retain the
common service contracts. Developers MAY rewrite control flow, data structure
representation, scheduling, UI submission and error handling for the native
environment. Automatic translation is optional.

### PPA-06. Demonstrate functional equivalence

The migration fixture MUST declare equivalent initial state and stimuli,
the observable task outputs and effects, comparison rules, and relevant
permitted differences before the run. An independent check MUST assess
each route against the task contract and compare the observed results over
the same inputs. Cover normal operation and at least one meaningful boundary
or failure for the task. Throughput, resource use, frame cadence and binding
call count MAY differ unless the task explicitly constrains them. If timing
changes a required observable effect, the fixture MUST measure that effect.

## Device abstraction and portability

### PPA-07. Public boundary

Portable application logic and its language adapters MUST consume public
typed service contracts. Registers, physical pins, clocks and IPC mechanisms
belong below that boundary. Providers MUST remain independent of
application policy and either language binding. A provider can be replaced
behind the contract. The integration code can select routes and providers
at build, install or run time.

### PPA-08. State exactly what is portable

Claims MUST distinguish semantic compatibility, source portability and
architecture portability. Semantic compatibility identifies tests against
the same service meaning. Source portability identifies an unchanged source
variant built and exercised across claimed configurations with supported
declarations and data. Architecture portability identifies an independently
demonstrated implementation on a different hardware platform or execution
design. Evidence from a host model or a second board using the same SoC
MUST retain that scope. A claimant MAY leave any portability axis unqualified.
An architecture portability claim that names a different hardware platform
MUST exercise that platform.

## Resource-constrained execution

### PPA-09. Finite resource budgets

The implementation MUST declare finite limits for application state,
interpreted memory and in-flight resources within the claim. Admission and
operations MUST respect those limits and give an explicit outcome when an
operation cannot proceed. A bounded fallback MAY succeed when it preserves
the contract. Static storage, bounded allocation, quotas and isolated
workspaces are implementation choices. Document the supported concurrency
and serialized paths.

### PPA-10. Explicit resource ownership

Each resource contract MUST declare authority, acquisition, conflicts,
scope, allowed uses, lifetime and failure rules. Exclusive or conflicting
requests MUST be rejected before partial acquisition or resource effects.
An unrelated launch, stop or fault MUST NOT withdraw a valid lease held
by another scope. An operation declared compatible with a live borrow MUST
preserve that borrow and its contracted contents. Immutable read-only access
MAY be shared without a claim.

### PPA-11. Safe completion and reuse

Application stop and error paths MUST retire acquired resources, reject
stale or unauthorized work before effects, and prevent reuse while old work
can still reach a resource or its storage. Borrow types MUST document access,
capacity and lifetime, plus layout when relevant. Retirement failure MUST
preserve a safe retry or track the affected resource until it can be safely
reclaimed. A provider-local failure MUST NOT withdraw authority from
unrelated work. Implementations MAY use cancellation and quiescence,
isolated staging, quarantine or other mechanisms that enforce the same
observable guarantees.

### PPA-12. Bounded progress and terminal outcomes

In-scope operations MUST have documented work or blocking bounds and
applicable timeout, cancellation and completion rules. A caller's finite
operation budget MUST survive internal handoff, retries and cleanup.
Expiration MUST prevent new ordinary work. A documented bounded safety
action MAY continue past that boundary. Output validity, observable partial
effects and terminal failures MUST be reported according to the contract.
Subsequent cleanup errors MUST NOT erase the originating terminal failure
or prevent other required retirement attempts. Where elapsed time is used,
the time source MUST be monotonic over its declared domain and report
invalid or non-progressing observations when they prevent a bounded wait.

### PPA-13. Admission, stop and failure

Each route MUST define eligibility, observable execution and terminal
outcomes. Start failure MUST release partial acquisitions. Both routes MUST
expose a stop mechanism for active applications, and the interpreted route
MUST provide a finite execution-limit mode. Stop acknowledgement MUST
be distinguishable from safe completion. After accepting stop the
implementation MUST block new ordinary work from the stopping scope.
An uncooperative scope MUST enter an observable fault state that prevents
unsafe reuse or follow a declared recovery policy. Implementations MAY
expose a local run-until-stopped mode. Callback names, dispatch order
inside cleanup, handle representation, scheduler, core count and IPC
transport are implementation choices.

### PPA-14. Versioned configuration and admission

A claim MUST identify the specification revision, target and software build,
enabled service contracts and versions, binding mappings, declared limits,
execution and failure policy, and paired workload evidence. Admission MUST
reject unavailable required operations before work that depends on them.
Program identity that is declared persistent MUST retain its meaning across
reordering and disabled configurations. Optional operations MAY have
documented fallbacks. Registry layout, static linking and configuration
syntax are implementation choices.

## Optional extensions

Declare extensions only when the target offers corresponding behavior and
an applicable versioned contract. A board may provide Time, Input, Lights,
Display, Camera, Storage, External Link, Power, audio or other services
without claiming that every operation is shared. The base architecture
requires the shared surface in PPA-02. It places no specific connector,
framebuffer, detector, transport, watchdog or launcher in the minimum set.

### PPA-15. Independent recovery

A claim of independent recovery MUST name its trigger, finite grace,
mechanism and reset scope. Target evidence MUST show the escalation and
its reported cause. If the failing application can start automatically,
recovery MUST prevent an automatic repeat fault. If persistent artifacts
are promised across recovery, the reset MUST preserve the declared data
under the tested failure model.

### PPA-16. Reachable persisted launcher entries

If claimed, an accepted launcher entry MUST be reachable under the declared
capacity and after reload when persistence is promised. Failure to represent
an entry MUST be explicit. Pagination, bounded overflow lists and rejection
are valid choices when they retain the declared meaning of existing entries.
