## 1. Дизайн
- [x] Согласован единый media_player для файлов, музыки и TTS; разрешено самостоятельное выполнение и deploy.
- [x] Записаны proposal/design/spec и подробный план docs/superpowers/plans/2026-11-30-local-audio-output.md.
- [x] Baseline:3109passed, coverage99.23%.

## 2. Реализация
- [ ] Standalone backend/SberCast/clock/session и тесты.
- [ ] Потоковый codec и проверка CBR/cancellation/ограниченной памяти.
- [ ] HA runtime/entities, Media Source/TTS, настройки и panel5локалей.

## 3. Проверка и установка
- [ ] Полный pytest>=99%, Ruff/mypy, strict OpenSpec и независимое review.
- [ ] Аппаратные тесты файлов/TTS/Stop/replace/длительной передачи.
- [ ] Backup, установка на root@192.168.1.40, restart и post-start validation.
