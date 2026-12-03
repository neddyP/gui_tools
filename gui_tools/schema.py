"""Check tool arguments against their JSON schema.

Models sometimes send "3" for 3, or "[10, 20]" for [10, 20]. Those are repaired.
Anything that would change the meaning is refused with a message that says what to send.
"""

import difflib
import json

from .errors import ToolError

_WORDS = {
    "array": "a list",
    "object": "an object",
    "string": "text",
    "integer": "a whole number",
    "number": "a number",
    "boolean": "true or false",
}


def check(schema: dict, value, where: str = "") -> dict:
    """Return a cleaned copy of value with defaults filled in, or raise ToolError."""
    kinds = schema.get("type", [])
    kinds = [kinds] if isinstance(kinds, str) else kinds
    if kinds:
        value = _as_type(kinds, value, where)
    if "enum" in schema and value not in schema["enum"]:
        raise ToolError(f"{where or 'value'} cannot be {value!r}. Use one of: {', '.join(map(str, schema['enum']))}.")
    if isinstance(value, dict):
        return _object(schema, value, where)
    if isinstance(value, list):
        _limits(len(value), schema.get("minItems"), schema.get("maxItems"), where, "item(s)")
        if "items" in schema:
            return [check(schema["items"], item, f"{where}[{i}]") for i, item in enumerate(value)]
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        _limits(value, schema.get("minimum"), schema.get("maximum"), where, "")
    return value


def _object(schema: dict, value: dict, where: str) -> dict:
    properties = schema.get("properties", {})
    prefix = f"{where}." if where else ""
    clean = {}
    for key, item in value.items():
        if key in properties:
            if item is not None:
                clean[key] = check(properties[key], item, prefix + key)
        elif schema.get("additionalProperties") is False:
            close = difflib.get_close_matches(key, properties, 1, 0.5)
            hint = f"Did you mean {close[0]}?" if close else f"Known arguments: {', '.join(properties) or 'none'}."
            raise ToolError(f"Unknown argument {prefix}{key}. {hint}")
        else:
            clean[key] = item
    for key in schema.get("required", []):
        if key not in clean:
            raise ToolError(f"Missing argument {prefix}{key}: {properties.get(key, {}).get('description', 'it is required')}")
    for key, sub in properties.items():
        if key not in clean and "default" in sub:
            clean[key] = sub["default"]
    return clean


def _as_type(kinds: list, value, where: str):
    if any(_is(kind, value) for kind in kinds):
        return round(value) if kinds == ["integer"] else value
    for kind in kinds:
        repaired = _repair(kind, value)
        if repaired is not None:
            return repaired
    wanted = " or ".join(_WORDS[kind] for kind in kinds)
    raise ToolError(f"{where or 'The arguments'} must be {wanted}, not {json.dumps(value)[:80]}.")


def _is(kind: str, value) -> bool:
    if kind == "boolean":
        return isinstance(value, bool)
    if kind in ("integer", "number"):
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, {"array": list, "object": dict, "string": str}[kind])


def _repair(kind: str, value):
    """Turn text that clearly spells the right thing into that thing. None means it does not."""
    if not isinstance(value, str) or kind == "string":
        return None
    try:
        parsed = json.loads(value.strip().lower() if kind == "boolean" else value)
    except ValueError:
        return None
    if not _is(kind, parsed):
        return None
    return round(parsed) if kind == "integer" else parsed


def _limits(size, low, high, where: str, unit: str):
    unit = f" {unit}" if unit else ""
    if low is not None and size < low:
        raise ToolError(f"{where} needs at least {low}{unit}, got {size}.")
    if high is not None and size > high:
        raise ToolError(f"{where} allows at most {high}{unit}, got {size}.")
