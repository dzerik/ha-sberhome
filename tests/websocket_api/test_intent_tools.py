"""Scenario panel against the real HA WebSocket registry and the simulated Sber cloud."""

from __future__ import annotations

import httpx
import pytest

from custom_components.sberhome.listeners import ListenerFilter, ListenerSpec

from ..fake_cloud import device

SCENARIO = {"id": "morning", "home_id": "home-1", "name": "Утро", "is_active": True}
PATH = "/scenario/v2/scenario/morning"
TARGET = {"intent_id": "morning", "home_id": "home-1", "confirmed": True}


@pytest.fixture
async def coord(fake_cloud, setup_sberhome):
    fake_cloud.devices = [
        device(
            "lamp",
            reported=[
                {"type": "BOOL", "key": "online", "bool_value": True},
                {"type": "INTEGER", "key": "brightness", "integer_value": 55},
            ],
        )
    ]
    fake_cloud.scenarios = [SCENARIO]
    fake_cloud.on("GET", PATH, {"result": SCENARIO})
    return (await setup_sberhome()).runtime_data


async def test_old_tab_or_bad_confirmation_cannot_run(coord, panel, fake_cloud):
    baseline = len(fake_cloud.requests)
    for extra in ({}, {"confirmed": False}, {"confirmed": 1}, {"confirmed": "true"}):
        for endpoint, params in [
            ("intents/test", {}),
            ("intents/control", {"home_id": "home-1", "operation": "run"}),
        ]:
            response = await panel(endpoint, intent_id="morning", **params, **extra)
            assert response["error"]["code"] == "invalid_format"
    assert len(fake_cloud.requests) == baseline


@pytest.mark.parametrize("operation", ["run", "stop", "cancel", "enable", "disable"])
async def test_each_control_sends_one_specific_action(coord, panel, fake_cloud, operation):
    toggle = operation in {"enable", "disable"}
    method = "PATCH" if toggle else "POST"
    path = PATH + "/" + ("active" if toggle else operation)
    fake_cloud.on(method, path, {})
    baseline = len(fake_cloud.requests)
    response = await panel("intents/control", **TARGET, operation=operation)
    assert response["result"] == {"success": True}
    sent = fake_cloud.sent(method, path)
    assert len(sent) == 1
    assert [r for r in fake_cloud.requests[baseline:] if r.method != "GET"] == sent
    if toggle:
        assert fake_cloud.body(sent[0]) == {"is_active": operation == "enable"}
        assert coord.scenarios[0].is_active is (operation == "enable")


@pytest.mark.parametrize(
    ("operation", "change"),
    [
        ("run", {"home_id": "other"}),
        ("run", {"id": "other"}),
        ("run", {"is_faulty": True}),
        ("enable", {"is_faulty": True}),
        ("cancel", {"is_active": False}),
    ],
)
async def test_no_command_to_stale_or_faulty_scenario(coord, panel, fake_cloud, operation, change):
    fake_cloud.on("GET", PATH, {**SCENARIO, **change})
    baseline = len(fake_cloud.requests)
    response = await panel("intents/control", **TARGET, operation=operation)
    assert response["error"]["code"] == "unavailable"
    assert all(r.method == "GET" for r in fake_cloud.requests[baseline:])


@pytest.mark.parametrize("status", [409, 500])
async def test_cancel_failure_never_falls_back_to_stop(coord, panel, fake_cloud, status):
    fake_cloud.on("POST", PATH + "/cancel", httpx.Response(status, json={"message": "secret"}))
    result = await panel("intents/control", **TARGET, operation="cancel")
    assert result["error"]["code"] == "control_failed"
    assert "secret" not in result["error"]["message"]
    if status == 409:
        assert "stop" in result["error"]["message"].lower()
    assert not fake_cloud.sent("POST", PATH + "/stop")


