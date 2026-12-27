"""Check installed dependencies and the packages included with HACS."""

import hashlib
import json
import tomllib
from importlib import import_module
from importlib.metadata import distribution, version
from pathlib import Path

import pytest
from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "sberhome"


def test_bundled_diagnostics_match_the_release():
    folder = ROOT / "_salute_diagnostics"
    receipt = json.loads((folder / "WHEEL.json").read_text())
    assert receipt["package"] == "salute-diagnostics"
    assert receipt["version"]
    assert receipt["files"]
    for filename, digest in receipt["files"].items():
        assert hashlib.sha256((folder / filename).read_bytes()).hexdigest() == digest, filename


@pytest.mark.parametrize(
    "package", ["salute-client", "salute-c2c-spec", "salute-mapper", "salute-scenarios"]
)
def test_installed_version_matches_manifest_and_project(package):
    manifest = json.loads((ROOT / "manifest.json").read_text())
    project = tomllib.loads((ROOT.parents[1] / "pyproject.toml").read_text())["project"]
    expected = f"=={version(package)}"
    for requirements in (manifest["requirements"], project["dependencies"]):
        pins = [r.specifier for r in map(Requirement, requirements) if r.name == package]
        assert [str(pin) for pin in pins] == [expected]


def test_public_salute_modules_use_the_installed_distributions():
    assert not list(ROOT.glob("_mapper_*.py"))
    for name in ("salute_client", "salute_c2c_spec", "salute_mapper", "salute_scenarios"):
        package = distribution(name.replace("_", "-"))
        module = import_module(name)
        assert Path(module.__file__).samefile(package.locate_file(f"{name}/__init__.py"))
        assert not (ROOT / f"_{name}").exists()


def test_adapters_use_the_same_mapper_and_scenario_types_as_the_public_api():
    import salute_scenarios
    from salute_mapper import gateway_entities

    from custom_components.sberhome import intents
    from custom_components.sberhome.adapters import entities
    from custom_components.sberhome.intents import service

    assert entities.gateway_entities is gateway_entities.map_device_to_entities
    assert entities.GatewayEntity is gateway_entities.GatewayEntity
    assert intents.IntentSpec is salute_scenarios.IntentSpec
    assert intents.encode_scenario is salute_scenarios.encode_scenario
    assert service.prepare_update is salute_scenarios.prepare_update
