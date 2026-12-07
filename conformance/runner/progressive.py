"""Score partial 0.3.0 observations without executing the implementation."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
import re

from conformance.oracle import shared_script
from conformance.runner.run import ROOT, digest, read_json
from tools.check_docs import heading_anchors


SPEC = ROOT / "docs/spec/v0.3"
FIXTURES = ROOT / "conformance/fixtures"
LIGHTS = FIXTURES / "shared_script.json"
MIGRATION = FIXTURES / "uart_logger_migration.json"
LIGHT_CASES = {
    "native-and-script-lights-normalize-units-and-results": ("PN-02", ("PPA-03",)),
    "native-and-script-share-exclusive-light-authority": ("PN-03", ("PPA-04", "PPA-10")),
}


class MissingEvidence(ValueError):
    """An observation cannot support a verdict at the stated scope."""


def matrix() -> list[dict]:
    specification = (SPEC / "README.md").read_text(encoding="utf-8")
    identities = re.findall(r"^### (PPA-\d\d)\. ", specification, re.M)
    anchors = heading_anchors(specification)
    plan = (SPEC / "CONFORMANCE.md").read_text(encoding="utf-8")
    scenarios = re.findall(r"^\| (PN-\d\d) \| ([^|]+) \|", plan, re.M)
    with (SPEC / "requirements.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if (not identities or len(set(identities)) != len(identities)
            or identities != [row["requirement_id"] for row in rows]):
        raise ValueError("matrix does not match the normative requirements in order")
    if not scenarios or len(set(dict(scenarios))) != len(scenarios):
        raise ValueError("scenario IDs must be present and unique")
    coverage = {identity: [] for identity in identities}
    for name, scope in scenarios:
        for identity in scope.strip().split(", "):
            if identity not in coverage:
                raise ValueError(f"{name} names unknown requirement {identity}")
            coverage[identity].append(name)
    for row in rows:
        identity = row["requirement_id"]
        source, _, anchor = row["normative_source"].partition("#")
        if source != "README.md" or anchor not in anchors or not anchor.startswith(identity.lower() + "-"):
            raise ValueError(f"incorrect normative source for {identity}")
        if not coverage[identity] or row["scenario_ids"].split() != coverage[identity]:
            raise ValueError(f"incorrect scenario coverage for {identity}")
    rationale = (SPEC / "SPEC_RATIONALE.md").read_text(encoding="utf-8")
    if re.findall(r"^\| (PPA-\d\d) \|", rationale, re.M) != identities:
        raise ValueError("rationale does not cover each requirement in order")
    prior_audit = rationale.split("## v0.1 architecture clauses", 1)[1].split("## v0.2 amended clauses", 1)[0]
    with (SPEC.parent / "v0.1/requirements.csv").open(encoding="utf-8", newline="") as stream:
        legacy_ids = [row["requirement_id"] for row in csv.DictReader(stream)]
    if re.findall(r"^\| ((?:[A-Z]+-)+\d\d) \|", prior_audit, re.M) != legacy_ids:
        raise ValueError("the clause audit does not cover every v0.1 matrix entry")
    return rows


def check_uart_logger(case: dict, events: list[dict]) -> None:
    wire_digest = hashlib.sha256(bytes.fromhex(case["wire_hex"])).hexdigest()
    by_route = {event.get("route"): event for event in events}
    if len(events) != 2 or set(by_route) != {"prototype", "native"}:
        raise MissingEvidence("one observation for each workload route is required")
    expected = case["expect"]
    for route, event in by_route.items():
        if event["event"] != "migration" or event["input_sha256"] != wire_digest:
            raise MissingEvidence(f"{route} did not identify the paired fixture input")
        rows, counters = event["rows"], event["counters"]
        if (not isinstance(rows, list) or any(not isinstance(row, str) for row in rows)
                or not isinstance(counters, dict) or counters.keys() != expected["counters"].keys()
                or any(type(value) is not int for value in counters.values())):
            raise MissingEvidence(f"{route} has invalid row or counter observations")
        if rows != expected["rows"]:
            raise ValueError(f"{route} produced unexpected accepted CSV rows")
        if counters != expected["counters"]:
            raise ValueError(f"{route} produced unexpected parser counters")


def check_lights(case: dict, events: list[dict]) -> None:
    if len(events) != len(case["actions"]):
        raise MissingEvidence("the trace does not contain all requested binding observations")
    shared_script.check(case, events, {})


def score_observation(bundle: Path, declared_hashes: dict, case: dict, check,
                      scenario: str, requirements: tuple[str, ...], scope: str) -> dict:
    case_id = case["id"]
    evidence = bundle / "traces" / f"{case_id}.jsonl"
    record = {"id": case_id, "scenario": scenario, "requirements": requirements, "scope": scope}
    try:
        if not evidence.is_file() or digest(evidence) != declared_hashes.get(case_id):
            raise MissingEvidence("trace is missing or its fingerprint differs from the manifest")
        record["evidence"] = {"path": evidence.relative_to(bundle).as_posix(),
                              "sha256": declared_hashes[case_id]}
        events = [json.loads(line) for line in evidence.read_text(encoding="utf-8").splitlines()]
        if not events or any(not isinstance(event, dict) or not isinstance(event.get("event"), str)
                             for event in events):
            raise MissingEvidence("trace does not carry JSONL events")
        check(case, events)
    except (MissingEvidence, json.JSONDecodeError, UnicodeError, KeyError, TypeError) as error:
        return {**record, "status": "NOT RUN", "reason": str(error)}
    except ValueError as error:
        return {**record, "status": "FAIL", "reason": str(error)}
    return {**record, "status": "PASS"}


def score(bundle: Path) -> dict:
    rows = matrix()
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    if manifest["schema_version"] != 1 or manifest["specification"] != "0.3.0":
        raise ValueError("manifest must declare version 1 for specification 0.3.0")
    for field in ("implementation", "implementation_revision", "configuration", "environment"):
        if not manifest[field]:
            raise ValueError(f"manifest lacks {field}")
    for fixture in (LIGHTS, MIGRATION):
        if manifest["fixtures_sha256"].get(fixture.stem) != digest(fixture):
            raise ValueError(f"fixture fingerprint mismatch for {fixture.name}")
    if manifest.get("legacy_manifest_sha256"):
        legacy_path = bundle / "manifest.json"
        if digest(legacy_path) != manifest["legacy_manifest_sha256"]:
            raise ValueError("underlying implementation manifest fingerprint mismatch")
        legacy = read_json(legacy_path)
        if (legacy["implementation_revision"] != manifest["implementation_revision"]
                or legacy["fixtures_sha256"].get(LIGHTS.stem) != digest(LIGHTS)):
            raise ValueError("underlying binding observations have different provenance")

    traces = manifest["traces_sha256"]
    lights = [score_observation(
        bundle, traces, case, check_lights, *LIGHT_CASES[case["id"]],
        "Lights binding and provider effects with controlled scheduling and peripheral hooks",
    ) for case in read_json(LIGHTS) if case["id"] in LIGHT_CASES]
    migration = score_observation(
        bundle, traces, read_json(MIGRATION), check_uart_logger, "PN-04", ("PPA-06",),
        "UART Logger parser cores on host, coverage limited to accepted CSV rows and counters",
    )
    observations = [*lights, migration]
    requirements = []
    for row in rows:
        identity = row["requirement_id"]
        evidence = [check for check in observations if identity in check["requirements"]]
        failed = any(check["status"] == "FAIL" for check in evidence)
        requirements.append({"id": identity, "status": "FAIL" if failed else "NOT RUN",
                             "observations": [check["id"] for check in evidence],
                             "reason": ("A scoped observation contradicts the requirement." if failed else
                                        "This bundle lacks the complete evidence required by the scenario plan.")})
    sources = (Path(__file__), Path(shared_script.__file__), LIGHTS, MIGRATION,
               SPEC / "README.md", SPEC / "CONFORMANCE.md", SPEC / "requirements.csv")
    return {
        "specification": "0.3.0",
        "configuration": manifest["configuration"],
        "manifest_sha256": digest(manifest_path),
        "suite_sha256": hashlib.sha256("".join(map(digest, sources)).encode("ascii")).hexdigest(),
        "qualification": "FAIL" if any(row["status"] == "FAIL" for row in requirements) else "NOT RUN",
        "observations": observations,
        "requirements": requirements,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, nargs="?")
    parser.add_argument("--check-matrix", action="store_true")
    args = parser.parse_args()
    try:
        if args.check_matrix:
            print(f"Verified {len(matrix())} progressive requirements and the prior-clause crosswalk.")
        if args.bundle is None:
            if args.check_matrix:
                return 0
            parser.error("provide a bundle or --check-matrix")
        report = score(args.bundle)
        (args.bundle / "progressive-report.json").write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n",
        )
    except (KeyError, IndexError, OSError, TypeError, ValueError) as error:
        parser.exit(2, f"Cannot score progressive evidence: {error}\n")
    for result in report["observations"]:
        print(f"{result['status']} {result['id']}")
    print(f"{report['qualification']} Progressive qualification (scoped evidence only)")
    return 1 if report["qualification"] == "FAIL" else 2


if __name__ == "__main__":
    raise SystemExit(main())
