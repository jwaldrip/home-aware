"""Load the same standalone decoder used by Home Aware without importing HA Core."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

_path = Path(__file__).resolve().parents[3] / "custom_components/home_aware/atlas_model.py"
_spec = spec_from_file_location("atlas_model", _path)
model = module_from_spec(_spec)
_spec.loader.exec_module(model)
