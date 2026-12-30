# SberHome — Справочник по сущностям и автоматизациям

> Версия интеграции: **6.5.0b2**
> Этот документ — справочник для уже установившего интеграцию. Установка, авторизация (Сбер ID и SMS), [параметры интеграции](README.md#параметры-интеграции), [удаление](README.md#удаление), [решение проблем](README.md#решение-проблем), [известные ограничения](README.md#известные-ограничения), благодарности, лицензия — в [README.md](README.md).

---

## Содержание

1. [Введение](#введение)
2. [Поддерживаемые платформы](#поддерживаемые-платформы)
3. [Справочник сущностей по категориям](#справочник-сущностей-по-категориям)
   - [Освещение (light, led_strip)](#освещение-light-led_strip)
   - [Розетки и реле (socket, relay)](#розетки-и-реле-socket-relay)
   - [Чайники (kettle)](#чайники-kettle)
   - [Датчики климата (sensor_temp)](#датчики-климата-sensor_temp)
   - [Датчики протечки (sensor_water_leak)](#датчики-протечки-sensor_water_leak)
   - [Датчики открытия (sensor_door)](#датчики-открытия-sensor_door)
   - [Датчики движения (sensor_pir)](#датчики-движения-sensor_pir)
   - [Датчики дыма (sensor_smoke)](#датчики-дыма-sensor_smoke)
   - [Датчики газа (sensor_gas)](#датчики-газа-sensor_gas)
   - [Шторы, жалюзи, ворота, клапаны (cover)](#шторы-жалюзи-ворота-клапаны-cover)
   - [Кондиционеры и обогреватели (climate)](#кондиционеры-и-обогреватели-climate)
   - [Вентиляторы и очистители воздуха (fan)](#вентиляторы-и-очистители-воздуха-fan)
   - [Увлажнители (hvac_humidifier)](#увлажнители-hvac_humidifier)
   - [Телевизоры (tv)](#телевизоры-tv)
   - [Роботы-пылесосы (vacuum_cleaner)](#роботы-пылесосы-vacuum_cleaner)
   - [Сценарные выключатели (scenario_button)](#сценарные-выключатели-scenario_button)
   - [Домофоны (intercom)](#домофоны-intercom)
   - [Хабы (hub)](#хабы-hub)
   - [Колонки Sber (sber_speaker)](#колонки-sber-sber_speaker)
   - [Стереопара](#стереопара)
4. [Специальные сущности](#специальные-сущности)
   - [Sber-сценарии как кнопки HA](#sber-сценарии-как-кнопки-ha)
   - [Присутствие дома (at_home)](#присутствие-дома-at_home)
   - [LED-индикатор колонок](#led-индикатор-колонок)
   - [Обновления прошивок (update)](#обновления-прошивок-update)
   - [Sber-группы как switch (v5.4.0+)](#sber-группы-как-switch-v540)
   - [TTS-уведомления (notify, v5.6.0+)](#tts-уведомления-notify-v560)
5. [HA events — sberhome_intent](#ha-events--sberhome_intent)
6. [YAML-конфигурация](#yaml-конфигурация)
   - [sberhome.intents (v5.2.0+)](#sberHomeintents-v520)
   - [sberhome.listeners (v5.5.0+)](#sberhomelisteners-v550)
7. [Сервисы HA](#сервисы-ha)
8. [Панель SberStack](#панель-sberstack)
9. [Multi-home](#multi-home)
10. [Световые эффекты (v5.4.0+)](#световые-эффекты-v540)
11. [Нативный TTS — подробно](#нативный-tts--подробно)
12. [Локальный аудиовыход Home Assistant (бета)](#локальный-аудиовыход-home-assistant-бета)

---

## Введение

После установки и авторизации интеграция подтягивает из Sber Gateway все устройства, привязанные к вашему аккаунту. Откройте **Настройки → Устройства и службы → SberHome → Настроить → Импорт устройств**, отметьте нужные устройства и сохраните выбор. Панель для этого не требуется.

Как найти сущности в HA:

- **Настройки → Устройства и службы → SberHome** — полный список устройств.
- **SberStack → Дом → Устройства** (если установлена отдельная интеграция SberStack UI) — список с поиском и фильтрами.
- Имена `entity_id` строятся по шаблону `<platform>.sberhome_<slug_имени_устройства>`.

Обновление состояний:

- Основной канал — **WebSocket push** (`wss://ws.iot.sberdevices.ru`). Изменение в Sber-устройстве приходит в HA обычно менее чем за 2 секунды.
- Резервный канал — **REST polling** (по умолчанию каждые 30 секунд; пока WS активен — раз в 10 минут только для discovery новых устройств).
- Интервал polling настраивается: Настройки → Устройства и службы → SberHome → **Настроить → Настройки подключения** (10–3600 секунд, по умолчанию 30). Там же размер буферов DevTools (10–5000 записей, по умолчанию 200) и ожидание подтверждения команды (1–120 секунд, по умолчанию 10) — подробно в [README.md → Параметры интеграции](README.md#параметры-интеграции).
- Если облако Сбера не отвечает, сущности SberHome (в том числе уведомления «Sber TTS/TTC», сценарии и «Я дома») недоступны до следующего удачного опроса или изменения, пришедшего по WebSocket. В журнал пишется одна запись при потере связи и одна при её возвращении — отдельно для опроса и для WebSocket.
- Команда на несколько сущностей одного типа за один вызов (например, `light.turn_off` для всей комнаты) уходит в облако по очереди, по одной сущности.

---

### Навигация в панели SberStack

Откройте **SberStack → Дом → Автоматизации**. На всех уровнях вкладки расположены вертикально, в том числе на телефоне. Стрелки перемещают фокус, Home и End переходят к краям списка. Для открытия раздела нажмите Enter или пробел. При выходе из голосовых команд активная запись останавливается.

**Дом и группы** содержит переключатели режима присутствия и групп устройств. На телефоне нажмите название блока, чтобы развернуть его. Поиск сценариев учитывает выбранный дом, название и фразы. **Проверить без запуска** сравнивает состояния локально, без команд и событий. **Запустить в Салюте** после подтверждения выполнит реальные действия. [Подробности](#сценарии). Для удаления сценария нужно нажать корзину дважды.

Верхний фильтр ограничивает сценарии, переключатели и получателей выбранным домом. Группы, объединяющие устройства из разных домов, видны только в режиме **Все дома**. Если доступно несколько домов, в этом режиме выберите дом в форме команды.

В **Озвучке** и **Команде** по умолчанию отмечены все колонки выбранного дома. Снимите отметки с ненужных. Пример YAML обновится вместе с выбором. При пустом списке получателей отправка недоступна. В **Голосовых командах** отметьте колонки вручную. При смене дома выбор сбросится.

### Как проверить обратный импорт

В SberStack UI 1.10.0b1 откройте «Салют» и нажмите **Петли и совпадения**. В поиске можно ввести исходный `entity_id`. В карточке на вкладке «Сведения» видны источник и признак сопоставления. Метка предупреждает о возможном дубликате при импорте. Импорт и управление остаются доступными.

- **Из этого HA** появляется при совпадении ID с активным экспортом, который мост считает известным Сберу, или при совпадении состава виртуального хаба VHub. В нескольких установках могут встречаться одинаковые ID.
- Для VHub проверяются производитель `HA-SberBridge`, общий префикс `external_id` и связь по `parent_id`. Должны совпасть количество устройств каждого типа, производители и модели. Нужен хотя бы один однозначный пример с совпавшим именем и известной моделью. Если подходят несколько хабов или мостов, отметка остаётся неоднозначной.
- Если хаб найден, но один и тот же тип и модель встречаются несколько раз, SberHome ищет единственное совпадение имени в обеих группах. При нескольких кандидатах панель показывает «Несколько сущностей» и оставляет `bridge_source_entity_id` пустым. Это предупреждение, выбор импорта не меняется.
- **Совпадение по реестру HA** сохраняет прежнюю проверку производителя `HA-SberBridge` и ID сущности в локальном реестре.
- **Возможная петля** требует проверки. Так отмечаются ещё не подтверждённый экспорт, совпадение метки установки или оборудования, а также единственный кандидат по имени, модели и категории. При нескольких кандидатах или противоречии ID источник остаётся пустым.
- При отсутствии моста или достаточных признаков отметки может не быть. Имя само по себе не подтверждает связь.

В `sberhome/get_devices` и `sberhome/device_detail` доступны `is_own_loop`, `loop_status`, `loop_reason`, `bridge_source_entity_id`, `discovery` и `gateway_fields`. В диагностике записи для каждого устройства сохраняются статус, причина и три флага наличия полей. По ним можно проверить, вернулись ли `external_id`, объект `partner_meta` и непустой `partner_meta.ha_serial_number`. Значения меток в эти флаги не копируются. Полный JSON карточки может содержать личные данные.

### Сверка публикаций MQTT Bridge

В SberStack UI с правами администратора откройте список устройств моста, выберите **Обслуживание → Сверить с домом** и укажите дом. Сверка читает последний полный список устройств всех домов, включая отключённые для импорта в HA. При выборе другого дома статус пересчитывается. Запрос не меняет устройства и не отправляет сообщения в MQTT.

Данные действительны 15 минут с момента опроса. После неудачного или частичного обновления дождитесь следующего полного опроса. Если идентификаторы контроллера или сущности неоднозначны, панель не считает устройство отсутствующим. Проверка подтверждает наличие в инвентаре, отображение карточки в приложении Салют она проверить не может.

Если в полном списке есть только сам контроллер, его подтверждённые публикации
без совпадений попадут в фильтр отсутствующих. Если у устройства совпал внешний
идентификатор, но указан другой контроллер, оно в фильтр не попадёт.

### Шаблоны и продолжение в HA

Откройте **Автоматизации → Сценарии → Шаблоны сценариев**. Местные заготовки доступны сразу. Для озвучки можно заранее выбрать одну колонку выбранного дома. Если каталог возвращает HTTP 501, доступны только местные заготовки. «Загрузить из Салюта» запрашивает каталог при нажатии. У облачных предложений копируются только название и фразы. Выберите устройства и действия, проверьте дом и сохраните черновик. Включайте автозапуск после проверки. Для голосовых названий используйте кириллицу.

В редакторе HA можно использовать [готовый шаблон](blueprints/automation/scenario_actions.yaml). Выберите сущность события сценария SberHome и добавьте собственные действия. Шаблон обрабатывает успешный запуск один раз и при необходимости проверяет причину `PHRASES`. Для этого же сценария выберите один способ подключения, иначе две автоматизации выполнятся независимо.

### Комнаты, колонки и звук

В **Устройствах** выберите дом. **Комнаты → HA** предлагает совпадения по названиям только для подключённых устройств без пространства. Проверьте строки, выберите существующие пространства или создание по имени комнаты. Сохранение меняет привязки в HA. Комнаты Салюта сохраняют свои названия.

**Настроить колонки** позволяет выбрать параметр, значение и совместимые устройства. Проверьте список перед применением и результат каждой операции после. Эквалайзер подтверждённой пары настраивается один раз на пару. Если до отправки команды изменился состав пары, SberHome отменит запись. Обновите настройки колонок, проверьте пару и уровни полос, затем повторите действие.

В **Звук → Мои профили** сохраняются ручные значения полос, включая предыдущую ручную кривую при выбранном заводском пресете. Данные раздельны для каждой колонки или пары и учётной записи в этом браузере. Восстановление переключает эквалайзер в ручной режим, сохраняя состояние включения. Очистка данных сайта удалит эти профили.

## Поддерживаемые платформы

| HA Platform | Когда создаётся | Примерный entity_id |
|---|---|---|
| `binary_sensor` | Датчики (протечка, движение, дверь, дым, газ), online-состояние хаба/колонки | `binary_sensor.sberhome_datchik_dveri_door` |
| `button` | Sber-сценарии (облачные кнопки), кнопки домофона (unlock, reject_call) | `button.sberhome_scenarios_ukhod_iz_doma` |
| `climate` | Кондиционеры, обогреватели, радиаторы, бойлеры, тёплый пол | `climate.sberhome_konditsioner_gostinaya` |
| `cover` | Шторы, жалюзи, ворота, клапаны | `cover.sberhome_shtory_zal` |
| `event` | Сценарные выключатели (физические и виртуальные кнопки Sber) | `event.sberhome_vyklyuchatel_button_1_event` |
| `fan` | Вентиляторы (hvac_fan), очистители воздуха (hvac_air_purifier) | `fan.sberhome_ochistitel_vozdukha` |
| `humidifier` | Увлажнители (hvac_humidifier) | `humidifier.sberhome_uvlazhnytel` |
| `light` | Умные лампы, LED-ленты, LED-индикатор колонок | `light.sberhome_lampa_spalni`, `light.sber_indicator_color` |
| `media_player` | Телевизоры (tv) | `media_player.sberhome_televizor_zal` |
| `notify` | Нативный TTS — озвучка на колонках Sber | `notify.sberhome_moy_dom` |
| `number` | Числовые параметры (целевая температура чайника, таймер LED-ленты, влажность, светопропускание) | `number.sberhome_chaiynik_temperature_set` |
| `select` | Выбор режима (скорость вентилятора, направление потока, программа пылесоса и т.п.) | `select.sberhome_konditsioner_air_flow_direction` |
| `sensor` | Измеряемые величины (температура, влажность, давление, напряжение, ток, мощность, уровень воды, батарея, сигнал) | `sensor.sberhome_datchik_temperatura` |
| `switch` | Розетки, реле, Sber-группы устройств, child_lock, alarm_mute, ночной режим климата, ионизация | `switch.sberhome_rozetka_kuhnya` |
| `update` | Доступность обновлений прошивки (отключено по умолчанию) | `update.sberhome_lampa_spalni_firmware` |
| `vacuum` | Роботы-пылесосы | `vacuum.sberhome_pylesos` |

---

## Справочник сущностей по категориям

В автоматизациях используйте варианты из списка режимов или источников конкретной сущности. Например, режим `auto` доступен у очистителя воздуха, а у обычного вентилятора доступны `low`, `medium`, `high` и `turbo`. При недоступном режиме интеграция отклонит всю команду, включая одновременное включение. Проверьте также диапазон и шаг числовой настройки в карточке сущности.

### Освещение (light, led_strip)

**Primary entity:** `light.<name>`

Поддерживаемые функции зависят от конкретной лампы:

| Функция | HA-атрибут | Условие появления |
|---|---|---|
| Вкл/выкл | `state` | Всегда |
| Яркость | `brightness` | Если устройство поддерживает `light_brightness` |
| Цвет (HS) | `hs_color` | Если поддерживает `light_colour` |
| Цветовая температура | `color_temp_kelvin` | Если поддерживает `light_colour_temp` |
| Световые эффекты (сцены) | `effect`, `effect_list` | Если в firmware есть `light_mode=scene` |

В цветном режиме изменение яркости сохраняет оттенок и насыщенность. Если лампа сообщает
список режимов, SberHome учитывает его вместе с диапазонами цвета и температуры.
При отсутствии списка используются доступные диапазоны. Команды для неподдерживаемого
режима или температуры за пределами диапазона отклоняются до обращения к устройству.

**Дополнительные сущности LED-ленты (led_strip):**

| Entity | Платформа | Описание |
|---|---|---|
| `number.<name>_sleep_timer` | `number` | Таймер автовыключения, 0–720 минут |

**Диагностические сущности (общие для всех устройств):**

| Entity | Платформа | Описание |
|---|---|---|
| `sensor.<name>_battery_percentage` | `sensor` | Заряд батареи, % |
| `sensor.<name>_signal_strength` | `sensor` | Уровень сигнала (low/medium/high или dBm) |
| `binary_sensor.<name>_battery_low_power` | `binary_sensor` | Низкий заряд батареи |
| `binary_sensor.<name>_online` | `binary_sensor` | Подключено к сети (DIAGNOSTIC) |
| `update.<name>_firmware` | `update` | Обновление прошивки (отключено по умолчанию) |

**Пример автоматизации — включить ночной режим подсветки:**

```yaml
automation:
  - alias: "Ночная подсветка в коридоре"
    trigger:
      - platform: time
        at: "22:00:00"
    action:
      - service: light.turn_on
        target:
          entity_id: light.sberhome_lampa_koridor
        data:
          brightness_pct: 15
          color_temp_kelvin: 2700
```

**Пример автоматизации — световой будильник:**

```yaml
automation:
  - alias: "Световой будильник"
    trigger:
      - platform: time
        at: "07:00:00"
    action:
      - service: light.turn_on
        target:
          entity_id: light.sberhome_lampa_spalnya
        data:
          brightness_pct: 1
          color_temp_kelvin: 2700
      - delay: "00:10:00"
      - service: light.turn_on
        target:
          entity_id: light.sberhome_lampa_spalnya
        data:
          brightness_pct: 100
          color_temp_kelvin: 6500
          transition: 600
```

---

### Розетки и реле (socket, relay)

**Primary entity:** `switch.<name>`

**Дополнительные сущности:**

| Entity | Платформа | Описание |
|---|---|---|
| `sensor.<name>_cur_voltage` / `_voltage` | `sensor` | Напряжение, В |
| `sensor.<name>_cur_current` / `_current` | `sensor` | Ток, А |
| `sensor.<name>_cur_power` / `_power` | `sensor` | Мощность, Вт |
| `switch.<name>_child_lock` | `switch` (CONFIG) | Защита от детей |

**Пример автоматизации — защитное отключение по мощности:**

```yaml
automation:
  - alias: "Отключить при перегрузке"
    trigger:
      - platform: numeric_state
        entity_id: sensor.sberhome_rozetka_kuhnya_cur_power
        above: 2500
        for: "00:00:30"
    action:
      - service: switch.turn_off
        target:
          entity_id: switch.sberhome_rozetka_kuhnya
      - service: notify.persistent_notification
        data:
          message: "Розетка кухни отключена — превышение мощности (>2500 Вт)"
          title: "SberHome — предупреждение"
```

**Пример автоматизации — контроль потребления:**

```yaml
automation:
  - alias: "Уведомление: стиральная машина завершила работу"
    trigger:
      - platform: numeric_state
        entity_id: sensor.sberhome_rozetka_stiralka_cur_power
        below: 10
        for: "00:02:00"
    condition:
      - condition: numeric_state
        entity_id: sensor.sberhome_rozetka_stiralka_cur_power
        above: 0
    action:
      - service: notify.mobile_app
        data:
          message: "Стирка завершена"
```

---

### Чайники (kettle)

**Primary entity:** `switch.<name>`

**Дополнительные сущности:**

| Entity | Платформа | Описание |
|---|---|---|
| `number.<name>_kitchen_water_temperature_set` | `number` | Целевая температура, 60–100 °C с шагом 10 |
| `sensor.<name>_kitchen_water_temperature` | `sensor` | Текущая температура воды, °C |
| `sensor.<name>_kitchen_water_level` | `sensor` | Уровень воды, % |
| `binary_sensor.<name>_kitchen_water_low_level` | `binary_sensor` | Низкий уровень воды (PROBLEM) |
| `switch.<name>_child_lock` | `switch` (CONFIG) | Защита от детей |

**Пример автоматизации — утренний сценарий:**

```yaml
automation:
  - alias: "Вскипятить чайник перед подъёмом"
    trigger:
      - platform: time
        at: "06:55:00"
    condition:
      - condition: time
        weekday:
          - mon
          - tue
          - wed
          - thu
          - fri
    action:
      - service: number.set_value
        target:
          entity_id: number.sberhome_chaiynik_kitchen_water_temperature_set
        data:
          value: 100
      - service: switch.turn_on
        target:
          entity_id: switch.sberhome_chaiynik
```

---

### Датчики климата (sensor_temp)

**Primary entity:** нет единой primary — все сущности создаются как extras.

| Entity | Платформа | Описание |
|---|---|---|
| `sensor.<name>_temperature` | `sensor` | Температура, °C |
| `sensor.<name>_humidity` | `sensor` | Влажность, % |
| `sensor.<name>_air_pressure` | `sensor` | Давление, гПа |
| `select.<name>_sensor_sensitive` | `select` (CONFIG) | Чувствительность (auto/high) |
| `select.<name>_temp_unit_view` | `select` (CONFIG) | Единица отображения (celsius/fahrenheit) |

**Пример автоматизации — контроль микроклимата:**

```yaml
automation:
  - alias: "Уведомление о высокой температуре"
    trigger:
      - platform: numeric_state
        entity_id: sensor.sberhome_datchik_temperatura_gostinaya
        above: 28
    action:
      - service: notify.persistent_notification
        data:
          message: >
            Температура в гостиной {{ states('sensor.sberhome_datchik_temperatura_gostinaya') }} °C.
            Рекомендую включить кондиционер.
          title: "Жарко!"
```

**Пример автоматизации — автозапуск увлажнителя:**

```yaml
automation:
  - alias: "Включить увлажнитель при низкой влажности"
    trigger:
      - platform: numeric_state
        entity_id: sensor.sberhome_datchik_temperatura_spalnya_humidity
        below: 40
        for: "00:15:00"
    action:
      - service: humidifier.turn_on
        target:
          entity_id: humidifier.sberhome_uvlazhnytel_spalnya
```

---

### Датчики протечки (sensor_water_leak)

**Primary entity:** `binary_sensor.<name>` (device_class: `moisture`)

| Entity | Платформа | Описание |
|---|---|---|
| `binary_sensor.<name>` | `binary_sensor` | Обнаружена вода (on = протечка) |

**Пример автоматизации — аварийное перекрытие воды:**

```yaml
automation:
  - alias: "Авария: закрыть клапан при протечке"
    trigger:
      - platform: state
        entity_id: binary_sensor.sberhome_datchik_protechki_kuhnya
        to: "on"
    action:
      - service: cover.close_cover
        target:
          entity_id: cover.sberhome_klapan_voda
      - service: notify.mobile_app
        data:
          message: "ВНИМАНИЕ! Обнаружена протечка на кухне. Клапан закрыт."
          title: "Протечка!"
```

---

### Датчики открытия (sensor_door)

**Primary entity:** `binary_sensor.<name>` (device_class: `door`)

| Entity | Платформа | Описание |
|---|---|---|
| `binary_sensor.<name>` | `binary_sensor` | Открыто/закрыто (on = открыто) |
| `binary_sensor.<name>_tamper_alarm` | `binary_sensor` (DIAGNOSTIC) | Вскрытие корпуса (tamper) |
| `select.<name>_sensor_sensitive` | `select` (CONFIG) | Чувствительность (auto/high) |

**Пример автоматизации — уведомление при открытии:**

```yaml
automation:
  - alias: "Уведомление: открыта входная дверь"
    trigger:
      - platform: state
        entity_id: binary_sensor.sberhome_datchik_dveri_vkhod
        to: "on"
    condition:
      - condition: state
        entity_id: binary_sensor.sber_at_home
        state: "off"
    action:
      - service: notify.mobile_app
        data:
          message: "Входная дверь открылась, но вас нет дома"
          title: "Безопасность"
```

---

### Датчики движения (sensor_pir)

Когда датчик передаёт оба признака движения, SberHome использует `pir`, включая значение `false`. Если `pir` отсутствует или пуст, используется `motion_state`.

**Primary entity:** `binary_sensor.<name>` (device_class: `motion`)

| Entity | Платформа | Описание |
|---|---|---|
| `binary_sensor.<name>` | `binary_sensor` | Обнаружено движение (on = есть движение) |
| `select.<name>_sensor_sensitive` | `select` (CONFIG) | Чувствительность (auto/high) |

**Пример автоматизации — свет по датчику движения:**

```yaml
automation:
  - alias: "Свет в коридоре по движению"
    trigger:
      - platform: state
        entity_id: binary_sensor.sberhome_datchik_dvizheniya_koridor
        to: "on"
    action:
      - service: light.turn_on
        target:
          entity_id: light.sberhome_lampa_koridor
        data:
          brightness_pct: 80

  - alias: "Выключить свет в коридоре после простоя"
    trigger:
      - platform: state
        entity_id: binary_sensor.sberhome_datchik_dvizheniya_koridor
        to: "off"
        for: "00:05:00"
    action:
      - service: light.turn_off
        target:
          entity_id: light.sberhome_lampa_koridor
```

---

### Датчики дыма (sensor_smoke)

**Primary entity:** `binary_sensor.<name>` (device_class: `smoke`)

| Entity | Платформа | Описание |
|---|---|---|
| `binary_sensor.<name>` | `binary_sensor` | Обнаружен дым (on = тревога) |
| `switch.<name>_alarm_mute` | `switch` (CONFIG) | Заглушить сигнализацию |

**Пример автоматизации — противопожарная сигнализация:**

```yaml
automation:
  - alias: "Пожарная тревога"
    trigger:
      - platform: state
        entity_id: binary_sensor.sberhome_datchik_dyma_kuhnya
        to: "on"
    action:
      - service: light.turn_on
        target:
          area_id: all
        data:
          hs_color: [0, 100]
          brightness: 255
      - service: notify.mobile_app
        data:
          message: "ПОЖАРНАЯ ТРЕВОГА! Обнаружен дым на кухне!"
          title: "ТРЕВОГА"
          data:
            priority: high
```

---

### Датчики газа (sensor_gas)

**Primary entity:** `binary_sensor.<name>` (device_class: `gas`)

| Entity | Платформа | Описание |
|---|---|---|
| `binary_sensor.<name>` | `binary_sensor` | Обнаружена утечка газа (on = тревога) |
| `switch.<name>_alarm_mute` | `switch` (CONFIG) | Заглушить сигнализацию |
| `select.<name>_sensor_sensitive` | `select` (CONFIG) | Чувствительность |

---

### Шторы, жалюзи, ворота, клапаны (cover)

**Primary entity:** `cover.<name>`

| Категория Sber | HA device_class |
|---|---|
| `curtain` | `curtain` |
| `window_blind` | `blind` |
| `gate` | `gate` |
| `valve` | — (без device_class) |

**Поддерживаемые операции:**

| Сервис HA | Описание |
|---|---|
| `cover.open_cover` | Открыть |
| `cover.close_cover` | Закрыть |
| `cover.set_cover_position` | Установить позицию (0–100%) |
| `cover.stop_cover` | Остановить |

**HA-атрибуты:**

| Атрибут | Описание |
|---|---|
| `current_position` | Текущая позиция, 0–100% |
| `state` | `open` / `closed` / `opening` / `closing` |

**Двустворчатые шторы** — для двустворчатых моделей создаются отдельные сущности `cover.<name>_left` и `cover.<name>_right`.

**Дополнительные сущности (жалюзи, шторы, ворота):**

| Entity | Платформа | Описание |
|---|---|
| `select.<name>_open_rate` | `select` (CONFIG) | Скорость открытия (auto/low/high) |

**Для window_blind дополнительно:**

| Entity | Платформа | Описание |
|---|---|
| `number.<name>_light_transmission_percentage` | `number` | Светопропускаемость, 0–100% |

**Пример автоматизации — шторы по времени:**

```yaml
automation:
  - alias: "Открыть шторы утром"
    trigger:
      - platform: time
        at: "08:00:00"
    condition:
      - condition: time
        weekday: [mon, tue, wed, thu, fri]
    action:
      - service: cover.set_cover_position
        target:
          entity_id: cover.sberhome_shtory_spalnya
        data:
          position: 80

  - alias: "Закрыть шторы на закате"
    trigger:
      - platform: sun
        event: sunset
        offset: "-00:30:00"
    action:
      - service: cover.close_cover
        target:
          entity_id: cover.sberhome_shtory_spalnya
```

---

### Кондиционеры и обогреватели (climate)

Категории: `hvac_ac`, `hvac_heater`, `hvac_radiator`, `hvac_boiler`, `hvac_underfloor_heating`

**Primary entity:** `climate.<name>`

Радиатор, обогреватель, бойлер и тёплый пол показывают `heat` при включении и `off` при выключении. Для выбора температуры ориентируйтесь на минимум, максимум и шаг в карточке. Например, у радиатора с диапазоном 25–40 °C и шагом 5 °C можно выбрать 25, 30, 35 или 40 °C. При вызове из автоматизации SberHome отклонит значение 26 °C до отправки в Салют.

Если устройство сообщает `hvac_temp_set_float`, можно задавать дробные значения через карточку и `climate.set_temperature`. В автоматизации укажите число с точкой, например `temperature: 21.5`. SberHome использует диапазон и шаг из описания устройства. Если шаг отсутствует, применяется 0,1 °C. Если диапазон не указан, используются границы категории.

Карточка показывает подтверждённую устройством дробную уставку. Пока показания нет, используется последняя запрошенная температура. Устройства с единственным ключом `hvac_temp_set` продолжают принимать целые значения.

**Поддерживаемые HVAC-режимы (зависит от модели):**

| HVAC mode | Описание |
|---|---|
| `off` | Выключен |
| `cool` | Охлаждение |
| `heat` | Нагрев |
| `dry` | Осушение |
| `fan_only` | Только вентилятор |
| `auto` | Авто |

**HA-атрибуты:**

| Атрибут | Описание |
|---|---|
| `temperature` | Целевая температура, °C |
| `current_temperature` | Текущая температура, °C |
| `fan_mode` | Скорость вентилятора |

**Дополнительные сущности (для hvac_ac):**

| Entity | Платформа | Описание |
|---|---|
| `select.<name>_hvac_air_flow_direction` | `select` | Направление потока (auto/top/middle/bottom) |
| `number.<name>_hvac_humidity_set` | `number` | Целевая влажность, 30–80% |
| `switch.<name>_hvac_night_mode` | `switch` (CONFIG) | Ночной режим |
| `switch.<name>_hvac_ionization` | `switch` (CONFIG) | Ионизация |

**Для hvac_heater, hvac_boiler, hvac_underfloor_heating:**

| Entity | Платформа | Описание |
|---|---|
| `select.<name>_hvac_thermostat_mode` | `select` | Режим термостата (auto/eco/comfort/boost) |
| `select.<name>_hvac_heating_rate` | `select` (CONFIG) | Скорость нагрева (slow/medium/fast) |

**Пример автоматизации — программируемый обогрев:**

```yaml
automation:
  - alias: "Включить обогрев перед приходом домой"
    trigger:
      - platform: time
        at: "17:30:00"
    condition:
      - condition: time
        weekday: [mon, tue, wed, thu, fri]
    action:
      - service: climate.set_hvac_mode
        target:
          entity_id: climate.sberhome_konditsioner_gostinaya
        data:
          hvac_mode: heat
      - service: climate.set_temperature
        target:
          entity_id: climate.sberhome_konditsioner_gostinaya
        data:
          temperature: 22

  - alias: "Выключить климат в режиме ночного сна"
    trigger:
      - platform: time
        at: "23:30:00"
    action:
      - service: climate.set_hvac_mode
        target:
          entity_id: climate.sberhome_konditsioner_gostinaya
        data:
          hvac_mode: "off"
```

---

### Вентиляторы и очистители воздуха (fan)

Категории: `hvac_fan`, `hvac_air_purifier`

**Primary entity:** `fan.<name>`

**Поддерживаемые операции:** `fan.turn_on`, `fan.turn_off`, `fan.set_preset_mode`

**Preset modes:**

| Категория | Доступные режимы |
|---|---|
| `hvac_fan` | `low`, `medium`, `high`, `turbo` |
| `hvac_air_purifier` | `auto`, `low`, `medium`, `high`, `turbo` |

**Дополнительные сущности для hvac_fan:**

| Entity | Платформа | Описание |
|---|---|
| `select.<name>_hvac_direction_set` | `select` | Направление потока (auto/top/middle/bottom/swing) |

**Дополнительные сущности для hvac_air_purifier:**

| Entity | Платформа | Описание |
|---|---|
| `switch.<name>_hvac_night_mode` | `switch` (CONFIG) | Ночной режим |
| `switch.<name>_hvac_ionization` | `switch` (CONFIG) | Ионизация |
| `switch.<name>_hvac_aromatization` | `switch` (CONFIG) | Ароматизация |
| `switch.<name>_hvac_decontaminate` | `switch` (CONFIG) | Обеззараживание |
| `binary_sensor.<name>_hvac_replace_filter` | `binary_sensor` (DIAGNOSTIC) | Требуется замена фильтра |
| `binary_sensor.<name>_hvac_replace_ionizator` | `binary_sensor` (DIAGNOSTIC) | Требуется замена ионизатора |

**Пример автоматизации — включить очиститель при плохом воздухе:**

```yaml
automation:
  - alias: "Включить очиститель при высокой влажности"
    trigger:
      - platform: numeric_state
        entity_id: sensor.sberhome_datchik_spalnya_humidity
        above: 70
        for: "00:30:00"
    action:
      - service: fan.turn_on
        target:
          entity_id: fan.sberhome_ochistitel_vozdukha_spalnya
      - service: fan.set_preset_mode
        target:
          entity_id: fan.sberhome_ochistitel_vozdukha_spalnya
        data:
          preset_mode: "high"
```

---

### Увлажнители (hvac_humidifier)

**Primary entity:** `humidifier.<name>`

**Поддерживаемые операции:** `humidifier.turn_on`, `humidifier.turn_off`, `humidifier.set_humidity`, `humidifier.set_mode`

**HA-атрибуты:**

| Атрибут | Описание |
|---|---|
| `humidity` | Целевая влажность, % |
| `current_humidity` | Текущая влажность, % |
| `mode` | Текущий режим |

**Доступные режимы:** `auto`, `low`, `medium`, `high`, `turbo`

**Диапазон влажности:** 30–80% (шаг 5%)

**Дополнительные сущности:**

| Entity | Платформа | Описание |
|---|---|
| `switch.<name>_hvac_night_mode` | `switch` (CONFIG) | Ночной режим |
| `switch.<name>_hvac_ionization` | `switch` (CONFIG) | Ионизация |
| `sensor.<name>_hvac_water_level` | `sensor` | Уровень воды в резервуаре, % |
| `sensor.<name>_hvac_water_percentage` | `sensor` | Уровень воды, % |
| `binary_sensor.<name>_hvac_water_low_level` | `binary_sensor` | Низкий уровень воды (PROBLEM) |
| `binary_sensor.<name>_hvac_replace_filter` | `binary_sensor` (DIAGNOSTIC) | Требуется замена фильтра |
| `binary_sensor.<name>_hvac_replace_ionizator` | `binary_sensor` (DIAGNOSTIC) | Требуется замена ионизатора |

---

### Телевизоры (tv)

**Primary entity:** `media_player.<name>`

**HA-атрибуты:**

| Атрибут | Описание |
|---|---|
| `state` | `on` / `off`; `unknown`, если питание не подтверждено |
| `assumed_state` | При неподтверждённом питании HA предлагает отдельные кнопки включения и выключения |
| `volume_level` | Уровень громкости, 0.0–1.0 |
| `is_volume_muted` | Флаг отключения звука |
| `source` | Текущий источник |

**Стандартные сервисы HA:**

| Сервис | Описание |
|---|---|
| `media_player.turn_on` / `turn_off` | Вкл/выкл |
| `media_player.set_volume_level` | Установить громкость (0.0–1.0) |
| `media_player.volume_up` / `volume_down` | Изменить громкость на шаг |
| `media_player.mute_volume` | Отключить/включить звук |
| `media_player.select_source` | Переключить источник |

Некоторые Salute TV отдают `on_off=false` с меткой 1970 года даже после
включения. Это неинициализированный статус: интеграция показывает «Неизвестно»,
а штатная карточка HA предлагает «Включить» и «Выключить» независимо от него.
Используйте явную нужную команду; при неизвестном питании один `toggle`
не может определить, включён ли телевизор. Свежий desired может отображаться
как предполагаемое состояние, но не считается подтверждением от устройства.
После получения нормального reported управление возвращается к обычному виду.
Доступность облачного соединения (`online`) не означает, что экран включён.

**Дополнительные сервисы интеграции:**

| Сервис | Поля | Описание |
|---|---|---|
| `sberhome.send_custom_key` | `key`: `confirm` / `back` / `home` | Нажатие системной кнопки |
| `sberhome.send_direction` | `direction`: `up` / `down` / `left` / `right` | D-pad навигация |
| `sberhome.play_channel` | `channel`: 1–999 | Переключить на канал |

**Пример автоматизации — выключить ТВ по расписанию:**

```yaml
automation:
  - alias: "Выключить ТВ в полночь"
    trigger:
      - platform: time
        at: "00:00:00"
    condition:
      - condition: state
        entity_id: media_player.sberhome_televizor_gostinaya
        state: "on"
    action:
      - service: media_player.turn_off
        target:
          entity_id: media_player.sberhome_televizor_gostinaya
```

**Пример использования кастомного сервиса:**

```yaml
action:
  - service: sberhome.send_custom_key
    target:
      entity_id: media_player.sberhome_televizor_gostinaya
    data:
      key: "home"
```

---

### Роботы-пылесосы (vacuum_cleaner)

**Primary entity:** `vacuum.<name>`

**Поддерживаемые операции:**

| Сервис HA | Описание |
|---|---|
| `vacuum.start` | Начать уборку |
| `vacuum.pause` | Пауза |
| `vacuum.stop` | Остановить |
| `vacuum.return_to_base` | Вернуться на базу |
| `vacuum.locate` | Издать звуковой сигнал |

**HA-атрибуты:**

| Атрибут | Описание |
|---|---|
| `battery_level` | Заряд батареи, % |
| `activity` | Текущая активность (`cleaning`, `paused`, `returning`, `docked`, `idle`, `error`) |

**Дополнительные сущности:**

| Entity | Платформа | Описание |
|---|---|
| `select.<name>_vacuum_cleaner_program` | `select` | Программа уборки (perimeter/spot/smart) |
| `select.<name>_vacuum_cleaner_cleaning_type` | `select` | Тип уборки (dry/wet/mixed) |
| `switch.<name>_child_lock` | `switch` (CONFIG) | Защита от детей |

**Пример автоматизации — уборка в отсутствие:**

```yaml
automation:
  - alias: "Запустить пылесос когда ушли из дома"
    trigger:
      - platform: state
        entity_id: binary_sensor.sber_at_home
        to: "off"
        for: "00:10:00"
    condition:
      - condition: time
        after: "10:00:00"
        before: "18:00:00"
    action:
      - service: vacuum.start
        target:
          entity_id: vacuum.sberhome_pylesos

  - alias: "Вернуть пылесос при приходе домой"
    trigger:
      - platform: state
        entity_id: binary_sensor.sber_at_home
        to: "on"
    condition:
      - condition: state
        entity_id: vacuum.sberhome_pylesos
        state: "cleaning"
    action:
      - service: vacuum.return_to_base
        target:
          entity_id: vacuum.sberhome_pylesos
```

---

### Сценарные выключатели (scenario_button)

Физические и виртуальные кнопки Sber (включая c2c-кнопки типа «Эмуляция присутствия»).

**Primary entity:** нет единой primary.

**Создаваемые event-сущности:**

Для однокнопочных выключателей: `event.<name>_button_event`

Для многокнопочных — по одной entity на кнопку:

- `event.<name>_button_1_event`, `event.<name>_button_2_event`, ..., вплоть до `event.<name>_button_10_event`

Для выключателей с направленными кнопками:

- `event.<name>_button_left_event`, `event.<name>_button_right_event`
- `event.<name>_button_top_left_event`, `event.<name>_button_top_right_event`
- `event.<name>_button_bottom_left_event`, `event.<name>_button_bottom_right_event`

**Типы событий для каждой кнопки:**

| Тип события | Описание |
|---|---|
| `click` | Одиночное нажатие |
| `double_click` | Двойное нажатие |
| `long_press` | Долгое нажатие |

**Пример автоматизации — управление светом с кнопки:**

```yaml
automation:
  - alias: "Кнопка 1: включить свет"
    trigger:
      - platform: event
        event_type: state_changed
        event_data:
          entity_id: event.sberhome_vyklyuchatel_button_1_event
    condition:
      - condition: template
        value_template: "{{ trigger.event.data.new_state.attributes.event_type == 'click' }}"
    action:
      - service: light.turn_on
        target:
          entity_id: light.sberhome_lampa_gostinaya

  - alias: "Кнопка 1: двойной клик — выключить весь свет"
    trigger:
      - platform: event
        event_type: state_changed
        event_data:
          entity_id: event.sberhome_vyklyuchatel_button_1_event
    condition:
      - condition: template
        value_template: "{{ trigger.event.data.new_state.attributes.event_type == 'double_click' }}"
    action:
      - service: light.turn_off
        target:
          area_id: all
```

---

### Домофоны (intercom)

**Primary entity:** `binary_sensor.<name>` (обнаружение звонка / входящий вызов)

**Дополнительные сущности:**

| Entity | Платформа | Описание |
|---|---|
| `binary_sensor.<name>_incoming_call` | `binary_sensor` | Входящий вызов (on = звонок) |
| `button.<name>_unlock` | `button` | Открыть дверь |
| `button.<name>_reject_call` | `button` | Отклонить вызов |

**Пример автоматизации — автоматическое открытие двери:**

```yaml
automation:
  - alias: "Открыть дверь по команде"
    trigger:
      - platform: event
        event_type: sberhome_intent
        event_data:
          source: sber_only
          type: SUCCESS
          scenario_id: "<идентификатор-сценария>"
          trigger_type: PHRASES
    action:
      - service: button.press
        target:
          entity_id: button.sberhome_domofon_unlock

  - alias: "Уведомление о звонке в дверь"
    trigger:
      - platform: state
        entity_id: binary_sensor.sberhome_domofon_incoming_call
        to: "on"
    action:
      - service: notify.mobile_app
        data:
          message: "Звонок в дверь"
          title: "Домофон"
```

---

### Хабы (hub)

**Primary entity:** `binary_sensor.<name>` (device_class: `connectivity`)

**Дополнительные сущности:**

| Entity | Платформа | Описание |
|---|---|
| `binary_sensor.<name>_online` | `binary_sensor` (DIAGNOSTIC) | Подключение к сети |
| `binary_sensor.<name>_zigbee_ready` | `binary_sensor` (DIAGNOSTIC) | Zigbee-мост готов |
| `binary_sensor.<name>_matter_ready` | `binary_sensor` (DIAGNOSTIC) | Matter-контроллер готов |
| `binary_sensor.<name>_sub_pairing` | `binary_sensor` (DIAGNOSTIC) | Режим сопряжения |
| `sensor.<name>_subdevice_count` | `sensor` | Количество устройств, подключённых через хаб |

`sensor.<name>_subdevice_count` обновляется раз в час через `/devices/{id}/discovery`. Полезно для проверки что Zigbee-хаб не «потерял» дочерние устройства после рестарта.

---

### Колонки Sber (sber_speaker)

Категория охватывает: SberBoom Home, SberBoom Mini, SberPortal, SberBox, SberSatellite.

> **Архитектурное ограничение:** управление воспроизведением (play/pause/next) через Gateway REST API недоступно — Sber закрыл этот путь для сторонних клиентов. Экспонируется статус подключения и диагностика.

**Primary entity:** `binary_sensor.<name>` (device_class: `connectivity`)

**Дополнительные сущности:**

| Entity | Платформа | Описание |
|---|---|
| `binary_sensor.<name>_online` | `binary_sensor` (DIAGNOSTIC) | Подключена к сети |
| `binary_sensor.<name>_zigbee_ready` | `binary_sensor` (DIAGNOSTIC) | Zigbee-мост готов |
| `binary_sensor.<name>_matter_ready` | `binary_sensor` (DIAGNOSTIC) | Matter-контроллер готов |
| `binary_sensor.<name>_staros_has_hub` | `binary_sensor` (DIAGNOSTIC) | StarOS hub инициализирован |
| `binary_sensor.<name>_sub_pairing` | `binary_sensor` (DIAGNOSTIC) | Режим сопряжения |
| `binary_sensor.<name>_detector` | `binary_sensor` (DIAGNOSTIC) | Радар-детектор |
| `sensor.<name>_stereo_channel` | `sensor` (DIAGNOSTIC) | Канал колонки в стереопаре (`none`, `left`, `right`) |
| `select.<name>_position` | `select` (DIAGNOSTIC) | Ранее созданный селектор сохраняется. Для новых устройств по умолчанию отключён, если колонка не поддерживает команду смены канала. |
| `light.sber_indicator_color` | `light` | LED-индикатор (общий для всех колонок, цвет HSV) |
| `sensor.<name>_subdevice_count` | `sensor` | Количество дочерних устройств хаба |

---

### Стереопара

При смене левого и правого каналов идентификатор пары сохраняется. Канал определяется по последнему показанию колонки. Перед сменой канала SberHome проверяет, доступна ли команда `position` в текущем описании устройства.

1. Создайте стереопару в приложении «Салют» и назначьте ей комнату.
2. Откройте **SberStack → Дом → Устройства**, выберите категорию **Стереопара** и подключите пару. Импорт каждой колонки настраивается отдельно. Комната пары не переносится на колонки.
3. Проверьте два показателя на странице устройства. **Состав стереопары** подтверждается при наличии левого и правого каналов в одном доме. **Подключение** показывает доступность пары по данным облака.
4. Для управления музыкой подключите обе колонки к версии **SBoom** с поддержкой стереопар. Подтвердите каждую новую колонку кнопкой «+». Карточка пары в панели SberStack покажет ссылку на устройство SBoom. На нём включите медиаплеер пары, если он отключён. В некоторых версиях HA облачная диагностика и локальный плеер отображаются на разных устройствах.

5. В карточке пары откройте **Звук**. Выключатель, пресеты и пять полос общие для двух каналов. Для автоматизаций выбирайте сущности устройства пары. Изменение полосы сохраняет кривую как **Своя настройка**. Выбор готового пресета сохраняет ручную кривую для следующего переключения.

После изменения звука или разделения пары в «Салюте» вызовите `sberhome.refresh`. Эквалайзер пары появляется, когда Сбер передаёт обе кривые, а HA подтверждает состав пары.

Если сведений о каналах ещё нет или они противоречат друг другу, откройте карточку пары в панели. После подтверждения устройство появится автоматически. У ранее подтверждённой пары при потере канала пропадут ссылки на участников. При замене колонки возникнет новая пара.

Для TTS, TTC, голосовой команды или аудиовыхода HA выбирайте физическую колонку по каналу. «Весь дом» по-прежнему отправляет сообщение на каждую физическую колонку. Чтобы избежать повторов, для одной реплики сначала выберите одну сторону.

## Специальные сущности

### Sber-сценарии как кнопки HA

Каждый ваш сценарий из приложения «Салют!» создаётся как `button`-сущность под виртуальным устройством **«Sber Scenarios»**:

```
button.sberhome_scenarios_<slug_имени>
```

Например, сценарий «Уход из дома» → `button.sberhome_scenarios_ukhod_iz_doma`

Нажатие (в UI или через автоматизацию) → сценарий выполняется в Sber-облаке (POST `/scenario/v2/scenario/{id}/run`). Это тот же эффект, что и кнопка «Запустить» в приложении «Салют!».

У каждого сценария также есть кнопки «Остановить»/«Отменить» и переключатель
автосрабатывания. Новые сценарии появляются после обновления инвентаря без
перезапуска интеграции. При переименовании обновляются исходные имена всех
четырёх сущностей; `entity_id`, заданные вами имена и отключение сущностей
сохраняются. Удалённый сценарий становится недоступен, а возвращённый с тем же
облачным ID использует прежние сущности.

**Пример:**

```yaml
automation:
  - alias: "Запустить сценарий «Уход из дома» при уходе"
    trigger:
      - platform: state
        entity_id: binary_sensor.sber_at_home
        to: "off"
    action:
      - service: button.press
        target:
          entity_id: button.sberhome_scenarios_ukhod_iz_doma
```

---

### Присутствие дома (at_home)

| Entity | Описание |
|---|---|
| `binary_sensor.sber_at_home` | Зеркалит глобальную переменную `at_home` из Sber-облака |
| `switch.sber_at_home` | Запись обратно в Sber: включить = «я дома», выключить = «меня нет» |

Используйте как `condition` или `trigger` в автоматизациях.

Новые дома обнаруживаются после обновления списка домов без reload.
Переключатель «Дома (имя дома)» следует переименованию дома, сохраняя свой
`entity_id` и пользовательское имя. При ошибке запроса список домов сохраняется
до следующего успешного обновления.

**Пример — синхронизация HA presence → Sber:**

```yaml
automation:
  - alias: "Установить at_home в Sber когда пришёл домой"
    trigger:
      - platform: state
        entity_id: device_tracker.my_phone
        to: "home"
    action:
      - service: switch.turn_on
        target:
          entity_id: switch.sber_at_home

  - alias: "Сбросить at_home в Sber при уходе"
    trigger:
      - platform: state
        entity_id: device_tracker.my_phone
        to: "not_home"
        for: "00:05:00"
    action:
      - service: switch.turn_off
        target:
          entity_id: switch.sber_at_home
```

---

### LED-индикатор колонок

`light.sber_indicator_color` — единая сущность, управляющая LED-кольцом на колонках Sber через `IndicatorAPI` (HSV цвет + яркость). Обновляется раз в час.

**Поддерживает:** `light.turn_on` (с `hs_color` и `brightness`), `light.turn_off`

**Пример — индикатор тревоги:**

```yaml
automation:
  - alias: "Красный индикатор при срабатывании датчика"
    trigger:
      - platform: state
        entity_id: binary_sensor.sberhome_datchik_dyma_kuhnya
        to: "on"
    action:
      - service: light.turn_on
        target:
          entity_id: light.sber_indicator_color
        data:
          hs_color: [0, 100]
          brightness: 255

  - alias: "Погасить индикатор когда тревога снята"
    trigger:
      - platform: state
        entity_id: binary_sensor.sberhome_datchik_dyma_kuhnya
        to: "off"
    action:
      - service: light.turn_off
        target:
          entity_id: light.sber_indicator_color
```

---

### Обновления прошивок (update)

`update.<device_name>_firmware` создаётся для каждого устройства, но **отключён по умолчанию** (слишком шумно при большом количестве устройств).

**Как включить:**

> Настройки → Устройства и службы → SberHome → выберите нужное устройство → «+N hidden entities» → включите «Firmware»

Когда Sber выпускает обновление — HA отображает золотой колокольчик в шапке. Фактическая установка прошивки выполняется через приложение «Салют!» (server-side rollout, установка из HA не реализована).

---

### Sber-группы как switch (v5.4.0+)

Каждая непустая группа устройств из приложения «Салют!» (тип `GROUP`) появляется в HA как `switch`:

```
switch.<group_name>
```

**Логика состояния:**

| Условие | Состояние HA |
|---|---|
| Хоть одно устройство группы включено | `on` |
| Все on_off-устройства группы выключены | `off` |
| В группе нет устройств с `on_off` (например, только шторы) | `unknown` |
| Все устройства группы offline | `unavailable` |

Включение/выключение отправляет единственную bulk-команду на Sber-сервер — он сам рассылает её по всем устройствам группы. Это быстрее и атомарнее, чем N отдельных команд из HA.

Новые группы появляются после обновления инвентаря, когда в них есть участники.
Переименование сохраняет `entity_id` и заданное вами имя. Удалённая или пустая
группа, а также группа, сменившая тип с `GROUP`, становится `unavailable`;
при возврате того же ID используется прежняя сущность. Состояние учитывает
всех участников Sber-группы, включая устройства, не выбранные для отдельных
сущностей HA; их WebSocket-обновления также обновляют группу.

**Пример — управление группой:**

```yaml
automation:
  - alias: "Выключить освещение прихожей на ночь"
    trigger:
      - platform: time
        at: "23:30:00"
    action:
      - service: switch.turn_off
        target:
          entity_id: switch.sberhome_osveshchenie_prikhozheiy
```

---

### TTS-уведомления (notify, v5.6.0+)

Для каждого дома в аккаунте Sber регистрируется `notify`-сущность:

```
notify.sberhome_<slug_имени_дома>
```

Например, для дома «Мой дом» → `notify.sberhome_moy_dom`

Полное описание механизма и ограничений — в разделе [Нативный TTS — подробно](#нативный-tts--подробно).

---

## HA events — sberhome_intent

Когда интеграция получает новую запись журнала Сбера, она публикует событие `sberhome_intent` на шине Home Assistant. Так можно реагировать на голос, расписание, датчик и геолокацию.

Для каждого запуска приходит одно базовое событие с `source: sber_only`. Для каждого совпавшего слушателя дополнительно приходит событие с `source: listener` и его `slug`. Чтобы выполнить действие один раз, мастер в панели фильтрует базовые события по `scenario_id` и `type: SUCCESS`. Флажок **Только при голосовом запуске** добавляет `trigger_type: PHRASES`. Для сценария с тем же именем в другом доме идентификатор будет другим.

### Payload события

| Поле | Тип | Описание |
|---|---|---|
| `name` | `str` | Имя Sber-сценария |
| `scenario_id` | `str` | UUID сценария |
| `event_time` | `str` | ISO-8601 UTC с микросекундами |
| `type` | `str` | `SUCCESS` / `ERROR` / `CANCELLED` |
| `trigger_type` | `str \| null` | Что запустило сценарий (см. ниже) |
| `home_id` | `str \| null` | UUID дома, где сработал сценарий |
| `account_id` | `str \| null` | Sber-аккаунт |
| `event_id` | `str \| null` | UUID события для дедупликации |
| `description` | `str \| null` | Описание сценария (включает HA-managed маркер для YAML-managed intents) |
| `slug` | `str \| null` | Slug listener'а (если событие сгенерировано listener'ом), иначе `null` |
| `source` | `str` | `"sber_only"` (обычное срабатывание) / `"listener"` (сгенерировано listener'ом) |

### Значения trigger_type

| Значение | Когда возникает |
|---|---|
| `PHRASES` | Голосовая команда через колонку Sber |
| `TIME` | Срабатывание по расписанию |
| `DEVICE` | Срабатывание по датчику (Sber-side automation) |
| `GEO_TIME` | Геофенс + время |
| `CONDITIONS` | Составное условие |
| `CHECK_DEVICE` | Проверка состояния устройства |
| `CHECK_SCENARIO` | Проверка сценария |
| `null` | Sber не указал тип (или ручной запуск) |

> **Ограничение Sber API:** поле с распознанным STT-текстом (что именно сказал пользователь) в event payload не передаётся. Доступен только сам факт срабатывания и тип триггера. Чтобы различать разные фразы одного сценария — создавайте отдельные сценарии (intents) под каждую фразу.

### Примеры автоматизаций с trigger sberhome_intent

**По имени сценария:**

```yaml
automation:
  - alias: "Реакция на голосовую команду «Доброе утро»"
    trigger:
      - platform: event
        event_type: sberhome_intent
        event_data:
          source: sber_only
          type: SUCCESS
          name: "Доброе утро"
    action:
      - service: light.turn_on
        target:
          entity_id: light.sberhome_lampa_spalnya
        data:
          brightness_pct: 50
          color_temp_kelvin: 3000
      - service: climate.set_hvac_mode
        target:
          entity_id: climate.sberhome_konditsioner_spalnya
        data:
          hvac_mode: heat
```

**Только голосовые срабатывания:**

```yaml
automation:
  - alias: "Только голосовая команда — включить режим вечеринки"
    trigger:
      - platform: event
        event_type: sberhome_intent
        event_data:
          source: sber_only
          type: SUCCESS
          name: "Начать вечеринку"
          trigger_type: "PHRASES"
    action:
      - service: light.turn_on
        target:
          area_id: gostinaya
        data:
          effect: "Радуга"
```

**По slug listener'а (v5.5.0+):**

```yaml
automation:
  - alias: "Утренние сценарии по расписанию Sber"
    trigger:
      - platform: event
        event_type: sberhome_intent
        event_data:
          source: listener
          type: SUCCESS
          slug: morning_routine
    action:
      - service: cover.open_cover
        target:
          entity_id: cover.sberhome_shtory_spalnya
      - service: climate.set_temperature
        target:
          entity_id: climate.sberhome_konditsioner_spalnya
        data:
          temperature: 21
```

---

## YAML-конфигурация

### sberhome.intents (v5.2.0+)

YAML-intents позволяют декларативно описать голосовые сценарии прямо в `configuration.yaml`. При каждом reload они создаются или обновляются в Sber-облаке (additive — существующие пользовательские сценарии не удаляются).

Для создания сценария нужно хотя бы одно облачное действие. Устаревший тип `ha_event_only` сохранён для совместимости и сам по себе не создаёт такое действие. HA получает событие из журнала Сбера.

**Базовая структура:**

```yaml
# configuration.yaml
sberhome:
  intents:
    - slug: morning                       # опционально, автогенерируется из name
      name: "Доброе утро"
      home: "Мой дом"                     # опционально, default: первый дом аккаунта
      phrases:
        - "доброе утро"
        - "проснуться"
      enabled: true                       # опционально, default: true
      description: "Утренний сценарий"   # опционально
      actions:
        - type: tts
          phrase: "Доброе утро!"
          device_ids: ["<uuid-колонки>"]
```

**Указание дома (v5.3.0+):**

```yaml
# Приоритет: home_id > home > первый дом аккаунта
sberhome:
  intents:
    - slug: morning_home
      name: "Доброе утро дома"
      home: "Мой дом"               # резолв по имени (регистр и пробелы в конце игнорируются)
      phrases: ["доброе утро"]
      actions:
        - type: tts
          phrase: "Доброе утро!"
          device_ids: ["<uuid-колонки-дома>"]

    - slug: morning_dacha
      name: "Доброе утро на даче"
      home_id: "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"   # явный UUID
      phrases: ["доброе утро на даче"]
      actions:
        - type: tts
          phrase: "Доброе утро!"
          device_ids: ["<uuid-колонки-на-даче>"]
```

**Поддерживаемые action-типы:**

```yaml
actions:
  # tts — произнести фразу через колонку Sber
  - type: tts
    phrase: "Доброе утро! Сегодня рабочий день."
    device_ids:
      - "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"   # UUID колонки из панели SberStack

  # device_command — отправить команду устройству
  - type: device_command
    device_id: "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"   # UUID устройства
    attributes:
      - key: on_off
        type: BOOL
        bool_value: true
      - key: light_brightness
        type: INTEGER
        integer_value: 200
```

**Полный пример:**

```yaml
sberhome:
  intents:
    - slug: good_morning
      name: "Доброе утро"
      home: "Мой дом"
      phrases:
        - "доброе утро"
        - "просыпаться"
        - "начать день"
      actions:
        - type: tts
          phrase: "Доброе утро! Запускаю утренний сценарий."
          device_ids: ["<uuid-колонки-в-спальне>"]
        - type: device_command
          device_id: "<uuid-лампы>"
          attributes:
            - key: on_off
              type: BOOL
              bool_value: true
            - key: light_brightness
              type: INTEGER
              integer_value: 100

    - slug: good_night
      name: "Спокойной ночи"
      home: "Мой дом"
      phrases:
        - "спокойной ночи"
        - "выключить всё"
      actions:
        - type: tts
          phrase: "Спокойной ночи!"
          device_ids: ["<uuid-колонки-в-спальне>"]
```

**Автоматизация по YAML intent:**

```yaml
automation:
  - alias: "Утренний сценарий HA"
    trigger:
      - platform: event
        event_type: sberhome_intent
        event_data:
          source: sber_only
          type: SUCCESS
          name: "Доброе утро"
    action:
      - service: cover.open_cover
        target:
          entity_id: cover.sberhome_shtory_spalnya
      - service: climate.set_temperature
        target:
          entity_id: climate.sberhome_konditsioner_spalnya
        data:
          temperature: 22
          hvac_mode: heat
```

**Поведение при конфликтах:**

- Задайте постоянный `slug`. SberHome хранит связь между ним и ID облачного сценария в записи интеграции. Сохранённые в описании маркеры старых версий тоже распознаются.
- Если пользователь отредактирует такой сценарий в приложении «Салют!» — следующий reload YAML перезапишет его.
- Сценарии без YAML-counterpart (orphans) не удаляются автоматически — только предупреждение в логах.

Если Салют очистил описание до первого запуска этой версии, проверьте одноимённые
сценарии в нужном доме. Чтобы выбрать конкретную копию для управления из YAML,
добавьте к её описанию в `sberhome.intents` поле `scenario_id` с облачным ID
сценария. Используйте ID сценария из Салюта, а не имя сущности `switch.*` в HA.

```yaml
sberhome:
  intents:
    - slug: morning
      scenario_id: "example-id"
      name: Утро
      phrases: ["доброе утро"]
      actions: [{type: ha_event_only}]
```

Замените `example-id` на нужный ID. После привязки перезагрузка применит к
выбранной копии имя, фразы и действия из YAML. Другие копии останутся как есть.
Если ID не удаётся подтвердить, SberHome пропустит этот сценарий и сообщит об
ошибке. При окончательном удалении сценария в облаке можно указать ID замены
или задать новый `slug` и убрать `scenario_id` для создания нового сценария.
Если облако отклонило запись, прежняя привязка сохранится. При повреждённом
ответе со списком сценариев SberHome пропустит синхронизацию до следующей попытки.
Если облако возвращает несколько страниц, SberHome читает их до начала записи.
Повторившаяся страница или превышение 100 страниц прерывает синхронизацию.

**Применить изменения без перезапуска HA:**

```
Разработчик → Сервисы → sberhome.reload_intents
```

---

### sberhome.listeners (v5.5.0+)

Listeners — read-only подписка на Sber-события без создания сценариев в Sber. Позволяют ловить события от сценариев с любым триггером (расписание, датчик, геолокация), не только голосовые.

**Базовая структура:**

```yaml
# configuration.yaml
sberhome:
  listeners:
    - slug: morning_schedule               # уникальный идентификатор
      name: "Утреннее расписание"
      enabled: true                        # опционально, default: true
      description: "Ловим утренний сценарий Sber"   # опционально
      filter:                              # обязательно, минимум одно поле
        trigger_type: TIME
        scenario_name: "Доброе утро"      # опционально: точное имя сценария
```

**Поля фильтра:**

| Поле | Тип | Описание |
|---|---|---|
| `trigger_type` | `str` или `list[str]` | Тип триггера Sber-сценария. AND между полями, OR внутри списка |
| `scenario_name` | `str` | Точное имя сценария (нечувствительно к регистру и пробелам) |
| `scenario_id` | `str` | UUID сценария (exact match) |
| `home` | `str` | Имя дома (резолвится в UUID при старте HA) |
| `home_id` | `str` | UUID дома (exact match) |

Минимум одно поле обязательно.

**Допустимые значения trigger_type:**

`PHRASES`, `TIME`, `DEVICE`, `GEO_TIME`, `CONDITIONS`, `CHECK_DEVICE`, `CHECK_SCENARIO`, `UNDEFINED_TYPE`

**Полный пример с несколькими listeners:**

```yaml
sberhome:
  listeners:
    # Ловим утренний TIME-сценарий по расписанию
    - slug: morning_time
      name: "Утренние time-сценарии"
      filter:
        trigger_type: TIME
        scenario_name: "Доброе утро"

    # Ловим любой GEO или DEVICE сценарий в «Мой дом»
    - slug: geo_or_device_home
      name: "Гео или device дома"
      filter:
        trigger_type: [GEO_TIME, DEVICE]
        home: "Мой дом"

    # Ловим конкретный сценарий по UUID
    - slug: specific_scenario
      name: "Конкретный сценарий"
      filter:
        scenario_id: "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
```

**Привязка автоматизации к listener:**

```yaml
automation:
  - alias: "Утреннее расписание Sber — реакция HA"
    trigger:
      - platform: event
        event_type: sberhome_intent
        event_data:
          source: listener
          type: SUCCESS
          slug: morning_time
    action:
      - service: cover.open_cover
        target:
          entity_id: cover.sberhome_shtory_gostinaya
      - service: switch.turn_on
        target:
          entity_id: switch.sberhome_rozetka_kofevar

  - alias: "Геофенс сработал — выключить свет"
    trigger:
      - platform: event
        event_type: sberhome_intent
        event_data:
          source: listener
          type: SUCCESS
          slug: geo_or_device_home
          trigger_type: "GEO_TIME"
    action:
      - service: light.turn_off
        target:
          area_id: all
```

**Ограничения listeners:**

- Listeners — **только чтение**. Они не создают и не изменяют сценарии в Sber.
- Sber-сценарий с нужным триггером должен быть заранее создан в приложении «Салют!».
- Изменение `listeners:` в YAML требует перезапуска HA (или вызова `sberhome.reload_intents` начиная с v5.5.1).
- Slug listener'а не может совпадать со slug intent'а — при коллизии listener отключается с предупреждением в лог.

---

## Сервисы HA

Все сервисы вызываются через **Разработчик → Сервисы** (Developer Tools → Services) или из автоматизаций.

Сервисы `refresh`, `reload_intents`, `send_raw_command`, `tts_send` и `ttc_send` доступны сразу после запуска Home Assistant, даже если запись SberHome ещё не загрузилась. Все они принимают необязательное поле `config_entry_id` — запись интеграции, к которой адресован вызов. Без него используется первая загруженная запись SberHome.

**Ошибки.** Если вызов не удался, сервис завершается ошибкой с переведённым сообщением: запись SberHome не найдена или не загружена, облако Сбера недоступно или отклонило команду, колонки не найдены и т.п. Автоматизация на этом шаге останавливается (или продолжает, если у шага стоит `continue_on_error: true`). В версиях до 5.43.0 включительно такие ошибки возвращались в ответе как `{"ok": false, "error": "..."}`, и вызов считался успешным. При успехе ответ, как и раньше, содержит `"ok": true` и данные сервиса.

```yaml
action:
  - service: sberhome.tts_send
    continue_on_error: true  # не останавливать автоматизацию, если колонка недоступна
    data:
      message: "Стиральная машина закончила"
```

### sberhome.refresh

Принудительное обновление состояний всех устройств через REST polling. Полезно после временной сетевой ошибки или перед чтением датчика в автоматизации, если нужна гарантированно свежая метрика.

Вызов ждёт окончания опроса облака (а также настроек колонок, если они доступны для вашего входа). Если опрос не удался — облако недоступно, ограничило частоту запросов, отвергло данные входа или вернуло ошибку, — сервис завершается ошибкой, и автоматизация не продолжит работу со старыми значениями.

```yaml
action:
  - service: sberhome.refresh
```

### sberhome.reload_intents

Перечитывает `sberhome.intents` и `sberhome.listeners` из `configuration.yaml`, включая файлы из `homeassistant.packages`, и синхронизирует их с Салютом без перезапуска HA.

Response payload содержит поля `intents_count`, `listeners_count` и отчёт синхронизации `results` (по `entry_id` записи). Если YAML не читается или содержит ошибку, сервис завершается ошибкой; если часть голосовых команд не удалось применить в облаке, — тоже ошибкой со списком их slug (подробности в журнале), а listeners при этом всё равно применяются.

Сервис может вызвать только администратор Home Assistant. Автоматизации вызывают его как раньше; скрипт — если его запустил администратор или автоматизация (запуск скрипта пользователем без прав администратора закончится ошибкой доступа).

```yaml
action:
  - service: sberhome.reload_intents
```

### sberhome.send_raw_command

Отправляет произвольный `desired_state` в Sber API в обход стандартного маппинга. Debug-инструмент для экспериментов с wire-форматом.

Сервис может вызвать только администратор Home Assistant. Автоматизации вызывают его как раньше; скрипт — если его запустил администратор или автоматизация (запуск скрипта пользователем без прав администратора закончится ошибкой доступа). `device_id` — латинские буквы, цифры, `-` и `_` (до 128 символов). `state` — непустой список объектов (или тот же список строкой JSON), у каждого объекта обязателен строковый `key`; не больше 64 атрибутов и 16 КБ в JSON.

```yaml
action:
  - service: sberhome.send_raw_command
    data:
      device_id: "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
      state:
        - key: "on_off"
          type: "BOOL"
          bool_value: true
        - key: "light_colour"
          type: "COLOR"
          color_value:
            hue: 120
            saturation: 100
            brightness: 50
```

### sberhome.send_custom_key / send_direction / play_channel

Специальные сервисы для управления телевизорами. Подробнее — в разделе [Телевизоры (tv)](#телевизоры-tv).

---

## Панель SberStack

Установите **SberStack UI** и откройте панель **SberStack** в боковом меню HA. Администратору доступны разделы **Дом** (`/sberstack/home`) и **Диагностика → Дом** (`/sberstack/diagnostics/home`). Панель обращается к SberHome через WebSocket API Home Assistant. Все команды этого API проверяют права администратора.

### Устройства

Основной рабочий инструмент. Показывает все устройства из Sber Gateway с возможностью:

- Включить/исключить устройство из HA (opt-in picker)
- Искать по имени
- Фильтровать по категории
- Переключать домá (dropdown «Все дома»)
- Открыть карточку устройства: сырые атрибуты, raw reported_state, assigned HA entity_id

Устройства неподдерживаемых категорий отображаются приглушённо с бейджем «не поддерживается» и не включаются в HA.

### Автоматизации

#### Сценарии

После установки новой версии обновите страницу панели. Откройте **SberStack → Дом → Автоматизации → Сценарии**. Выбор дома в шапке ограничивает список сценариев и журнал.

**Запустить в Салюте** (▶) открывает подтверждение. После подтверждения Сбер сразу выполнит действия сценария. Например, может включиться свет, колонка произнесёт фразу или запустится связанная автоматизация Home Assistant. Выключенный автозапуск сам по себе не блокирует ручной запуск. При отмене подтверждения команда не уходит.

Стрелка рядом с кнопкой запуска открывает **Управление сценарием**.

- **Проверить без запуска** сравнивает значения условий с последними известными состояниями устройств и показывает подходящих слушателей для разных возможных причин. Проверка выполняется внутри Home Assistant. Она не опрашивает облако, не отправляет команды и события, не обновляет время срабатывания. Совпадение по снимку не означает, что сценарий запустится. Проверить таким способом расписание, выдержку по времени или текущее исполнение другого сценария нельзя.
- **Остановить выполнение** прерывает оставшиеся действия текущего запуска. Уже выполненные действия сохраняются.
- **Отменить ожидающий запуск** пропускает ожидающий запуск. Если выполнение уже началось, используйте остановку. Отключение автозапуска влияет на последующие срабатывания. Для неисправного сценария запуск и включение автозапуска недоступны.
- **Дублировать в черновик** копирует условия и действия, в том числе неизвестные действия Сбера. Они доступны только для чтения. Копия получает новое имя, по умолчанию автозапуск выключен. Проверьте фразы и устройства, прежде чем нажать **Создать**. Закрытие черновика не меняет исходный сценарий.
- **Продолжить в Home Assistant** готовит YAML одной автоматизации. Выберите свет, сцену, скрипт или музыку и конкретную цель. Для музыки нужны действие `sboom_ha.play_music`, плеер SBoom и поисковая фраза. Для стереопары выберите её общий плеер. В `data.device_id` попадёт одно устройство Home Assistant. Скопируйте результат, откройте редактор новой автоматизации и вставьте текст в режиме YAML. Проверьте действие и сохраните. Сам мастер не меняет настройки и не вызывает сервисы.

**Последние запуски** показывает до 20 последних записей журнала Сбера для выбранного дома. Время указано в часовом поясе браузера. Тип результата приходит из облака. Если причина отсутствует, панель показывает «Причина не указана». По такой записи нельзя отличить ручной запуск от других источников. Кнопка **Обновить** перечитывает список и журнал.

**Редактор сценария**

- Откройте **Новый сценарий** или выберите существующий для редактирования.
- Кнопки ↑/↓ рядом с действиями в редакторе меняют порядок их выполнения.
  Настройки и задержка перемещаются вместе с действием; новый порядок
  применяется после нажатия «Сохранить» и сохраняется при повторном открытии.
  На границах списка соответствующая кнопка отключена; для единственного
  действия и Sber-only сценариев кнопки перемещения не отображаются.
- Действие «Команды ассистенту по периодам суток» (6.4.0b1+) содержит список
  команд: утро/вечер/ночь, колонка и текст. Можно добавлять и удалять строки,
  но на каждый период допускается только одна команда. Порядок строк задаёт
  облако и может изменить его после сохранения. Вложенные задержки
  и служебные поля существующих команд сохраняются. Каждая строка должна
  быть заполнена; неподдерживаемые варианты остаются read-only.
- Группа И/ИЛИ (6.4.0b5+) сохраняет вложенные условия. Внутри можно добавить
  событие устройства, проверку состояния другого устройства, проверку
  сценария или вложенную группу. В И требуется одно событие устройства и
  дополнительные проверки; вложенные группы доступны внутри ИЛИ. Облако
  может раскрыть ИЛИ в равнозначный список альтернатив после сохранения.
  Проверки внутри И не становятся отдельными
  триггерами. Сенсорные атрибуты доступны, даже если у датчика нет команд записи.
  Для проверки сценария выберите его и укажите точный код статуса из Сбера
  (например, `pending`); неподтверждённый список статусов не подставляется.
  Неизвестные ветви остаются read-only и сохраняются при изменении соседних.

**⚡ Listeners** — список активных YAML-listeners (read-only):

- Slug, имя, summary фильтра, `last_fired_at`

**🔊 TTS** — нативная озвучка:

- Колонки по домам и нативный режим озвучки
- Тестовая форма: дом, фраза, выбор колонок, отображение latency
- Автогенерированный YAML-сниппет для копи-пасты в `configuration.yaml`

### Диагностика → Дом → Мониторинг

Сверху — карточка состояния: общий вердикт, устройства, опрос, WebSocket, срок действия токенов Сбер ID, Companion и умного дома (значения токенов не показываются), ошибки за сессию. Ниже — DevTools для отладки:

| Инструмент | Описание |
|---|---|
| **State Diffs** | Дельта `reported_state` между тиками — показывает что именно изменилось, без полного payload |
| **Command Tracker** | Отслеживает отправленные команды и проверяет их применение в следующем `reported_state` (ловит silent rejection от Sber) |
| **Schema Validation** | Сверяет ключи с реестром Gateway и клиентом Салюта, показывает новые ключи, неизвестные типы и пропущенные поля значений. Одинаковый набор неизвестных ключей одного устройства попадает в историю один раз, пока набор не изменится или проблема не исчезнет. Распознанный ключ может не иметь отдельной сущности HA. |
| **Replay / Inject** | Подать синтетический WS-payload в coordinator для тестирования без физического устройства |
| **Per-device Diagnose** | Один клик → вердикт `ok` / `warning` / `broken` + конкретный следующий шаг |

Внизу — журнал WS-сообщений: кольцевой буфер входящих и исходящих сообщений (и подставленных через Replay) с фильтрами по топику и направлению.

### Диагностика → Дом → Отладка

Один выбор устройства сверху и две подвкладки:

- **Payload** — разобранное состояние устройства и сырой JSON от Sber
- **Отправка команды** (Send command) — отправка команды (`sberhome.send_raw_command` через UI): форма по возможностям устройства или JSON-редактор, показ ответа

### Дом → Настройки

- Просмотр и изменение параметров интеграции — интервала опроса, размера буферов DevTools и ожидания подтверждения команды (те же, что в форме «Настроить», см. [README.md → Параметры интеграции](README.md#параметры-интеграции)); применяются без перезагрузки записи
- Принудительный повторный вход с очисткой токенов: **Настройки → Устройства и службы → SberHome → Настроить → Сбросить авторизацию и войти заново**. Подтвердите сброс и откройте уведомление о повторной авторизации. Все токены Сбер ID, SMS, API умного дома и настроек колонок удаляются; устройства, сущности и настройки сохраняются. До завершения входа интеграция недоступна (см. [README.md → Повторный вход](README.md#повторный-вход)).

---

## Multi-home

Если к аккаунту Sber привязано несколько домов:

- Интеграция создаёт по одной `notify.sberhome_<slug>` на каждый дом.
- В SberStack переключатель «Все дома» позволяет выбирать дом в «Устройствах» и «Автоматизациях».
- Устройства из разных домов доступны одновременно и различаются по `device_info.configuration_url` или `device_info.location` (имя дома/комнаты).
- YAML intents/listeners: `home:` / `home_id:` указывает в какой дом отправлять сценарий. Без указания — первый дом аккаунта.
- `sberhome_intent` events содержат `home_id` — можно фильтровать в automation по конкретному дому.

**Пример автоматизации только для конкретного дома:**

```yaml
automation:
  - alias: "Реакция только на события из «Дача»"
    trigger:
      - platform: event
        event_type: sberhome_intent
        event_data:
          source: sber_only
          type: SUCCESS
          name: "Доброе утро"
          home_id: "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx"
    action:
      - service: light.turn_on
        target:
          entity_id: light.sberhome_lampa_dacha_spalnya
```

---

## Световые эффекты (v5.4.0+)

Если прошивка лампы или LED-ленты поддерживает динамические сцены, HA автоматически добавляет `LightEntityFeature.EFFECT`. Список доступных эффектов отображается в стандартной light-card в Lovelace.

**Проверка поддержки:** эффекты появляются только если в `attributes[].light_mode.enum_values` устройства есть значение `"scene"`. Лампы без поддержки scene-режима feature не получают.

**Включить эффект:**

```yaml
action:
  - service: light.turn_on
    target:
      entity_id: light.sberhome_lenta_zal
    data:
      effect: "Радуга"
```

**Узнать доступные эффекты:** посмотреть атрибут `effect_list` в Developer Tools → States или в Lovelace light-card (dropdown).

**При неизвестном имени эффекта** — в лог пишется warning, лампа включается обычным `turn_on` без сцены.

**Примеры автоматизаций:**

```yaml
automation:
  - alias: "Световое шоу на праздник"
    trigger:
      - platform: event
        event_type: sberhome_intent
        event_data:
          source: sber_only
          type: SUCCESS
          name: "Начать вечеринку"
    action:
      - service: light.turn_on
        target:
          entity_id:
            - light.sberhome_lenta_gostinaya
            - light.sberhome_lenta_kuhnya
        data:
          effect: "Радуга"
          brightness_pct: 100

  - alias: "Романтическое освещение"
    trigger:
      - platform: event
        event_type: sberhome_intent
        event_data:
          source: sber_only
          type: SUCCESS
          name: "Романтический вечер"
    action:
      - service: light.turn_on
        target:
          entity_id: light.sberhome_lenta_spalnya
        data:
          effect: "Свеча"
          brightness_pct: 30
```

---

## Нативный TTS — подробно

TTS использует прежние сервисы и notify-сущности, но отправляет текст
непосредственно колонке по LAN/WSS. Штатный синтез выполняет колонка;
промежуточный аудиофайл HA и Sber-сценарий не используются.

### Условия работы

- Запись SberHome со входом через **Сбер ID**; SMS-вход не даёт токен SberCast.
- Колонка того же аккаунта, доступный серийный номер в данных устройства,
  LAN-доступ HA к колонке и работающая авторизация.
- Включение потокового аудиовыхода HA, PyAV, UDP и PTP для TTS не нужны.
- Проверено на SberBoom Home R2. Другие модели доступны для проверки;
  автономная работа без Интернета не заявлена.

### Как находится колонка

Для TTS, голосовых команд и аудиовыхода HA используется один порядок поиска.
Если SBoom уже подключён к этой колонке и знает её идентификатор, SberHome
берёт адрес активного подключения. Иначе он проверяет последний успешный адрес
и адрес из настроек SBoom по сертификату колонки. Последний успешный адрес
хранится в памяти до перезагрузки записи SberHome.

Если подходящего адреса нет, SberHome обращается к общему кэшу Zeroconf в HA
и ищет колонку по имени. При задержке ответа он дополнительно запрашивает
список сервисов `_staros._tcp.local.`. Это помогает колонкам, которые
возвращают данные устройства только в ответ на запрос списка. Серийный номер
и модель должны совпасть. При нескольких адресах IPv4 проверяется сертификат
колонки до начала отправки. Если SBoom передал канал другому клиенту, повторите
запрос после освобождения канала. После начала передачи команда не отправляется повторно.

### Вызов и выбор колонок

Прежний notify адресует все колонки своего дома:

```yaml
action: notify.send_message
target:
  entity_id: notify.moi_dom_sber_tts_moi_dom
data:
  message: "Ужин готов"
```

Для конкретных колонок используйте существующий `sberhome.tts_send`:

```yaml
action: sberhome.tts_send
data:
  message: "Температура {{ states('sensor.kitchen_temperature') }} градусов"
  device_ids:
    - "<raw-sber-device-uuid>"
```

`device_ids` содержит UUID Сбера из раздела «Устройства» SberStack; это не HA entity_id.
Строгий `notify.send_message` не принимает дополнительное поле device_ids.
Без списка `sberhome.tts_send` адресует все колонки всех домов записи.
Шаблоны HA рендерятся перед отправкой. Пустое сообщение, более 1000 символов,
неизвестная цель или отсутствие серийного номера вызывают ошибку.

### UI и подтверждения

**Automations → 🔊 TTS** сохраняет выбор дома, колонок, тест фразы и YAML-пример.
Отображается нативный режим; создавать сценарий не требуется. Показанное время
измеряет подтверждение приёма текста, а не длительность или окончание речи.

Для одного дома запросы сериализуются, однако ACK не позволяет построить очередь
с ожиданием конца каждой фразы. Не заявлены отмена речи и восстановление музыки.
При тайм-ауте нет автоматического повтора или перехода на сценарий: текст мог
уже быть принят. При нескольких целях возможен частичный успех.

Существующие TTS-сценарии не удаляются, но больше не используются. TTC продолжает
работать через свой сценарий; нативный TTC не включён.

### Управление выполнением сценариев (6.4.0b6+)

В устройстве **Sber Scenarios** у каждого сценария есть три отдельные кнопки:
запуск, остановка и отмена. «Остановить» прерывает выполнение. «Отменить»
предназначена для ожидающего запуска: выполняющийся сценарий облако отменить
не разрешает и возвращает подсказку использовать остановку. Две последние
кнопки отправляют соответствующие операции
облаку Сбера; включение автосрабатывания по триггерам остаётся отдельным
переключателем. Кнопки и сущности `event.*` новых сценариев появляются после обновления списка.
Сущности удалённых сценариев становятся недоступны. Идентификаторы прежних сущностей
сохраняются, существующие автоматизации перенастраивать не нужно.

Сигнал домашней переменной по WebSocket вызывает перечитку состояний «дома /
не дома» для известных домов аккаунта. Если push недоступен, остаётся плановый опрос.


### Изменение и копирование сценариев (7.1.0b14)

Перед записью правок и созданием копии интеграция повторно запрашивает
исходный сценарий в Салюте. Так при переименовании сохраняются порядок
действий, задержки, получатели уведомлений и параметры устройств.
Копия получает отдельный идентификатор. Если оригинал удалён, откройте
список сценариев заново.

Сценарий из нескольких шагов можно переименовать. Если редактор не может
безопасно изменить действие или условие, запись прерывается. Для изменения
такого фрагмента используйте приложение Салют. Существующие файлы YAML
менять не требуется.

### Сохранность расписаний сценариев (6.4.0b7)

Простой редактор поддерживает ежедневное повторение в выбранные дни недели
с одним временем. При изменении дней или времени сохраняются исходные
дата начала и часовой пояс. Нужен хотя бы один день и заполненное время.

Сложные и одноразовые TIME, которые редактор не умеет изменять без потерь,
показываются как «Расписание Сбера (только чтение)». Они сохраняются целиком
при изменении имени, фраз и действий; редактор не превращает их в ежедневные.
Это сохранение уже полученных форм, а не обещание создания любых RRULE.

Удаление выбранного расписания сохраняет остальные условия, действия и
автосрабатывание. Если удалить последний триггер и не оставить голосовую
фразу, сохранение будет заблокировано с объяснением. Для временной остановки
автосрабатывания используйте его переключатель. Кнопка «Отменить» пропускает
ожидающий запуск и сохраняет само расписание.

## Локальный аудиовыход Home Assistant (бета)

Для Node-RED доступны [готовые импортируемые flows](examples/node_red/README.md):
TTS, файл/URL с Stop, уведомление от датчика и последовательные сообщения
с ожиданием завершения. Они используют стандартные действия HA и существующие сущности.

Требуется Home Assistant **2026.2.3+**; проверены CI на2026.2.3 и установка на2026.11.3.

Для колонок Sber доступен отдельный медиаплеер **«Аудиовыход HA»**:
он воспроизводит файлы, музыку и результат обычного `tts.speak` через локальную сеть.
Нужна авторизация Сбер ID и доступность колонки из сети HA. При входе только по SMS
без отдельного Сбер ID этот канал недоступен; остальные функции SberHome сохраняются.

Начиная с **6.5.0b3**, ограничения по модели нет: функция доступна для импортированных
StarOS-устройств с данными SberCast. Аппаратно проверена SberBoom Home R2;
остальные модели доступны экспериментально. Каждую колонку нужно включить отдельно.
Наличие переключателя не подтверждает совместимость прошивки: при включении
проверяются авторизация, сертификат и соединение; слышимость проверяет владелец.

1. Отметьте колонку в **Настройки → Устройства и службы → SberHome → Настроить → Импорт устройств**.
2. Откройте её вкладку **«Звук»** и включите **«Разрешить аудиовыход HA»**.
   В штатном интерфейсе HA: **Настройки → Устройства и службы → Устройства →
   ваша колонка**, блок **«Настройки»**.
3. После проверки подключения нажмите **«Проверить звук»** во вкладке «Звук»
   или в блоке **«Диагностика»** карточки устройства HA. Само включение молчит.
4. Откройте медиаплеер: он доступен стандартному медиабраузеру, dashboard и
   автоматизациям `media_player.play_media` / `media_player.media_stop`.
5. Для речи выберите этот медиаплеер в действии **TTS: Произнести**, используя
   настроенный провайдер, например Piper.

HA сам получает и преобразует источник; колонке не нужен доступ к URL файла.
Поддерживаются MP3, WAV, FLAC и Ogg (Opus/Vorbis), локальная медиатека HA и прямые
HTTP(S)-аудиопотоки. Сервер источника должен разрешать скачивание; DRM, HLS/DASH и
списки воспроизведения не заявлены. Никаких токенов, настройки протокола или APK
от пользователя не требуется. Громкость регулируется на колонке либо существующим
средством управления ею; отдельный аудиоплеер беты не заявляет Volume/Mute.

Новый запуск **заменяет текущую передачу**. Вызов TTS совместим с `announce=True`,
но бета не обещает восстановление прерванной музыки и не рекламирует функцию
announcements. Pause, Seek, очередь и синхронные группы пока не поддерживаются.
Существующие `sberhome.tts_send` и TTS-notify передают текст штатному синтезу колонки;
это отдельный путь от аудиопотока HA.
На проверенной владельцем R2 поток HA смешивается со штатным воспроизведением;
для других моделей и прошивок такое поведение пока не подтверждено.

Выключение функции останавливает передачу, но сохраняет сущности и их IDs для
автоматизаций. Смена IP не меняет идентичность устройства: она определяется по
serial/product и проверенному сертификату. Несовпадение сертификата блокирует
передачу; повторная проверка перечитывает доверенные данные backend.
Диагностический сенсор аудиовыхода можно включить вручную в реестре сущностей.
Состояние «воспроизведение» означает активную передачу HA, а не аппаратную
проверку слышимости. Микрофонный обратный канал в эту функцию не входит.

### Голосовые команды ассистенту

Откройте **Автоматизации → Голосовые команды**, выберите дом и колонки.
В режиме «Текст» выберите TTS Home Assistant (например, Piper), язык и фразу
без «Салют». В режиме «Аудио» запишите микрофон или загрузите файл, прослушайте
его и нажмите «Отправить». Запись ограничена 28 секундами и 2 МиБ; для браузерного
микрофона нужны HTTPS/localhost и разрешение. При HTTP доступна загрузка файла.
STT Home Assistant не используется: распознаёт сама колонка.

Для автоматизации скопируйте YAML из вкладки либо вызовите `sberhome.voice_send`
с `message`, обязательными `device_ids` Сбера и необязательными `tts_entity_id`,
`language`, `tts_options`, `config_entry_id`. Не подставляйте HA device_id.
Ответ можно получить через `response_variable`: `ok` и `results` отражают
доставку аудио каждой колонке. Проверяйте частичные ошибки; повторяйте осознанно,
поскольку протокол не подтверждает выполнение действия ассистентом.

Нужны Сбер ID, колонка того же аккаунта с серийным номером и доступ по LAN.
Включать «Аудиовыход HA» не требуется. Аппаратно проверена R2, другие модели
требуют проверки владельцами. TTS Home Assistant может быть облачным, как и
распознавание колонки; автономная работа без Интернета не заявлена.
Нативная TTS-озвучка и прежний TTC доступны рядом в отдельных вкладках.


С SBoom **0.41.0+** нативный TTS и голосовой ввод автоматически идут через
его существующее соединение с той же колонкой. Управление, опрос и уведомления
SBoom остаются активными. Настройки выбора транспорта не требуются.
Без SBoom используется прямой JWT-доступ SberHome; нажимать «+» и вводить PIN
не нужно. Сбер ID остаётся необходимым в обоих случаях. PIN-доступ SBoom
сам по себе не подтверждает право на нативные голосовые функции.

Для SBoom 0.40.x сохранена временная аренда соединения при голосовой команде;
более старый SBoom нужно обновить. Ошибка общего соединения не вызывает повторную
отправку напрямую. Активный аудиопоток HA остановите перед голосовой командой;
обычное штатное воспроизведение колонки этим ограничением не обозначается.