async def test_preview_reads_cache_and_matches_without_firing(coord, panel, fake_cloud, hass):
    events = []
    hass.bus.async_listen("sberhome_intent", events.append)
    voice = ListenerSpec(
        "voice",
        "Утро",
        ListenerFilter(
            trigger_types=frozenset({"PHRASES"}),
            home_id="home-1",
            scenario_id="morning",
            scenario_name="утро",
        ),
    )
    coord.listener_registry.replace(
        [
            voice,
            ListenerSpec("off", "Off", enabled=False),
            ListenerSpec("other", "Other", ListenerFilter(home_id="other")),
            ListenerSpec("all", "All"),
        ]
    )
    baseline = len(fake_cloud.requests)
    condition = {
        "type": "device",
        "data": {
            "device_id": "lamp",
            "operator": "GREATER",
            "attribute": {"key": "brightness", "type": "INTEGER", "integer_value": 50},
        },
    }
    check = {
        "type": "check_device",
        "data": {
            "device_id": "lamp",
            "attribute": {"key": "online", "type": "BOOL", "bool_value": False},
        },
    }
    unknown = {"type": "unknown", "unknown": True}
    raw = {
        "id": "morning",
        "name": "Утро",
        "home_id": "home-1",
        "phrases": ["утро"],
        "triggers": [
            {
                "type": "group",
                "data": {"relation": "AND", "conditions": [condition, check, unknown]},
            },
            {"type": "group", "data": {"relation": "OR", "conditions": [unknown, condition]}},
            {"type": "group", "data": {"relation": "OR", "conditions": [unknown, check]}},
            {"type": "group", "data": {"relation": "X", "conditions": []}},
            {"type": "time"},
            condition,
            {**condition, "data": {**condition["data"], "delay_seconds": 10}},
            {**condition, "data": {**condition["data"], "device_id": "missing"}},
            {**check, "data": {**check["data"], "operator": "GREATER"}},
        ],
    }
    response = await panel("intents/preview", spec=raw)
    result = response["result"]
    assert [c["match"] for c in result["conditions"]] == [
        False,
        True,
        None,
        None,
        None,
        True,
        None,
        None,
        None,
    ]
    assert result["conditions"][0]["children"][0]["actual"] == 55
    assert result["listeners"] == [
        {"trigger_type": None, "slugs": ["all"]},
        {"trigger_type": "PHRASES", "slugs": ["voice", "all"]},
        {"trigger_type": "CONDITIONS", "slugs": ["all"]},
        {"trigger_type": "TIME", "slugs": ["all"]},
        {"trigger_type": "DEVICE", "slugs": ["all"]},
    ]
    broken = await panel("intents/preview", spec={**raw, "triggers": [{"data": 1}]})
    assert broken["error"]["code"] == "invalid_format"
    await hass.async_block_till_done()
    assert voice.last_fired_at is None
    assert not events
    assert len(fake_cloud.requests) == baseline


async def test_journal_filters_and_orders_home_events(panel, fake_cloud, setup_sberhome):
    fake_cloud.homes.append({"id": "home-2", "name": "Дача", "group_type": "HOME"})
    fake_cloud.scenarios = [{**SCENARIO, "timezone": "Asia/Omsk", "meta": {"private": True}}]
    fake_cloud.devices = [device("lamp")]
    await setup_sberhome()
    event = {
        "name": "Утро",
        "object_id": "morning",
        "home_id": "",
        "account_id": "private",
        "event_time": "2026-09-01T10:00:00Z",
        "id": "one",
        "type": "SUCCESS",
        "data": {"start_scenario_reason": {"type": "PHRASES", "extra": "private"}},
    }

    def history(request):
        if request.url.params["home_id"] == "home-2":
            return httpx.Response(500, json={})
        return httpx.Response(
            200,
            json={
                "events": [
                    event,
                    event,
                    {**event, "id": "bad", "event_time": "broken"},
                    {**event, "id": "other", "home_id": "home-2"},
                    {**event, "id": "two", "event_time": "2026-09-01T09:30:01-01:00", "data": {}},
                ]
            },
        )

    fake_cloud.on("GET", "/scenario/v2/event", history)
    result = (await panel("intents/list", include_history=True))["result"]
    assert "private" not in str(result)
    assert result["history_unavailable"] == ["home-2"]
    assert [row["trigger_type"] for row in result["history"]] == [None, "PHRASES"]
    assert [row["home_id"] for row in result["history"]] == ["home-1", "home-1"]
    assert result["intents"][0]["last_fired_at"] == "2026-09-01T09:30:01-01:00"
    assert result["intents"][0]["raw_extras"] == {"timezone": "Asia/Omsk"}


