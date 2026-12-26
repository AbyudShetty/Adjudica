import csv
from collections import defaultdict
from hashlib import sha256
import io
import re

from .common import ARRAY_FIELDS, CASE_ID, HEAD, check, digest, read_json, strict_json, within

REQUEST_FILES = {"sample_marketing_requests.csv", "marketing_requests.csv"}


def load_requests(dataset, filename, schemas):
    if filename not in REQUEST_FILES:
        raise ValueError("manifest requests_file is not a published input")
    requests = {}
    with (dataset / filename).open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            row = {k: v if v != "" else None for k, v in row.items()}
            errors = schemas.errors("Request", row)
            cid = row.get("case_id")
            if errors or not cid or not CASE_ID.fullmatch(cid) or cid in requests:
                raise ValueError(f"invalid or duplicate input request {cid}: {errors}")
            requests[cid] = row
    return requests


def manifest_checks(run_dir, manifest, dataset, requests, prompt_dir, schemas, *, pilot=False):
    problems = schemas.errors("RunManifest", manifest)
    run_id = manifest.get("run_id")
    ids = manifest["case_ids"]
    if run_id != run_dir.name or not re.fullmatch(r"run-\d{8}T\d{6}Z-[0-9a-f]{8}", run_id or ""):
        problems.append("run ID does not identify the run directory")
    for name, expected in [
        ("schema", "run-manifest/1"), ("spec_version", "decision-spec/1"),
    ]:
        if manifest.get(name) != expected:
            problems.append(f"{name} must be {expected}")
    if not ids or len(ids) != len(set(ids)) or set(ids) - requests.keys():
        problems.append("manifest case IDs are empty, duplicated, or outside the request input")
    versions = {"contracts/1": "policy-2026.12.1", "contracts/1.1": "policy-2026.12.2"}
    if versions.get(manifest.get("contract_version")) != manifest.get("policy_version") or manifest.get("contract_version") not in versions:
        problems.append("unsupported contract and policy version pair")
    if manifest["requests_file"] == "marketing_requests.csv" and set(ids) != requests.keys() and not pilot:
        problems.append("scored manifest does not cover all scored requests")
    recorded = set()
    for relative, expected in manifest.get("input_fingerprints", {}).items():
        # Current snapshots prefix paths with dataset/, while the prose also allows relative paths.
        if relative.startswith("dataset/"):
            relative = relative[len("dataset/"):]
        try:
            path = within(dataset, relative)
            if relative in recorded or sha256(path.read_bytes()).hexdigest() != expected:
                problems.append(f"input fingerprint mismatch or duplicate: {relative}")
        except (OSError, ValueError):
            problems.append(f"unreadable fingerprint input: {relative}")
        recorded.add(relative)
    required = {manifest["requests_file"], *(path.name for path in dataset.glob("*.sqlite")),
                *(path.relative_to(dataset).as_posix() for path in (dataset / "campaign_briefs").glob("*.md"))}
    if manifest.get("contract_version") == "contracts/1.1":
        required |= {p.relative_to(dataset).as_posix() for p in dataset.rglob("*") if p.is_file()}
    if required - recorded:
        problems.append(f"required input fingerprints absent: {sorted(required - recorded)}")
    prompts = []
    for relative, expected in manifest.get("prompt_fingerprints", {}).items():
        try:
            if sha256(within(prompt_dir, relative).read_bytes()).hexdigest() != expected:
                prompts.append(f"prompt differs from current copy: {relative}")
        except (OSError, ValueError):
            prompts.append(f"prompt unavailable for revision check: {relative}")
    return (check("run.manifest", problems, "Run identity, versions, case selection and input hashes checked.",
                  severity="critical"), prompts)


def whitespace_outside_strings(text):
    quoted = escaped = False
    for char in text:
        if escaped:
            escaped = False
        elif quoted and char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif not quoted and char in " \t\r\n":
            return True
    return False


def load_output(path, schemas):
    data = path.read_bytes()
    issues = []
    if data.startswith(b"\xef\xbb\xbf") or b"\r" in data or not data.endswith(b"\n"):
        issues.append("CSV must be UTF-8 without BOM and use LF line endings")
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    if tuple(reader.fieldnames or ()) != HEAD:
        issues.append("CSV header differs from the required column order")
    rows, errors = {}, defaultdict(list)
    seen = set()
    for row in reader:
        cid = row.get("case_id")
        if not cid or not CASE_ID.fullmatch(cid):
            issues.append(f"invalid case ID at CSV line {reader.line_num}")
            continue
        if cid in seen:
            errors[cid].append("duplicate CSV row")
            continue
        seen.add(cid)
        if None in row or any(row.get(key) is None for key in HEAD):
            errors[cid].append("row does not have the required number of fields")
            continue
        try:
            for key in ARRAY_FIELDS:
                if whitespace_outside_strings(row[key]):
                    errors[cid].append(f"{key} is not compact single-line JSON")
                row[key] = strict_json(row[key])
            row["unallocated_budget_usd"] = strict_json(row["unallocated_budget_usd"])
            decoded = {k.removesuffix("_json"): v for k, v in row.items()}
            schema_errors = schemas.errors("OutputRow", decoded)
            errors[cid].extend(schema_errors)
            if not schema_errors:
                digest(row)  # Also rejects exponent overflow to infinity.
                rows[cid] = row
        except (ValueError, TypeError) as exc:
            errors[cid].append(str(exc))
    return rows, seen, errors, issues


