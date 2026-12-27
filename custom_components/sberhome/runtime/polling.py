"""Scheduling and failure policy for independently polled cloud endpoints."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable

from salute_client.exceptions import ApiError as CoreApiError
from salute_client.exceptions import RateLimitError

from ..const import LOGGER

# Пауза после ответа 429 без заголовка Retry-After: облако ограничило частоту,
# но не сказало, на сколько. Минута — не долбим облако штатным 30-секундным
# интервалом и не пропадаем надолго.
RATE_LIMIT_DEFAULT_BACKOFF_SEC = 60.0

# Верхняя граница паузы по Retry-After: ошибочный заголовок («через неделю»)
# не должен выключить опрос надолго.
RATE_LIMIT_MAX_BACKOFF_SEC = 3600.0

# Ответы, означающие «аккаунту этот эндпоинт недоступен»: опрос отключается
# молча, это не сбой и не повод беспокоить пользователя.
UNSUPPORTED_STATUS_CODES = frozenset({403, 404, 405, 501})


def rate_limit_delay(retry_after: float | None) -> float:
    """Пауза в секундах по ``RateLimitError.retry_after``: умолчание и верхняя граница."""
    if retry_after is None:
        return RATE_LIMIT_DEFAULT_BACKOFF_SEC
    return min(max(retry_after, 0.0), RATE_LIMIT_MAX_BACKOFF_SEC)


class ThrottledPoll:
    """Throttle-состояние одного best-effort polling-домена.

    Общий паттерн для scenarios/OTA/discovery/indicator: не чаще
    ``interval`` секунд; при исключении в action — disable до manual
    refresh (``reset()``). Раньше это было 4 копии одинакового
    if/try/except/finally в coordinator (~80 строк) — см. SOLID-аудит.
    """

    __slots__ = (
        "disabled",
        "interval",
        "last_error",
        "last_poll_at",
        "name",
        "retry_at",
        "unsupported",
    )

    def __init__(self, interval: float, name: str) -> None:
        self.interval = interval
        self.name = name
        self.disabled: bool = False
        self.last_poll_at: float | None = None
        # Почему отключён: «не поддерживается» (ответ 403/404/405/501 —
        # аккаунту этот эндпоинт недоступен) — ожидаемо и не требует действий;
        # любой другой сбой — повод показать пользователю.
        self.unsupported: bool = False
        self.last_error: str | None = None
        # Не раньше этого момента (epoch seconds): облако ответило 429.
        self.retry_at: float = 0.0

    def due(self, now: float) -> bool:
        """True если пора поллить (не disabled, интервал и пауза 429 прошли)."""
        if self.disabled or now < self.retry_at:
            return False
        return self.last_poll_at is None or now - self.last_poll_at >= self.interval

    def defer(self, now: float, delay: float) -> None:
        """Отложить опрос на ``delay`` секунд от ``now`` (ответ 429), не отключая его."""
        self.retry_at = now + delay

    def reset(self) -> None:
        """Manual refresh — снять disable-флаг."""
        self.disabled = False
        self.unsupported = False
        self.last_error = None

    async def async_run(self, action: Callable[[], Awaitable[None]]) -> None:
        """Run when due. Delay a rate-limited endpoint and suspend other failures."""
        now = time.time()
        if not self.due(now):
            return
        try:
            await action()
        except RateLimitError as err:
            delay = rate_limit_delay(err.retry_after)
            LOGGER.debug("%s polling rate limited — retry in %.0f s", self.name, delay)
            self.defer(now, delay)
        except Exception as err:
            LOGGER.debug(
                "%s polling failed — disabling until manual refresh",
                self.name,
                exc_info=True,
            )
            self.disabled = True
            self.unsupported = (
                isinstance(err, CoreApiError)
                and getattr(err, "status_code", None) in UNSUPPORTED_STATUS_CODES
            )
            self.last_error = f"{type(err).__name__}: {err}"[:300]
        finally:
            self.last_poll_at = now
