from pathlib import Path
import yaml

from .paths import PROJECT_ROOT


def load_settings(name: str, config_root: Path | None = None) -> dict:
    path = (config_root or PROJECT_ROOT / "configs") / name
    with path.open(encoding="utf-8") as stream:
        value = yaml.safe_load(stream)
    if not isinstance(value, dict):
        raise ValueError(f"Configuration must be a mapping: {path}")
    return value


def evaluation_sample_modes(research: dict) -> list[str]:
    modes = research["evaluation"].get("sample_modes", ["theoretical"])
    if (not isinstance(modes, list) or not modes
            or any(mode not in ("theoretical", "tradable") for mode in modes)
            or len(modes) != len(set(modes)) or "theoretical" not in modes):
        raise ValueError("evaluation.sample_modes must be unique theoretical/tradable modes "
                         "and include theoretical")
    return list(modes)
