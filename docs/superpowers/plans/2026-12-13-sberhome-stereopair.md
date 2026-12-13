# SberHome · облачная стереопара · план реализации

> Для исполнителя — используйте `subagent-driven-development` или `executing-plans`. Отмечайте шаги по мере проверки.

**Цель** — дать пользователю выбрать «Стереопару» как одно устройство HA, видеть его комнату, подключение и две стороны даже при импорте одной из физических колонок.

**Архитектура** — чистая функция строит связи из всех DeviceDto. Координатор публикует снимок для сенсоров и панели. Общий ключ устройства позволяет SBoom присоединить один локальный медиаплеер.

**Стек** — Python 3.13+, aiosber, sbermap, CoordinatorEntity, Lit, pytest, Chromium.

**Спецификация** — `sboom_ha/docs/superpowers/specs/2026-12-13-native-stereo-design.md`, [наблюдения пользователя](https://github.com/dzerik/sboom_ha/issues/7#issuecomment-7665016960). План лежит в локальном каталоге docs, который игнорирует Git. При фиксации плана добавить файл явно. Пакет ниже обозначен `C = custom_components/sberhome`.

## Общие ограничения

Начинать от актуального main (проверен 2baaad8, 6.6.1). Рабочая HA 6.6.0 и 05ee21f имеют тот же исследованный Python-код. aiosber не импортирует HA, aiohttp или voluptuous. Не менять выбор импорта или комнаты пользователей. Не создавать сокеты для родителя. Отдельный коммит на завершённый этап с `python scripts/bump_version.py 6.7.0b1`, затем `beta` для следующего номера, синхронно CHANGELOG.md. Перед выпуском сверить доступность версий.

## Приоритеты ревью

- Два одинаковых имени и две одиночные колонки в том же доме — один состав строго по parent_id.
- P выбран один, L/R скрыты фильтром импорта — обе роли видны, физические сущности не создаются.
- Пустой глобальный enum и валидный inline position — читаемый канал без права записи.
- Частичный снимок, удаление и повторное создание P — без чужих участников и устаревших команд.
- P присутствует одновременно с двумя участниками в Gateway — нет третьего адресата для речи или аудио.

---

### 1. Категория и индекс состава

**Файлы** — `C/aiosber/service/stereo.py` (новый), `C/sbermap/spec/ha_mapping.py`, `C/sbermap/transform/{category_specs,mapper}.py`, `C/coordinator.py`. Тесты в `tests/aiosber/service/test_stereo.py` и `tests/sbermap/spec/test_ha_mapping.py`.

- [x] Собрать минимальную фикстуру для `DeviceDto.from_dict`. Включить `P.children={"count":"0","limit":"2"}`, `full_categories=[{"slug":"default"}]`, пустой linked, комнату у P и дом у L/R. Добавить обычные колонки U,V с тем же именем и пустым parent_id.

```python
from custom_components.sberhome.aiosber.dto import DeviceDto
from custom_components.sberhome.aiosber.service.stereo import index_pairs
from custom_components.sberhome.sbermap import resolve_device_category

def member(uid, serial, channel):
    return DeviceDto.from_dict({
        "id": uid, "parent_id": "P", "serial_number": serial,
        "device_info": {"model": "sberboom-r2"},
        "image_set_type": "dt_boom_r2_xmas_dark_blue_s",
        "reported_state": [{"key": "position", "type": "ENUM", "enum_value": channel}],
    })

def test_pair_without_children_list():
    p = DeviceDto.from_dict({
        "id": "P", "serial_number": "cloud-uuid", "device_info": {"model": "stereopair"},
        "image_set_type": "dt_stereopair_r2_dark_blue_dark_blue_s",
        "children": {"count": "0", "limit": "2"}, "full_categories": [{"slug": "default"}],
    })
    devices = {"R": member("R", "b"*24, "right"), "P": p, "L": member("L", "a"*24, "left")}
    assert resolve_device_category(p) == "sber_stereo_pair"
    pair = index_pairs(devices, {key: "H" for key in devices})["P"]
    assert (pair.status, pair.left_id, pair.right_id) == ("confirmed", "L", "R")
    assert pair.pair_id == "504644658c6af35ed0548beb"
```

- [x] Выполнить `pytest --no-cov tests/aiosber/service/test_stereo.py tests/sbermap/spec`. Сначала отсутствует индекс, старый resolver возвращает None.
- [x] В `resolve_device_category` распознавать точную модель `stereopair`, при отсутствии модели разрешать префикс `dt_stereopair_`. Известная другая модель и конфликтующие типы не дают автоматически назначить пару. Добавить категорию в таблицы, ограничить выдачу для P сенсором состава и connectivity. Глобальные FeatureSpec и поля `staros_*` не должны создавать у P переключатели. Проверить согласованность `test_platform_table_compliance.py` с реальной выдачей.
- [x] Реализовать `index_pairs(devices: Mapping[str, DeviceDto], homes: Mapping[str, str | None]) -> dict[str, Pair]`. `Pair` — frozen dataclass с `status: str` и необязательными строками `left_id, right_id, pair_id`. Группировать по явному `child.parent_id == parent.id` у распознанного родителя. Для подтверждения нужны известный общий дом, ровно два физических участника, уникальные serial и reported position left/right. Прочие известные родительские отношения игнорировать. При отсутствии сведений — `incomplete`, дубликатах, чужом доме, третьем участнике или цикле — `conflict`, в обоих случаях `pair_id=None`.

```python
from hashlib import sha256
from json import dumps

def pair_digest(left: str, right: str) -> str:
    return sha256(dumps(sorted((left, right))).encode("utf-8")).hexdigest()[:24]
```

- [x] На полном refresh и push пересобирать индекс из `state_cache.get_all_devices()` и `device_home_id` до `enabled_device_ids`. Публиковать изменение участника даже при неизменном DTO выбранного P. Проверить зеркальную перестановку каналов, другую комнату, отсутствующий serial, U/V, одинаковые каналы, два P и исчезновение родителя. Повторить команду до зелёного результата, зафиксировать `feat: распознавать состав стереопары SberHome`.

### 2. Устройство и диагностика только для чтения

**Файлы** — `C/{entity,identity,sensor,binary_sensor,select,diagnostics}.py`, `C/sbermap/transform/feature_specs.py`, `C/websocket_api/{_common,enabled,devices}.py`, `C/strings.json`, `C/translations/{en,ru,be,kk,uz}.json`. Добавить `tests/test_stereo_entities.py`, дополнить `tests/test_select_enum_fallback.py` и `tests/websocket_api/test_panel_selection.py`.

- [x] На предыдущей фикстуре проверить включение только P. Создать тест старого `select.*_position` с пустым enum-кэшем и `attributes[].enum_values.values=["none","left","right"]`. Использовать текущие `_make_coord` и `_entity` из теста select. При отсутствии `position` в commands попытка записи должна завершиться `ServiceValidationError` до HTTP. Ранее select возвращал None либо пытался писать.

```python
def test_position_uses_reported_enum():
    from custom_components.sberhome.sbermap import map_device_to_entities
    position = next(e for e in map_device_to_entities(member("L", "a"*24, "left"))
                    if e.state_attribute_key == "position" and e.platform == "select")
    assert position.state == "left"
    assert tuple(position.options) == ("none", "left", "right")
```

- [x] Запустить `pytest --no-cov tests/test_stereo_entities.py tests/test_select_enum_fallback.py tests/websocket_api/test_panel_selection.py`. Для проверки отсутствия inline и общего кэша тест выше использует fallback на три известных значения только у speaker.position.
- [x] Вывести канал физической колонки диагностическим сенсором. Для совместимости сохранить уже зарегистрированные select с тем же unique_id, валидировать право записи по DTO текущей колонки, убрать из нового UI редактирование read-only канала. Новым установкам без команды не добавлять активный дублирующий select. Варианты брать из inline enum, затем из известных значений. Не затрагивать position штор и остальные enum.
- [x] Для выбранной полной пары возвращать `DeviceInfo(identifiers={("sber_stereo_pair", pair_id)}, name=display_name, model="stereopair")` с предложенной комнатой P. В `find_ha_device` применять тот же ключ. Уникальные ID сенсоров `stereo_{pair_id}_topology` и `stereo_{pair_id}_online`. Состояние первого — `confirmed/incomplete/conflict`, атрибуты — подписи и доступные ссылки на L/R. Connectivity брать только из reported online P, отдельно от статуса состава. Скрытым детям не придумывать entity_id. Выбор импорта по `device_uid(P)` сохранить отдельным.
- [x] Привязку SBoom показывать по реестру устройств и сущностей, включая отключённый плеер. Для каждой отсутствующей стороны показать инструкцию добавления в SBoom через «+», при загруженных обеих — переход на страницу общего устройства для включения плеера. При временном пропадании ребёнка оставить старый объект в диагностическом состоянии без активных ссылок. При смене состава вывести старый объект из доступных, новый зарегистрировать однократно. Для первой неполной P показать причину в панели, регистрацию отложить до подтверждения. Проверить позднее создание после setup, очистку подписок, переименования, включение и выключение импорта, две очередности загрузки SBoom/SberHome и отсутствие дублирования в реестре. Проверить экспорт псевдонимов без исходных serial и адресов. Повторить тесты, зафиксировать `feat: показывать стереопару и каналы в Home Assistant`.

### 3. Панель, речь и аудиовыход

**Файлы** — `C/websocket_api/{devices,tts_surrogate,ttc_surrogate,voice}.py`, `C/www/components/sberhome-{device-picker,device-modal,voice-view,tts-view,ttc-view}.js`, `C/www/i18n/dicts.js`, `C/{audio,voice_commands}.py`, `C/{tts_surrogate,ttc_surrogate}/service.py`. Тесты в `tests/websocket_api/test_panel_devices.py`, `tests/test_voice_commands.py`, `tests/tts_surrogate/test_service.py`, `tests/frontend/voice-panel.test.cjs`.

- [x] Для P с выключенным импортом R проверить ответ `get_devices` и `device_detail`. Ожидаемые добавочные поля в администраторском WS для подтверждённой пары приведены ниже. На физическом устройстве вернуть роль и ссылку на P. При неполном составе отправлять только известные поля и статус.

```json
{"category":"sber_stereo_pair","stereo":{"status":"confirmed","pair_id":"504644658c6af35ed0548beb","members":[{"device_id":"L","channel":"left"},{"device_id":"R","channel":"right"}]}}
```

- [x] Выполнить `pytest --no-cov tests/websocket_api tests/test_voice_commands.py tests/tts_surrogate tests/test_audio_runtime.py`. До реализации поле stereo отсутствует. Добавить в панель строку «Стереопара», комнату P и ссылки «Левая»/«Правая». Оставить собственную комнату детей как есть. Не выводить команды сырого редактора как штатные медиакнопки.
- [x] Переиспользовать общий формат подписи для целей речи. Проверить, что P исключена из TTS, TTC, Voice, SberCast discovery и списка хабов, в том числе при явно переданном ID. Для адресата P отказ до создания сценария или отправки. Проверить реальные прежние маршруты L/R и «весь дом» с mocks, зафиксировать количество вызовов.
- [x] Запустить `node --test tests/frontend/voice-panel.test.cjs` с Chromium по настройке CI, `pytest` (≥99%), `ruff check custom_components/sberhome tests`, `ruff format --check custom_components/sberhome tests` и `mypy custom_components/sberhome`. В USAGE.md описать включение P и роль SBoom. Зафиксировать `feat: показывать участников стереопары в панели SberHome`.

### Проверки и аппаратная приёмка

- [x] В HA 2026.2.3 проверена общая запись устройства, в HA 2026.8.1 проверены раздельные записи двух интеграций с одинаковым идентификатором. В обоих случаях 28 проверок реестра, выбора и панели прошли. Ссылка ведёт на устройство плеера, снятие импорта сохраняет отключённый пользователем плеер.
- [x] Полный прогон на HA 2026.2.3 прошёл с покрытием 99,13%. В Chromium прошли 18 сценариев, включая переходы между сторонами и защиту от смены комнаты во время подключения.
- [ ] На реальной стереопаре проверить, звучит ли одна адресная реплика на двух каналах. Не менять семантику рассылки до этого замера.
