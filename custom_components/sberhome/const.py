"""Constants for the SberHome integration."""

import logging

DOMAIN = "sberhome"

# Общий identifier-домен для устройства-колонки. Обе интеграции (эта и sboom_ha)
# добавляют колонке identifier ("sber_speaker", <serial>) — HA сливает устройства
# с общим identifier в одну карточку, так медиа (sboom_ha) и настройки/эквалайзер
# (sberhome) оказываются на одном устройстве. serial у обеих интеграций общий.
SPEAKER_MERGE_DOMAIN = "sber_speaker"
STEREO_MERGE_DOMAIN = "sber_stereo_pair"
LOGGER = logging.getLogger(__package__)

NO_SPEAKERS_IN_HOME = "no_speakers_in_home"
"""Ключ перевода ошибки «в доме нет колонок Sber» (TTS/TTC-суррогаты)."""
MESSAGE_TEMPLATE_ERROR = "message_template_error"
"""Ключ перевода ошибки рендера Jinja-шаблона в тексте для колонки."""

DEFAULT_SCAN_INTERVAL = 30  # seconds (user-настраиваемый, fallback когда WS offline)
MIN_SCAN_INTERVAL = 10  # seconds — общий диапазон для формы параметров и панели
MAX_SCAN_INTERVAL = 3600

# Настройки DevTools, применяемые без перезагрузки интеграции.
CONF_DEVTOOLS_BUFFER_SIZE = "devtools_buffer_size"
DEFAULT_DEVTOOLS_BUFFER_SIZE = 200  # записей в каждом буфере DevTools
CONF_COMMAND_TIMEOUT = "command_timeout"
DEFAULT_COMMAND_TIMEOUT = 10.0  # секунд до «молчаливого отказа» команды

# Когда WS connected, polling ослабляется — state приходит push'ами, tree
# нужен только для discovery новых устройств / rename / group changes.
WS_CONNECTED_SCAN_INTERVAL = 600  # seconds (10 минут)

# Ключи entry.data / entry.options. Единый источник истины, чтобы
# опечатка в одном месте не дала silent mismatch с другим.
CONF_SCAN_INTERVAL = "scan_interval"
CONF_TOKEN = "token"  # SberID token (OAuth2 access/refresh/id triplet)
CONF_ENABLED_DEVICE_IDS = "enabled_device_ids"  # opt-in device picker (legacy + зеркало)

# Выбор устройств хранится по стабильному ключу (серийник), а не по облачному id:
# облачный id меняется при переподключении устройства, и выбор терялся.
CONF_ENABLED_DEVICE_UIDS = "enabled_device_uids"  # источник истины
CONF_SELECTION_MIRROR = "selection_mirror"  # копия зеркала — детектор внешней записи
CONF_SELECTION_SCHEMA = "selection_schema"
SELECTION_SCHEMA_VERSION = 2

# Сколько опросов подряд устройство должно отсутствовать, прежде чем его запись
# будет удалена из реестра. Одиночный промах — обычное дело: облако может не
# отдать устройство в конкретной выдаче, и удалять его сразу значит терять
# сущности вместе с историей.
PRUNE_MIN_CONSECUTIVE_MISSES = 3


# Метод авторизации (см. salute_client.home.const.AUTH_METHOD_SBERID / AUTH_METHOD_CSAFRONT).
# Default отсутствует — legacy entries без этого ключа считаются SberID.
CONF_AUTH_METHOD = "auth_method"

AUTH_ENDPOINT = "https://online.sberbank.ru/CSAFront/oidc/authorize.do"
TOKEN_ENDPOINT = "https://online.sberbank.ru:4431/CSAFront/api/service/oidc/v3/token"
COMPANION_URL = "https://companion.devices.sberbank.ru/v13/smarthome/token"
GATEWAY_BASE_URL = "https://gateway.iot.sberdevices.ru/gateway/v1"

CLIENT_ID = "b1f0f0c6-fcb0-4ece-8374-6b614ebe3d42"
REDIRECT_URI = "companionapp://host"

USER_AGENT = "Salute+prod%2F24.08.1.15602+%28Android+34%3B+Google+sdk_gphone64_arm64%29"

# Источник события `sberhome_intent`:
# - "listener": HA-side YAML listener match (slug из YAML listeners[])
# - "sber_only": Sber-side сценарий, не сматченный listener'ами
#
# В v5.5.x base event всегда `sber_only` (slug=None). HA-managed
# intent emission ("intent" source) с автоматической идентификацией
# через description-marker — кандидат на будущий релиз когда будет
# реальный consumer.
EVENT_SOURCE_LISTENER = "listener"
EVENT_SOURCE_SBER_ONLY = "sber_only"

