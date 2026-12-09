# OpenRGB FourLineDisplay usermod

This package ports MoonModules/WLED-MM's `usermod_v2_four_line_display_ALT`
implementation and its 4LD font asset into upstream WLED's PlatformIO usermod
build. The port keeps its four-row brightness, speed, intensity, palette and
effect layout; network/status overlays; clock and screen-saver behavior; and
configurable display type, pin, contrast, refresh, sleep, and clock settings.
Its default display is the 128x64 SSD1306 used by the ESP8266 OpenRGB build.

The display's default I2C pin entries use WLED's global I2C bus, so the global
SDA/SCL settings are authoritative (GPIO 4/5 in the dedicated environment).
setting both display pins to GPIO values selects a software-I2C pair; leave
both pins at `-1` to use the configured global bus. The settings page offers
only the supported 128x64 SSD1306 display type.

The WLED-MM source is licensed under EUPL-1.2; its full license is included in
`LICENSE`. The included 4LD font file retains its original Benji credit. The
port was modified on 2026-12-09 for upstream WLED APIs and bounded ESP8266
rendering.
