"""Validate order JSONL records and keep only bounded rejection metadata."""

import json
import re
from pathlib import Path

from jsonschema import Draft202012Validator

VERSION = "1.0.0"
MAX_BATCH_BYTES = 4 * 1024 * 1024
EVENT_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
SCHEMA = json.loads(Path(__file__).with_name("order.schema.json").read_text(encoding="utf-8"))
VALIDATOR = Draft202012Validator(SCHEMA)


def read_input(path):
    with path.open("rb") as source:
        content = source.read(MAX_BATCH_BYTES + 1)
    return content


def batch_lines(content):
    if len(content) > MAX_BATCH_BYTES:
        raise ValueError("The input exceeds the 4 MiB batch limit")
    lines = content.splitlines()
    if not lines:
        raise ValueError("The input must contain at least one JSONL record")
    return lines


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def reject_constant(value):
    raise ValueError(f"Invalid JSON constant {value}")


def validate_line(line):
    try:
        record = json.loads(
            line.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=reject_constant
        )
    except (ValueError, RecursionError):
        return None, None, ["invalid_json"]
    event_id = record.get("event_id") if isinstance(record, dict) else None
    valid_id = isinstance(event_id, str) and EVENT_ID.fullmatch(event_id) is not None
    reasons = {
        ".".join([*(str(part) for part in error.absolute_path), error.validator])
        for error in VALIDATOR.iter_errors(record)
    }
    if not valid_id:
        reasons.add("event_id.identifier")
    if isinstance(record, dict) and isinstance(record.get("amount_minor"), float):
        reasons.add("amount_minor.integer_literal")
    return record, event_id if valid_id else None, sorted(reasons)
