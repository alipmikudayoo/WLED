# OpenRGB OLED and FourLineDisplay usermod

This package ports MoonModules/WLED-MM's `usermod_v2_four_line_display_ALT`
implementation and 4LD font asset to upstream WLED's PlatformIO usermod build.
It provides the original four-row brightness, speed, intensity, palette and
effect layout, network/status overlays, clock and screen-saver behavior, and
configurable display settings. The dedicated ESP8266 build uses a 128x64
SSD1306 OLED and retains E1.31 and DDP realtime LED streaming.

This documented customization is specifically for a 4 MB ESP8266 D1 mini.
ESP32 boards and builds are out of scope.

The WLED-MM source is licensed under EUPL-1.2; its full license is included in
`LICENSE`. The included 4LD font file retains its original Benji credit.

## Hardware and display setup

The dedicated `esp8266_4mb_argb_oled` environment targets a 4 MB D1 mini:

| Function | GPIO |
| --- | --- |
| OLED SDA | GPIO4 (D2) |
| OLED SCL | GPIO5 (D1) |
| ARGB data | GPIO14 (D5) |

The display's default I2C pin entries use WLED's global I2C bus, so the global
SDA/SCL settings are authoritative. Set both display-specific pins to `-1` to
use that bus. Setting both to GPIO values selects a software-I2C pair. The
settings page offers only the supported 128x64 SSD1306 display type.

Button pins are disabled until configured. Assign a physical pin to one of the
four button slots in **LED Settings**. The existing button types remain
available; **PC Watt (OLED)** is appended as an additional type. Its input is
active-low. Pressing a button configured with this type toggles between the
normal FourLineDisplay screen and the PC watt screen; preset actions are not
used.

The PC watt screen shows total, CPU, and GPU power. Missing sensor values show
as `N/A`; if no telemetry arrives for more than five seconds, it displays
`PC: OFFLINE`.

## Windows HWiNFO sender

The companion script is `scripts/pc_watt_sender.py`. It requires Python 3.10+
and has no third-party dependencies.

1. In HWiNFO, open **Settings > Main Settings**, enable **Shared Memory
   Support**, and restart HWiNFO.
2. From the repository root in PowerShell, create and use a virtual
   environment:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r scripts\requirements.txt
   .\.venv\Scripts\python.exe scripts\pc_watt_sender.py --wled-url http://192.168.1.8
   ```

The sender polls HWiNFO every 1.5 seconds and sends on meaningful changes or a
three-second heartbeat. HTTP requests time out after 0.5 seconds. Missing
HWiNFO data and connection errors are retried without stopping the script.
Total power is reported only when HWiNFO exposes a matching system-power
sensor; it is not estimated by adding CPU and GPU readings.

## Telemetry endpoint

The firmware accepts a GET request with exactly three query parameters:

```text
http://<wled-address>/json/pcwatt?c=65.2&g=120.0&t=240.5
```

`c`, `g`, and `t` are CPU, GPU, and total watts. Each accepts a non-negative
value up to 6553.4 with at most one decimal place, or `-1` when unavailable.
At least one reading must be available. The endpoint updates display telemetry
only and has no authentication; use it only on a trusted local network.

## Build and flash

```powershell
npm ci
npm run build
python -m platformio run -e esp8266_4mb_argb_oled
python -m platformio run -e esp8266_4mb_argb_oled -t upload
```

The target configures COM4 for upload. Wi-Fi credentials are not included;
provision the device through WLED's normal setup.

## Implementation files

- `usermod_v2_four_line_display_ALT.h` — PC watt page, offline timeout, and
  telemetry endpoint.
- `wled00/button.cpp` and `wled00/const.h` — additional button type and
  active-low input behavior.
- `wled00/data/settings_leds.htm`, `settings_time.htm`, and `common.js` —
  button selection and UI labels.
- `scripts/pc_watt_sender.py` and `scripts/requirements.txt` — Windows sender
  and dependency list.

The latest build used 46,888 of 81,920 bytes of static RAM and 791,091 of
1,044,464 bytes of flash. One post-flash `/json/info` sample reported 23,056
bytes free heap; runtime heap while streaming has not been measured.