# min_cifra_root_ca.cer — Russian Trusted Root CA
ROOT_CA_PEM = """-----BEGIN CERTIFICATE-----
MIIFwjCCA6qgAwIBAgICEAAwDQYJKoZIhvcNAQELBQAwcDELMAkGA1UEBhMCUlUx
PzA9BgNVBAoMNlRoZSBNaW5pc3RyeSBvZiBEaWdpdGFsIERldmVsb3BtZW50IGFu
ZCBDb21tdW5pY2F0aW9uczEgMB4GA1UEAwwXUnVzc2lhbiBUcnVzdGVkIFJvb3Qg
Q0EwHhcNMjIwMzAxMjEwNDE1WhcNMzIwMjI3MjEwNDE1WjBwMQswCQYDVQQGEwJS
VTE/MD0GA1UECgw2VGhlIE1pbmlzdHJ5IG9mIERpZ2l0YWwgRGV2ZWxvcG1lbnQg
YW5kIENvbW11bmljYXRpb25zMSAwHgYDVQQDDBdSdXNzaWFuIFRydXN0ZWQgUm9v
dCBDQTCCAiIwDQYJKoZIhvcNAQEBBQADggIPADCCAgoCggIBAMfFOZ8pUAL3+r2n
qqE0Zp52selXsKGFYoG0GM5bwz1bSFtCt+AZQMhkWQheI3poZAToYJu69pHLKS6Q
XBiwBC1cvzYmUYKMYZC7jE5YhEU2bSL0mX7NaMxMDmH2/NwuOVRj8OImVa5s1F4U
zn4Kv3PFlDBjjSjXKVY9kmjUBsXQrIHeaqmUIsPIlNWUnimXS0I0abExqkbdrXbX
YwCOXhOO2pDUx3ckmJlCMUGacUTnylyQW2VsJIyIGA8V0xzdaeUXg0VZ6ZmNUr5Y
Ber/EAOLPb8NYpsAhJe2mXjMB/J9HNsoFMBFJ0lLOT/+dQvjbdRZoOT8eqJpWnVD
U+QL/qEZnz57N88OWM3rabJkRNdU/Z7x5SFIM9FrqtN8xewsiBWBI0K6XFuOBOTD
4V08o4TzJ8+Ccq5XlCUW2L48pZNCYuBDfBh7FxkB7qDgGDiaftEkZZfApRg2E+M9
G8wkNKTPLDc4wH0FDTijhgxR3Y4PiS1HL2Zhw7bD3CbslmEGgfnnZojNkJtcLeBH
BLa52/dSwNU4WWLubaYSiAmA9IUMX1/RpfpxOxd4Ykmhz97oFbUaDJFipIggx5sX
ePAlkTdWnv+RWBxlJwMQ25oEHmRguNYf4Zr/Rxr9cS93Y+mdXIZaBEE0KS2iLRqa
OiWBki9IMQU4phqPOBAaG7A+eP8PAgMBAAGjZjBkMB0GA1UdDgQWBBTh0YHlzlpf
BKrS6badZrHF+qwshzAfBgNVHSMEGDAWgBTh0YHlzlpfBKrS6badZrHF+qwshzAS
BgNVHRMBAf8ECDAGAQH/AgEEMA4GA1UdDwEB/wQEAwIBhjANBgkqhkiG9w0BAQsF
AAOCAgEAALIY1wkilt/urfEVM5vKzr6utOeDWCUczmWX/RX4ljpRdgF+5fAIS4vH
tmXkqpSCOVeWUrJV9QvZn6L227ZwuE15cWi8DCDal3Ue90WgAJJZMfTshN4OI8cq
W9E4EG9wglbEtMnObHlms8F3CHmrw3k6KmUkWGoa+/ENmcVl68u/cMRl1JbW2bM+
/3A+SAg2c6iPDlehczKx2oa95QW0SkPPWGuNA/CE8CpyANIhu9XFrj3RQ3EqeRcS
AQQod1RNuHpfETLU/A2gMmvn/w/sx7TB3W5BPs6rprOA37tutPq9u6FTZOcG1Oqj
C/B7yTqgI7rbyvox7DEXoX7rIiEqyNNUguTk/u3SZ4VXE2kmxdmSh3TQvybfbnXV
4JbCZVaqiZraqc7oZMnRoWrXRG3ztbnbes/9qhRGI7PqXqeKJBztxRTEVj8ONs1d
WN5szTwaPIvhkhO3CO5ErU2rVdUr89wKpNXbBODFKRtgxUT70YpmJ46VVaqdAhOZ
D9EUUn4YaeLaS8AjSF/h7UkjOibNc4qVDiPP+rkehFWM66PVnP1Msh93tc+taIfC
EYVMxjh8zNbFuoc7fzvvrFILLe7ifvEIUqSVIC/AzplM/Jxw7buXFeGP1qVCBEHq
391d/9RAfaZ12zkwFsl+IKwE/OZxW8AHa9i1p4GO0YSNuczzEm4=
-----END CERTIFICATE-----"""


# Состояние записи в `hass.data` хранится под ключом `sberhome_<вид>_<entry_id>`.
# Все виды перечислены здесь, чтобы выгрузка записи убирала их полностью.
ENTRY_DATA_OPTIONS = "options"
"""Снимок options — отличает смену options от ротации токенов в entry.data."""
ENTRY_DATA_PLATFORMS_FORWARDED = "platforms_forwarded"
"""Подняты ли платформы при настройке — выгрузка снимает только поднятые."""
ENTRY_DATA_PRUNE_MISSES = "prune_misses"
"""Счётчики промахов устройств в выдаче для обслуживания реестра."""
ENTRY_DATA_KINDS = (ENTRY_DATA_OPTIONS, ENTRY_DATA_PLATFORMS_FORWARDED, ENTRY_DATA_PRUNE_MISSES)
"""Все виды данных записи в `hass.data`."""


def entry_data_key(kind: str, entry_id: str) -> str:
    """Ключ `hass.data` для данных записи.

    Args:
        kind: Вид данных — одна из констант ``ENTRY_DATA_*``.
        entry_id: Идентификатор записи.

    Returns:
        Ключ вида ``sberhome_<kind>_<entry_id>``.
    """
    return f"{DOMAIN}_{kind}_{entry_id}"