def load_jsonl(path, schema, schemas):
    objects, problems = [], []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (FileNotFoundError, UnicodeError) as exc:
        return [], [f"{path.name}: {exc}"]
    for i, line in enumerate(lines, start=1):
        try:
            obj = strict_json(line)
            digest(obj)
            errors = schemas.errors(schema, obj)
            problems.extend(f"line {i}: {error}" for error in errors)
            if not errors:
                objects.append(obj)
        except (TypeError, ValueError) as exc:
            problems.append(f"line {i}: {exc}")
    return objects, problems


def case_artifacts(run_dir, trace_dir, request, row, manifest, schemas):
    cid = request["case_id"]
    run_id = manifest["run_id"]
    problems, warnings = [], []
    try:
        result = read_json(run_dir / "cases" / f"{cid}.json")
        if not isinstance(result, dict):
            raise ValueError("case result is not an object")
        if result.get("case_id") != cid or result.get("status") not in {"ok", "held", "degraded", "error"}:
            problems.append("case result has wrong identity or invalid status")
        if manifest.get("contract_version") == "contracts/1.1":
            body = {k: v for k, v in result.items() if k != "checkpoint_sha256"}
            if digest(body) != result.get("checkpoint_sha256"):
                problems.append("checkpoint body hash mismatch")
            if digest(result.get("output_row")) != result.get("output_row_sha256"):
                problems.append("checkpoint output hash mismatch")
        ident = (manifest.get("model_config") or {}).get("identity") or {}
        prov = result.get("provenance") or {}
        if ident.get("code_sha256") and prov.get("code_sha256") != ident["code_sha256"]:
            problems.append("checkpoint was produced by different code than the run manifest records")
        if prov.get("policy_version") not in (None, manifest.get("policy_version")):
            problems.append("checkpoint policy version differs from the run manifest")
        if ident.get("model") and prov.get("models") and set(prov["models"]) != {ident["model"]}:
            problems.append("checkpoint model differs from the run manifest")
        for field, expected_type in (("output_row", dict), ("plan", dict), ("validation", list), ("unresolved", list)):
            if not isinstance(result.get(field), expected_type):
                problems.append(f"case result {field} is missing or malformed")
        if row is not None:
            emitted = result.get("output_row")
            if isinstance(emitted, dict) and isinstance(emitted.get("rationale"), str):
                # The CSV writer flattens CR/LF in rationale; the receipt hashes the structured row.
                emitted = dict(emitted, rationale=emitted["rationale"].replace("\r", " ").replace("\n", " "))
            if emitted != row:
                problems.append("case result output differs from CSV after line-ending normalization")
        spec = result.get("spec")
        errors = schemas.errors("DecisionSpec", spec)
        problems.extend(errors)
        if errors:
            spec = None
        elif spec["case_id"] != cid or spec.get("spec_version") != manifest["spec_version"]:
            problems.append("decision specification identity or version differs")
            spec = None
        for item in result.get("validation") or []:
            problems.extend(schemas.errors("ValidationResult", item))
    except (OSError, ValueError, TypeError) as exc:
        result, spec = {}, None
        problems.append(f"invalid or missing case result: {exc}")
    events, failures = load_jsonl(trace_dir / f"{cid}.jsonl", "TraceEvent", schemas)
    problems.extend(failures)
    by_type = defaultdict(list)
    if [e["seq"] for e in events] != list(range(1, len(events) + 1)):
        problems.append("trace sequence is missing, duplicated or out of order")
    for event in events:
        if (event["run_id"], event["case_id"], event.get("policy_version"), event.get("schema")) != (
            run_id, cid, manifest["policy_version"], "trace-event/1"
        ):
            problems.append(f"trace event {event['seq']} identity/version mismatch")
        by_type[event["type"]].append(event.get("payload", {}))
    required = ("case_start", "evidence_compiled", "metrics_computed", "optimization",
                "plan_verified", "validation", "case_end")
    if any(len(by_type[kind]) != 1 for kind in required) or not events:
        problems.append("missing or duplicated required trace steps")
    elif events[0]["type"] != "case_start" or events[-1]["type"] != "case_end":
        problems.append("trace start or end out of order")
    elif tuple(e["type"] for e in events if e["type"] in required) != required:
        problems.append("required trace stages are out of order")
    if by_type["case_start"]:
        start = by_type["case_start"][0]
        if start.get("request") != request:
            problems.append("trace request differs from source input")
        if not re.fullmatch(r"[0-9a-f]{64}", result.get("evidence_fingerprint") or "") or (
            start.get("evidence_fingerprint") != result.get("evidence_fingerprint")
        ):
            problems.append("trace and case evidence fingerprints are missing or disagree")
    if by_type["case_end"] and row is not None:
        end = by_type["case_end"][-1]
        if end.get("output_row_sha256") != digest(result.get("output_row")):
            problems.append("terminal trace hash does not authenticate the case result output")
        if end.get("status") != result.get("status") or end.get("unresolved") != result.get("unresolved"):
            problems.append("terminal trace status or unresolved obligations disagree with case result")
        if end.get("status") != "ok" or end.get("unresolved") or end.get("fallback"):
            warnings.append("agent reported a held/degraded/error case, unresolved work or fallback")
    if row is not None and by_type["metrics_computed"]:
        if by_type["metrics_computed"][-1].get("rows") != row["decision_metrics_json"]:
            problems.append("computed metric trace differs from CSV")
    if by_type["llm_call"] and any(
        not all(payload.get(k) for k in ("call_id", "provider", "model", "prompt_sha256", "schema_sha256"))
        for payload in by_type["llm_call"]
    ):
        warnings.append("LLM trace lacks documented call identifiers or payload hashes")
    return result, spec, by_type, events, problems, warnings
