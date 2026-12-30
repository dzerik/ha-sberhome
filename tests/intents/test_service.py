"""IntentService tests."""

from __future__ import annotations

from copy import deepcopy
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.exceptions import ServiceValidationError
from salute_client.home.dto.scenario import ScenarioEventDto
from salute_client.home.dto.union import UnionDto
from salute_scenarios.spec import IntentAction, IntentSpec

from custom_components.sberhome.intents.service import IntentService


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


@pytest.mark.parametrize(
    "invalid", [None, {}, [None], [{"name": "no identifier"}], [{"id": "one", "name": None}]]
)
async def test_malformed_snapshot_blocks_yaml_creation(invalid):
    from custom_components.sberhome.intents.reconciler import reconcile_intents

    service, coord = _build_service(list_response={"scenarios": invalid})
    spec = IntentSpec(
        name="Morning", phrases=["morning"], actions=[], raw_extras={"yaml_slug": "morning"}
    )
    report = await reconcile_intents(service, [spec], bindings={})
    assert report.failed and not report.created
    coord.client.transport.post.assert_not_awaited()


@pytest.mark.parametrize("wrapped", [True, False])
async def test_existing_scenario_on_second_page_is_not_recreated(wrapped):
    from custom_components.sberhome.intents.reconciler import reconcile_intents

    service, coord = _build_service()
    first, last = MagicMock(), MagicMock()
    data = {"scenarios": [SAMPLE_SCENARIO]}
    first.json.return_value = {
        **({"result": data} if wrapped else data),
        "pagination": {"offset": "0", "limit": 1, "has_next": True},
    }
    last.json.return_value = {
        "scenarios": [{**SAMPLE_SCENARIO, "name": "Evening", "id": "sc-2"}],
        "pagination": {"offset": 1, "has_next": False},
    }
    coord.client.transport.get.side_effect = [first, last]
    spec = IntentSpec(name="Evening", phrases=["evening"], raw_extras={"yaml_slug": "evening"})
    report = await reconcile_intents(service, [spec], bindings={})
    assert report.failed and "scenario_id" in report.failed[0][1]
    assert coord.client.transport.get.await_args.kwargs["params"]["pagination.offset"] == "1"
    coord.client.transport.post.assert_not_awaited()


@pytest.mark.parametrize("rows", [[], [SAMPLE_SCENARIO]])
async def test_pagination_must_make_progress(rows):
    service, coord = _build_service(
        list_response={"result": {"scenarios": rows, "pagination": {"has_next": True}}}
    )
    with pytest.raises(ValueError):
        await service.list_intents(require_complete=True)
    assert coord.client.transport.get.await_count <= 2


@pytest.mark.parametrize(
    "payload",
    [
        {"scenarios": [SAMPLE_SCENARIO], "pagination": {"offset": 1}},
        {"scenarios": [SAMPLE_SCENARIO], "pagination": {"has_next": "unknown"}},
        {"result": {"scenarios": [], "pagination": {}}, "pagination": {"has_next": True}},
    ],
)
async def test_conflicting_pagination_cannot_authorize_creation(payload):
    service, coord = _build_service(list_response=payload)
    with pytest.raises(ValueError):
        await service.list_intents(require_complete=True)
    assert coord.client.transport.get.await_count == 1


async def test_paginated_scenarios_have_a_finite_request_budget():
    service, coord = _build_service()

    def page(*args, **kwargs):
        response = MagicMock()
        response.json.return_value = {
            "scenarios": [{**SAMPLE_SCENARIO, "id": str(coord.client.transport.get.await_count)}],
            "pagination": {"has_next": True},
        }
        return response

    coord.client.transport.get.side_effect = page
    with pytest.raises(ValueError, match="Too many"):
        await service.list_intents(require_complete=True)
    assert coord.client.transport.get.await_count == 100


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
    service, coord = _build_service(
        list_response=SAMPLE_SCENARIO, **{f"{operation}_response": response}
    )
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


@pytest.mark.parametrize("failure", ["patch", "put", "restore", "changed", "saved", "unknown"])
async def test_partial_disabled_update_reconciles_only_our_scenario(failure):
    """Use a readback after an ambiguous write and never execute a scenario."""
    before = {**SAMPLE_SCENARIO, "is_active": False, "opaque": {"value": 7}}
    cloud = deepcopy(before)
    service, coord = _build_service()
    client = coord.client
    url = "/scenario/v2/scenario/sc-1"

    def read(path):
        assert path == url
        if failure == "unknown" and cloud != before:
            raise TimeoutError
        return MagicMock(json=lambda: {"result": deepcopy(cloud)})

    def put(path, *, json):
        assert path == url
        if failure == "restore" and json["name"] == before["name"]:
            raise TimeoutError
        cloud.clear()
        cloud.update(deepcopy(json), is_active=True)
        if failure == "put" and json["name"] != before["name"]:
            raise TimeoutError
        return MagicMock(json=lambda: deepcopy(cloud))

    def patch(target, active):
        assert target == "sc-1" and active is False
        if cloud["name"] != before["name"]:
            if failure == "changed":
                cloud["name"] = "Другая правка"
            if failure == "saved":
                cloud["is_active"] = False
            raise TimeoutError
        cloud["is_active"] = False

    client.transport.get.side_effect = read
    client.transport.put.side_effect = put
    client.scenarios.set_active = AsyncMock(side_effect=patch)
    spec = IntentSpec(id="sc-1", name="Новое", phrases=["новое"], enabled=False)
    if failure == "saved":
        saved = await service.update_intent("sc-1", spec)
        assert not saved.enabled
        assert saved.name == "Новое"
    else:
        with pytest.raises(ServiceValidationError) as err:
            await service.update_intent("sc-1", spec)
        if failure in ("patch", "put"):
            assert err.value.translation_key == "intent_update_restored"
            assert cloud == before
            failure = "retry"
            client.scenarios.set_active.side_effect = None
            assert not (await service.update_intent("sc-1", spec)).enabled
        else:
            assert err.value.translation_key == "intent_update_check"
            if failure in ("changed", "unknown"):
                assert client.transport.put.await_count == 1
    client.scenarios.execute_command.assert_not_awaited()
    client.transport.delete.assert_not_awaited()


@pytest.mark.parametrize("bad", [None, {"id": "other", "steps": [], "is_active": False}])
async def test_disabled_update_needs_recoverable_snapshot(bad):
    """No mutation without a verified backup for the exact ID."""
    service, coord = _build_service(list_response={"result": bad})
    with pytest.raises(ServiceValidationError) as err:
        await service.update_intent(
            "sc-1", IntentSpec(name="Draft", phrases=["hello"], enabled=False)
        )
    assert err.value.translation_key == "intent_update_unavailable"
    coord.client.transport.put.assert_not_awaited()
