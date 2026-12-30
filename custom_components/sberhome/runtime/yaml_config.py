"""YAML intents and listeners shared by startup and the reload service."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from ..const import DOMAIN, LOGGER
from ..intents.reconciler import ReconcileReport, reconcile_intents
from ..intents.service import IntentService
from ..intents.yaml_loader import INTENTS_SCHEMA, DuplicateScenarioId, load_intents_from_config
from ..listeners import LISTENERS_SCHEMA, load_listeners_from_config

if TYPE_CHECKING:
    from salute_scenarios.spec import IntentSpec

    from ..coordinator import SberHomeConfigEntry, SberHomeCoordinator

# YAML-config для voice intents — опциональная декларативная альтернатива
# UI-вкладке «Voice Intents». См. intents/yaml_loader.py для shape.
CONF_INTENTS = "intents"
# YAML-config для read-only listeners (Sber scenario events → HA events).
# См. listeners/yaml_loader.py для shape.
CONF_LISTENERS = "listeners"

CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.Schema(
            {
                vol.Optional(CONF_INTENTS, default=[]): INTENTS_SCHEMA,
                vol.Optional(CONF_LISTENERS, default=[]): LISTENERS_SCHEMA,
            }
        ),
    },
    extra=vol.ALLOW_EXTRA,
)

# Ключ в hass.data для хранения распарсенных YAML intent'ов между
# `async_setup()` (где config доступен) и `async_setup_entry()` /
# service reload (где доступа к config-arg нет).
_HASS_DATA_YAML_INTENTS = f"{DOMAIN}_yaml_intents"
# Аналогичный ключ для listeners — раздаётся между async_setup и
# async_setup_entry где coordinator + state_cache уже готовы для резолва
# `filter.home` (по имени) → home_id (UUID).
_HASS_DATA_YAML_LISTENERS = f"{DOMAIN}_yaml_listeners"


@callback
def async_load_yaml(hass: HomeAssistant, config: dict[str, Any]) -> None:
    """Keep setup available even when an optional YAML section is invalid."""
    domain_config = config.get(DOMAIN) or {}
    raw_intents = domain_config.get(CONF_INTENTS) or []
    intent_specs: list = []
    if raw_intents:
        try:
            intent_specs = load_intents_from_config(raw_intents)
        except (vol.Invalid, ValueError) as err:
            LOGGER.error(
                "Ошибка в configuration.yaml sberhome.intents: %s. "
                "YAML-intents игнорируются до исправления.",
                err,
            )
            intent_specs = []
        else:
            LOGGER.info(
                "YAML sberhome.intents: загружено %d intent(s) — будут "
                "синхронизированы с Sber после первого refresh.",
                len(intent_specs),
            )
    hass.data[_HASS_DATA_YAML_INTENTS] = intent_specs

    # Listeners: парсим в том же async_setup. Slugs intents считаем
    # «зарезервированными» — listener с тем же slug автоматически
    # будет отключён (см. listeners.yaml_loader).
    raw_listeners = domain_config.get(CONF_LISTENERS) or []
    listener_specs: list = []
    if raw_listeners:
        reserved_slugs = {slug for s in intent_specs if (slug := s.raw_extras.get("yaml_slug"))}
        try:
            listener_specs = load_listeners_from_config(
                raw_listeners, reserved_slugs=reserved_slugs
            )
        except (vol.Invalid, ValueError) as err:
            LOGGER.error(
                "Ошибка в configuration.yaml sberhome.listeners: %s. "
                "YAML-listeners игнорируются до исправления.",
                err,
            )
            listener_specs = []
        else:
            LOGGER.info(
                "YAML sberhome.listeners: загружено %d listener(s) — "
                "будут активированы после первого refresh (home_id резолв).",
                len(listener_specs),
            )
    hass.data[_HASS_DATA_YAML_LISTENERS] = listener_specs


_YAML_LOCK = f"{DOMAIN}_yaml_lock"
_INTENT_IDS = "yaml_intent_ids"


async def _sync_yaml(
    hass: HomeAssistant,
    entry: SberHomeConfigEntry,
    coord: SberHomeCoordinator,
    specs: list[IntentSpec],
) -> ReconcileReport:
    """Persist IDs per config entry, including successes before a partial failure."""
    before = entry.data.get(_INTENT_IDS, {})
    bindings = dict(before)
    try:
        return await reconcile_intents(
            IntentService(coord), specs, homes=coord.state_cache.get_homes(), bindings=bindings
        )
    finally:
        if bindings != before:
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, _INTENT_IDS: bindings}
            )


async def async_reconcile_yaml_intents(
    hass: HomeAssistant, coordinator: SberHomeCoordinator
) -> None:
    """Применить кэшированные в hass.data YAML-intents к Sber.

    Best-effort: ошибка не блокирует setup интеграции. Подробный отчёт
    о create/update/orphan/failed уходит в LOGGER.info / warning.
    """
    try:
        async with hass.data.setdefault(_YAML_LOCK, asyncio.Lock()):
            yaml_specs = hass.data.get(_HASS_DATA_YAML_INTENTS) or []
            if not yaml_specs:
                return
            assert coordinator.config_entry is not None
            report = await _sync_yaml(hass, coordinator.config_entry, coordinator, yaml_specs)
        LOGGER.info("YAML intents reconciled: %s", report.summary_line())
    except Exception:
        LOGGER.exception(
            "YAML intents reconcile failed — продолжаем без них. "
            "После исправления вызовите service `sberhome.reload_intents`."
        )


def async_apply_yaml_listeners(hass: HomeAssistant, coordinator: SberHomeCoordinator) -> None:
    """Подключить YAML-listeners к coordinator.listener_registry.

    Резолв filter.home: если в YAML был ``home`` (имя), ищем UUID
    среди реальных домов из state_cache. Если не нашли — listener
    отключается (enabled=False) с warning в лог. Если в YAML был
    ``home_id`` и он уже UUID реального дома — пропускаем как есть.

    Идемпотентно: ``listener_registry.replace(...)`` полностью
    заменяет содержимое реестра.
    """
    from dataclasses import replace

    yaml_listeners = hass.data.get(_HASS_DATA_YAML_LISTENERS) or []
    if not yaml_listeners:
        # Явно очищаем registry — могло остаться от прошлого reload'а.
        coordinator.listener_registry.replace([])
        return

    homes = coordinator.state_cache.get_homes()
    homes_by_id = {h.id for h in homes}
    homes_by_name = {h.name.strip().casefold(): h.id for h in homes if h.name}

    resolved_specs = []
    for spec in yaml_listeners:
        raw_home = spec.filter.home_id
        if raw_home is None:
            resolved_specs.append(spec)
            continue
        if raw_home in homes_by_id:
            # Уже UUID реального дома — оставляем как есть.
            resolved_specs.append(spec)
            continue
        resolved_home_id = homes_by_name.get(raw_home.strip().casefold())
        if resolved_home_id is None:
            LOGGER.warning(
                "Listener %r filter.home=%r не найден среди реальных домов — disabled",
                spec.name,
                raw_home,
            )
            resolved_specs.append(replace(spec, enabled=False))
            continue
        new_filter = replace(spec.filter, home_id=resolved_home_id)
        new_spec = replace(spec, filter=new_filter)
        resolved_specs.append(new_spec)

    coordinator.listener_registry.replace(resolved_specs)
    LOGGER.info(
        "YAML listeners применены: %d (enabled=%d) к coordinator.listener_registry",
        len(resolved_specs),
        sum(1 for s in resolved_specs if s.enabled),
    )


async def async_reload_yaml(hass: HomeAssistant, entry: SberHomeConfigEntry) -> dict[str, Any]:
    """Validate configuration and apply the updated intents and listeners."""
    async with hass.data.setdefault(_YAML_LOCK, asyncio.Lock()):
        return await _reload_locked(hass, entry)


async def _reload_locked(hass: HomeAssistant, entry: SberHomeConfigEntry) -> dict[str, Any]:
    from homeassistant.config import async_hass_config_yaml

    coord = entry.runtime_data

    try:
        yaml_config = await async_hass_config_yaml(hass)
    except OSError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="yaml_unavailable",
            translation_placeholders={"error": str(err)},
        ) from err
    except HomeAssistantError as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="yaml_invalid",
            translation_placeholders={"error": str(err)},
        ) from err

    try:
        validated = CONFIG_SCHEMA({DOMAIN: yaml_config.get(DOMAIN) or {}})
        specs = load_intents_from_config(validated[DOMAIN].get(CONF_INTENTS) or [])
    except DuplicateScenarioId as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="yaml_duplicate_scenario_id",
            translation_placeholders={"slug": err.slug},
        ) from err
    except (vol.Invalid, ValueError) as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="yaml_invalid",
            translation_placeholders={"error": str(err)},
        ) from err

    # Listeners (v5.5.0+) перечитываем в той же service-команде.
    # Cross-collection slug collision: intents reserved первыми.
    raw_listeners = validated[DOMAIN].get(CONF_LISTENERS) or []
    try:
        reserved_slugs = {slug for s in specs if (slug := s.raw_extras.get("yaml_slug"))}
        listener_specs = load_listeners_from_config(raw_listeners, reserved_slugs=reserved_slugs)
    except (vol.Invalid, ValueError) as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="yaml_invalid",
            translation_placeholders={"error": f"listeners: {err}"},
        ) from err
    hass.data[_HASS_DATA_YAML_INTENTS] = specs
    hass.data[_HASS_DATA_YAML_LISTENERS] = listener_specs

    report = await _sync_yaml(hass, entry, coord, specs)
    # Listeners применяются отдельно от reconcile — home_id резолв
    # из state_cache + replace в coordinator.listener_registry.
    async_apply_yaml_listeners(hass, coord)

    LOGGER.info(
        "Service sberhome.reload_intents: %d intent(s) + %d listener(s), %s",
        len(specs),
        len(listener_specs),
        report.summary_line(),
    )
    if report.failed:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="intents_reconcile_failed",
            translation_placeholders={
                "count": str(len(report.failed)),
                "intents": ", ".join(slug for slug, _reason in report.failed),
            },
        )
    return {
        "ok": True,
        "intents_count": len(specs),
        "listeners_count": len(listener_specs),
        "results": {entry.entry_id: report.to_dict()},
    }
