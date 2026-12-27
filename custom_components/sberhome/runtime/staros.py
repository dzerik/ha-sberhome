"""StarOS speaker settings, refresh policy and serialized equalizer writes."""

from __future__ import annotations

import asyncio
import dataclasses
import time
from collections.abc import Callable
from typing import Any

from homeassistant.const import STATE_OFF, STATE_ON, Platform
from salute_client.exceptions import ApiError as CoreApiError
from salute_client.exceptions import AuthError as CoreAuthError
from salute_client.exceptions import RateLimitError
from salute_client.home.api import StarosSettingsAPI
from salute_client.home.const import STAROS_SETTINGS_POLL_INTERVAL_SEC
from salute_client.home.dto.settings import StarosDeviceDto
from salute_mapper.equalizer import EqualizerWrite, plan_equalizer_restore, plan_equalizer_write
from salute_mapper.staros import build_staros_value, product_supports_equalizer

from ..adapters.staros import (
    StarosSettingEntity,
    build_synthetic_equalizer,
    map_settings_screen_to_entities,
)
from ..const import LOGGER
from ..monitoring.staros_redact import redact_staros_tree
from .polling import ThrottledPoll, rate_limit_delay

# Окно после записи настройки колонки, в течение которого автоматические
# перечитки /v18 пропускаются (сервер ещё отдаёт старое значение). Защита
# optimistic-состояния от преждевременного затирания.
STAROS_WRITE_COOLDOWN_SEC = 12


def _optimistic_staros_state(platform: Platform, value: Any) -> Any:
    """HA-представление нового значения настройки колонки (optimistic)."""
    if platform is Platform.SWITCH:
        return STATE_ON if value else STATE_OFF
    if platform is Platform.SELECT:
        return str(value)
    return value


def _staros_access_denied(err: Exception) -> bool:
    """True, если канал настроек колонок недоступен этому входу.

    `AuthError` — токен не принят и после refresh; `ApiError(403)` — доступ
    запрещён (транспорт не обновляет токен на 403). В обоих случаях
    повторять опрос бессмысленно.
    """
    if isinstance(err, CoreAuthError):
        return True
    return isinstance(err, CoreApiError) and err.status_code == 403


