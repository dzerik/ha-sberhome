# Security Policy

## Supported versions

Исправления безопасности выпускаются для последней поддерживаемой ветки.
При сообщении о проблеме укажите точные версии Home Assistant и интеграции.
Удалите из примеров токены, коды подтверждения и адреса с параметрами авторизации.

## Reporting a vulnerability

**НЕ создавайте публичный GitHub issue для security-проблемы.**

Используйте один из приватных каналов:

1. **GitHub Security Advisory (рекомендуется)** —
   откройте https://github.com/dzerik/ha-sberhome/security/advisories/new
   («Report a vulnerability»). Это создаст приватное обсуждение
   между вами и мейнтейнером. GitHub email-уведомит мейнтейнера.

2. **Email** — на адрес владельца репозитория, указанный в
   `git log` коммитов или в профиле maintainer'а.

Что включить в репорт:

- Описание уязвимости и потенциального impact'а.
- Версия интеграции (`manifest.json:version`).
- Шаги воспроизведения или PoC (если есть).
- Предлагаемое исправление (опционально).

### Response time

Best-effort, проект ведётся в свободное время:

- Подтверждение получения: 7 дней.
- Initial assessment: 14 дней.
- Public disclosure после fix'а: согласовывается с reporter'ом
  (обычно после release patch'а).

## Scope

В scope security-репортов:

- **Утечка токенов** (Sber ID OAuth2 / CSAFront SMS-OTP) — например,
  логирование access_token в plain text, передача в third-party
  без TLS, экспозиция через diagnostics.
- **SSRF / RCE** — через payload в HA service-call или WS endpoint.
- **Auth bypass** — обход OAuth-flow / pin code в panel.
- **Privilege escalation** в HA через интеграцию.
- **Dependency vulnerabilities** — CVE в `httpx`,
  `websockets`, других зависимостях.

Out of scope:

- **Уязвимости в Sber Gateway API** — это не наша поверхность,
  репортите Sber'у напрямую.
- **Социальная инженерия** — фишинговый сайт `id.sber.ru` и т.п.
- **Self-XSS в HA panel** — требует уже скомпрометированный
  HA-аккаунт.

## Автоматические проверки

CodeQL проверяет Python и GitHub Actions. Dependabot следит за обновлениями
зависимостей. В PR проверяются новые зависимости, в том числе изменения
в требованиях интеграции. Ежедневно и перед выпуском CI разрешает зависимости
из `manifest.json` с ограничениями Home Assistant и запускает `pip-audit`.
Версия HA и контрольная сумма файла ограничений указаны в
[проверке безопасности](.github/workflows/security.yml).
