# Prana WiFi for Home Assistant

### ! Prana has an [official integration](https://www.home-assistant.io/integrations/prana), which is local only and needs firmware 49 or newer
### ! This integration talks to devices locally (firmware 47 or newer), falls back to Bluetooth and Prana cloud

Support for non Wifi versions was added in the latest versions - Bluetooth using the available adapter on HA or a proxy such as a shelly gen3 (or newer, using the latest firmware - which is beta at the time this readme was written). Help needed to test and improve support.

A custom Home Assistant integration for Prana WiFi ventilation/recuperator units. Control your Prana devices directly from Home Assistant with full support for fan speeds, presets, sensors, and more.

If you use this, open an issue and submit feedback. This is the only way to improve it.

## Features

Nearly all controls from the mobile app. Only the scheduler is missing, but it doesn't make sense to add it, you can just create automations in homeassistant.

- **Local First**: Devices are controlled over your local network when they support it, over Bluetooth when they cannot be reached there, and through the Prana cloud as the last resort
- **Bluetooth**: Devices without Wi-Fi are discovered and controlled over Bluetooth, without a Prana account
- **Climate Control**: Turn your Prana unit on/off, set fan speeds, and activate presets
- **Environmental Sensors**: Monitor temperature (in/out), humidity, CO2 equivalent, TVOC, and atmospheric pressure
- **Preset Modes**: Night, Boost, Heating, Winter, Auto, and Auto+ modes
- **Individual Fan Control**: Set input and output fan speeds independently
- **Display Brightness**: Adjust the device display brightness (0-6, 0 turns the display off)
- **Display Item**: Choose what the device display shows (fan speed, temperatures, CO2, TVOC, humidity, pressure, date, time)
- **Prana Neo**: Its Fresh air and Extract modes, Auto turbo and Auto comfort, over the local network
- **Real-time Updates**: Device state is polled locally every 10 seconds, over Bluetooth once a minute, or pushed by the cloud

## Installation

### HACS (Recommended)

