"""Команды панели об устройствах: список, карточка, схема записи, перечитка."""

from __future__ import annotations

import httpx
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from tests.registry_helpers import sole_device

from ..fake_cloud import FakeSberCloud, device
from .conftest import Panel

ENABLED = {"enabled_device_uids": ["SN-lamp"]}


async def test_stereo_parent_detail_and_speech_lists(hass, setup_sberhome, fake_cloud, panel):
    from homeassistant.helpers import device_registry as dr
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from tests.stereo_fixtures import DIGEST, cloud_snapshot

    cloud_snapshot(fake_cloud)
    home = await setup_sberhome(options={"enabled_device_uids": ["cloud-uuid", "a" * 24]})
    sboom = MockConfigEntry(domain="sboom_ha")
    sboom.add_to_hass(hass)
    devices = dr.async_get(hass)
    pair = sole_device(devices, ("sber_stereo_pair", DIGEST))
    local = devices.async_get_or_create(
        config_entry_id=sboom.entry_id, identifiers={("sber_stereo_pair", DIGEST)}, name="SBoom"
    )
    player = er.async_get(hass).async_get_or_create(
        "media_player",
        "sboom_ha",
        f"sboom_ha_stereo_{DIGEST}",
        device_id=local.id,
        config_entry=sboom,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    rows = {d["device_id"]: d for d in (await panel("get_devices"))["result"]["devices"]}
    stereo = rows["P"]["stereo"]
    assert rows["P"]["category"] == "sber_stereo_pair"
    assert rows["P"]["room_name"] == "Кухня" and not rows["R"]["room_name"]
    assert stereo["status"] == "confirmed" and stereo["pair_id"] == DIGEST
    assert stereo["ha_device_id"] == pair.id and stereo["player_entity_id"] == player.entity_id
    assert stereo["player_device_id"] == local.id
    assert stereo["player_disabled"] is True
    assert [(m["channel"], m["device_id"]) for m in stereo["members"]] == [
        ("left", "L"),
        ("right", "R"),
    ]
    assert "entity_id" not in stereo["members"][1]
    assert rows["R"]["stereo"]["channel"] == "right" and rows["R"]["stereo"]["parent_id"] == "P"
    assert (await panel("device_detail", device_id="P"))["result"]["stereo"] == stereo
    assert (await panel("device_detail", device_id="L"))["result"]["stereo"] == rows["L"]["stereo"]
    for endpoint in ("voice/status", "tts_surrogate/status", "ttc_surrogate/status"):
        response = (await panel(endpoint))["result"]["homes"][0]
        targets = {speaker["id"]: speaker for speaker in response["speakers"]}
        assert targets.keys() == {"L", "R", "U", "V"}
        assert targets["R"]["channel"] == "right" and targets["L"]["channel"] == "left"
        assert "channel" not in targets["U"]
    cloud_snapshot(fake_cloud, R=None)
    await home.runtime_data.async_refresh()
    assert (await panel("device_detail", device_id="P"))["result"]["stereo"] == {
        "status": "incomplete"
    }
    assert "stereo" not in (await panel("device_detail", device_id="L"))["result"]


async def test_write_schema_describes_only_writable_attributes(
    hass: HomeAssistant, setup_sberhome, fake_cloud: FakeSberCloud, panel: Panel
) -> None:
    """Форма действия строится по командам устройства с текущими значениями."""
    fake_cloud.devices = [
        device(
            "lamp",
            commands=[
                {"key": k}
                for k in (
                    "on_off",
                    "light_brightness",
                    "light_mode",
                    "light_colour",
                    "temp",
                    "label",
                )
            ],
            reported=[
                {"key": "on_off", "type": "BOOL", "bool_value": True},
                {"key": "light_brightness", "type": "INTEGER", "integer_value": "250"},
                {"key": "light_mode", "type": "ENUM", "enum_value": "white"},
                {"key": "light_colour", "type": "COLOR", "color_value": {"h": 1, "s": 2, "v": 3}},
                {"key": "temp", "type": "FLOAT", "float_value": 21.5},
                {"key": "label", "type": "STRING", "string_value": "x"},
                {"key": "broken", "type": "INTEGER", "integer_value": "n/a"},
            ],
            attributes=[
                {"key": "on_off", "type": "BOOL"},
                {
                    "key": "light_brightness",
                    "type": "INTEGER",
                    "int_values": {"range": {"min": 50, "max": 1000}, "unit": "%"},
                },
                {
                    "key": "light_mode",
                    "type": "ENUM",
                    "enum_values": {"values": ["white", "colour"]},
                },
                {
                    "key": "light_colour",
                    "type": "COLOR",
                    "color_values": {
                        "h": {"min": 0, "max": 360},
                        "s": {"min": 0, "max": 100, "step": 5},
                    },
                },
                {"key": "temp", "type": "FLOAT", "float_values": {"range": {"min": 5, "max": 30}}},
                {"key": "label", "type": "STRING", "color_values": {}},
                {"key": "broken", "type": "INTEGER"},
                {"key": "online", "type": "BOOL"},
            ],
        )
    ]
    await setup_sberhome(options=ENABLED)

    response = await panel("device_write_schema", device_id="lamp")

    assert response["success"]
    fields = {f["key"]: f for f in response["result"]["fields"]}
    # Атрибуты без команды (online, broken) в форму не попадают.
    assert list(fields) == [
        "on_off",
        "light_brightness",
        "light_mode",
        "light_colour",
        "temp",
        "label",
    ]
    assert fields["on_off"]["current"] is True
    assert fields["light_brightness"] == {
        "key": "light_brightness",
        "label": fields["light_brightness"]["label"],
        "type": "INTEGER",
        "current": 250,
        "range": {"min": 50, "max": 1000},
        "unit": "%",
    }
    assert fields["light_mode"]["enum"] == ["white", "colour"]
    assert fields["light_mode"]["current"] == "white"
    assert fields["light_colour"]["color"] == {
        "h": {"min": 0, "max": 360, "step": 1},
        "s": {"min": 0, "max": 100, "step": 5},
    }
    assert fields["light_colour"]["current"] == {"h": 1, "s": 2, "v": 3}
    assert fields["temp"]["frange"] == {"min": 5, "max": 30}
    assert fields["temp"]["current"] == 21.5
    assert fields["label"]["current"] == "x"
    assert "color" not in fields["label"]


async def test_write_schema_unparseable_integer_has_no_current_value(
    hass: HomeAssistant, setup_sberhome, fake_cloud: FakeSberCloud, panel: Panel
) -> None:
    fake_cloud.devices = [
        device(
            "lamp",
            commands=[{"key": "light_brightness"}],
            reported=[{"key": "light_brightness", "type": "INTEGER", "integer_value": "n/a"}],
            attributes=[{"key": "light_brightness", "type": "INTEGER"}],
        )
    ]
    await setup_sberhome(options=ENABLED)

    response = await panel("device_write_schema", device_id="lamp")

    assert response["result"]["fields"][0]["current"] is None


async def test_write_schema_unknown_device_is_empty(
    hass: HomeAssistant, setup_sberhome, panel: Panel
) -> None:
    await setup_sberhome(options=ENABLED)

    response = await panel("device_write_schema", device_id="ghost")

    assert response["result"] == {"device_id": "ghost", "fields": []}


async def test_device_list_reports_location_groups_icon_and_selection(
    hass: HomeAssistant, setup_sberhome, fake_cloud: FakeSberCloud, panel: Panel
) -> None:
    fake_cloud.groups = [
        {"id": "grp-1", "name": "Вытяжки", "group_type": "GROUP"},
        {"id": "grp-2", "group_type": "GROUP"},
    ]
    fake_cloud.devices = [
        device(
            "lamp",
            name="Люстра",
            group_ids=["room-1", "grp-1", "grp-2"],
            images={"cards_3d_on": "/cards/lamp.png"},
            connection_type="ConnTypeZigbee",
            reported=[{"key": "on_off", "type": "BOOL", "bool_value": True}],
        ),
        device("socket", image_set_type="dt_socket_sber", images={"list_on": "/list/socket.png"}),
        device("mystery", image_set_type="totally_unknown_thing", images=["bad"]),
    ]
    await setup_sberhome(options=ENABLED)

    response = await panel("get_devices")

    assert response["success"]
    result = response["result"]
    assert result["configured"] is True
    by_id = {d["device_id"]: d for d in result["devices"]}
    lamp = by_id["lamp"]
    assert lamp["name"] == "Люстра"
    assert lamp["enabled"] is True
    assert lamp["platforms"] == ["light"]
    assert lamp["room_name"] == "Кухня"
    assert lamp["home_name"] == "Дом"
    assert lamp["groups"] == [{"id": "grp-1", "name": "Вытяжки"}, {"id": "grp-2", "name": "grp-2"}]
    assert lamp["icon_field"] == "cards_3d_on"
    assert lamp["features"] == ["on_off"]
    assert lamp["connection_type"] == "ConnTypeZigbee"
    assert lamp["ha_area_id"] is not None
    assert by_id["socket"]["enabled"] is False
    assert by_id["socket"]["icon_field"] == "list_on"
    assert by_id["socket"]["ha_area_id"] is None
    assert by_id["mystery"]["category"] is None
    assert by_id["mystery"]["icon_field"] is None


async def test_device_list_marks_devices_bridged_back_from_this_home_assistant(
    hass: HomeAssistant, setup_sberhome, fake_cloud: FakeSberCloud, panel: Panel
) -> None:
    """Устройство, которое мост HA→Сбер выставил из этого же HA, помечено петлёй."""
    er.async_get(hass).async_get_or_create("light", "hue", "kitchen", suggested_object_id="kitchen")
    fake_cloud.devices = [
        device("light.kitchen", manufacturer="HA-SberBridge"),
        device("light.elsewhere", manufacturer="HA-SberBridge"),
        device("bridged-no-entity-id", manufacturer="HA-SberBridge"),
    ]
    await setup_sberhome(options={})

    response = await panel("get_devices")

    result = response["result"]
    assert result["configured"] is False
    by_id = {d["device_id"]: d for d in result["devices"]}
    assert by_id["light.kitchen"]["is_bridge"] is True
    assert by_id["light.kitchen"]["bridge_name"] == "HA-SberBridge"
    assert by_id["light.kitchen"]["is_own_loop"] is True
    assert by_id["light.elsewhere"]["is_own_loop"] is False
    assert by_id["bridged-no-entity-id"]["is_own_loop"] is False
    assert all(d["enabled"] for d in result["devices"])


async def test_device_detail_returns_state_entities_and_raw_payload(
    hass: HomeAssistant, setup_sberhome, fake_cloud: FakeSberCloud, panel: Panel
) -> None:
    fake_cloud.devices = [
        device(
            "vac",
            image_set_type="hvac_vacuum_cleaner",
            reported=[{"key": "vacuum_cleaner_status", "type": "ENUM", "enum_value": "cleaning"}],
        )
    ]
    await setup_sberhome(options={"enabled_device_uids": ["SN-vac"]})

    response = await panel("device_detail", device_id="vac")

    assert response["success"]
    result = response["result"]
    assert result["category"] == "vacuum_cleaner"
    assert result["room_name"] == "Кухня"
    assert result["reported_state"][0]["enum_value"] == "cleaning"
    assert result["raw_payload"]["id"] == "vac"
    assert result["ha_entities"]
    # Состояние-перечисление HA сериализуется строкой, а не падает на JSON.
    assert all(
        e["state"] is None or isinstance(e["state"], (str, int, float, bool))
        for e in result["ha_entities"]
    )


async def test_device_detail_unknown_device(
    hass: HomeAssistant, setup_sberhome, panel: Panel
) -> None:
    await setup_sberhome(options={})

    response = await panel("device_detail", device_id="ghost")

    assert response["success"] is False
    assert response["error"]["code"] == "not_found"


async def test_refetch_device_returns_fresh_cloud_payload(
    hass: HomeAssistant, setup_sberhome, fake_cloud: FakeSberCloud, panel: Panel
) -> None:
    fake_cloud.devices = [device("lamp")]
    await setup_sberhome(options=ENABLED)
    fake_cloud.on("GET", "/devices/lamp", {"result": {"id": "lamp", "fresh": True}})

    response = await panel("refetch_device", device_id="lamp")

    assert response["result"] == {"device_id": "lamp", "raw_payload": {"id": "lamp", "fresh": True}}


async def test_refetch_device_reports_cloud_error(
    hass: HomeAssistant, setup_sberhome, fake_cloud: FakeSberCloud, panel: Panel
) -> None:
    fake_cloud.devices = [device("lamp")]
    await setup_sberhome(options=ENABLED)
    fake_cloud.on("GET", "/devices/lamp", httpx.Response(500, json={"message": "boom"}))

    response = await panel("refetch_device", device_id="lamp")

    assert response["success"] is False
    assert response["error"]["code"] == "fetch_failed"


async def test_condition_schema_exposes_read_only_sensor_attributes(
    hass: HomeAssistant, setup_sberhome, fake_cloud: FakeSberCloud, panel: Panel
) -> None:
    """Read-only sensor values can be compared without exposing them as writable actions."""
    fake_cloud.devices = [
        device(
            "sensor",
            commands=[],
            reported=[{"key": "water_leak_state", "type": "BOOL", "bool_value": False}],
            attributes=[{"key": "water_leak_state", "type": "BOOL"}],
        )
    ]
    await setup_sberhome()
    normal = await panel("device_write_schema", device_id="sensor")
    condition = await panel("device_write_schema", device_id="sensor", include_readonly=True)
    assert normal["result"]["fields"] == []
    assert condition["result"]["fields"] == [
        {"key": "water_leak_state", "type": "BOOL", "label": "Water leak state", "current": False}
    ]


async def test_loop_uses_exported_ids_even_without_partner_meta(
    hass: HomeAssistant, setup_sberhome, fake_cloud: FakeSberCloud, panel: Panel
) -> None:
    from types import SimpleNamespace

    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.sberhome.diagnostics import async_get_config_entry_diagnostics

    bridge_entry = MockConfigEntry(domain="sber_mqtt_bridge")
    bridge_entry.add_to_hass(hass)
    er.async_get(hass).async_get_or_create("light", "hue", "one", suggested_object_id="one")
    bridge_entry.runtime_data = SimpleNamespace(
        bridge=SimpleNamespace(
            enabled_entity_ids=["light.one", "light.two"],
            cloud_known_entities=["light.one"],
            ha_serial_prefix="abc12345",
            entities={
                "light.one": SimpleNamespace(
                    name="Lamp",
                    original_name="Lamp",
                    category="light",
                    linked_device={"name": "Lamp", "model": "M-1", "mac": "test-device"},
                )
            },
        )
    )
    fake_cloud.devices = [
        device("cloud", external_id="light.one", manufacturer="Vendor"),
        device("pending", serial="light.two"),
        device(
            "foreign", external_id="light.one", partner_meta={"ha_serial_number": "ha-12345678"}
        ),
        device("possible", name="Lamp"),
        device("hardware", partner_meta={"ha_serial_number": "test-device"}),
        device("plain", name="No link", partner_meta={"secret": "private"}),
        device("marker", partner_meta={"ha_serial_number": "ha-abc12345"}),
        device("conflict", external_id="light.one", serial="light.two"),
    ]
    entry = await setup_sberhome(options={"enabled_device_uids": []})
    rows = {d["device_id"]: d for d in (await panel("get_devices"))["result"]["devices"]}
    assert rows["cloud"]["is_own_loop"] and rows["cloud"]["loop_status"] == "confirmed"
    assert rows["cloud"]["loop_reason"] == "external_id"
    assert rows["cloud"]["bridge_source_entity_id"] == "light.one"
    assert rows["cloud"]["manufacturer"] == "Vendor" and not rows["cloud"]["enabled"]
    assert rows["possible"]["loop_reason"] == "product"
    assert rows["plain"]["loop_status"] == "unknown"
    assert rows["marker"]["loop_reason"] == "instance_marker"
    assert rows["hardware"]["loop_reason"] == "hardware_marker"
    for key in ("pending", "possible", "marker", "hardware"):
        assert rows[key]["loop_status"] == "possible" and not rows[key]["is_own_loop"]
    for key in ("foreign", "conflict"):
        assert rows[key]["loop_status"] == "conflict" and not rows[key]["is_own_loop"]
    detail = (await panel("device_detail", device_id="cloud"))["result"]
    for field in (
        "is_own_loop",
        "loop_status",
        "bridge_source_entity_id",
        "discovery",
        "gateway_fields",
    ):
        assert detail[field] == rows["cloud"][field]
    assert "private" not in str(rows) and "test-device" not in str(rows)
    diagnostics = (await async_get_config_entry_diagnostics(hass, entry))["devices"]
    assert diagnostics["cloud"]["loop_status"] == "confirmed"
    assert diagnostics["foreign"]["gateway_fields"]["ha_serial_number"]
    assert "ha-12345678" not in str(diagnostics) and "light.one" not in str(diagnostics)


async def test_mqtt_external_id_matches_only_a_local_child(
    hass: HomeAssistant, setup_sberhome, fake_cloud: FakeSberCloud, panel: Panel
) -> None:
    from base64 import urlsafe_b64encode
    from types import SimpleNamespace

    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.sberhome.diagnostics import async_get_config_entry_diagnostics

    login = "synthetic-controller"
    bridge_entry = MockConfigEntry(domain="sber_mqtt_bridge", data={"sber_login": login})
    bridge_entry.add_to_hass(hass)
    sources = {"light.a": SimpleNamespace(), "light.b": SimpleNamespace()}
    bridge_entry.runtime_data = SimpleNamespace(
        bridge=SimpleNamespace(
            enabled_entity_ids=list(sources), cloud_known_entities=list(sources), entities=sources
        )
    )

    def external(value):
        return "demo::" + urlsafe_b64encode(value.encode()).decode().rstrip("=")

    fake_cloud.devices = [
        device(
            "root",
            external_id=external(login),
            serial="",
            device_info={"manufacturer": "WirenBoard", "model": "hub", "partner": "b2b"},
            full_categories=[{"slug": "hub"}],
        ),
        *(
            device(
                key,
                name="Spot",
                serial="",
                parent_id="root",
                external_id=external(value),
                device_info={"manufacturer": "B2B", "model": "light", "partner": "b2b"},
                full_categories=[{"slug": "light"}],
            )
            for key, value in [
                ("a", login + "-light.a"),
                ("b", login + "-light.b"),
                ("other", "foreign-light.a"),
            ]
        ),
    ]
    ha_entry = await setup_sberhome(options={"enabled_device_uids": []})
    rows = {d["device_id"]: d for d in (await panel("get_devices"))["result"]["devices"]}
    assert {k for k, row in rows.items() if row["is_own_loop"]} == {"root", "a", "b"}
    assert rows["a"]["bridge_source_entity_id"] == "light.a"
    assert rows["b"]["bridge_source_entity_id"] == "light.b"
    assert rows["root"]["bridge_source_entity_id"] is None
    assert rows["other"]["bridge_source_entity_id"] is None
    diagnostics = await async_get_config_entry_diagnostics(hass, ha_entry)
    for result in (rows, diagnostics):
        assert login not in str(result)
        assert external(login + "-light.a") not in str(result)


async def test_vhub_complete_local_export_with_duplicate_names(
    hass: HomeAssistant, setup_sberhome, fake_cloud: FakeSberCloud, panel: Panel
) -> None:
    from types import SimpleNamespace

    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.sberhome.diagnostics import async_get_config_entry_diagnostics
    from tests.test_import_options import _open_import

    entry = MockConfigEntry(domain="sber_mqtt_bridge")
    entry.add_to_hass(hass)
    entities = {
        "light." + key: SimpleNamespace(
            category="light",
            name="Lamp",
            original_name="Lamp",
            linked_device={"manufacturer": "Vendor", "model": "X"},
        )
        for key in ["a", "b", "c"]
    }
    bridge = SimpleNamespace(
        enabled_entity_ids=list(entities),
        cloud_known_entities=list(entities),
        entities=entities,
        redefinitions={"light.a": {"name": "Desk"}},
    )
    entry.runtime_data = SimpleNamespace(bridge=bridge)
    fake_cloud.devices = [
        device(
            "hub",
            device_info={"manufacturer": "HA-SberBridge", "model": "VHub"},
            external_id="scope::root",
            full_categories=[{"slug": "hub"}],
        ),
        *(
            device(
                key,
                name="Desk" if key == "a" else "Lamp",
                parent_id="hub",
                external_id="scope::" + key,
                serial="",
                device_info={"manufacturer": "Vendor", "model": "X"},
                full_categories=[{"slug": "light"}],
            )
            for key in ["a", "b", "c"]
        ),
        device("native", name="Unrelated"),
    ]
    ha_entry = await setup_sberhome(options={"enabled_device_uids": []})
    rows = {d["device_id"]: d for d in (await panel("get_devices"))["result"]["devices"]}
    assert {k for k, d in rows.items() if d["is_own_loop"]} == {"a", "b", "c"}
    assert rows["a"]["bridge_source_entity_id"] == "light.a"
    assert rows["a"]["loop_reason"] == "vhub_name"
    assert rows["b"]["bridge_source_entity_id"] is None
    assert rows["b"]["loop_reason"] == "vhub_group"
    assert not any(d["enabled"] for d in rows.values())
    detail = (await panel("device_detail", device_id="b"))["result"]
    assert detail["loop_reason"] == "vhub_group" and detail["is_own_loop"]
    assert detail["bridge_source_entity_id"] is None
    form = await _open_import(hass, ha_entry)
    labels = {
        o["value"]: o["label"]
        for o in next(iter(form["data_schema"].schema.values())).config["options"]
    }
    assert "light.a" in labels["a"] and "HA" in labels["b"] and "None" not in labels["b"]
    diag = (await async_get_config_entry_diagnostics(hass, ha_entry))["devices"]
    assert diag["a"]["loop_reason"] == "vhub_name"
    assert "light.a" not in str(diag)
    bridge.cloud_known_entities = ["light.a"]
    refreshed = (await panel("get_devices"))["result"]["devices"]
    assert not any(d["is_own_loop"] for d in refreshed)
