#!/usr/bin/env python3
"""Изменить цвет лампы. Запуск python examples/set_color.py DEVICE_ID H S B."""

from __future__ import annotations

import asyncio
import sys
from getpass import getpass

from salute_client.home import (
    AttributeValueDto,
    AttrKey,
    ColorValue,
    SberClient,
)


async def main(token: str, device_id: str, hue: int, saturation: int, brightness: int) -> int:
    client = await SberClient.from_companion_token(token)
    try:
        color = ColorValue(hue=hue, saturation=saturation, brightness=brightness)
        await client.devices.set_state(
            device_id,
            [
                AttributeValueDto.of_bool(AttrKey.ON_OFF, True),
                AttributeValueDto.of_color(AttrKey.LIGHT_COLOUR, color),
            ],
        )
        print(f"✅ Цвет установлен: H={hue}° S={saturation}% B={brightness}%")
        return 0
    finally:
        await client.aclose()


if __name__ == "__main__":
    if len(sys.argv) != 5:
        print(__doc__)
        sys.exit(2)
    sys.exit(
        asyncio.run(
            main(
                token=getpass("Companion token > "),
                device_id=sys.argv[1],
                hue=int(sys.argv[2]),
                saturation=int(sys.argv[3]),
                brightness=int(sys.argv[4]),
            )
        )
    )