1. Ensure [HACS](https://hacs.xyz/) is installed in your Home Assistant instance
2. Open HACS in the Home Assistant sidebar
3. Search for "Prana WiFi" in HACS
4. Click **Download**
5. Restart Home Assistant

### Manual Installation

1. Download the `custom_components/prana_wifi` folder from this repository
2. Copy the `prana_wifi` folder to your Home Assistant `custom_components` directory
   ```
   <config>/custom_components/prana_wifi/
   ```
3. Restart Home Assistant

## Configuration

1. Go to **Settings** > **Devices & Services** in Home Assistant
2. Click **+ Add Integration**
3. Search for "Prana WiFi"
4. Choose **Prana account** and enter your Prana cloud account credentials (the same you use in the Prana mobile app)
5. Click **Submit**

The integration will automatically discover all Prana devices associated with your account, and find them on your local network.

### Devices with Bluetooth only

A device that is in no Prana account is set up on its own, over Bluetooth. Home Assistant offers it under **Settings** > **Devices & Services** once it is heard; you can also add the integration, choose **A device with Bluetooth only** and pick the device or enter its Bluetooth address.

Something has to be able to connect to the device, see [Bluetooth](#bluetooth) below. Devices of a configured account are not offered: those use Bluetooth already.

### Connection options

Under **Settings** > **Devices & Services** > **Prana WiFi** > **Configure**:

- **Connections to use**: all of them (the default), Bluetooth and the cloud only, or the cloud only.
- **Local addresses**: devices are found on the local network automatically (mDNS). If a device is not found, for example because it is on another network or VLAN, set its IP address here. Give the device a fixed address in your router first. Leave the address empty to go back to automatic discovery.

## How It Works

### Architecture

Devices with firmware 47 or newer have a local HTTP API. The integration polls it every 10 seconds and sends commands to it directly. Bluetooth is next, and the Prana cloud is used only when it has to be:

```
Home Assistant <---> Prana WiFi Device                        (local, preferred)
Home Assistant <---> Bluetooth adapter, proxy or Shelly <---> Prana Device    (second)
Home Assistant <---> Prana Cloud API <---> Prana WiFi Device  (last: pushed by the cloud, else polled)
```

- **Fallback**: after 3 failed local polls a device is switched to Bluetooth, and after 3 failed Bluetooth polls to the cloud. The local API is tried again every minute and Bluetooth every 5 minutes; the more direct connection takes over as soon as it answers.
- **Older firmware**: devices without the local API (firmware 46 and older) use Bluetooth or the cloud. Firmware 47 and 48 do not report the Night and Boost modes locally; those two are read and set over Bluetooth, or through the cloud without it.
- **No polling of the cloud**: the cloud pushes what a device sends it over a WebSocket, which is open only while a device needs it. The cloud is polled (once a minute) only if that connection cannot be established.
- **Without internet**: once set up, the integration starts without the cloud, using the devices it already knows.

The `Connection` sensor of each device shows which of the three is in use.

A device on the cloud connection is followed in two ways. Its sensor readings (temperatures, humidity, CO2, TVOC, pressure) are the ones it sends to the cloud every minute. What it does (mode, speeds, brightness) comes from its state, which it sends now and then, after a command for example, so that part can be old. A sensor reading is shown for 5 minutes from when the device reported it; a device that stops sending has unknown sensors after that.

### Bluetooth

The integration connects to a device over Bluetooth through whichever of these is in range of it:

- a Bluetooth adapter of the Home Assistant machine, or a Bluetooth proxy that makes connections (an ESPHome proxy, for example);
- a Shelly device (Gen3 or newer, mains powered) with firmware 2.3.0 or newer, that is set up in Home Assistant with its Bluetooth scanner enabled. Older Shelly firmware only listens. The integration uses the two Shelly devices that hear the Prana device best. A Shelly device that has a password is used with the password its own integration has.

A Prana device accepts one Bluetooth connection at a time. The integration connects for a few seconds once a minute, so the Prana app can still use Bluetooth in between.

Older devices do not have every button of the newer remote control: some ignore the buttons for a given speed and for Auto and Auto+. The integration reads the device after such a button. When the device did not follow, it presses the buttons every device has instead: one speed step at a time, and the Auto button that goes from manual to Auto, to Auto+ and back. This was tested by making a Prana 200 on firmware 49 ignore the newer buttons, not on an older device.

The Home Assistant adapter and proxy route was tested with simulated devices only; the Shelly route with Prana 200 units on firmware 47 to 49. Please open an issue with your model if something does not work.

### Authentication

The integration authenticates with the Prana cloud using your account credentials. Tokens are automatically refreshed as needed to maintain the connection.

### What is trusted

The local API and the Bluetooth service of a Prana device have no password: anything on your network, or in radio range, can read and control a device, with or without this integration. The integration cannot change that. What it does:

- An address announced on the network is only used if it is a private one. On a network with public addresses, set the address of each device in the options.
- A device that answers at its address is not moved to another address that is announced for it.
- A device with firmware 49 or newer has to tell the serial the account has for it. Older firmware does not tell one.
- Values a device reports are only taken if they can be what they are said to be.
- A name heard over Bluetooth is shown as plain letters, digits and spaces.

### Data Flow

1. **State**: The device is polled locally every 10 seconds, or over Bluetooth once a minute; in cloud mode its state is pushed by the cloud
2. **State Parsing**: Raw device data is parsed into meaningful sensor values and entity states
3. **Commands**: When you change a setting (speed, preset, etc.), the command is sent to the device over the local network, else over Bluetooth, else to the cloud API
4. **Optimistic Updates**: The UI updates immediately while the command is being processed

### API Communication

- **Local**: `http://<device>/getState` and `/set...`, plain HTTP on port 80, no authentication
- **Bluetooth**: service `0xBABA`; the state is read from characteristic `0xCCCE`, buttons of the remote control are written to `0xCCCC`
- **Cloud Base URL**: `https://iot.sensesaytech.com/api`
- **Cloud Protocol**: HTTPS and WebSocket with token-based authentication
- **Polling Interval**: 10 seconds locally

## Entities

For each Prana device, the following entities are created:

### Climate Entity

| Entity | Description |
|--------|-------------|
| `climate.{device_name}` | Main climate entity for fan control |

**Features:**
- HVAC modes: Off, Fan Only
- Fan speeds: 0 up to the highest speed of the device
- Preset modes: Boost, Auto, Auto+, Night

Auto+ is left out for a device whose local API reports that it does not have that mode.

### Sensors

| Entity | Description | Unit |
|--------|-------------|------|
| `sensor.{device_name}_tvoc` | Volatile Organic Compounds | ppb |
| `sensor.{device_name}_co2_equivalent` | CO2 equivalent | ppm |
| `sensor.{device_name}_humidity` | Humidity | % |
| `sensor.{device_name}_atmospheric_pressure` | Atmospheric pressure | mmHg |
| `sensor.{device_name}_inside_temperature_in` | Inside temperature in | °C |
| `sensor.{device_name}_inside_temperature_out` | Inside temperature out | °C |
| `sensor.{device_name}_outside_temperature` | Outside temperature | °C |
| `sensor.{device_name}_inside_temperature_2` | Second inside temperature (the fourth probe), only for devices that report it | °C |
| `sensor.{device_name}_connection` | Connection in use: Local, Bluetooth or Cloud | |
| `sensor.{device_name}_wi_fi_signal` | Wi-Fi signal the device reports to the Prana cloud, asked for at the start and once an hour. Devices of an account only | dBm |
| `sensor.{device_name}_filter_contamination` | How contaminated the filter is, as the Prana app shows it. From the Prana cloud, asked for at the start and once an hour. Devices of an account only | % |
| `binary_sensor.{device_name}_filter` | Problem while the filter contamination is above 80 %, which lists the device in the Maintenance view of Home Assistant. Devices of an account only | |

### Number Controls

| Entity | Description | Range |
|--------|-------------|-------|
| `number.{device_name}_display_brightness` | Display brightness; 0 turns the display off | 0-6 |
| `number.{device_name}_fan_input_speed` | Input fan speed | 0-max |
| `number.{device_name}_fan_output_speed` | Output fan speed | 0-max |

The highest speed is reported by the device over the local API (6 on a Prana 200, for example). A device that was never reached there is taken to have 5.

### Switches

| Entity | Description |
|--------|-------------|
| `switch.{device_name}_power` | Power on/off |
| `switch.{device_name}_heating_mode` | Heating mode on/off |
| `switch.{device_name}_winter_mode` | Winter mode on/off |
| `switch.{device_name}_night_mode` | Night mode on/off. A device in Auto or Auto+ shows Night at its lowest speed by itself; that Night ends with the automatic mode |
| `switch.{device_name}_boost_mode` | Boost mode on/off |
| `switch.{device_name}_auto_mode` | Auto mode on/off |
| `switch.{device_name}_auto_plus_mode` | Auto+ mode on/off, for devices that have it |
| `switch.{device_name}_bound_mode` | Bind the input and output fans to one speed; not possible while Auto or Auto+ is on |

### Select

| Entity | Description | Options |
|--------|-------------|---------|
| `select.{device_name}_display` | What the device display shows | Fan speed, Inside temperature, Outside temperature, CO2, TVOC, Humidity, Atmospheric pressure, Date, Time |

The display item is set over Bluetooth or through the cloud; the local API has no command for it and does not report it. For a device on the local connection the select shows what Bluetooth or the cloud last reported.

### Prana Neo

A Prana Neo is recognised over the local API. Its entities differ from the ones above:

| Entity | Description |
|--------|-------------|
| `number.{device_name}_fresh_air_mode` | Fresh air mode: position 1-3, 0 turns it off |
| `number.{device_name}_extract_mode` | Extract mode: position 1-3, 0 turns it off |
| `switch.{device_name}_auto_turbo_mode` | Auto turbo, which is what a Neo has for Auto |
| `switch.{device_name}_auto_comfort_mode` | Auto comfort, which is what a Neo has for Auto+ |
| `sensor.{device_name}_supply_air_temperature` | Supply air temperature, in place of Inside temperature in |
| `sensor.{device_name}_extract_air_temperature` | Extract air temperature, in place of Inside temperature out |

- A Neo has no Boost and no Heating mode, so it gets no switch or preset for them.
- The outside temperature and atmospheric pressure sensors are only created for a Neo that reports them.
- Fresh air and Extract are read and set over the local network only. The two controls are unavailable while the device is on Bluetooth or the cloud, and on firmware that does not report them.

Neo support follows what Prana published about its local API and was tested with Prana's device simulator only, not with a real unit. Bluetooth and the cloud were not tried with a Neo at all. Please open an issue if you have one, whether it works or not.

## Contributing

Contributions are welcome! Here's how you can help:

### Reporting Issues

1. Check if the issue already exists in the [GitHub Issues](https://github.com/boot-nyxpoint/prana-wifi/issues)
2. If not, create a new issue with:
   - A clear description of the problem
   - Steps to reproduce
   - Home Assistant version
   - Integration version
   - Relevant log entries (enable debug logging if needed)

### Development Setup

1. Fork the repository
2. Clone your fork:
   ```bash
   git clone https://github.com/YOUR_USERNAME/prana-wifi.git
   cd prana-wifi
   ```
3. Create a virtual environment:
   ```bash
   python -m venv venv
   source venv/bin/activate  # On Windows: venv\Scripts\activate
   ```
4. Install dependencies:
   ```bash
   pip install -r requirements.txt
   pip install -r requirements.test.txt
   ```

### Running Tests

```bash
pytest tests/
```

### Code Style

This project uses:
- **Ruff** for linting
- **MyPy** for type checking

Run linting:
```bash
ruff check .
```

Run type checking:
```bash
mypy custom_components/prana_wifi
```

### Pull Requests

1. Create a new branch for your feature/fix:
   ```bash
   git checkout -b feature/your-feature-name
   ```
2. Make your changes
3. Ensure tests pass and code style is correct
4. Commit with a descriptive message
5. Push to your fork
6. Open a Pull Request against the `main` branch

### Debug Logging

To enable debug logging for troubleshooting, add to your `configuration.yaml`:

```yaml
logger:
  default: info
  logs:
    custom_components.prana_wifi: debug
```

## Requirements

- Home Assistant 2025.12.1 or newer
- A Prana ventilation unit with Wi-Fi or Bluetooth
- For devices with Wi-Fi: a Prana cloud account (same credentials as the mobile app)

## License

This project is licensed under the GNU General Public License v3.0 - see the [LICENSE](LICENSE) file for details.

## Disclaimer

This integration is not officially affiliated with or endorsed by Prana. Use at your own risk. The integration relies on the local, Bluetooth and cloud interfaces of the devices, which may change without notice.

This module is licensed under GPL v3. This means you are free to use in non-commercial projects. The GPL license clearly explains that there is no warranty for this free software. Please see the included [LICENSE](LICENSE) file for details.

## Credits

- **Device state parsing**: [prana_rc](https://github.com/corvis/prana_rc) project with its authors and contributors
- **Display select**: [@KalfDmytro](https://github.com/KalfDmytro), in [#15](https://github.com/boot-nyxpoint/prana-wifi/pull/15)
- **Code Owner**: [@boot-nyxpoint](https://github.com/boot-nyxpoint)
