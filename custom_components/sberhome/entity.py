"""Base entity for SberHome integration — fully DTO-driven."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from salute_client.home.dto import AttributeValueDto

from .const import DOMAIN, LOGGER, SPEAKER_MERGE_DOMAIN
from .coordinator import SberHomeCoordinator
from .devices.identity import device_uid
from .runtime.action_errors import async_translate_cloud_errors

if TYPE_CHECKING:
    from salute_client.home.dto.device import DeviceDto

    from .adapters.entities import HaEntityData


def supports_sub_pairing(dto: DeviceDto) -> bool:
    """Only devices advertising child pairing are hubs. Stereo groups also have children."""
    return dto.reported("sub_pairing") is not None or any(
        attr.key == "sub_pairing" for attr in dto.attributes or ()
    )


class SberBaseEntity(CoordinatorEntity[SberHomeCoordinator]):
    """Base class for all SberHome entities (DTO-driven)."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: SberHomeCoordinator,
        device_id: str,
        unique_id_suffix: str = "",
    ) -> None:
        super().__init__(coordinator)
        self._device_id = device_id
        dto = coordinator.devices.get(device_id)
        device_real_id = (dto.id if dto else None) or device_id
        self._attr_unique_id = (
            f"{device_real_id}_{unique_id_suffix}" if unique_id_suffix else device_real_id
        )
        if unique_id_suffix:
            # translation_key → имя берётся из translations (entity.<platform>.<key>.name).
            # НЕ ставим _attr_name: в HA он перебивает и translation_key, и
            # device_class-локализацию (см. Entity._name_internal). Если перевода
            # нет — HA молча использует локализованное имя device_class, а для
            # ключей без device_class именуем через translations на 5 языках.
            self._attr_translation_key = unique_id_suffix
        else:
            self._attr_name = None

    @property
    def available(self) -> bool:
        """Available ≡ coordinator live + device в state_cache + online=True.

        Sber API даёт online-флаг в reported_state, key="online", type=BOOL.
        Отсутствует он — считаем available (legacy-устройства). Ложью он
        бывает редко и только для battery-powered sensors с sleep-mode.
        """
        if not super().available:
            return False
        dto = self.coordinator.state_cache.get_device(self._device_id)
        if dto is None:
            return False
        for av in dto.reported_state:
            if av.key == "online":
                # BOOL API value. av.value type-aware возвращает bool_value.
                online = av.value
                if isinstance(online, bool):
                    return online
                break
        return True

    @property
    def _device_dto(self) -> DeviceDto | None:
        """Типизированный DTO из StateCache."""
        return self.coordinator.state_cache.get_device(self._device_id)

    def _entity_data(self, unique_id: str) -> HaEntityData | None:
        """Найти HaEntityData по unique_id в coordinator.entities[device_id]."""
        for ent in self.coordinator.entities.get(self._device_id, []):
            if ent.unique_id == unique_id:
                return ent
        return None

    @property
    def device_info(self) -> DeviceInfo:
        dto = self._device_dto
        # Единое правило идентичности (identity.device_uid): тем же ключом
        # ключуется выбор устройств. Расхождение этих двух правил и приводило к
        # тому, что переподключённое устройство теряло все сущности.
        serial = device_uid(dto, self._device_id)
        name = dto.display_name if dto else None
        model = dto.device_info.model if dto and dto.device_info else None
        sw_version = dto.sw_version if dto else None
        room_name = self.coordinator.state_cache.device_room(self._device_id)
        identifiers = {(DOMAIN, serial)}
        # Колонкам добавляем общий с sboom_ha identifier — HA сольёт устройства
        # в одну карточку (медиа sboom_ha + настройки sberhome). Общий ключ —
        # тот же serial, которым обе интеграции ключуют колонку.
        from salute_mapper.gateway_entities import resolve_device_category

        if dto is not None and resolve_device_category(dto) == "sber_speaker":
            identifiers.add((SPEAKER_MERGE_DOMAIN, serial))
        return DeviceInfo(
            identifiers=identifiers,
            name=name,
            manufacturer=(dto.device_info.manufacturer if dto and dto.device_info else None)
            or "Sber",
            model=model,
            sw_version=sw_version,
            serial_number=serial,
            suggested_area=room_name,
        )

    def _track_command(
        self, states_dicts: list[dict[str, Any]], requested_at: float, error: str | None = None
    ) -> None:
        """Записать команду в confirmation-tracker (DevTools не должны ломать отправку)."""
        try:
            self.coordinator.command_tracker.record_sent(
                self._device_id,
                states_dicts,
                context_id=self._context.id if self._context is not None else None,
                requested_at=requested_at,
                error=error,
            )
        except Exception:  # pragma: no cover — DevTools must never break sending
            LOGGER.exception("CommandTracker.record_sent failed")

    async def _async_send_attrs(self, attrs: list[AttributeValueDto]) -> None:
        """Send list[AttributeValueDto] via SDK + optimistic cache update.

        Raises:
            HomeAssistantError: Облако отвергло команду; при ошибке авторизации
                дополнительно запускается повторный вход (см. action_errors).
        """
        states_dicts = [a.to_dict() for a in attrs]
        requested_at = time.time()
        async with async_translate_cloud_errors(self.coordinator):
            try:
                # DeviceService.set_state делает HTTP PUT + optimistic patch
                # state_cache (см. salute_client/home/service/device_service.py).
                await self.coordinator.async_send_device_state(self._device_id, attrs)
            except Exception as err:
                # Облако отклонило сам PUT — видно в DevTools; наружу уходит
                # переведённая HomeAssistantError.
                self._track_command(
                    states_dicts, requested_at, error=f"{type(err).__name__}: {err}"
                )
                raise

        # Логируем исходящую команду в WS ring buffer — пользователь видит
        # свои команды рядом с входящими push'ами в панели логов.
        self.coordinator.record_command(self._device_id, states_dicts)
        # DevTools #4: запоминаем команду в confirmation-tracker.  На
        # следующем reported_state для этого device tracker сверит какие
        # keys подтвердились — Sber протокол не даёт correlation id, так
        # что watch-and-match это единственный способ поймать silent
        # rejection (HTTP 200, но device ничего не применил).
        self._track_command(states_dicts, requested_at)

        # Optimistic patch уже сделан DeviceService.set_state — нужно лишь
        # пересобрать mapped entities и уведомить HA-подписчиков.
        self.coordinator.rebuild_caches_and_notify()
