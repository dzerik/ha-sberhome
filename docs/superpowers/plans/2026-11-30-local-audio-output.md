# Local Audio Output Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans for integration and dispatching-parallel-agents for independent codec/protocol work. Steps use checkbox syntax.

**Goal:** Реализовать единый аудиоплеер SberHome для файлов, музыки и TTS и установить проверенный код на root@192.168.1.40.

**Architecture:** Standalone SberCast и codec внедряются в HA runtime через DI. HA entities/panel управляют одним owner на колонку; existing SberID authority отвечает за refresh.

**Tech Stack:** Python3.13/3.14, httpx, websockets, PyAV/libopus, HA Media Source/zeroconf.

**Spec:** openspec/changes/add-local-audio-output/design.md и specs/local-audio-output/spec.md.

## Global Constraints

- aiosber не импортирует HA/aiohttp/voluptuous, не использует global state/keyring/SSH.
- CBR64k,48kHz stereo,20ms,160bytes raw Opus/168bytes UDP; clock monotonic.
- Все entities одного устройства имеют стабильную serial identity; config off по умолчанию.
- Пользователь30.11 поручил самостоятельные решения и установку: промежуточные approvals не запрашивать.
- Не сбрасывать credentials и не менять пользовательский ha-sberhome.iml/main checkout.
- Каждый commit включает штатный version bump; публичный релиз не требуется для установки.

## Review Focus

- TTS реально передаёт announce=True: не отвергать нормальный tts.speak.
- Stop/disable во время загрузки должны отменять будущий запуск.
- IP/сертификат/serial нельзя связывать только по отображаемому имени.
- Долгий файл не загружается целиком; EOF/разрыв не оставляет Alive/task.
- Недоступность codec/LAN не должна блокировать запуск Gateway и всей интеграции.

## Task 1: Контракт и подтверждённый baseline

Files: openspec/changes/add-local-audio-output/*, этот план, CHANGELOG.md, version files.
- [x] Согласовать сущности и UX в диалоге; самостоятельное выполнение разрешено.
- [x] Проверить baseline:3109passed,99.23% coverage.
- [x] Зафиксировать спецификацию/план, strict OpenSpec; commit docs с beta bump.

## Task 2: Standalone SberCast

Create aiosber/sbercast/{__init__,wire,backend,clock,session}.py и tests/aiosber/sbercast/.
Consumes: existing HttpTransport/SberID bearer; async iterator[bytes] Opus.
Produces: SberCastBackend.list_devices(source_id), CastDevice(serial/product/canonical ID/certificate/token),
SberCastSession(host,device,source_id).play(frames)/stop()/aclose().
- [x] Написать RED wire/expiry/fingerprint/clock/session tests по research.
- [x] Реализовать backend auth, pinned WSS, PTP, Start/Alive/Stop с отменой и replace.
- [x] Запустить targeted pytest, Ruff/mypy; сохранить результаты review.

## Task 3: Потоковый codec

Create aiosber/audio/{__init__,codec}.py и tests/aiosber/audio/.
Consumes: URL HTTP(S) либо подготовленный локальный media source stream, injectable HTTP client.
Produces: AudioStream с async iterator160byte Opus, metadata, cancellation/aclose.
- [x] RED: decode/resample mono/stereo, CBR size, long input bounded queue, cancellation.
- [x] PyAV backend вне event loop, проверка runtime codec, HTTP streaming без shell.
- [x] Реальные encode/decode fixture tests; совместимые wheels amd64/aarch64; targeted lint/types.

## Task 4: HA runtime и UX

Create audio.py/audio_entities.py; modify lifecycle __init__/coordinator, platforms,
websocket_api/staros.py, speaker-settings.js, strings/translations.
Consumes: SberCastBackend/Session и AudioStream; existing settings bearer.
Produces: per-device manager enable/play/stop/test/status; один MediaPlayerEntity.
- [x] RED HA enable/options/registry/Media Source/tts.speak/disable/unload tests.
- [x] Инъекция auth/HTTP/discovery, serial mapping, lazy startup и ownership.
- [x] MediaPlayer play/browse/stop, config switch/test/sensor и existing panel UI.
- [x] Проверить all5locales, ошибки/редакцию, существующие TV/surrogate tests.

## Task 5: Review, аппаратная проверка и установка

- [x] Полный pytest>=99%, Ruff format/check, mypy и strict OpenSpec.
- [x] Независимое review всей реализации; исправить существенные замечания.
- [x] Аппаратно проверить короткий/полный файл, TTS, длительный поток, Stop/replace и повтор.
- [x] Backup установленного кода вне custom_components, установка архива, config check и restart.
- [x] Проверить integration version, entities, отсутствие ошибок в логах и воспроизведение через HA.
- [x] Обновить USAGE/CHANGELOG/spec validation и память; сообщить результат и непроверенные свойства.


## Результаты исполнения

Реализация и аппаратная приёмка завершены для R2. Полный протокол проверки,
найденные ограничения и различие между передачей и слышимостью записаны в
[отчёте](../../research/2026-12-01-local-audio-validation.md).
3363теста прошли наPython3.13 и3.14 с99.26%покрытия; Ruff/mypy/hassfest чисты.
Сборка6.5.0b2 установлена и сверена по233файлам. Выпуск беты выполняется после
финальных проверок GitHub; установка и credentials не требуют повторного сопряжения.
