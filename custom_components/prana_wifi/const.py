"""Constants for the prana_wifi integration."""

DOMAIN = "prana_wifi"
API_BASE_URL = "https://iot.sensesaytech.com/api"
API_WS_URL = "wss://iot.sensesaytech.com/api/ws/plugins/telemetry"

CONF_DEVICES = "devices"
CONF_HOSTS = "hosts"

SOURCE_LOCAL = "local"
SOURCE_CLOUD = "cloud"

# Highest speed the cloud API can set; devices report their own over the local API.
DEFAULT_MAX_SPEED = 5

PRESET_NIGHT = "night"
PRESET_BOOST = "boost"
PRESET_HEATING = "heating"
PRESET_WINTER = "winter"
PRESET_AUTO = "auto"
PRESET_AUTO_PLUS = "auto_plus"
PRESET_BOUND = "bound"
