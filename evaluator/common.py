from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha256
import json
import re
from pathlib import Path

from jsonschema import Draft202012Validator

SCHEMAS = Path(__file__).resolve().parents[1] / "contracts" / "schemas"
HEAD = (
    "case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
    "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale",
)
ARRAY_FIELDS = [key for key in HEAD if key.endswith("_json")]
CASE_ID = re.compile(r"case_[0-9]+")


def strict_json(text):
    def pairs(items):
        obj = {}
        for key, value in items:
            if key in obj:
                raise ValueError(f"duplicate JSON key {key}")
            obj[key] = value
        return obj

    def invalid(token):
        raise ValueError(f"non-JSON numeric constant {token}")

    return json.loads(text, object_pairs_hook=pairs, parse_constant=invalid)


def read_json(path):
    return strict_json(path.read_text(encoding="utf-8"))


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return sha256(canonical(value).encode("utf-8")).hexdigest()


def number(value):
    if isinstance(value, bool):
        raise ValueError("boolean is not numeric")
    return Fraction(str(value))


def equal(actual, expected):
    if expected is None or isinstance(expected, bool):
        return actual is expected
    if isinstance(expected, (int, float, Fraction)):
        try:
            return number(actual) == number(expected)
        except (ValueError, TypeError, ZeroDivisionError):
            return False
    return actual == expected


def matches(operator, lhs, rhs):
    return lhs <= rhs if operator == "<=" else lhs >= rhs


def pair(row):
    return row["ad_variant_id"], row["scope"]["scope_id"]


def allocations(row):
    result = {}
    for entry in row["allocations_json"]:
        key = pair(entry)
        if key in result:
            raise ValueError(f"duplicate allocation {key}")
        result[key] = number(entry["allocation_usd"])
    return result


def within(root, relative):
    root = root.resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError(f"path escapes root: {relative}")
    return path


class Schemas:
    def __init__(self, directory=SCHEMAS):
        self.validators = {
            path.name.split(".")[0]: Draft202012Validator(read_json(path))
            for path in directory.glob("*.schema.json")
        }

    def errors(self, name, value):
        # The parallel Codex producer writes an additive reasoning counter
        # before all schema snapshots declare it. It is a subset of output.
        validator = self.validators[name]
        if (name == "UsageRecord" and isinstance(value, dict) and "reasoning_tokens" in value
                and "reasoning_tokens" not in validator.schema.get("properties", {})):
            count = value["reasoning_tokens"]
            if count is not None and (type(count) is not int or count < 0):
                return ["reasoning_tokens: expected a nonnegative integer or null"]
            value = {k: v for k, v in value.items() if k != "reasoning_tokens"}
        return [
            f"{'/'.join(map(str, error.path)) or '$'}: {error.message}"
            for error in validator.iter_errors(value)
        ]


@dataclass(frozen=True)
class Check:
    check_id: str
    status: str
    message: str
    refs: tuple = ()
    severity: str = "high"
    mandatory: bool = True


def check(check_id, problems, success, *, refs=(), severity="high"):
    return Check(check_id, "fail" if problems else "pass",
                 " | ".join(problems) if problems else success, tuple(refs), severity)


def verdict(checks):
    if any(
        (c.status == "not_assessed" and c.mandatory)
        or (c.status == "fail" and (c.mandatory or c.severity in {"critical", "high"}))
        for c in checks
    ):
        return "FAIL"
    return "PASS_WITH_WARNINGS" if any(c.status != "pass" for c in checks) else "PASS"


def deterministic_verdict(checks):
    """The verdict without the model judge: what the independent code checks alone establish."""
    return verdict([c for c in checks if not c.check_id.startswith("judge.")])
