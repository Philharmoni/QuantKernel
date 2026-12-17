"""Load, validate, and serialize the factor registry.

On disk, each factor_id is a top-level mapping key; all callers receive
validated specs that include factor_id. Legacy registry formats are rejected.
"""
import yaml

from core.config.settings import load_settings

REQUIRED_FIELDS = ("factor_id", "version", "category", "inputs", "description",
                   "lookback", "min_periods", "expected_direction",
                   "valid_from", "pit")


def make_spec(*, factor_id, category, description, direction=0, lookback=None,
              min_periods=None, inputs=None, valid_from=None, pit=None, version=1,
              config_root=None, **extra):
    """Build a canonical factor SPEC without technical metadata boilerplate."""
    if valid_from is None:
        valid_from = load_settings("factor_research.yaml", config_root)["sample"]["quote_coverage_start"]
    spec = {
        "factor_id": factor_id,
        "version": version,
        "category": category,
        "inputs": dict(inputs or {}),
        "description": description,
        "lookback": lookback,
        "min_periods": min_periods,
        "expected_direction": direction,
        "valid_from": valid_from,
        "pit": pit or "Only data visible at T is used; input_end is applied before calculation.",
        **extra,
    }
    return normalize_factor_spec(spec)


def normalize_factor_spec(spec) -> dict:
    """Validate canonical metadata without migrating legacy fields."""
    if not isinstance(spec, dict):
        raise ValueError("Factor spec must be a mapping")
    if "formula" in spec or "unit" in spec:
        raise ValueError("Legacy formula/unit fields are unsupported; use description")
    normalized = dict(spec)
    missing = [field for field in REQUIRED_FIELDS if field not in normalized]
    if missing:
        raise ValueError(f"Factor spec missing fields: {missing}")
    if not isinstance(normalized["description"], str) or not normalized["description"].strip():
        raise ValueError("Factor spec description must be non-empty text")
    if normalized["expected_direction"] not in (-1, 0, 1):
        raise ValueError(f"factor_registry: {normalized['factor_id']} expected_direction must be -1/0/1")
    lookback = normalized["lookback"]
    min_periods = normalized["min_periods"]
    if isinstance(min_periods, int) and not isinstance(min_periods, bool):
        if not isinstance(lookback, int) or min_periods < 1 or min_periods > lookback:
            raise ValueError(f"factor_registry: {normalized['factor_id']} min_periods must be within [1, lookback]")
    elif min_periods not in (None, "exact_endpoints"):
        raise ValueError(f"factor_registry: {normalized['factor_id']} invalid min_periods {min_periods}")
    return normalized


def normalize_factor_registry(registry) -> dict:
    if not isinstance(registry, dict) or not registry:
        raise ValueError("factor_registry.yaml must contain a non-empty factor mapping")
    if "factors" in registry:
        raise ValueError("Legacy factors list is unsupported; use a factor_id mapping")
    factors = []
    for factor_id, body in registry.items():
        if not isinstance(body, dict):
            raise ValueError(f"factor_registry: {factor_id} must contain a metadata mapping")
        if "factor_id" in body:
            raise ValueError(f"factor_registry: {factor_id} repeats factor_id inside its body")
        factors.append({"factor_id": factor_id, **body})
    seen = set()
    normalized = []
    for factor in factors:
        factor = normalize_factor_spec(factor)
        factor_id = factor["factor_id"]
        if factor_id in seen:
            raise ValueError(f"factor_registry: duplicate factor_id {factor_id}")
        seen.add(factor_id)
        normalized.append(factor)
    return {"factors": normalized}


def load_factor_registry(config_root=None) -> dict:
    return normalize_factor_registry(load_settings("factor_registry.yaml", config_root))


def factor_map(config_root=None) -> dict:
    return {factor["factor_id"]: factor for factor in load_factor_registry(config_root)["factors"]}


def _flow_value(value) -> str:
    text = yaml.safe_dump([value], allow_unicode=True, default_flow_style=True,
                          sort_keys=False, width=10**6).strip()
    return text[1:-1].strip()


def factor_registry_block(spec) -> str:
    spec = normalize_factor_spec(spec)
    factor_id = spec["factor_id"]
    lines = [f"{factor_id}:"]
    for key, value in spec.items():
        if key != "factor_id":
            lines.append(f"  {key}: {_flow_value(value)}")
    return "\n".join(lines)


def factor_registry_text(specs) -> str:
    return "\n\n".join(factor_registry_block(spec) for spec in specs) + "\n"
