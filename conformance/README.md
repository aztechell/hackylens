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
verdicts. Exit code 1 indicates a contradiction. Code 2 indicates missing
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
