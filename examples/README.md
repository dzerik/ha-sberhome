# Примеры для Салюта

[Примеры Node-RED](node_red/README.md) работают через Home Assistant.

Выполните команды из корня SberHome в отдельном окружении Python.

```bash
python -m pip install 'salute-client[home]==0.4.7'
python examples/list_devices.py
python examples/ws_listen.py
```

Первый скрипт выполняет вход через Sber ID и выводит список устройств.
Второй запрашивает токен Companion и слушает события до Ctrl+C.
Скрипт `python examples/set_color.py DEVICE_ID 120 100 80` отправляет реальную
команду лампе. Аргументы после идентификатора задают тон, насыщенность и яркость.
Токен вводится в скрытом приглашении.

Для автономной проверки без аккаунта используйте примеры из `salute-client`
с аргументом `--demo`.
