"""IntentService — high-level CRUD над `coordinator.client.scenarios`.

WS endpoints (`websocket_api/intents.py`) делегируют сюда. Сам coordinator
не зависит от модуля intents — service инжектится снаружи.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from homeassistant.exceptions import ServiceValidationError, TemplateError
from homeassistant.helpers.template import Template

from ..const import DOMAIN, MESSAGE_TEMPLATE_ERROR
from ..intent_dispatcher import extract_trigger_type, parse_event_time
from .encoder import decode_scenario, encode_scenario
from .schedules import ScheduleError
from .spec import IntentSpec

if TYPE_CHECKING:
    from ..coordinator import SberHomeCoordinator


@dataclass(slots=True)
class IntentHistory:
    """Display-safe subset of recent events. Never expose raw data or account IDs."""

    rows: list[dict[str, Any]] = field(default_factory=list)
    unavailable: list[str] = field(default_factory=list)


class IntentService:
    """Operations on Sber-сценариях, представленных как IntentSpec.

    Все методы async, ошибки от Sber API (httpx errors, ApiError)
    пробрасываются — WS-endpoint их catch'ает и переводит в
    `connection.send_error`.
    """

    def __init__(self, coordinator: SberHomeCoordinator) -> None:
        self._coord = coordinator

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------
    async def list_intents(self, history: IntentHistory | None = None) -> list[IntentSpec]:
        """Все сценарии Sber как IntentSpec'ы.

        Дёргает /scenario/v2/scenario, parsing в spec'ы. Кэш сценариев
        в координаторе (coordinator.scenarios) тоже обновляется
        периодически, но мы шлём свежий fetch — UI ждёт точного списка
        после CRUD-операций.
        """
        # API возвращает list[ScenarioDto] — но мы хотим raw dict для
        # forward-compat с raw_extras. Используем low-level transport.
        resp = await self._coord.client.transport.get("/scenario/v2/scenario")
        payload = resp.json()
        # Sber отдаёт {"scenarios": [...], "pagination": {...}} — НЕ
        # обёрнутый в "result" (live observation).
        scenarios = _extract_scenarios_list(payload)
        specs = [decode_scenario(s) for s in scenarios]
        # Заполняем last_fired_at из event log (best-effort).
        await self._populate_last_fired_at(specs, history)
        return specs

    async def get_intent(self, scenario_id: str) -> IntentSpec | None:
        """Один сценарий по id, или None если не найден."""
        resp = await self._coord.client.transport.get(f"/scenario/v2/scenario/{scenario_id}")
        payload = resp.json()
        if isinstance(payload, dict) and "result" in payload and len(payload) <= 2:
            payload = payload["result"]
        if not isinstance(payload, dict) or not payload.get("id"):
            return None
        spec = decode_scenario(payload)
        await self._populate_last_fired_at([spec])
        return spec

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------
    async def create_intent(self, spec: IntentSpec) -> IntentSpec:
        """Создать новый Sber-сценарий из IntentSpec.

        Returns:
            IntentSpec с заполненным id (из ответа Sber).
        """
        self._render_phrase_templates(spec)
        body = self._encode_for_write(spec)
        # Sber требует POST без id — encoder его и не выставляет (spec.id
        # игнорируется на encode).
        body.pop("id", None)
        resp = await self._coord.client.transport.post("/scenario/v2/scenario", json=body)
        payload = resp.json()
        if isinstance(payload, dict) and "result" in payload and len(payload) <= 2:
            payload = payload["result"]
        result = decode_scenario(payload) if isinstance(payload, dict) else spec
        if not spec.enabled and result.id:
            # The cloud can ignore is_active:false on POST. Its dedicated
            # endpoint must confirm deactivation before a disabled create succeeds.
            try:
                await self._coord.client.scenarios.set_active(result.id, False)
            except Exception:
                await self.delete_intent(result.id)
                raise
            result.enabled = False
        return result

    async def update_intent(self, scenario_id: str, spec: IntentSpec) -> IntentSpec:
        """Обновить существующий сценарий.

        IMPORTANT: spec.raw_extras должен быть actually populated decoder'ом
        (т.е. UI должен передавать spec полученный из list/get, не
        сконструированный с нуля). Иначе при update теряются image/meta/
        home_id и Sber может ответить ошибкой.
        """
        self._render_phrase_templates(spec)
        body = self._encode_for_write(spec)
        # Sber хочет id внутри body для PUT — encoder его не ставит,
        # но можем добавить из аргумента.
        body["id"] = scenario_id
        resp = await self._coord.client.transport.put(
            f"/scenario/v2/scenario/{scenario_id}", json=body
        )
        payload = resp.json()
        if isinstance(payload, dict) and "result" in payload and len(payload) <= 2:
            payload = payload["result"]
        result = decode_scenario(payload) if isinstance(payload, dict) else spec
        if not spec.enabled:
            await self._coord.client.scenarios.set_active(scenario_id, False)
            result.enabled = False
        return result

    async def delete_intent(self, scenario_id: str) -> None:
        await self._coord.client.transport.delete(f"/scenario/v2/scenario/{scenario_id}")

    async def test_intent(self, scenario_id: str) -> dict[str, Any]:
        """«Test now» — реально запустить сценарий через Sber API.

        Endpoint `POST /scenario/v2/scenario/{id}/run` (то же что кнопка
        «Запустить действие» в мобильном приложении Sber). Sber выполнит
        actions (TTS / device_command / push) и запишет в event log →
        scenario_widgets WS push прилетит в HA → coordinator dispatch'ит
        sberhome_intent event автоматически.

        То есть нам НИЧЕГО fire'ить вручную не нужно — Sber-side
        run триггерит наш стандартный pipeline.
        """
        # Sanity check — intent существует.
        spec = await self.get_intent(scenario_id)
        if spec is None:
            raise ValueError(f"Intent {scenario_id} not found")

        result = await self._coord.client.scenarios.run(scenario_id)
        return {
            "ok": True,
            "scenario_id": scenario_id,
            "name": (spec.name or "").strip(),
            "sber_response": result,
        }

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _encode_for_write(spec: IntentSpec) -> dict[str, Any]:
        try:
            body = encode_scenario(spec)
        except ScheduleError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key=err.translation_key
            ) from err
        if not body["steps"][0]["condition"]["nested_conditions_data"]["conditions"]:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="scenario_trigger_required"
            )
        return body

    def _render_phrase_templates(self, spec: IntentSpec) -> None:
        """Render-on-save для TTS phrase'ов с Jinja2-шаблонами (issue #25).

        Sber-облако хранит phrase как plain text и не интерпретирует Jinja2.
        Чтобы шаблоны `{{ states('sensor.x') }}` хотя бы работали при
        сохранении — рендерим на стороне HA и в Sber отправляем уже
        подставленное значение.

        Ограничения (документировать в UI/issue):
        - Значение фиксируется на момент сохранения intent'а.
          Для «живых» значений (обновлять каждое срабатывание) надо
          либо пересохранять intent, либо использовать `notify.sber_tts_*`
          из HA-автоматизации — там HA рендерит service-data на каждом
          вызове.
        - После сохранения spec.actions[i].data['phrase'] содержит
          rendered text, не оригинальный шаблон — round-trip оригинала
          не сохраняется (ограничение wire-формата Sber).

        Мутирует ``spec.actions[i].data`` in-place.
        """
        for action in spec.actions:
            if action.type != "tts":
                continue
            phrase = action.data.get("phrase")
            if not isinstance(phrase, str) or ("{{" not in phrase and "{%" not in phrase):
                continue
            try:
                rendered = Template(phrase, self._coord.hass).async_render(parse_result=False)
            except TemplateError as err:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key=MESSAGE_TEMPLATE_ERROR,
                    translation_placeholders={"error": str(err)},
                ) from err
            action.data["phrase"] = str(rendered)

    async def _populate_last_fired_at(
        self, specs: list[IntentSpec], history: IntentHistory | None = None
    ) -> None:
        """Share one bounded history request per home between list and journal."""
        homes = self._coord.state_cache.get_homes()
        if not homes or (not specs and history is None):
            return
        limit = min(200, max(20, len(specs) * 2))
        ordered: list[tuple[datetime, dict[str, Any]]] = []
        seen: set[str] = set()
        for home in homes:
            if not home.id:
                continue
            try:
                events = await self._coord.client.scenarios.history(home.id, limit=limit)
            except Exception:
                if history is not None:
                    history.unavailable.append(home.id)
                continue
            for event in events:
                if (
                    not event.object_id
                    or event.object_type not in (None, "SCENARIO")
                    or (event.home_id and event.home_id != home.id)
                    or (event.id and event.id in seen)
                ):
                    continue
                when = parse_event_time(event.event_time)
                if when is None or when.tzinfo is None:
                    continue
                if event.id:
                    seen.add(event.id)
                ordered.append(
                    (
                        when,
                        {
                            "scenario_id": event.object_id,
                            "home_id": home.id,
                            "event_time": event.event_time,
                            "name": event.name,
                            "type": event.type,
                            "trigger_type": extract_trigger_type(event),
                        },
                    )
                )
        ordered.sort(key=lambda pair: pair[0], reverse=True)
        latest: dict[tuple[str | None, str], str] = {}
        for _, row in ordered:
            for home_id in (row["home_id"], None):
                latest.setdefault((home_id, row["scenario_id"]), row["event_time"])
            if history is not None:
                history.rows.append(row)
        for spec in specs:
            if spec.id:
                spec.last_fired_at = latest.get((spec.home_id, spec.id))


def _extract_scenarios_list(payload: Any) -> list[dict[str, Any]]:
    """Достать `scenarios[]` из ответа /scenario/v2/scenario."""
    if isinstance(payload, dict) and "result" in payload and len(payload) <= 2:
        payload = payload["result"]
    if isinstance(payload, dict):
        items = payload.get("scenarios")
        if isinstance(items, list):
            return [s for s in items if isinstance(s, dict)]
    if isinstance(payload, list):
        return [s for s in payload if isinstance(s, dict)]
    return []


__all__ = ["IntentService"]
