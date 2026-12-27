"""Architectural boundaries of the HACS mapper copy and its HA adapters."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "custom_components" / "sberhome"
ADAPTERS = ROOT / "adapters"


def imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.add("." * node.level + (node.module or ""))
            names.update(f"{node.module or ''}.{alias.name}" for alias in node.names)
    return {part for name in names for part in name.split(".") if part}


def test_integration_uses_adapters_without_legacy_mapper():
    assert (ADAPTERS / "entities.py").is_file()
    assert not list((ROOT / "sbermap").rglob("*.py"))
    assert not [path for path in ROOT.rglob("*.py") if "sbermap" in imports(path)]


def test_adapters_do_not_own_transport_or_import_bundled_libraries():
    modules = list(ADAPTERS.glob("*.py"))
    assert modules
    forbidden = {
        "voluptuous",
        "aiohttp",
        "httpx",
        "_salute_mapper",
        "_salute_scenarios",
        "coordinator",
        "websocket_api",
    }
    for path in modules:
        assert not imports(path) & forbidden, path


def test_shared_mapper_is_independent_of_home_assistant():
    import salute_mapper

    modules = list(Path(salute_mapper.__file__).parent.rglob("*.py"))
    assert modules
    for path in modules:
        assert not imports(path) & {
            "homeassistant",
            "adapters",
            "salute_mapper",
            "voluptuous",
            "aiohttp",
            "httpx",
        }, path
