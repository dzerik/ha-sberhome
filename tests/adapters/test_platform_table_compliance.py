"""Проверка таблицы платформ после привязки правил Gateway к типам HA.

Библиотека строит таблицу по общему реестру. Здесь ожидаемый набор независимо
собирается из публичных описаний интеграции с учётом специальных сущностей.
"""

from __future__ import annotations

from homeassistant.const import Platform
from salute_mapper.categories import CATEGORY_TO_HA_PLATFORMS
from salute_mapper.gateway_registry import CATEGORIES, FEATURES

# Платформы, добавляемые для категории ВНЕ SberHome-пайплайна.
# Каждая запись обязана иметь комментарий-обоснование.
ALLOWED_EXTRA: dict[str, set[Platform]] = {
    # LED-индикатор колонки создаётся отдельной entity в light.py через
    # IndicatorAPI независимо от FEATURES.
    "sber_speaker": {Platform.LIGHT},
    # Состав и связь создаются вместе по подтверждённому pair_id.
    "sber_stereo_pair": {Platform.BINARY_SENSOR},
}


def _derived_platforms(category: str) -> set[Platform]:
    """Платформы, которые SberHome реально создаст для категории."""
    platforms: set[Platform] = set()
    spec = CATEGORIES.get(category)
    if spec is not None and spec.primary_platform is not None:
        platforms.add(Platform(spec.primary_platform))
    for fs in FEATURES.values():
        if fs.platform is None:
            continue
        # Только category-scoped extras. Global features (battery,
        # signal_strength, online) применимы ко всем категориям и в
        # документационную таблицу не входят.
        if fs.categories is not None and category in fs.categories:
            platforms.add(Platform(fs.platform))
    return platforms


def test_table_covers_every_category_spec():
    """Каждая категория из CATEGORIES задокументирована в таблице."""
    missing = set(CATEGORIES) - set(CATEGORY_TO_HA_PLATFORMS)
    assert not missing, f"Категории без записи в CATEGORY_TO_HA_PLATFORMS: {missing}"


def test_table_has_no_stale_categories():
    """В таблице нет категорий, которых больше нет в CATEGORIES."""
    stale = set(CATEGORY_TO_HA_PLATFORMS) - set(CATEGORIES)
    assert not stale, f"Устаревшие категории в CATEGORY_TO_HA_PLATFORMS: {stale}"


def test_no_duplicate_platforms_in_tuples():
    """Кортежи не содержат дублей (был copy-paste `socket: (..SWITCH, ..SWITCH)`)."""
    for cat, platforms in CATEGORY_TO_HA_PLATFORMS.items():
        assert len(platforms) == len(set(platforms)), f"Дубли платформ у {cat}: {platforms}"


def test_table_matches_actual_registries():
    """Типы платформ HA должны совпадать с доступными сущностями каждой категории."""
    problems: list[str] = []
    for cat in sorted(CATEGORIES):
        documented = {Platform(p) for p in CATEGORY_TO_HA_PLATFORMS.get(cat, ())}
        expected = _derived_platforms(cat) | ALLOWED_EXTRA.get(cat, set())
        if documented != expected:
            extra = documented - expected
            missing = expected - documented
            problems.append(
                f"{cat}: documented={sorted(p.value for p in documented)} "
                f"expected={sorted(p.value for p in expected)} "
                f"(missing={sorted(p.value for p in missing)}, "
                f"extra={sorted(p.value for p in extra)})"
            )
    assert not problems, "CATEGORY_TO_HA_PLATFORMS разъехался с реестрами:\n" + "\n".join(problems)
