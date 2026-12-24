"""Constants for the prana_wifi integration."""

DOMAIN = "prana_wifi"
API_BASE_URL = "https://iot.sensesaytech.com/api"
API_WS_URL = "wss://iot.sensesaytech.com/api/ws/plugins/telemetry"

CONF_DEVICES = "devices"
CONF_HOSTS = "hosts"
# Which connections are used: all of them, or not the ones before a given one.
CONF_CONNECTION = "connection"
CONNECTION_AUTO = "auto"
CONNECTION_BLUETOOTH = "bluetooth"
CONNECTION_CLOUD = "cloud"

SOURCE_LOCAL = "local"
SOURCE_BLUETOOTH = "bluetooth"
SOURCE_CLOUD = "cloud"

# Manufacturer in the Bluetooth advertisement of a Prana device.
BLUETOOTH_MANUFACTURER_ID = 257

# Highest speed a device is taken to have; it reports its own over the local API.
DEFAULT_MAX_SPEED = 5

PRESET_NIGHT = "night"
PRESET_BOOST = "boost"
PRESET_HEATING = "heating"
PRESET_WINTER = "winter"
PRESET_AUTO = "auto"
PRESET_AUTO_PLUS = "auto_plus"
PRESET_BOUND = "bound"
