"""Keep Home Assistant entry points stable as internal packages evolve."""

import ast
from importlib.util import resolve_name
from pathlib import Path

from custom_components.sberhome import PLATFORMS

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "sberhome"


def test_integration_root_contains_only_platforms_entry_points_and_shared_files():
    expected = {
        "__init__.py",
        "config_flow.py",
        "const.py",
        "coordinator.py",
        "diagnostics.py",
        "entity.py",
        "manifest.json",
        "quality_scale.yaml",
        "repairs.py",
        "services.yaml",
        "settings.py",
        "strings.json",
        "system_health.py",
        "yaml_utils.py",
        *(f"{platform.value}.py" for platform in PLATFORMS),
    }
    assert {
        path.name for path in ROOT.iterdir() if path.is_file() and not path.name.startswith(".")
    } == expected


def _imports(path: Path) -> set[str]:
    """Collect module and symbol imports, resolving relative imports in subpackages."""
    package = ".".join(("sberhome", *path.parent.relative_to(ROOT).parts))
    names = set()
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and ast.unparse(node.test) in (
            "TYPE_CHECKING",
            "typing.TYPE_CHECKING",
        ):
            node.body.clear()  # annotations do not create a runtime dependency
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package)
            names.update(f"{module}.{alias.name}" for alias in node.names)
    return {name.removeprefix("custom_components.") for name in names}


def test_lifecycle_does_not_handle_service_calls():
    entry_point = _imports(ROOT / "__init__.py")
    assert not entry_point.intersection(
        {
            "homeassistant.core.ServiceCall",
            "homeassistant.helpers.service.async_register_admin_service",
        }
    )


def test_internal_packages_do_not_import_coordinator_or_ha_entry_points():
    """Only platform implementations and the integration glue should load the coordinator."""
    forbidden = {
        "coordinator",
        "websocket_api",
        "config_flow",
        *(platform.value for platform in PLATFORMS),
    }
    for package in ("adapters", "auth", "monitoring", "runtime"):
        for path in (ROOT / package).rglob("*.py"):
            imports = {
                name.split(".")[1] for name in _imports(path) if name.startswith("sberhome.")
            }
            assert not imports.intersection(forbidden), (path, imports.intersection(forbidden))
