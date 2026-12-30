"""Reconciler: применяет YAML-intents к Sber через IntentService.

Стратегия — **additive** (v5.2.0):

1. Парсим YAML-список → ``list[IntentSpec]`` со ``yaml_slug``.
2. Запрашиваем все intent'ы из Sber.
3. Делим их на:

   - Управляемые сценарии узнаём по сохранённому ID или маркеру описания.
   - Для привязки ранее созданного сценария можно указать scenario_id в YAML.
   - Совпадение имени само по себе не даёт разрешения на запись.

4. Для каждого YAML intent'а:

   - Найден в HA-managed → **UPDATE** (перезатираем согласно YAML).
   - Не найден → **CREATE** с marker'ом в description.

5. HA-managed intent'ы Sber, которых нет в YAML → **НЕ удаляем**
   (additive). Логируем warning, чтобы пользователь видел: «есть
   sirota'й HA-managed intent, удалите вручную из приложения «Салют!»
   если он лишний».

Sync conflict (пользователь редактировал в Sber-app):
    update перезатрёт правки. Это согласовано пользователем при
    проектировании фичи — приоритет YAML как single source of truth.

Все операции бест-эффорт: ошибка в одном intent'е логируется, но
не блокирует обработку остальных. Итоговый отчёт ``ReconcileReport``
показывает что было создано/обновлено/пропущено/упало.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from salute_client.home.dto.union import UnionDto
from salute_scenarios.spec import IntentSpec

from .marker import build_description, parse_slug_from_description

if TYPE_CHECKING:
    from .service import IntentService

_LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class ReconcileReport:
    """Итог одной reconcile-итерации — для service-response / тестов."""

    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    orphans: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)  # (slug, reason)

    def to_dict(self) -> dict[str, object]:
        return {
            "created": list(self.created),
            "updated": list(self.updated),
            "unchanged": list(self.unchanged),
            "orphans": list(self.orphans),
            "failed": [{"slug": s, "error": e} for s, e in self.failed],
            "total_yaml": len(self.created) + len(self.updated) + len(self.unchanged),
        }

    def summary_line(self) -> str:
        return (
            f"created={len(self.created)} updated={len(self.updated)} "
            f"unchanged={len(self.unchanged)} orphans={len(self.orphans)} "
            f"failed={len(self.failed)}"
        )


def _resolve_home_id(spec: IntentSpec, homes: list[UnionDto]) -> tuple[str | None, str | None]:
    """Резолвим target home_id для YAML intent'а.

    Приоритет:
    1. `raw_extras["yaml_home_id"]` (явно задан) — берётся как есть,
       проверка существования делается на ловкость Sber (он сам отвергнёт
       если id невалидный).
    2. `raw_extras["yaml_home_name"]` — резолв по `home.name` среди
       `homes`. Регистр игнорируется, trailing whitespace тоже.
    3. Иначе — default home: первый в списке (это и есть «Мой дом» для
       большинства аккаунтов; для multi-home — первый по порядку
       state_cache.get_homes()).

    Returns:
        Кортеж `(home_id, warning)`. `warning` ставится если YAML
        просил конкретный дом, который не нашёлся — reconciler
        включит его в `report.failed[slug] = warning`.
    """
    extras = spec.raw_extras

    explicit_id = extras.get("yaml_home_id")
    if explicit_id:
        return str(explicit_id), None

    name_hint = extras.get("yaml_home_name")
    if name_hint:
        needle = name_hint.strip().casefold()
        for home in homes:
            if home.id and home.name and home.name.strip().casefold() == needle:
                return home.id, None
        # Запрошенный дом не найден — это user-config error, не молчим.
        return None, (f"home={name_hint!r} not found among {[h.name for h in homes if h.name]}")

    # Default = первый дом (см. websocket_api/rooms.py: default = homes[0]).
    # Если домов нет совсем (пустой state_cache / тест) — возвращаем
    # None без warning'а: пользователь не просил явный home, и Sber
    # сам подставит default-дом на стороне сервера.
    if homes:
        return homes[0].id, None
    return None, None


def _has_explicit_home(spec: IntentSpec) -> bool:
    """Задан ли дом в YAML явно (``home`` или ``home_id``)."""
    extras = spec.raw_extras or {}
    return bool(extras.get("yaml_home_id") or extras.get("yaml_home_name"))


def _prepare_for_sber(spec: IntentSpec, slug: str, home_id: str | None) -> IntentSpec:
    """Подготовить YAML-spec для отправки в Sber: подставить description-маркер
    и target home_id.

    Возвращаем новый instance (мутации избегаем — IntentSpec.actions
    содержит references на оригиналы).
    """
    user_desc = spec.description or ""
    return IntentSpec(
        id=spec.id,
        name=spec.name,
        phrases=list(spec.phrases),
        triggers=list(spec.triggers),
        actions=list(spec.actions),
        enabled=spec.enabled,
        description=build_description(slug, user_desc),
        home_id=home_id,
        raw_extras=dict(spec.raw_extras),
    )


def _spec_equivalent(yaml_spec: IntentSpec, sber_spec: IntentSpec) -> bool:
    """Достаточно ли близки YAML и Sber-версии чтобы пропустить update?

    Сравниваем то, что критично для wire: name, phrases (set), enabled
    и action-dispatch (тип + сериализованный data).
    description-маркер не сравниваем — у sber_spec он уже с маркером,
    а у yaml_spec без.

    Reconcile-инвариант: если ничего из критичного не изменилось — не
    делаем лишних HTTP-вызовов. Минимизирует фланкинг логов и нагрузку
    на Sber.
    """
    if yaml_spec.name.strip() != sber_spec.name.strip():
        return False
    if set(yaml_spec.phrases) != set(sber_spec.phrases):
        return False
    if yaml_spec.enabled != sber_spec.enabled:
        return False
    # home_id — None считаем эквивалентным любому (default-home semantics).
    if yaml_spec.home_id and sber_spec.home_id and yaml_spec.home_id != sber_spec.home_id:
        return False
    # Actions: type + data. Сравниваем как мультимножество, НЕ по порядку:
    # decode раскладывает actions в порядке реестра (tts→device_command→…),
    # а не в исходном порядке tasks, поэтому позиционный zip давал бы вечные
    # ложные «updated» для любого multi-action intent'а с иным YAML-порядком.
    if len(yaml_spec.actions) != len(sber_spec.actions):
        return False
    return _actions_multiset(yaml_spec.actions) == _actions_multiset(sber_spec.actions)


def _actions_multiset(actions: list) -> list[str]:
    """Сортированные (type, data)-ключи для order-independent сравнения."""
    return sorted(
        json.dumps({"type": a.type, "data": a.data}, sort_keys=True, ensure_ascii=False)
        for a in actions
    )


async def _linked_intent(
    service: IntentService,
    spec: IntentSpec,
    slug: str,
    home_id: str | None,
    by_id: dict[str, IntentSpec],
    markers: dict[str, set[str]],
    bindings: dict[str, str],
) -> IntentSpec | None:
    """Resolve ownership by ID, never by display name or supported action types."""
    ids = set(markers.get(slug, ()))
    if slug in bindings:
        ids.add(bindings[slug])
    if not spec.id and len(ids) > 1:
        raise ValueError("Multiple scenarios for this slug. Set scenario_id in YAML.")
    target = spec.id or next(iter(ids), None)
    if target:
        saved = by_id.get(target)
        if saved is None:
            # The list can be incomplete or lag behind a successful write.
            saved = await service.get_intent(target)
            if not saved or saved.id != target:
                raise ValueError("Cannot verify the linked scenario")
        marker = parse_slug_from_description(saved.description)
        if marker not in (None, slug) or any(
            other != slug and sid == target for other, sid in bindings.items()
        ):
            raise ValueError("Scenario already belongs to another YAML slug")
        return saved

    # Legacy installations may have several unmarked copies. Even an exact
    # name match must not silently give YAML ownership of a user's scenario.
    for item in by_id.values():
        if not item.name.strip():
            raise ValueError("Cannot prove absence with an unnamed scenario")
        if (
            item.name.strip() == spec.name.strip()
            and (not home_id or not item.home_id or item.home_id == home_id)
            and not parse_slug_from_description(item.description)
            and item.id not in bindings.values()
        ):
            raise ValueError("Unlinked scenario with the same name. Set scenario_id in YAML.")
    return None


async def reconcile_intents(
    service: IntentService,
    yaml_specs: list[IntentSpec],
    homes: list[UnionDto] | None = None,
    *,
    bindings: dict[str, str] | None = None,
) -> ReconcileReport:
    """Применить YAML-конфигурацию intents к Sber.

    Args:
        service: уже инициализированный `IntentService` (через
            `coordinator.client.scenarios`).
        yaml_specs: список IntentSpec из ``yaml_loader.load_intents_from_config``
            с ``raw_extras["yaml_slug"]``.
        bindings: сохранённые в записи HA связи slug и ID. Обновляются на месте.
        homes: список домов из state_cache.get_homes() для резолюции
            `yaml_home`/`yaml_home_id`. Если None — все intent'ы пойдут
            без явного home_id (Sber выберет default-дом сам).

    Returns:
        ReconcileReport: детальный отчёт по операциям.
    """
    report = ReconcileReport()
    homes = homes or []

    # 1. Снапшот всех intent'ов из Sber.
    try:
        existing = await service.list_intents(require_complete=True)
    except Exception as err:
        _LOGGER.exception("Reconciler: list_intents failed, aborting")
        for spec in yaml_specs:
            report.failed.append(
                (spec.raw_extras.get("yaml_slug", "?"), f"list_intents failed: {err}")
            )
        return report

    # 2. A missing description does not invalidate previously confirmed ownership.
    if bindings is None:
        bindings = {}
    by_id = {sb.id: sb for sb in existing if sb.id}
    markers: dict[str, set[str]] = {}
    for sid, sb in by_id.items():
        marker = parse_slug_from_description(sb.description)
        if marker is not None:
            markers.setdefault(marker, set()).add(sid)

    yaml_slugs = {spec.raw_extras.get("yaml_slug", "") for spec in yaml_specs}

    # 3. Для каждого YAML intent: create / update / unchanged.
    for spec in yaml_specs:
        # Спеки приходят только из yaml_loader, а он всегда проставляет slug.
        slug = spec.raw_extras["yaml_slug"]

        home_id, home_warning = _resolve_home_id(spec, homes)
        if home_warning is not None:
            # User указал явный home, который не найден — failed.
            report.failed.append((slug, home_warning))
            _LOGGER.warning(
                "YAML intent slug=%s: %s — пропуск reconcile.",
                slug,
                home_warning,
            )
            continue

        prepared = _prepare_for_sber(spec, slug, home_id)
        try:
            existing_spec = await _linked_intent(
                service, spec, slug, home_id, by_id, markers, bindings
            )
            if existing_spec is None:
                # CREATE
                created = await service.create_intent(prepared)
                if not created.id:
                    raise ValueError("Create response did not contain a scenario ID")
                bindings[slug] = created.id
                report.created.append(slug)
                _LOGGER.info(
                    "YAML intent created: slug=%s name=%r id=%s",
                    slug,
                    spec.name,
                    created.id,
                )
            else:
                # Only commit ownership after a successful write or an exact match.
                assert existing_spec.id is not None
                # UPDATE — но сначала проверим эквивалентность. Дом сравниваем,
                # только если он задан в YAML явно: у спеки из YAML своего
                # home_id нет (он в raw_extras), и без подстановки перенос
                # сценария в другой дом через YAML никогда не применялся.
                explicit_home = home_id if _has_explicit_home(spec) else None
                if _spec_equivalent(replace(spec, home_id=explicit_home), existing_spec):
                    bindings[slug] = existing_spec.id
                    report.unchanged.append(slug)
                    _LOGGER.debug(
                        "YAML intent unchanged: slug=%s (Sber state matches YAML)",
                        slug,
                    )
                    continue

                # Mergим raw_extras: Sber может хранить служебные поля
                # (image, meta, home_id и т.п.), которые decoder бережно
                # сохраняет в raw_extras. Без этого update теряет их.
                # triggers: YAML их пока не описывает — сохраняем облачные
                # (device/time), иначе update молча стёр бы их. Если YAML
                # когда-нибудь начнёт задавать triggers — они в приоритете.
                prepared_with_extras = IntentSpec(
                    id=existing_spec.id,
                    name=prepared.name,
                    phrases=prepared.phrases,
                    triggers=list(prepared.triggers or existing_spec.triggers),
                    actions=prepared.actions,
                    enabled=prepared.enabled,
                    description=prepared.description,
                    # Явный дом из YAML переносит сценарий; без него сценарий
                    # остаётся в доме, куда его положили в облаке.
                    home_id=explicit_home or existing_spec.home_id,
                    raw_extras={**existing_spec.raw_extras, **prepared.raw_extras},
                )
                await service.update_intent(existing_spec.id, prepared_with_extras)
                bindings[slug] = existing_spec.id
                report.updated.append(slug)
                _LOGGER.info(
                    "YAML intent updated: slug=%s name=%r id=%s",
                    slug,
                    spec.name,
                    existing_spec.id,
                )
        except Exception as err:
            report.failed.append((slug, str(err)))
            _LOGGER.exception("YAML intent failed: slug=%s", slug)

    # 4. Orphan'ы — HA-managed без YAML-counterpart (additive: НЕ удаляем).
    for slug in sorted((markers.keys() | bindings.keys()) - yaml_slugs):
        sid = bindings.get(slug) or next(iter(markers[slug]))
        if (sb := by_id.get(sid)) is not None:
            report.orphans.append(slug)
            _LOGGER.warning(
                "YAML reconcile: orphan HA-managed intent slug=%s name=%r "
                "(не в текущей YAML-конфиге). Additive mode — НЕ удаляем. "
                "Чтобы убрать: удалите вручную в приложении «Салют!» либо "
                "верните секцию в configuration.yaml.",
                slug,
                sb.name,
            )

    _LOGGER.info("YAML reconcile summary: %s", report.summary_line())
    return report


__all__ = ["ReconcileReport", "reconcile_intents"]
