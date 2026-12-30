"""IntentService — high-level CRUD над `coordinator.client.scenarios`.

WS endpoints (`websocket_api/intents.py`) делегируют сюда. Сам coordinator
не зависит от модуля intents — service инжектится снаружи.
"""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from homeassistant.exceptions import ServiceValidationError, TemplateError
from homeassistant.helpers.template import Template
from salute_scenarios import ScenarioEditError, decode_scenario, prepare_create, prepare_update
from salute_scenarios.schedules import ScheduleError
from salute_scenarios.spec import IntentSpec

from ..const import DOMAIN, MESSAGE_TEMPLATE_ERROR
from .dispatcher import extract_trigger_type, parse_event_time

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
    async def list_intents(
        self, history: IntentHistory | None = None, *, require_complete: bool = False
    ) -> list[IntentSpec]:
        """Все сценарии Sber как IntentSpec'ы.

        Дёргает /scenario/v2/scenario, parsing в spec'ы. Кэш сценариев
        в координаторе (coordinator.scenarios) тоже обновляется
        периодически, но мы шлём свежий fetch — UI ждёт точного списка
        после CRUD-операций. Для записи из YAML require_complete запрещает
        отбрасывать повреждённые записи, которые допустимо пропустить в панели.
        """
        # API возвращает list[ScenarioDto] — но мы хотим raw dict для
        # forward-compat с raw_extras. Используем low-level transport.
        path = "/scenario/v2/scenario"
        transport = self._coord.client.transport
        seen: set[str] = set()
        specs: list[IntentSpec] = []
        # Never reconcile a partial list. Bound a faulty server that keeps
        # announcing new pages, even if it gives us distinct IDs each time.
        params: dict[str, str] = {}
        for _ in range(100):
            response = (
                await transport.get(path, params=params) if params else await transport.get(path)
            )
            items, more = _scenario_page(response.json(), seen, require_complete=require_complete)
            specs.extend(decode_scenario(item) for item in items)
            if not more:
                break
            params = {"pagination.offset": str(len(seen)), "pagination.limit": str(len(items))}
        else:
            raise ValueError("Too many scenario pages")
        # Заполняем last_fired_at из event log (best-effort).
        await self._populate_last_fired_at(specs, history)
        return specs

    async def get_intent(self, scenario_id: str) -> IntentSpec | None:
        """Один сценарий по id, или None если не найден."""
        spec = await self._read_intent(scenario_id)
        if spec is not None:
            await self._populate_last_fired_at([spec])
        return spec

    async def _read_intent(self, scenario_id: str) -> IntentSpec | None:
        resp = await self._coord.client.transport.get(f"/scenario/v2/scenario/{scenario_id}")
        payload = resp.json()
        if isinstance(payload, dict) and "result" in payload and len(payload) <= 2:
            payload = payload["result"]
        if not isinstance(payload, dict) or not payload.get("id"):
            return None
        return decode_scenario(payload)

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------
    async def create_intent(self, spec: IntentSpec) -> IntentSpec:
        """Создать новый Sber-сценарий из IntentSpec.

        Returns:
            IntentSpec с заполненным id (из ответа Sber).
        """
        body = await self._encode_for_write(spec)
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
        """Сохранить изменения с исходным идентификатором сценария."""
        body = await self._encode_for_write(spec, scenario_id)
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
        }

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    async def _encode_for_write(
        self, draft: IntentSpec, scenario_id: str | None = None
    ) -> dict[str, Any]:
        self._render_phrase_templates(draft)
        spec = deepcopy(draft)
        source_id = spec.raw_extras.pop("_source_id", None)
        if source_id is not None:
            # The panel only receives an ID, never the source account metadata.
            if not isinstance(source_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", source_id):
                raise ScenarioEditError("id", "некорректный идентификатор сценария")
            current = await self._read_intent(source_id)
            if current is None or current.id != source_id:
                raise ScenarioEditError("id", "исходный сценарий недоступен")
            spec.original = current.original
        try:
            body = (
                prepare_create(spec) if scenario_id is None else prepare_update(spec, scenario_id)
            )
        except ScheduleError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key=err.translation_key
            ) from err
        if not spec.phrases and not spec.triggers:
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


def _scenario_page(
    payload: Any, seen: set[str], *, require_complete: bool
) -> tuple[list[dict[str, Any]], bool]:
    """Accept Gateway and wrapped pages, never an ambiguous or repeated snapshot."""
    page = payload.get("pagination") if isinstance(payload, dict) else None
    if isinstance(payload, dict) and "result" in payload and len(payload) <= 2:
        payload = payload["result"]
        if isinstance(payload, dict) and "pagination" in payload:
            if page is not None and page != payload["pagination"]:
                raise ValueError("Conflicting scenario pagination")
            page = payload["pagination"]
    items = payload.get("scenarios") if isinstance(payload, dict) else payload
    # Preserve the read-only panel's best-effort list. The same fallback
    # must never be used to decide that an unlinked scenario is absent.
    if not require_complete and not (isinstance(page, dict) and page.get("has_next")):
        if not isinstance(items, list):
            return [], False
        return [s for s in items if isinstance(s, dict)], False
    if not isinstance(items, list):
        raise ValueError("Invalid scenario list")
    if page is None:
        page = {}
    if not isinstance(page, dict) or str(page.get("offset", len(seen))) != str(len(seen)):
        raise ValueError("Unexpected scenario page offset")
    more = page.get("has_next", False)
    if not isinstance(more, bool) or (not items and (more or seen)):
        raise ValueError("Incomplete scenario page")
    for item in items:
        sid = item.get("id") if isinstance(item, dict) else None
        if not isinstance(sid, str) or not sid.strip() or sid in seen:
            raise ValueError("Missing or repeated scenario ID")
        if require_complete and not isinstance(item.get("name"), str):
            raise ValueError("Invalid scenario name")
        seen.add(sid)
    return items, more


__all__ = ["IntentService"]