async def test_scenario_events_discovered_after_save_and_renamed_in_place(
    coord, panel, fake_cloud, hass
):
    from homeassistant.helpers import entity_registry as er

    registry = er.async_get(hass)
    unique = "sberhome_scenario_event_new"
    assert not registry.async_get_entity_id("event", "sberhome", unique)
    fake_cloud.scenarios.append({**SCENARIO, "id": "new", "name": "Новое утро"})
    assert (await panel("refresh_scenarios"))["success"]
    await hass.async_block_till_done()
    entity_id = registry.async_get_entity_id("event", "sberhome", unique)
    assert entity_id and "Новое утро" in hass.states.get(entity_id).attributes["friendly_name"]
    fake_cloud.scenarios[-1]["name"] = "Вечер"
    assert (await panel("refresh_scenarios"))["success"]
    await hass.async_block_till_done()
    assert "Вечер" in hass.states.get(entity_id).attributes["friendly_name"]
    assert registry.async_get_entity_id("event", "sberhome", unique) == entity_id
    event = {"scenario_id": "new", "name": "Вечер", "home_id": "home-1", "trigger_type": "TIME"}
    hass.bus.async_fire("sberhome_intent", {**event, "source": "sber_only"})
    await hass.async_block_till_done()
    state = hass.states.get(entity_id)
    assert state.attributes["scenario_id"] == "new"
    assert state.attributes["home_id"] == "home-1"
    hass.bus.async_fire(
        "sberhome_intent", {**event, "source": "listener", "trigger_type": "DEVICE"}
    )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id) == state
    fake_cloud.scenarios.pop()
    assert (await panel("refresh_scenarios"))["success"]
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "unavailable"


async def test_duplicate_keeps_unknown_tasks_and_creates_disabled_copy(coord, panel, fake_cloud):
    task = {"type": "FUTURE", "data": {"opaque": [1, 2]}, "start_delay": "3s"}
    fake_cloud.on("POST", "/scenario/v2/scenario", {"id": "copy", "is_active": True})
    fake_cloud.on("PATCH", "/scenario/v2/scenario/copy/active", {})
    result = await panel(
        "intents/create",
        spec={
            "name": "Утро (2)",
            "enabled": False,
            "home_id": "home-1",
            "phrases": ["утро"],
            "actions": [{"type": "FUTURE", "unknown": True, "data": {"raw": task}}],
        },
    )
    assert result["result"]["enabled"] is False
    saved = fake_cloud.body(fake_cloud.sent("POST", "/scenario/v2/scenario")[0])
    assert saved["steps"][0]["tasks"] == [task]
    assert "id" not in saved and saved["home_id"] == "home-1"
    assert fake_cloud.body(fake_cloud.sent("PATCH", "/scenario/v2/scenario/copy/active")[0]) == {
        "is_active": False
    }
    assert not fake_cloud.sent("PUT", PATH)


@pytest.mark.parametrize(
    ("actual", "reference", "match"), [("50", "50", True), ("50", "wrong", None)]
)
def test_preview_compares_wire_int64_values(actual, reference, match):
    from custom_components.sberhome.aiosber.dto.device import DeviceDto
    from custom_components.sberhome.aiosber.dto.enums import AttributeValueType
    from custom_components.sberhome.aiosber.dto.values import AttributeValueDto
    from custom_components.sberhome.intents.preview import preview_intent
    from custom_components.sberhome.intents.spec import IntentSpec, IntentTrigger
    from custom_components.sberhome.listeners import ListenerRegistry

    lamp = DeviceDto(
        id="lamp",
        reported_state=[
            AttributeValueDto(key="value", type=AttributeValueType.INTEGER, integer_value=actual)
        ],
    )
    spec = IntentSpec(
        triggers=[
            IntentTrigger(
                type="device",
                data={
                    "device_id": "lamp",
                    "attribute": {"key": "value", "type": "INTEGER", "integer_value": reference},
                },
            )
        ]
    )
    result = preview_intent(spec, {"lamp": lamp}, ListenerRegistry())
    assert result["conditions"][0]["match"] is match
