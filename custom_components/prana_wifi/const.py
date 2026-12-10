"""Constants for the prana_wifi integration."""

DOMAIN = "prana_wifi"
API_BASE_URL = "https://iot.sensesaytech.com/api"

PRESET_NIGHT = "night"
PRESET_BOOST = "boost"
PRESET_HEATING = "heating"
PRESET_WINTER = "winter"
PRESET_AUTO = "auto"
PRESET_AUTO_PLUS = "auto_plus"

# Display modes: option key -> (buttonNumber for the direct command,
# value of the "current display" byte in the state packet).
# Codes come from the Prana Online app (same numbers as the BLE command bytes).
DISPLAY_FAN = "fan_speed"
DISPLAY_T_IN = "t_in"
DISPLAY_T_OUT = "t_out"
DISPLAY_CO2 = "co2"
DISPLAY_TVOC = "tvoc"
DISPLAY_HUMIDITY = "humidity"
DISPLAY_PRESSURE = "pressure"
DISPLAY_DATE = "date"
DISPLAY_TIME = "time"

DISPLAY_MODES: dict[str, tuple[int, int]] = {
    DISPLAY_FAN: (90, 0),
    DISPLAY_T_IN: (91, 1),
    DISPLAY_T_OUT: (92, 2),
    DISPLAY_CO2: (93, 3),
    DISPLAY_TVOC: (94, 4),
    DISPLAY_HUMIDITY: (95, 5),
    DISPLAY_PRESSURE: (97, 7),
    DISPLAY_DATE: (99, 9),
    DISPLAY_TIME: (100, 10),
}

# Offset of the "current display" byte in the cloud state packet
# (byte 99 of the BLE state packet, which has 9 more header bytes).
STATE_DISPLAY_OFFSET = 90
