## Context

Согласован один аудиоплеер SberHome для файлов, музыки и TTS. В существующем коде
`media_player.py:SberSbermapMediaPlayer` управляет ТВ, а `sbermap/spec/ha_mapping.py`
не создаёт медиаплееры для колонок. `entity.py:SberBaseEntity.device_info` и
`identity.device_uid` уже определяют стабильную идентичность устройства.
`__init__._create_coordinator` создаёт общий authority Сбер ID и отдельный transport
настроек: его нужно переиспользовать, не создавать второго владельца refresh token.
`AuthManager.sberid_bearer()` возвращает нужный интерфейс. Настройки колонки уже
отображает `www/components/sberhome-speaker-settings.js` во вкладке «Звук».

Исследование собственного SberBoom Home R2 firmware1.105.38 подтвердило слышимые
файлы с Opus CBR64k, кадры10/20/40мс. Нормативный профиль здесь20мс. Не подтверждены
другие модели, долгие потоки, восстановление штатной музыки и микрофон. Трассы и
разбор остаются в `/home/dzerik/IdeaProjects/sboom_ha/research/`; проверенные wire
параметры записаны ниже, чтобы реализация не зависела от исследовательского CLI.

## Goals / Non-Goals

Первая бета: один медиаплеер на выбранной R2, Media Source и HTTP(S), tts.speak,
Stop, непрерывные файлы и прямые аудиопотоки, конфигурационный switch, тестовый звук.
Стабильные IDs сохраняются после отключения, смены IP и перезапуска. Включение
само не воспроизводит звук. Существующие cloud-функции продолжают работать при
недоступности LAN или отсутствии аудиоавторизации.

Не включаем DRM, видеосервисы, HLS/DASH/плейлисты как гарантированный формат,
публичный сервис регистрации устройств, микрофон, мультикомнатную синхронизацию,
автоматическое слияние записей разных интеграций, Pause/Seek/Enqueue и гарантированное
возобновление чужого воспроизведения. Volume/Mute включаются только после проверки
реальной команды с той же авторизацией, иначе feature flags отсутствуют.

## Decisions

### Сущности и UX

На существующем устройстве SberHome добавляется `media_player` с именем «Аудиовыход HA»
и unique_id на основе стабильного serial, а не IP или gateway ID. Config switch
«Разрешить аудиовыход HA» выключен по умолчанию. Button «Проверить звук» запускает
короткий негромкий сигнал только после явного нажатия; диагностический sensor
отключён в entity registry по умолчанию. Устройства R2 определяются по product,
а не по общей категории sber_speaker (она включает и другие классы).

В существующей вкладке «Звук» добавляются включение, готовность, тест и управление
аудиоплеером. Первое включение проверяет auth, доступность codec и LAN peer. Причины
ошибок различимы: нужен Сбер ID, модель не поддерживается, LAN недоступна, сертификат
не совпал, codec недоступен. Поля protocol/Opus/JWT скрыты от обычного UX.
Тот же switch/button доступны на `/config/devices/device/<id>`.

Уже созданный player сохраняется при отключении функции; передача прекращается,
доступность снимается, registry IDs не удаляются. Опции сохраняются по serial.
Первое включение и возвращение устройства добавляют entities через обычный lifecycle,
без переименования существующего ТВ и без перезапуска всего HA.

### Воспроизведение и TTS

PLAY_MEDIA, BROWSE_MEDIA и STOP — базовые flags. Заголовок/длительность/позиция
отражают собственную передачу HA, а не штатный проигрыватель колонки. Неизвестная
длительность остаётся неизвестной. Новый запуск последовательно заменяет старую
передачу; Stop и disable отменяют также подготовку и загрузку. Очередь не заявляется.
Неверный формат или URL возвращают понятную HA-ошибку, не молча обрезанный файл.

HA `TextToSpeechEntity.async_speak` передаёт `announce=True` даже при отсутствии
MEDIA_ANNOUNCE: обработчик MUST принимать этот совместимый вызов с базовой политикой
замены, иначе обычный tts.speak не заработает. До реализации восстановления флаг
MEDIA_ANNOUNCE не рекламируется. В документации явно указано, что TTS в этой бете
может заменить текущий звук и не восстанавливает музыку штатного ассистента.
Существующие tts_send/notify surrogate не перенаправляются автоматически.
Источник: https://github.com/home-assistant/core/blob/dev/homeassistant/components/tts/entity.py
и https://contributors.home-assistant.io/core/entities/media-player/.

HA-resolver преобразует Media Source/TTS в разрешённый URL. HTTP(S) получает сам HA;
прямые file:// и произвольные ffmpeg-протоколы отклоняются. URL/заголовки авторизации
не логируются. Декодирование идёт вне event loop с ограниченными буферами, backpressure
и отменой; полный файл не помещается в RAM. Выбран backend PyAV/libopus с обычными
wheel-пакетами. Совместимость с версией HA, CBR и amd64/aarch64 — обязательная проверка
до публикации; отсутствие codec объясняется пользователю без ручной установки APK.

### Standalone и HA

- `aiosber/sbercast/`: protobuf wire, backend device_list/JWT, pinned WSS, StarPTP,
  UDP send и управление Start/Alive/Stop. Нет HA, aiohttp, keyring, SSH или global caches.
