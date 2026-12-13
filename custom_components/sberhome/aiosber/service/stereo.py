"""Cloud stereo topology. Only reported roles and explicit Gateway links count."""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass

from ..dto import DeviceDto


@dataclass(frozen=True, slots=True)
class Pair:
    """Unverified links are never usable for addressing speakers."""

    status: str
    left_id: str | None = None
    right_id: str | None = None
    pair_id: str | None = None

    @property
    def members(self) -> tuple[tuple[str, str], ...]:
        if self.left_id and self.right_id:
            return (("left", self.left_id), ("right", self.right_id))
        return ()


def is_stereo_parent(dto: DeviceDto) -> bool:
    """An image is a fallback only for missing models, never an override."""
    model = dto.device_info.model if dto.device_info else None
    image = dto.image_set_type
    if dto.primary_category_slug not in (None, "", "default", "stereopair"):
        return False
    if image and not image.startswith("dt_stereopair_"):
        return False
    return model == "stereopair" if model else bool(image)


def _speaker(dto: DeviceDto) -> bool:
    model = dto.device_info.model if dto.device_info else None
    return (
        model.startswith("sberboom") if model else (dto.image_set_type or "").startswith("dt_boom")
    )


def _resolve(
    parent: DeviceDto,
    children: list[DeviceDto],
    homes: Mapping[str, str | None],
    serials: Counter[str],
) -> Pair:
    if len(children) > 2 or parent.parent_id:
        return Pair("conflict")
    home = homes.get(parent.id or "")
    channels: dict[str, tuple[str, str]] = {}
    for child in children:
        child_id = child.id or ""
        serial = (child.serial_number or "").strip()
        channel = child.reported_value("position")
        child_home = homes.get(child_id)
        if (
            not _speaker(child)
            or (child_home and home and child_home != home)
            or serials[serial] > 1
        ):
            return Pair("conflict")
        if channel in ("none", "", None):
            continue
        if channel not in ("left", "right") or channel in channels:
            return Pair("conflict")
        if child_id and serial and child_home:
            channels[channel] = (child_id, serial)
    if len(channels) != 2 or not home:
        return Pair("incomplete")
    left, right = channels["left"], channels["right"]
    # Also used by SBoom. JSON separators and the original case are significant.
    payload = json.dumps(sorted((left[1], right[1]))).encode()
    return Pair("confirmed", left[0], right[0], hashlib.sha256(payload).hexdigest()[:24])


def index_pairs(
    devices: Mapping[str, DeviceDto], homes: Mapping[str, str | None]
) -> dict[str, Pair]:
    """Index the whole account before filtering the imported devices."""
    children: dict[str, list[DeviceDto]] = defaultdict(list)
    serials: Counter[str] = Counter()
    for dto in devices.values():
        if dto.parent_id:
            children[dto.parent_id].append(dto)
        if dto.serial_number:
            serials[dto.serial_number.strip()] += 1
    return {
        uid: _resolve(parent, children[uid], homes, serials)
        for uid, parent in devices.items()
        if is_stereo_parent(parent)
    }
