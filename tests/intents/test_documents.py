"""Lossless edits over the observed eight-task read/write pair."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from salute_scenarios import (
    IntentAction,
    IntentSpec,
    IntentTrigger,
    ScenarioEditError,
    decode_scenario,
    encode_scenario,
    prepare_create,
    prepare_update,
)


@pytest.fixture
def document():
    return json.loads((Path(__file__).parent / "fixtures/scenario_full_example.json").read_text())


def test_rename_copy_and_reopen(document):
    previous = deepcopy(document)
    spec = decode_scenario(document)
    spec.name = "Изменено"
    saved = prepare_update(spec)
    assert saved == {**previous, "name": "Изменено"}
    assert prepare_update(decode_scenario(saved)) == saved
    copied = prepare_create(spec)
    assert "id" not in copied and "account_id" not in copied and "meta" not in copied
    assert copied["steps"] == previous["steps"]
    assert document == previous
    tasks = encode_scenario(spec)["steps"][0]["tasks"]
    for i in [0, 1, 7]:
        for key in ["parent_id", "categories_slugs"]:
            assert (
                tasks[i]["device_command_data"][key]
                == previous["steps"][0]["tasks"][i]["device_command_data"][key]
            )
    assert (
        tasks[6]["trigger_notify_task_data"]
        == previous["steps"][0]["tasks"][6]["trigger_notify_task_data"]
    )


def test_edit_one_neighbor(document):
    tasks = document["steps"][0]["tasks"]
    tasks.insert(3, {"type": "FUTURE", "custom": [False, None, 0, {}]})
    tasks[2]["pronounce_data"]["future_field"] = {"enabled": 0}
    spec = decode_scenario(document)
    spec.actions[2].data["phrase"] = "Обновлено"
    expected = deepcopy(document)
    expected["steps"][0]["tasks"][2]["pronounce_data"]["phrase"] = "Обновлено"
    assert prepare_update(spec) == expected
    spec.actions[3].data["raw"]["custom"][0] = 0
    with pytest.raises(ScenarioEditError, match=r"steps\[0\].tasks\[3\]"):
        prepare_update(spec)
    assert tasks[3]["custom"][0] is False


def test_risky_edit_is_blocked(document):
    with pytest.raises(ScenarioEditError, match="id"):
        prepare_update(IntentSpec())
    with pytest.raises(ScenarioEditError, match="id"):
        prepare_update(decode_scenario(document), "different")
    document["steps"].append(deepcopy(document["steps"][0]))
    spec = decode_scenario(document)
    spec.name = "Два шага"
    assert prepare_update(spec)["steps"] == document["steps"]
    spec.actions[0].data["device_id"] = "changed"
    with pytest.raises(ScenarioEditError, match="steps"):
        prepare_update(spec)


def test_duplicate_time_removal_and_condition_order(document):
    children = document["steps"][0]["condition"]["nested_conditions_data"]["conditions"]
    children.insert(0, children.pop())
    children.insert(2, deepcopy(children[1]))
    children[1]["metadata"] = [None, 0, False, {}]
    children[2]["metadata"] = [None, False, 0, {}]
    spec = decode_scenario(document)
    del spec.triggers[1]
    result = prepare_update(spec)
    kept = result["steps"][0]["condition"]["nested_conditions_data"]["conditions"]
    assert kept == [children[0], children[1], children[3]]
    assert kept[1]["metadata"][2] is False


def test_opaque_schedule_and_empty_input():
    raw = {
        "id": "original",
        "steps": [
            {"tasks": [], "condition": {"type": "TIME", "time_data": {"rrule": "unsupported"}}}
        ],
    }
    spec = decode_scenario(raw)
    spec.name = "Сложное правило"
    assert prepare_update(spec)["steps"] == raw["steps"]
    spec.triggers[0].data["rrule"] = "else"
    with pytest.raises(ValueError, match="TIME"):
        prepare_update(spec)
    new = IntentSpec(name="Новое", phrases=["тест"])
    assert "id" not in prepare_create(new)
    assert prepare_update(new, "new-id")["id"] == "new-id"


def test_device_patch_preserves_unknown_state_fields_and_guards_mode():
    value = {
        "state": {"key": "on_off", "type": "BOOL", "bool_value": False},
        "mode": "FUTURE",
        "relative": False,
        "extension": 0,
    }
    command = {
        "type": "DEVICE_COMMAND",
        "device_command_data": {"device_id": "lamp", "desired_state": [value]},
    }
    raw = {"id": "lamp", "description": "old", "steps": [{"tasks": [command]}]}
    spec = decode_scenario(raw)
    spec.description = ""
    spec.home_id = "home"
    attr = spec.actions[0].data["attributes"][0]
    attr["bool_value"] = True
    body = prepare_update(spec)
    state = body["steps"][0]["tasks"][0]["device_command_data"]["desired_state"][0]
    assert state == {**value, "state": {**value["state"], "bool_value": True}}
    assert "description" not in body and body["home_id"] == "home"
    attr["_mode"] = "INVERT"
    with pytest.raises(ScenarioEditError, match=r"desired_state\[0\].mode"):
        prepare_update(spec)
    spec.actions[0].data["attributes"].append(deepcopy(attr))
    with pytest.raises(ScenarioEditError, match="desired_state"):
        prepare_update(spec)


def test_invalid_action_and_ambiguous_replacement():
    task = {"type": "PRONOUNCE_COMMAND", "pronounce_data": {"phrase": "one", "device_ids": ["d"]}}
    spec = decode_scenario({"id": "s", "steps": [{"tasks": [task, task]}]})
    spec.actions.pop()
    spec.actions[0].data["phrase"] = "three"
    with pytest.raises(ScenarioEditError, match="tasks"):
        prepare_update(spec)
    spec.actions[0].data["phrase"] = ""
    with pytest.raises(ScenarioEditError, match="tasks"):
        prepare_update(spec)
    spec = decode_scenario({"id": "s", "steps": [{"tasks": [task, None]}]})
    spec.actions[0].data["phrase"] = "new"
    with pytest.raises(ScenarioEditError, match="tasks"):
        prepare_update(spec)


def test_add_and_delete_known_action_but_keep_opaque_task():
    raw = {
        "id": "s",
        "steps": [{"tasks": [{"type": "FUTURE"}, {"type": "TRIGGER_NOTIFY_COMMAND"}]}],
    }
    spec = decode_scenario(raw)
    spec.actions[1] = IntentAction("tts", {"phrase": "test", "device_ids": ["d"]})
    result = prepare_update(spec)
    assert [t["type"] for t in result["steps"][0]["tasks"]] == ["FUTURE", "PRONOUNCE_COMMAND"]
    spec.actions.pop(0)
    with pytest.raises(ScenarioEditError, match="tasks"):
        prepare_update(spec)


def test_preserve_root_and_guard_ambiguous_or():
    first = {"type": "PHRASES", "phrases_data": {"phrases": ["one"], "future": True}}
    raw = {"id": "sc", "steps": [{"tasks": [], "condition": first}]}
    spec = decode_scenario(raw)
    spec.phrases = ["two"]
    assert prepare_update(spec)["steps"][0]["condition"]["phrases_data"] == {
        "phrases": ["two"],
        "future": True,
    }
    branch = {"type": "FUTURE", "enabled": False}
    raw["steps"][0]["condition"] = branch
    spec = decode_scenario(raw)
    spec.phrases = ["new"]
    assert (
        prepare_update(spec)["steps"][0]["condition"]["nested_conditions_data"]["conditions"][0]
        == branch
    )
    spec.triggers[0].data["raw"]["enabled"] = 0
    with pytest.raises(ScenarioEditError, match="condition"):
        prepare_update(spec)
    raw["steps"][0]["condition"] = {
        "type": "CONDITIONS",
        "nested_conditions_data": {"relation": "OR", "conditions": [first, first]},
    }
    spec = decode_scenario(raw)
    spec.phrases = ["new"]
    with pytest.raises(ScenarioEditError, match="condition"):
        prepare_update(spec)


def test_add_phrase_after_schedule(document):
    children = document["steps"][0]["condition"]["nested_conditions_data"]["conditions"]
    children.pop()
    spec = decode_scenario(document)
    spec.phrases = ["хорошо"]
    after = prepare_update(spec)["steps"][0]["condition"]["nested_conditions_data"]["conditions"]
    assert after[:-1] == children and after[-1]["type"] == "PHRASES"


def test_new_invalid_nodes_never_silently_disappear():
    with pytest.raises(ScenarioEditError, match="tasks"):
        prepare_create(IntentSpec(actions=[IntentAction("unregistered")]))
    with pytest.raises(ScenarioEditError, match="condition"):
        prepare_create(IntentSpec(triggers=[IntentTrigger("future")]))


@pytest.mark.parametrize("kind", ["unknown", "check_device", "check_scenario", "future"])
def test_malformed_conditions_fail_before_write(kind):
    from salute_scenarios.conditions import encode_condition

    with pytest.raises(ValueError):
        encode_condition(IntentTrigger(kind))


@pytest.mark.parametrize("value", [True, False, float("inf"), float("nan"), "1e500s"])
def test_unrepresentable_delays_do_not_become_commands(value):
    from salute_scenarios.conditions import parse_delay_seconds

    assert parse_delay_seconds(value) == 0


def test_invalid_group_is_preserved_as_a_fragment():
    broken = {"type": "CONDITIONS", "nested_conditions_data": "future"}
    spec = decode_scenario({"id": "s", "steps": [None, {"condition": broken}]})
    assert spec.triggers[0].unknown
    assert prepare_update(spec)["steps"] == [None, {"condition": broken}]