- `aiosber/audio/`: codec и источник кадров. Интерфейс — отменяемый async iterator
  Opus-пакетов с фиксированными sample rate/frame size, без HA-зависимостей.
- `audio.py` HA-адаптер: opts, identity binding, discovery через HA zeroconf,
  resolver, entity notifications и lifecycle. В coordinator/runtime хранится владелец
  этого адаптера; shutdown ожидает полную остановку.
- Платформы и panel обращаются к одному owner; HTTP transport и bearer authority
  внедряются в экземпляры. В интерфейсе player достаточно play/stop/status.

```mermaid
flowchart LR
    A[HA Media Source / URL / TTS] --> B[Адаптер SberHome]
    B --> C[Потоковый codec]
    C --> D[SberCast session]
    D -->|WSS + UDP| E[SberBoom R2]
    F[Общий Sber ID authority] --> G[device_list / JWT / certificate]
    G --> D
```

### Авторизация и идентичность

GET `https://staros-api-md.devices.sberbank.ru/device_list?device_id=<own-client-id>`
с собственным Sber ID bearer возвращает SberCast JWT и публичный сертификат peer.
Companion token не подставляется вместо bearer. Backend HTTPS использует штатный
CA проекта. Общий authority обновляет одноразовый refresh token и сохраняет его
существующим TokenStore. Нет второго refresh manager на том же токене.

Собственный source ID `sberhome-audio_<persistent-uuid>` не равен идентичности колонки.
Он сортируется после `sberboom-r2_*`, сохраняя проверенную роль часов. Gateway ID,
serial и canonical product_serial сопоставляются явно. LAN endpoint должен быть
найден по согласованному serial/product и проверен SHA256 сертификата из backend
до передачи токена. Неизвестный либо изменившийся сертификат требует обновления
доверенного backend результата; простое принятие нового TLS-cert запрещено.
IP не хранится как постоянная идентичность и не хардкодится.

Без Сбер ID функция сообщает auth_required, не ломает SMS/Gateway и не очищает
существующие credentials. Подключение дополнительной авторизации использует
согласованный config flow; обычное включение не запускает интерактивный вход.
SberCast JWT кэшируется в экземпляре до истечения, с единственным refresh in-flight;
секреты отсутствуют в options, attributes, diagnostics и логах.

### Wire и lifecycle сессии

BACKEND_JWT token_type0; control WSS20000, StarCommand160. Start/Alive/Stop используют
общие session IDs. PTP на UDP10001; порт аудио берётся из согласованной сессии,
не4391. Пакет: LE seq uint32 + LE sample timestamp uint32 + raw Opus. Профиль:
48kHz stereo,20мс,960 samples/channel, CBR64кбит/с без VBR:160байт Opus,168байт UDP.
Моно/другие sample rates нормализуются codec. Запуск планируется по согласованным
монотонным часам с запасом; ACK не считается доказательством слышимого звука.
Alive каждые3сек, Stop в finally при окончании, ошибке, замене, unload и отмене.
Все socket/tasks/decoder закрываются; после сетевой ошибки бесконечный replay не
запускается. Для долгой передачи clock-sync обновляется, а pacing использует
монотонный deadline, не накапливающееся sleep(frame_ms).

```mermaid
stateDiagram-v2
    [*] --> Disabled
    Disabled --> Idle: enable + проверки
    Idle --> Preparing: play
    Preparing --> Playing: Start ACK + готовность
    Playing --> Idle: EOF / stop
    Preparing --> Idle: stop / ошибка
    Playing --> Idle: замена / ошибка
    Idle --> Disabled: disable
    Playing --> Disabled: disable / unload
```

## Validation and deployment

Исходная база worktree:3109passed, coverage99.23%,5 прежних предупреждений.
Тесты standalone: wire goldens, JWT expiry/refresh, certificate mismatch, source identity,
PTP,168byte CBR, cancellation/replacement/Alive и bounded streaming. HA-тесты:
options/registry identity, enable/disable, Media Source, настоящий tts.speak с
announce=True, ошибки, разгрузка и две независимые колонки без двойного owner.
Полный pytest>=99%, Ruff/mypy, strict OpenSpec и независимое ревью.

На железе: короткий файл, TTS, целый трек,30минут потока, Stop/замена, исчезновение
сети и повторный запуск. Результаты отправки и слышимость фиксируются отдельно;
физическую слышимость нельзя вывести из UDP-send/ACK. Установка на
root@192.168.1.40 разрешена пользователем: backup кода вне custom_components,
проверенный архив, HA config check, restart и post-start проверка сущностей/логов.
При проблемах установки — откат кода из backup. Credentials не сбрасываются.

## Remaining verification gates

Проверить реальные длительные потоки, codec wheels, команды громкости/mute и
доставку TTS на HA2026.11.3. Это обязательные проверки реализации; результаты пока
не объявлены успешными. Обратный микрофон и manufacturer enrollment не нужны
для аудиовыхода и не входят в изменение.


## Platform dependency decision (2026-12-01)

Use the public HA shared Zeroconf getter and declare `after_dependencies: [zeroconf]`.
Do not construct or close a private AsyncZeroconf inside HA: its constructor may
be redirected to the shared HA engine. A failure of Zeroconf itself during HA boot
can block SberHome through HA dependency scheduling; this platform prerequisite is
accepted. It is distinct from an absent LAN speaker or failed audio/auth/codec
preflight, which does not stop the Gateway. Media Source remains optional.
