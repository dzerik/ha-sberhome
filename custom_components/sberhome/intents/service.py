"""IntentService — high-level CRUD над `coordinator.client.scenarios`.

WS endpoints (`websocket_api/intents.py`) делегируют сюда. Сам coordinator
не зависит от модуля intents — service инжектится снаружи.
"""

from __future__ import annotations

from copy import deepcopy
from typing import TYPE_CHECKING, Any

from homeassistant.exceptions import ServiceValidationError, TemplateError
from homeassistant.helpers.template import Template

from ..const import DOMAIN, MESSAGE_TEMPLATE_ERROR
from .encoder import decode_scenario, encode_scenario
from .schedules import ScheduleError
from .spec import IntentSpec

if TYPE_CHECKING:
    from ..coordinator import SberHomeCoordinator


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
    async def list_intents(self) -> list[IntentSpec]:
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
        await self._populate_last_fired_at(specs)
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

    async def _saved_document(self, scenario_id: str) -> dict[str, Any]:
        """Read a complete, restorable snapshot of the requested scenario only."""
        response = await self._coord.client.transport.get(f"/scenario/v2/scenario/{scenario_id}")
        raw = response.json()
        if isinstance(raw, dict):
            raw = raw.get("result", raw)
        if (
            not isinstance(raw, dict)
            or raw.get("id") != scenario_id
            or not isinstance(raw.get("steps"), list)
            or not isinstance(raw.get("is_active"), bool)
        ):
            raise ValueError("Incomplete scenario snapshot")
        return deepcopy(raw)

    @staticmethod
    def _same_content(left: dict[str, Any], right: dict[str, Any]) -> bool:
        """Fail closed on unknown changes, including changes to nested actions."""
        return {**left, "is_active": False} == {**right, "is_active": False}

    async def _restore_disabled(
        self, scenario_id: str, original: dict[str, Any], attempted: dict[str, Any]
    ) -> dict[str, Any]:
        """Check ambiguous writes before compensating. Never execute a scenario."""
        current = await self._saved_document(scenario_id)
        if self._same_content(current, attempted):
            if not current["is_active"]:
                return current
            if original["is_active"]:
                return current
            # The cloud can enable a scenario again when replacing its content.
            if not self._same_content(current, original):
                try:
                    await self._coord.client.transport.put(
                        f"/scenario/v2/scenario/{scenario_id}", json=deepcopy(original)
                    )
                except Exception:
                    # Even a timeout can follow a committed write.
                    return await self._saved_document(scenario_id)
                current = await self._saved_document(scenario_id)
            if self._same_content(current, original) and current["is_active"]:
                try:
                    await self._coord.client.scenarios.set_active(scenario_id, False)
                except Exception:
                    # Confirm the actual result even if the acknowledgement was lost.
                    return await self._saved_document(scenario_id)
                return await self._saved_document(scenario_id)
        return current

    async def _update_disabled(
        self, scenario_id: str, body: dict[str, Any], spec: IntentSpec
    ) -> IntentSpec:
        """Keep an unmodified backup and report the verified outcome of both writes."""
        try:
            original = await self._saved_document(scenario_id)
        except Exception as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="intent_update_unavailable"
            ) from err
        try:
            response = await self._coord.client.transport.put(
                f"/scenario/v2/scenario/{scenario_id}", json=body
            )
            payload = response.json()
            if isinstance(payload, dict) and "result" in payload:
                payload = payload["result"]
            result = decode_scenario(payload) if isinstance(payload, dict) else spec
            await self._coord.client.scenarios.set_active(scenario_id, False)
        except Exception as err:
            try:
                current = await self._restore_disabled(scenario_id, original, body)
            except Exception:
                current = None
            if (
                current is not None
                and not current["is_active"]
                and self._same_content(current, body)
            ):
                return decode_scenario(current)
            key = "intent_update_restored" if current == original else "intent_update_check"
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key=key) from err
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
        if not spec.enabled:
            return await self._update_disabled(scenario_id, body, spec)
        resp = await self._coord.client.transport.put(
            f"/scenario/v2/scenario/{scenario_id}", json=body
        )
        payload = resp.json()
        if isinstance(payload, dict) and "result" in payload and len(payload) <= 2:
            payload = payload["result"]
        result = decode_scenario(payload) if isinstance(payload, dict) else spec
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
            "note": (
                "Sber-сценарий запущен. Через ~200 мс прилетит "
                "scenario_widgets WS push → HA fire'ит sberhome_intent."
            ),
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

    async def _populate_last_fired_at(self, specs: list[IntentSpec]) -> None:
        """Best-effort fill `last_fired_at` для каждого spec'а из event log.

        Multi-home: проходим по всем HOME-узлам, объединяем events,
        выбираем для каждого scenario_id максимальный event_time. Если
        у юзера несколько домов — sber-side у каждого свой event log,
        нужно слить.
        """
        homes = self._coord.state_cache.get_homes()
        if not homes or not specs:
            return
        limit = max(10, len(specs) * 2)
        latest_per_id: dict[str, str] = {}
        for home in homes:
            if not home.id:
                continue
            try:
                events = await self._coord.client.scenarios.history(home.id, limit=limit)
            except Exception:
                continue
            for ev in events:
                if not (ev.object_id and ev.event_time):
                    continue
                prev = latest_per_id.get(ev.object_id)
                if prev is None or ev.event_time > prev:
                    latest_per_id[ev.object_id] = ev.event_time
        for spec in specs:
            if spec.id and spec.id in latest_per_id:
                spec.last_fired_at = latest_per_id[spec.id]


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
