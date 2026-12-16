"""Settings: shared defaults (in git) + the user's profile (in me/, never in git).

    config/defaults.json      common settings: sheets, statuses, score weights, limits, letter rules
    me/profile.json           personal overlay created by onboarding: blacklist, role priorities,
                              signature in letters... Its shape is described by
                              templates/profile.schema.json and checked by validate_profile().

The profile is merged on top of the defaults: nested objects are merged key by key,
everything else (lists, numbers, strings) is replaced.
"""
from __future__ import annotations

import copy
import json
import math
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULTS_PATH = ROOT / "config" / "defaults.json"
SCHEMA_PATH = ROOT / "templates" / "profile.schema.json"
PROFILE_NAME = "profile.json"


def venv_python() -> Path:
    """Python of the kit's own virtual environment (created by `python run.py setup`)."""
    return ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def dependencies_ok() -> bool:
    """openpyxl is importable here, or in .venv (run.py reruns such commands there)."""
    import importlib.util
    import subprocess

    if importlib.util.find_spec("openpyxl") is not None:
        return True
    py = venv_python()
    if not py.exists():
        return False
    try:
        return subprocess.run([str(py), "-c", "import openpyxl"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


class ProfileError(ValueError):
    """me/profile.json does not match templates/profile.schema.json."""


def home_dir() -> Path:
    """Folder with the user's personal data: $JSK_HOME or me/ in the repository."""
    env = os.environ.get("JSK_HOME")
    return Path(env).expanduser().resolve() if env else ROOT / "me"


def output_path(out: str | Path) -> Path:
    """Where a collector may write its results: inside the personal folder only. A relative path is
    taken from the personal folder; an absolute one must point inside it (no overwriting other files)."""
    home = home_dir().resolve()
    path = Path(out)
    path = (path if path.is_absolute() else home / path).resolve()
    if not path.is_relative_to(home):
        raise ValueError(f"--out must be inside the personal folder {home}")
    return path


def read_json(path: Path) -> dict:
    with open(path, encoding="utf-8-sig") as f:  # -sig: tolerate a BOM added by Notepad
        return json.load(f)


def load_defaults() -> dict:
    return read_json(DEFAULTS_PATH)


def deep_merge(base: dict, overlay: dict) -> dict:
    """New dict: overlay on top of base; nested dicts are merged, other values replaced.

    Inputs are never shared with the result (deep copies), so changing the config
    later cannot change the profile or the defaults.
    """
    out = copy.deepcopy(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


# ---------------------------------------------------------------- profile validation

_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
}


SUPPORTED_KEYWORDS = {
    "$schema", "title", "description", "type", "enum", "required", "properties", "additionalProperties",
    "items", "minimum", "exclusiveMinimum", "minLength", "pattern", "propertyNames",
}


def _type_ok(value, expected: str) -> bool:
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        # NaN and Infinity are valid JSON for Python but never valid settings.
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if expected not in _TYPES:
        raise ValueError(f"profile schema: unsupported type {expected!r}")
    return isinstance(value, _TYPES[expected])


def check_schema(value, schema: dict, where: str = "profile") -> list[str]:
    """Validate against the small JSON Schema subset used by profile.schema.json.

    Supported keywords: type, enum, required, properties, additionalProperties, items,
    minimum, exclusiveMinimum, minLength, pattern, propertyNames. Enough for the profile,
    no extra dependency. Any other keyword is a bug in the schema and raises ValueError.
    """
    unknown = set(schema) - SUPPORTED_KEYWORDS
    if unknown:
        raise ValueError(f"profile schema: unsupported keywords {sorted(unknown)}")
    errors: list[str] = []
    expected = schema.get("type")
    if expected and not _type_ok(value, expected):
        return [f"{where}: ожидается {expected}, получено {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{where}: допустимо только {schema['enum']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{where}: меньше {schema['minimum']}")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            errors.append(f"{where}: должно быть больше {schema['exclusiveMinimum']}")
    if isinstance(value, str) and len(value.strip()) < schema.get("minLength", 0):
        errors.append(f"{where}: пустая строка")
    if isinstance(value, str) and "pattern" in schema and not re.fullmatch(schema["pattern"], value):
        errors.append(f"{where}: значение {value!r} не подходит под формат {schema['pattern']}")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{where}: нет обязательного поля {key!r}")
        props = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        names = schema.get("propertyNames")
        for key, item in value.items():
            if names:
                errors += check_schema(key, names, f"{where} (имя поля {key!r})")
            if key in props:
                errors += check_schema(item, props[key], f"{where}.{key}")
            elif extra is False:
                errors.append(f"{where}: неизвестное поле {key!r}")
            elif isinstance(extra, dict):
                errors += check_schema(item, extra, f"{where}.{key}")
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            errors += check_schema(item, schema["items"], f"{where}[{i}]")
    return errors


def validate_profile(profile) -> list[str]:
    """Problems in a profile dict; an empty list means it is valid."""
    return check_schema(profile, read_json(SCHEMA_PATH))


def load_profile(home: Path) -> dict:
    """The user's profile, or {} before onboarding created it. Invalid profile raises ProfileError."""
    path = home / PROFILE_NAME
    if not path.exists():
        return {}
    try:
        profile = read_json(path)
    except json.JSONDecodeError as exc:
        raise ProfileError(f"{path.name}: не JSON ({exc})") from exc
    errors = validate_profile(profile)
    if errors:
        raise ProfileError("; ".join(errors))
    return profile


CHANNEL_KEYS = ("min_chars", "max_chars", "min_paragraphs", "must_contain")


def merged_problems(config: dict) -> list[str]:
    """Problems only visible after the profile is merged with the defaults (e.g. floor vs target)."""
    problems = []
    for channel, rules_for in config["letter"]["channels"].items():
        missing = [k for k in CHANNEL_KEYS if k not in rules_for]
        if missing:
            problems.append(f"letter.channels.{channel}: не хватает {missing}")
        elif rules_for["min_chars"] > rules_for["max_chars"]:
            problems.append(f"letter.channels.{channel}: min_chars больше max_chars")
    salary = config["salary"]
    if salary.get("floor") and salary.get("target") and salary["floor"] > salary["target"]:
        problems.append("salary: минимум (floor) больше желаемой (target)")
    return problems


def profile_problems(profile) -> list[str]:
    """Everything wrong with a profile: its own schema, then the result of merging it with the defaults."""
    errors = validate_profile(profile)
    return errors or merged_problems(deep_merge(load_defaults(), profile))


def merged_config(home: Path | None = None, profile: dict | None = None) -> dict:
    """Defaults with the profile on top. Pass `profile` directly in tests."""
    defaults = load_defaults()
    if profile is None:
        profile = load_profile(home or home_dir())
    else:
        errors = validate_profile(profile)
        if errors:
            raise ProfileError("; ".join(errors))
    config = deep_merge(defaults, profile)
    problems = merged_problems(config)
    if problems:
        raise ProfileError("; ".join(problems))
    return config
