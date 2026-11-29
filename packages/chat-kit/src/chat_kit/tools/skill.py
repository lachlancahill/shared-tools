"""
What `load_skill` and `use_skill_tool` need that is not the registry itself.

The two tools are defined in `tools/__init__.py`, because they read the tool
registry (one renders tool documentation into a skill body, the other dispatches
to a registered tool) and this module is imported *by* the registry. What lives
here is everything they need that does not look the registry up: the schemas the
model sees, the body renderer, and the argument checks a deferred tool needs
because the provider is no longer doing them.

**Why we validate at all.** A tool a skill carries is not in the request, so the
provider cannot reject a malformed call for us - the model read the argument shape
out of the skill body, and the only thing between it and the tool function is
`check_arguments`. It covers the types, enums, arrays and numeric bounds used by
the deferred tools. `check_schema` raises on anything else so a new construct
cannot silently go unchecked (research/0039, 0062).
"""

import json
import logging

from chat_kit.skills import Skill

logger = logging.getLogger(__name__)

LOAD_SKILL_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {
            "type": "string",
            "description": (
                "The skill to load, by name, exactly as it is listed under '# Skills' in "
                "your instructions."
            ),
        }
    },
    "required": ["name"],
}

USE_SKILL_TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {
            "type": "string",
            "description": "The tool to call, named exactly as the skill listed it.",
        },
        "arguments": {
            "type": "object",
            "description": "Its arguments, as an object, exactly as the skill listed them.",
        },
    },
    "required": ["name", "arguments"],
}


# What the validator understands. The registry is pinned to this by a test that
# runs `check_schema` over every deferred tool. Unknown constructs fail the suite
# rather than leave a model-chosen argument unchecked.
_SCHEMA_KEYS = frozenset({"type", "properties", "required"})
_PROPERTY_KEYS = frozenset({"type", "description", "enum", "items", "minimum", "maximum"})
_TYPES: dict[str, type | tuple[type, ...]] = {
    "string": str,
    "number": (int, float),
    "integer": int,
    "boolean": bool,
    "object": dict,
    "array": list,
}


def check_schema(parameters: dict) -> None:
    """
    Raise if this schema uses a construct `check_arguments` would not check.

    Raising rather than answering, because the reader is whoever added the tool
    and the place they read it is the test suite. The honest options when it
    fires are to extend the validator or to leave that tool in the base set,
    where the provider checks it.
    """
    unknown = sorted(set(parameters) - _SCHEMA_KEYS)
    if unknown:
        raise ValueError(f"schema keywords the validator does not check: {unknown}")
    if parameters.get("type") != "object":
        raise ValueError(f"a tool's arguments must be an object, not {parameters.get('type')!r}")
    for name, rules in (parameters.get("properties") or {}).items():
        _check_property(name, rules)


def _check_property(name: str, rules: dict) -> None:
    unknown = sorted(set(rules) - _PROPERTY_KEYS)
    if unknown:
        raise ValueError(f"keywords on {name!r} the validator does not check: {unknown}")
    kind = rules.get("type")
    if kind not in _TYPES:
        raise ValueError(f"type of {name!r} the validator does not check: {kind!r}")
    if {"minimum", "maximum"} & rules.keys() and kind not in {"number", "integer"}:
        raise ValueError(f"numeric bounds on non-numeric {name!r}")
    if kind == "array":
        items = rules.get("items") or {}
        # An array of records, each checked field by field (legal's marking issues).
        if items.get("type") == "object" and "properties" in items:
            check_schema(items)
        else:
            _check_property(f"{name} item", items)