def _as_float(value: Any) -> float:
    """Best-effort приведение к float (для полос эквалайзера)."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


class StarosSettings:
    """Keep the per-entry StarOS cache and control access to speaker settings."""

    def __init__(self, api: StarosSettingsAPI | None, *, on_change: Callable[[], None]) -> None:
        self._api = api
        self._on_change = on_change
        self._equalizer_lock = asyncio.Lock()
        self._write_cooldown_until = 0.0
        self.devices: list[StarosDeviceDto] = []
        self.entities: dict[str, list[StarosSettingEntity]] = {}
        self.poll = ThrottledPoll(STAROS_SETTINGS_POLL_INTERVAL_SEC, "StarosSettings")

    @property
    def available(self) -> bool:
        return self._api is not None

    async def async_poll(self) -> None:
        """Throttled best-effort poll настроек колонок.

        В отличие от прочих доменов, `AuthError` (и 403) не просто отключает
        throttle до ручного refresh, а насовсем гасит домен
        (``_api = None``): для SMS-входа нужного токена нет, и
        повторные попытки бессмысленны. Основной refresh при этом не падает.
        """
        if self._api is None:
            return
        now = time.time()
        if not self.poll.due(now):
            return
        # Не перечитываем сразу после записи — сервер ещё отдаёт старое значение.
        if now < self._write_cooldown_until:
            return
        try:
            await self._refresh()
        except RateLimitError as err:
            self.poll.defer(now, rate_limit_delay(err.retry_after))
            LOGGER.debug("Staros settings polling rate limited", exc_info=True)
        except Exception as err:
            if _staros_access_denied(err):
                LOGGER.warning(
                    "Настройки колонок недоступны для этого входа — отключаю домен: %s",
                    err,
                )
                self._api = None
            else:
                LOGGER.debug("Staros settings polling failed", exc_info=True)
        finally:
            self.poll.last_poll_at = now

    async def async_refresh(self, *, respect_cooldown: bool = False) -> bool:
        """Немедленно перечитать настройки колонок (мимо интервала опроса).

        Нужно, чтобы правки, сделанные в приложении Сбера, подтягивались по
        кнопке «Обновить»/HA-action, а не ждали интервала. ``respect_cooldown``
        (для автоматических путей — WS-push) пропускает перечитку в окне сразу
        после записи, чтобы не затереть optimistic старым значением сервера.
        Возвращает True, если опрос выполнен (домен доступен).
        """
        if self._api is None:
            return False
        if respect_cooldown and time.time() < self._write_cooldown_until:
            return False
        try:
            await self._refresh()
        except Exception as err:
            if _staros_access_denied(err):
                LOGGER.warning(
                    "Настройки колонок недоступны для этого входа — отключаю домен: %s",
                    err,
                )
                self._api = None
            else:
                LOGGER.debug("Staros settings force-refresh failed", exc_info=True)
            return False
        else:
            self.poll.last_poll_at = time.time()
            self._on_change()
            return True

    async def async_dump_raw(self, serial: str | None = None) -> list[dict[str, Any]]:
        """Сырые /v18-деревья настроек колонок — для диагностического дампа.

        Живой запрос к каналу настроек: возвращает исходный JSON экрана
        (с раскрытыми подэкранами) по каждой колонке, чтобы по нему строить
        поддержку новых моделей и тест-фикстуры. `serial` ограничивает одной
        колонкой. Пустой список — канал настроек недоступен (SMS-вход/reauth).
        """
        api = self._api
        if api is None:
            return []
        out: list[dict[str, Any]] = []
        for dev in self.devices:
            if serial and dev.serial_number != serial:
                continue
            try:
                if not dev.product or not dev.serial_number:
                    raise ValueError("Missing StarOS product or serial number")
                tree = await api.get_settings_raw_deep(dev.product, dev.serial_number)
            except Exception as err:  # noqa: BLE001 — диагностика: не роняем весь дамп
                tree = {"error": f"{type(err).__name__}: {err}"}
            # Дамп предназначен для приложения к issue: вычищаем идентификаторы
            # устройства/сети из дерева и не отдаём реальный serial (псевдоним).
            out.append(
                {
                    "serial": f"device-{len(out) + 1}",
                    "product": dev.product,
                    "name": dev.name,
                    "tree": redact_staros_tree(tree),
                }
            )
        return out

    async def _refresh(self) -> None:
        """Загрузить устройства + экраны настроек, перемапить в сущности."""
        api = self._api
        if api is None:
            return
        devices = await api.list_devices()
        self.devices = devices
        new_entities: dict[str, list[StarosSettingEntity]] = {}
        for dev in devices:
            product = dev.product
            serial = dev.serial_number
            if not product or not serial:
                continue
            screen = await api.get_settings_deep(product, serial)
            entities = (
                map_settings_screen_to_entities(screen, product, serial)
                if screen is not None
                else []
            )
            # Аудио-эквалайзер сервер отдаёт в дереве не для всех прошивок, хотя
            # запись поддерживается. Если узла нет, а колонка его поддерживает —
            # синтезируем набор с известной структурой, перенося полосы с прошлого
            # опроса (реального read у канала нет, состояние optimistic).
            has_eq = any(e.eq_group for e in entities)
            if not has_eq and product_supports_equalizer(product):
                entities.extend(self._synthetic_equalizer_entities(product, serial))
            if screen is None and not entities:
                continue
            new_entities[serial] = entities
        self.entities = new_entities

    def _synthetic_equalizer_entities(self, product: str, serial: str) -> list[StarosSettingEntity]:
        """Синтетический эквалайзер, сохраняя полосы/enabled с прошлого опроса."""
        prev = self.entities.get(serial, [])
        # A previous manual edit or a restore is more accurate than reconstructing
        # the user's curve from the currently displayed factory preset.
        known = [s for s in prev if s.product == product and s.eq_group == "equalizer"]
        if any(s.eq_user_bands for s in known):
            return known
        bands: list[float] = []
        enabled = True
        for e in sorted(
            (x for x in prev if x.eq_role == "band" and x.eq_band_index is not None),
            key=lambda x: x.eq_band_index or 0,
        ):
            bands.append(_as_float(e.state))
        for e in prev:
            if e.eq_role == "enabled":
                enabled = e.state == STATE_ON
        return build_synthetic_equalizer(
            product,
            serial,
            enabled=enabled,
            bands=bands or None,
        )

    async def async_set(
        self,
        serial: str,
        product: str,
        node_id: str,
        node_type: str,
        value: Any,
        *,
        pair_id: Callable[[str], str | None] | None = None,
    ) -> None:
        """Записать одну настройку колонки + optimistic update.

        Следующий poll подтвердит реальное состояние. HA-value приводится к
        wire-типу через `build_staros_value`.
        """
        if self._api is None:
            return
        if node_type == "EQUALIZER":
            await self._write_equalizer(
                serial, product, pair_id, lambda rows: plan_equalizer_write(rows, node_id, value)
            )
            return
        await self._api.set_setting(
            product, serial, node_id, node_type, build_staros_value(node_type, value)
        )
        self._write_cooldown_until = time.time() + STAROS_WRITE_COOLDOWN_SEC
        entities = self.entities.get(serial)
        if entities:
            self.entities[serial] = [
                dataclasses.replace(ent, state=_optimistic_staros_state(ent.platform, value))
                if ent.node_id == node_id
                else ent
                for ent in entities
            ]
        self._on_change()

    async def async_restore_equalizer(
        self,
        serial: str,
        group: str,
        frequencies: list[int | None],
        levels: list[float],
        expected: list[float],
        *,
        pair_id: Callable[[str], str | None],
    ) -> None:
        """Restore one compatible personal curve, without any intermediate writes."""
        product = next(
            (e.product for e in self.entities.get(serial, []) if e.eq_group == group), None
        )
        if product is None:
            raise ValueError("Equalizer settings changed")
        await self._write_equalizer(
            serial,
            product,
            pair_id,
            lambda rows: plan_equalizer_restore(
                rows, group, frequencies=frequencies, levels=levels, expected=expected
            ),
        )

    async def _write_equalizer(
        self,
        serial: str,
        product: str,
        pair_id: Callable[[str], str | None] | None,
        build: Callable[[list[StarosSettingEntity]], EqualizerWrite[StarosSettingEntity]],
    ) -> None:
        """Serialize full writes and discard replies for a superseded target."""
        paired = product.lower() == "stereopair"
        target = pair_id(serial) if paired and pair_id else None
        if paired and not target:
            raise ValueError("Stereo pair changed")

        async with self._equalizer_lock:
            if paired and pair_id and pair_id(serial) != target:
                raise ValueError("Stereo pair changed")
            # Build only after the previous writer has committed its complete curve.
            rows = self.entities.get(serial, [])
            plan = build(rows)
            if self._api is None or plan.serial != serial or plan.product != product:
                raise ValueError("Equalizer settings changed")
            await self._api.set_setting(product, serial, plan.group, "EQUALIZER", plan.payload)
            if paired and pair_id and pair_id(serial) != target:
                return
            current = self.entities.get(serial, [])
            # Another setting can change on this speaker during the API call. Only
            # replace the reviewed group, and only while its snapshot still matches.
            if [e for e in current if e.eq_group == plan.group] != [
                e for e in rows if e.eq_group == plan.group
            ]:
                return
            updated = {e.node_id: e for e in plan.entities if e.eq_group == plan.group}
            self._write_cooldown_until = time.time() + STAROS_WRITE_COOLDOWN_SEC
            self.entities[serial] = [
                updated[e.node_id] if e.eq_group == plan.group else e for e in current
            ]
            self._on_change()
