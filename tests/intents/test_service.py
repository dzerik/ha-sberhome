"""IntentService tests."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.sberhome.aiosber.dto.scenario import ScenarioEventDto
from custom_components.sberhome.aiosber.dto.union import UnionDto
from custom_components.sberhome.intents.service import IntentService
from custom_components.sberhome.intents.spec import IntentAction, IntentSpec


def _build_service(
    *,
    list_response: dict | None = None,
    get_response: dict | None = None,
    create_response: dict | None = None,
    update_response: dict | None = None,
    history: list | None = None,
    home_id: str | None = "home-1",
) -> tuple[IntentService, MagicMock]:
    coord = MagicMock()

    # Transport mock for list/get/create/update/delete
    transport = MagicMock()
    transport.get = AsyncMock()
    transport.post = AsyncMock()
    transport.put = AsyncMock()
    transport.delete = AsyncMock()

    def _resp(payload):
        r = MagicMock()
        r.json = MagicMock(return_value=payload)
        return r

    if list_response is not None:
        transport.get.return_value = _resp(list_response)
    if create_response is not None:
        transport.post.return_value = _resp(create_response)
    if update_response is not None:
        transport.put.return_value = _resp(update_response)

    # PR #5 (v5.0.0): IntentService использует coord.client.transport (не home_api)
    coord.client = MagicMock()
    coord.client.transport = transport
    coord.client.scenarios = MagicMock()
    coord.client.scenarios.history = AsyncMock(return_value=history or [])
    coord.client.scenarios.execute_command = AsyncMock(return_value={"ok": True})

    coord.state_cache = MagicMock()
    if home_id:
        home_dto = UnionDto(id=home_id)
        coord.state_cache.get_home = MagicMock(return_value=home_dto)
        coord.state_cache.get_homes = MagicMock(return_value=[home_dto])
    else:
        coord.state_cache.get_home = MagicMock(return_value=None)
        coord.state_cache.get_homes = MagicMock(return_value=[])

    return IntentService(coord), coord


SAMPLE_SCENARIO = {
    "id": "sc-1",
    "name": "Утро",
    "is_active": True,
    "image": "https://...",
    "steps": [
        {
            "tasks": [
                {
                    "type": "PRONOUNCE_COMMAND",
                    "pronounce_data": {"phrase": "Доброе утро", "device_ids": ["s-1"]},
                }
            ],
            "condition": {
                "type": "PHRASES",
                "phrases_data": {"phrases": ["доброе утро"]},
            },
        }
    ],
}


class TestListIntents:
    @pytest.mark.asyncio
    async def test_returns_specs_with_last_fired_at(self):
        history = [
            ScenarioEventDto(
                id="e1",
                event_time="2026-04-27T13:00:00Z",
                object_id="sc-1",
                type="SUCCESS",
            )
        ]
        service, coord = _build_service(
            list_response={"scenarios": [SAMPLE_SCENARIO], "pagination": {}},
            history=history,
        )
        specs = await service.list_intents()
        assert len(specs) == 1
        assert specs[0].id == "sc-1"
        assert specs[0].name == "Утро"
        assert specs[0].last_fired_at == "2026-04-27T13:00:00Z"

    @pytest.mark.asyncio
    async def test_no_home_id_skips_last_fired_at(self):
        service, _ = _build_service(
            list_response={"scenarios": [SAMPLE_SCENARIO], "pagination": {}},
            home_id=None,
        )
        specs = await service.list_intents()
        assert specs[0].last_fired_at is None

    @pytest.mark.asyncio
    async def test_history_failure_does_not_break_list(self):
        service, coord = _build_service(
            list_response={"scenarios": [SAMPLE_SCENARIO], "pagination": {}},
        )
        coord.client.scenarios.history.side_effect = RuntimeError("boom")
        # list_intents должен переварить ошибку history без exception'а наружу.
        specs = await service.list_intents()
        assert len(specs) == 1
        assert specs[0].last_fired_at is None


class TestGetIntent:
    @pytest.mark.asyncio
    async def test_known_id_returns_spec(self):
        service, _ = _build_service(list_response={"result": SAMPLE_SCENARIO})
        spec = await service.get_intent("sc-1")
        assert spec is not None
        assert spec.id == "sc-1"

    @pytest.mark.asyncio
    async def test_missing_returns_none(self):
        service, _ = _build_service(list_response={})
        assert await service.get_intent("nope") is None


class TestCreateIntent:
    @pytest.mark.asyncio
    async def test_creates_and_returns_id(self):
        service, coord = _build_service(
            create_response={"result": {**SAMPLE_SCENARIO, "id": "new-id"}},
        )
        spec = IntentSpec(
            name="X",
            phrases=["x"],
            actions=[IntentAction(type="ha_event_only")],
        )
        result = await service.create_intent(spec)
        assert result.id == "new-id"
        # Проверяем что body не содержит id (POST без id).
        body = coord.client.transport.post.await_args[1]["json"]
        assert "id" not in body

    @pytest.mark.asyncio
    async def test_post_endpoint_used(self):
        service, coord = _build_service(create_response={"result": SAMPLE_SCENARIO})
        await service.create_intent(IntentSpec(name="X", phrases=["x"]))
        path = coord.client.transport.post.await_args[0][0]
        assert path == "/scenario/v2/scenario"


class TestUpdateIntent:
    @pytest.mark.asyncio
    async def test_put_includes_id_in_body(self):
        service, coord = _build_service(
            update_response={"result": SAMPLE_SCENARIO},
        )
        spec = IntentSpec(
            id="sc-1",
            name="Renamed",
            phrases=["x"],
            raw_extras={"image": "https://..."},
        )
        await service.update_intent("sc-1", spec)
        body = coord.client.transport.put.await_args[1]["json"]
        assert body["id"] == "sc-1"
        assert body["name"] == "Renamed"


class TestDeleteIntent:
    @pytest.mark.asyncio
    async def test_calls_delete_endpoint(self):
        service, coord = _build_service()
        await service.delete_intent("sc-99")
        path = coord.client.transport.delete.await_args[0][0]
        assert path == "/scenario/v2/scenario/sc-99"


class TestTestIntent:
    """Test now = реально запустить сценарий через POST /scenario/{id}/run.

    Sber-side actions выполняются, scenario_widgets WS push прилетит в HA
    автоматически и triggers sberhome_intent event через coordinator's
    стандартный pipeline.
    """

    @pytest.mark.asyncio
    async def test_calls_run_endpoint(self):
        service, coord = _build_service(list_response={"result": SAMPLE_SCENARIO})
        coord.client.scenarios.run = AsyncMock(return_value={"ok": True})

        result = await service.test_intent("sc-1")
        coord.client.scenarios.run.assert_awaited_once_with("sc-1")
        assert result["ok"] is True
        assert result["scenario_id"] == "sc-1"
        assert result["name"] == "Утро"

    @pytest.mark.asyncio
    async def test_missing_intent_raises_before_run(self):
        service, coord = _build_service(list_response={})
        coord.client.scenarios.run = AsyncMock()
        with pytest.raises(ValueError, match="not found"):
            await service.test_intent("missing")
        # run НЕ должен быть вызван если intent не найден
        coord.client.scenarios.run.assert_not_awaited()


class TestRenderPhraseTemplates:
    """Render-on-save: TTS phrase с Jinja2-шаблоном рендерится HA до отправки
    в Sber (issue #25). Sber-облако хранит plain text — pre-rendering это
    лучший доступный workaround без архитектурных изменений.
    """

    @pytest.mark.asyncio
    async def test_create_renders_jinja_template_in_tts_phrase(self, hass):
        service, coord = _build_service(create_response={"result": SAMPLE_SCENARIO})
        coord.hass = hass
        hass.states.async_set("sensor.t1", "22.5")

        spec = IntentSpec(
            name="Температура",
            phrases=["температура"],
            actions=[
                IntentAction(
                    type="tts",
                    data={
                        "phrase": "Сейчас {{ states('sensor.t1') }} градусов",
                        "device_ids": ["spk-1"],
                    },
                )
            ],
        )
        await service.create_intent(spec)
        body = coord.client.transport.post.await_args[1]["json"]
        rendered = body["steps"][0]["tasks"][0]["pronounce_data"]["phrase"]
        assert rendered == "Сейчас 22.5 градусов"
        # spec мутирован — render фиксирует значение для следующего save
        assert spec.actions[0].data["phrase"] == "Сейчас 22.5 градусов"

    @pytest.mark.asyncio
    async def test_update_renders_jinja_template_in_tts_phrase(self, hass):
        service, coord = _build_service(update_response={"result": SAMPLE_SCENARIO})
        coord.hass = hass
        hass.states.async_set("sensor.humidity", "60")

        spec = IntentSpec(
            id="sc-1",
            name="Влажность",
            phrases=["влажность"],
            actions=[
                IntentAction(
                    type="tts",
                    data={
                        "phrase": "{{ states('sensor.humidity') }}%",
                        "device_ids": ["spk-1"],
                    },
                )
            ],
            raw_extras={"image": "https://..."},
        )
        await service.update_intent("sc-1", spec)
        body = coord.client.transport.put.await_args[1]["json"]
        assert body["steps"][0]["tasks"][0]["pronounce_data"]["phrase"] == "60%"

    @pytest.mark.asyncio
    async def test_create_plain_phrase_passes_through(self, hass):
        """Plain-фразы без `{{`/`{%` идут как есть — нулевая регрессия для
        intent'ов без шаблонов."""
        service, coord = _build_service(create_response={"result": SAMPLE_SCENARIO})
        coord.hass = hass

        spec = IntentSpec(
            name="Привет",
            phrases=["привет"],
            actions=[
                IntentAction(
                    type="tts",
                    data={"phrase": "Доброе утро", "device_ids": ["spk-1"]},
                )
            ],
        )
        await service.create_intent(spec)
        body = coord.client.transport.post.await_args[1]["json"]
        assert body["steps"][0]["tasks"][0]["pronounce_data"]["phrase"] == "Доброе утро"

    @pytest.mark.asyncio
    async def test_create_bad_template_raises_before_api_call(self, hass):
        from homeassistant.exceptions import ServiceValidationError

        service, coord = _build_service(create_response={"result": SAMPLE_SCENARIO})
        coord.hass = hass

        spec = IntentSpec(
            name="X",
            phrases=["x"],
            actions=[
                IntentAction(
                    type="tts",
                    data={"phrase": "Темп {{ unclosed", "device_ids": ["spk-1"]},
                )
            ],
        )
        with pytest.raises(ServiceValidationError) as exc_info:
            await service.create_intent(spec)
        assert exc_info.value.translation_domain == "sberhome"
        assert exc_info.value.translation_key == "message_template_error"
        # Sber API НЕ должен быть дёрнут — render падает до запроса
        coord.client.transport.post.assert_not_awaited()


@pytest.mark.parametrize("operation", ["create", "update"])
@pytest.mark.parametrize("returned_active", [True, False])
async def test_disabled_save_applies_dedicated_active_endpoint(operation, returned_active):
    """Live cloud ignored is_active:false on POST; editing must also keep it disabled."""
    response = {**SAMPLE_SCENARIO, "is_active": returned_active}
    service, coord = _build_service(**{f"{operation}_response": response})
    coord.client.scenarios.set_active = AsyncMock()
    spec = IntentSpec(name="Отключённый", phrases=["проверка"], enabled=False)
    if operation == "create":
        result = await service.create_intent(spec)
    else:
        result = await service.update_intent("sc-1", spec)
    coord.client.scenarios.set_active.assert_awaited_once_with("sc-1", False)
    assert result.enabled is False


async def test_disabled_create_cleanup_if_deactivation_fails():
    """Do not leave a new active scenario behind when the required PATCH fails."""
    service, coord = _build_service(create_response=SAMPLE_SCENARIO)
    coord.client.scenarios.set_active = AsyncMock(side_effect=RuntimeError("patch failed"))
    with pytest.raises(RuntimeError, match="patch failed"):
        await service.create_intent(
            IntentSpec(name="Отключённый", phrases=["проверка"], enabled=False)
        )
    coord.client.transport.delete.assert_awaited_once_with("/scenario/v2/scenario/sc-1")


async def test_missing_home_id_skips_unaddressed_history():
    service, coord = _build_service(list_response=[SAMPLE_SCENARIO])
    coord.state_cache.get_homes.return_value = [UnionDto()]
    assert (await service.list_intents())[0].last_fired_at is None
    coord.client.scenarios.history.assert_not_awaited()