def _value_problem(name: str, rules: dict, value: object) -> str:
    """The declared type, enum and bounds, including each array item's rules."""
    kind = rules["type"]
    # A bool is an int to Python, and true is not a number to the model.
    if (kind == "boolean") != isinstance(value, bool) or not isinstance(value, _TYPES[kind]):
        return f"{name} should be a {kind}, not {type(value).__name__}."
    if rules.get("enum") and value not in rules["enum"]:
        return f"{name} should be one of: {', '.join(map(str, rules['enum']))}."
    if "minimum" in rules and value < rules["minimum"]:
        return f"{name} must be at least {rules['minimum']}."
    if "maximum" in rules and value > rules["maximum"]:
        return f"{name} must be at most {rules['maximum']}."
    if kind == "array":
        items = rules["items"]
        for number, item in enumerate(value, 1):
            if items.get("type") == "object" and "properties" in items:
                label = f"Item {number} of {name}"
                problem = _value_problem(label, {"type": "object"}, item)
                problem = problem or _record_problem(label, items, item)
            else:
                problem = _value_problem(f"Every item of {name}", items, item)
            if problem:
                return problem
    return ""


def _record_problem(label: str, schema: dict, record: dict) -> str:
    """The first thing wrong with one record of an array of records ("Item 2 of ...")."""
    fields = schema["properties"]
    required = schema.get("required") or ()
    for field in required:
        if record.get(field) in (None, ""):
            return f"{label} needs {field!r}."
    for field, value in record.items():
        rules = fields.get(field)
        if rules is None:
            return f"{label} has no field {field!r}. Its fields are: {', '.join(fields)}."
        if value in (None, "") and field not in required:
            continue
        problem = _value_problem(f"{label}: {field!r}", rules, value)
        if problem:
            return problem
    return ""


def check_arguments(tool_name: str, parameters: dict, arguments: dict) -> str:
    """
    The first thing wrong with these arguments as a sentence, or "" if nothing is.

    It names the argument, because the reader is the model: a rejection it can
    act on costs a retry, where "invalid arguments" costs the turn.

    An optional argument given as `""` or null is read as not given. Models pad
    optional arguments out routinely, and refusing that would be a failure
    invented here.
    """
    properties = parameters.get("properties") or {}
    required = parameters.get("required") or ()
    listed = ", ".join(properties) or "none"

    for name in required:
        if arguments.get(name) in (None, ""):
            return (
                f"`{tool_name}` needs the {name!r} argument and it was missing or empty. "
                f"Its arguments are: {listed}."
            )

    for name, value in arguments.items():
        rules = properties.get(name)
        if rules is None:
            return f"`{tool_name}` has no argument {name!r}. It takes: {listed}."
        if value in (None, "") and name not in required:
            continue
        problem = _value_problem(f"The {name!r} argument of `{tool_name}`", rules, value)
        if problem:
            return problem
    return ""


def render_body(skill: Skill, specs: dict) -> str:
    """
    The text a loaded skill puts in front of the model: its prose, then each tool
    it carries.

    The same text is the `load_skill` result on the turn that loads it and a
    section of the system prompt on every turn after, which is why it is one
    function. `specs` is the tool registry by name, passed in rather than
    imported because the registry imports this module.

    Each tool's description goes in **verbatim** and its schema **whole**: the
    tool is not in the request, so this is the only place the model can read what
    it is for and what arguments it takes. `ensure_ascii=False` keeps the argument
    descriptions readable prose rather than `\\u2014` escapes.
    """
    parts = [f"# The `{skill.name}` skill", "", skill.prose]
    if skill.tools:
        parts += [
            "",
            "## Tools this skill adds",
            "",
            "They are not in your tool list and cannot be called directly. Call one with "
            "`use_skill_tool`, giving its name and an `arguments` object built from the "
            "arguments below. They stay callable for the rest of this conversation.",
            "",
        ]
        for name in skill.tools:
            spec = specs[name]
            parts += [
                f"### `{name}`",
                "",
                spec.description,
                "",
                "Arguments:",
                "",
                "```json",
                json.dumps(spec.parameters, indent=2, ensure_ascii=False),
                "```",
                "",
            ]
    return "\n".join(parts).strip()
