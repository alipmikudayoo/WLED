#!/usr/bin/env python3
"""Send HWiNFO CPU/GPU/system power readings to a WLED PC Watt OLED page.

Windows 11 setup:
  1. Install HWiNFO64 and enable Shared Memory Support in its settings.
  2. Install Python 3.10+.
  3. From the repository root, run:
       py -m venv .venv
       .\\.venv\\Scripts\\python.exe -m pip install -r scripts\\requirements.txt
       .\\.venv\\Scripts\\python.exe scripts\\pc_watt_sender.py
  4. Override the WLED base URL when needed:
       .\\.venv\\Scripts\\python.exe scripts\\pc_watt_sender.py --wled-url http://192.168.1.8

The script uses only the Python standard library. Missing HWiNFO sensors and
network failures are reported and retried without stopping the sender. Total
power is N/A unless HWiNFO exposes a system-power sensor.
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes
import math
import os
import struct
import time
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


MAP_NAME = "Global\\HWiNFO_SENS_SM2"
MUTEX_NAME = "Global\\HWiNFO_SM2_MUTEX"
DEFAULT_WLED_URL = "http://192.168.1.8"
POLL_INTERVAL_SECONDS = 1.5
HEARTBEAT_SECONDS = 3.0
HTTP_TIMEOUT_SECONDS = 0.5
MUTEX_TIMEOUT_MS = 50
MAX_MAPPING_BYTES = 16 * 1024 * 1024
MAX_SENSOR_ELEMENTS = 1024
MAX_READING_ELEMENTS = 8192
MAX_WATTS = 6553.4
READING_TYPE_POWER = 5
WAIT_OBJECT_0 = 0
WAIT_ABANDONED = 0x80
FILE_MAP_READ = 0x0004
SYNCHRONIZE = 0x00100000
MUTEX_MODIFY_STATE = 0x0001


class MEMORY_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p),
        ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", ctypes.wintypes.DWORD),
        ("PartitionId", ctypes.wintypes.WORD),
        ("RegionSize", ctypes.c_size_t),
        ("State", ctypes.wintypes.DWORD),
        ("Protect", ctypes.wintypes.DWORD),
        ("Type", ctypes.wintypes.DWORD),
    ]


def _windows_api():
    if os.name != "nt":
        raise OSError("HWiNFO Shared Memory is available only on Windows.")

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenFileMappingW.argtypes = [
        ctypes.wintypes.DWORD,
        ctypes.wintypes.BOOL,
        ctypes.wintypes.LPCWSTR,
    ]
    kernel32.OpenFileMappingW.restype = ctypes.wintypes.HANDLE
    kernel32.OpenMutexW.argtypes = [
        ctypes.wintypes.DWORD,
        ctypes.wintypes.BOOL,
        ctypes.wintypes.LPCWSTR,
    ]
    kernel32.OpenMutexW.restype = ctypes.wintypes.HANDLE
    kernel32.MapViewOfFile.argtypes = [
        ctypes.wintypes.HANDLE,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
        ctypes.wintypes.DWORD,
        ctypes.c_size_t,
    ]
    kernel32.MapViewOfFile.restype = ctypes.c_void_p
    kernel32.VirtualQuery.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(MEMORY_BASIC_INFORMATION),
        ctypes.c_size_t,
    ]
    kernel32.VirtualQuery.restype = ctypes.c_size_t
    kernel32.WaitForSingleObject.argtypes = [ctypes.wintypes.HANDLE, ctypes.wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = ctypes.wintypes.DWORD
    kernel32.ReleaseMutex.argtypes = [ctypes.wintypes.HANDLE]
    kernel32.ReleaseMutex.restype = ctypes.wintypes.BOOL
    kernel32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
    kernel32.UnmapViewOfFile.restype = ctypes.wintypes.BOOL
    kernel32.CloseHandle.argtypes = [ctypes.wintypes.HANDLE]
    kernel32.CloseHandle.restype = ctypes.wintypes.BOOL
    return kernel32


def _decode_text(data: bytes, utf8: bool) -> str:
    value = data.split(b"\0", 1)[0]
    if utf8:
        return value.decode("utf-8", errors="replace")
    try:
        return value.decode("mbcs", errors="replace")
    except LookupError:
        return value.decode("cp1252", errors="replace")


def _read_c_string(address: int, length: int, utf8: bool) -> str:
    return _decode_text(ctypes.string_at(address, length), utf8).strip()


def _decode_sensor_names(view: int, offset: int, stride: int, count: int, version: int) -> list[str]:
    names = []
    for index in range(count):
        element = view + offset + index * stride
        user_name = ""
        if version >= 2 and stride >= 392:
            user_name = _read_c_string(element + 264, 128, True)
        if not user_name:
            user_name = _read_c_string(element + 136, 128, False)
        if not user_name:
            user_name = _read_c_string(element + 8, 128, False)
        names.append(user_name)
    return names


def _reading_label(element: int, stride: int, version: int) -> str:
    if version >= 2 and stride >= 444:
        label = _read_c_string(element + 316, 128, True)
        if label:
            return label
    label = _read_c_string(element + 140, 128, False)
    return label or _read_c_string(element + 12, 128, False)


def _reading_unit(element: int, stride: int, version: int) -> str:
    if version >= 2 and stride >= 460:
        unit = _read_c_string(element + 444, 16, True)
        if unit:
            return unit
    return _read_c_string(element + 268, 16, False)


def _watts_from_reading(element: int, stride: int, version: int) -> float | None:
    if stride < 292:
        return None

    value = struct.unpack("<d", ctypes.string_at(element + 284, 8))[0]
    unit = _reading_unit(element, stride, version).strip().lower()
    if unit in ("w", "watt", "watts"):
        factor = 1.0
    elif unit in ("kw", "kilowatt", "kilowatts"):
        factor = 1000.0
    elif unit in ("mw", "milliwatt", "milliwatts"):
        factor = 0.001
    else:
        return None
    watts = value * factor
    if not math.isfinite(watts) or watts < 0:
        return None
    return min(watts, MAX_WATTS)


def _candidate_score(kind: str, sensor_name: str, label: str) -> int:
    text = f"{sensor_name} {label}".lower()
    label_text = label.lower()
    if any(word in text for word in ("power limit", "limit power", "power target")):
        return 0

    if kind == "cpu":
        if "gpu" in text or "cpu" not in text or "power" not in text:
            return 0
        if "package" in text:
            return 100
        return 40
    if kind == "gpu":
        if "gpu" not in text or "power" not in text:
            return 0
        if "board" in text or "total" in text:
            return 90
        return 70
    if "cpu" in text or "gpu" in text or "system" not in text or "power" not in text:
        return 0
    if "total" in label_text:
        return 100
    return 70


def read_hwinfo_power() -> dict[str, float | None]:
    """Read bounded power readings from one HWiNFO shared-memory snapshot."""
    kernel32 = _windows_api()
    mapping = kernel32.OpenFileMappingW(FILE_MAP_READ, False, MAP_NAME)
    if not mapping:
        raise OSError(ctypes.get_last_error(), "HWiNFO shared-memory mapping is unavailable.")

    view = None
    mutex = None
    locked = False
    try:
        view = kernel32.MapViewOfFile(mapping, FILE_MAP_READ, 0, 0, 0)
        if not view:
            raise OSError(ctypes.get_last_error(), "Could not map HWiNFO shared memory.")

        mbi = MEMORY_BASIC_INFORMATION()
        if not kernel32.VirtualQuery(view, ctypes.byref(mbi), ctypes.sizeof(mbi)):
            raise OSError(ctypes.get_last_error(), "Could not query HWiNFO shared-memory size.")
        mapping_size = int(mbi.RegionSize)
        if mapping_size < 44 or mapping_size > MAX_MAPPING_BYTES:
            raise ValueError("HWiNFO shared-memory size is outside the supported bounds.")

        mutex = kernel32.OpenMutexW(SYNCHRONIZE | MUTEX_MODIFY_STATE, False, MUTEX_NAME)
        if not mutex:
            raise OSError(ctypes.get_last_error(), "HWiNFO shared-memory mutex is unavailable.")
        wait_result = kernel32.WaitForSingleObject(mutex, MUTEX_TIMEOUT_MS)
        if wait_result not in (WAIT_OBJECT_0, WAIT_ABANDONED):
            raise TimeoutError("Timed out waiting for HWiNFO shared-memory lock.")
        locked = True

        header = ctypes.string_at(view, 44)
        signature, version, _, _, sensor_offset, sensor_stride, sensor_count, reading_offset, reading_stride, reading_count = struct.unpack(
            "<IIIqIIIIII", header
        )
        if signature != int.from_bytes(b"HWiS", "little") or version < 1:
            raise ValueError("HWiNFO shared memory is inactive or has an unknown signature.")
        if sensor_count > MAX_SENSOR_ELEMENTS or reading_count > MAX_READING_ELEMENTS:
            raise ValueError("HWiNFO sensor counts exceed the supported bounds.")
        if sensor_stride < 264 or reading_stride < 316:
            raise ValueError("HWiNFO sensor element layout is too small.")
        if sensor_offset > mapping_size or sensor_count * sensor_stride > mapping_size - sensor_offset:
            raise ValueError("HWiNFO sensor section is outside the shared-memory mapping.")
        if reading_offset > mapping_size or reading_count * reading_stride > mapping_size - reading_offset:
            raise ValueError("HWiNFO reading section is outside the shared-memory mapping.")

        sensor_names = _decode_sensor_names(view, sensor_offset, sensor_stride, sensor_count, version)
        best: dict[str, tuple[int, float]] = {}
        for index in range(reading_count):
            element = view + reading_offset + index * reading_stride
            reading_type, sensor_index, _ = struct.unpack_from("<III", ctypes.string_at(element, 12))
            if reading_type != READING_TYPE_POWER or sensor_index >= len(sensor_names):
                continue
            label = _reading_label(element, reading_stride, version)
            sensor_name = sensor_names[sensor_index]
            watts = _watts_from_reading(element, reading_stride, version)
            if watts is None:
                continue
            for kind in ("cpu", "gpu", "total"):
                score = _candidate_score(kind, sensor_name, label)
                if score and (kind not in best or score > best[kind][0]):
                    best[kind] = (score, watts)

        return {
            "cpu": best.get("cpu", (0, None))[1],
            "gpu": best.get("gpu", (0, None))[1],
            "total": best.get("total", (0, None))[1],
        }
    finally:
        if locked and mutex:
            kernel32.ReleaseMutex(mutex)
        if view:
            kernel32.UnmapViewOfFile(view)
        if mutex:
            kernel32.CloseHandle(mutex)
        kernel32.CloseHandle(mapping)


def _format_watts(value: float | None) -> str:
    if value is None:
        return "-1"
    return f"{min(max(value, 0.0), MAX_WATTS):.1f}"


def _changed(current: dict[str, float | None], previous: dict[str, float | None] | None) -> bool:
    if previous is None:
        return True
    for key in ("cpu", "gpu", "total"):
        left, right = current[key], previous[key]
        if (left is None) != (right is None):
            return True
        if left is not None and right is not None and abs(left - right) >= 0.5:
            return True
    return False


def _endpoint(base_url: str) -> str:
    parsed = urlsplit(base_url)
    if parsed.scheme != "http" or not parsed.netloc:
        raise ValueError("WLED URL must be an http:// address, such as http://192.168.1.8")
    return base_url.rstrip("/") + "/json/pcwatt"


def send_to_wled(url: str, sample: dict[str, float | None]) -> None:
    query = urlencode({
        "c": _format_watts(sample["cpu"]),
        "g": _format_watts(sample["gpu"]),
        "t": _format_watts(sample["total"]),
    })
    request = Request(f"{url}?{query}", method="GET")
    with urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        if response.status != 200:
            raise URLError(f"WLED returned HTTP {response.status}")
        response.read(64)


def _display_value(value: float | None) -> str:
    return "N/A" if value is None else f"{value:.1f} W"


def main() -> int:
    parser = argparse.ArgumentParser(description="Send HWiNFO power sensors to a WLED OLED.")
    parser.add_argument("--wled-url", default=DEFAULT_WLED_URL, help="WLED base URL (default: %(default)s)")
    args = parser.parse_args()
    endpoint = _endpoint(args.wled_url)

    previous_sent = None
    last_sent_at = 0.0
    last_notice_at = 0.0
    while True:
        loop_started = time.monotonic()
        try:
            sample = read_hwinfo_power()
            if any(sample[key] is not None for key in ("cpu", "gpu", "total")):
                send_due = (
                    _changed(sample, previous_sent)
                    or loop_started - last_sent_at >= HEARTBEAT_SECONDS
                )
                if send_due:
                    send_to_wled(endpoint, sample)
                    previous_sent = sample
                    last_sent_at = time.monotonic()
                    print(
                        "Sent PC power: "
                        f"CPU {_display_value(sample['cpu'])}, "
                        f"GPU {_display_value(sample['gpu'])}, "
                        f"total {_display_value(sample['total'])}",
                        flush=True,
                    )
            elif loop_started - last_notice_at >= 15:
                print("No HWiNFO power sensors found; retrying.", flush=True)
                last_notice_at = loop_started
        except (OSError, TimeoutError, ValueError, struct.error, URLError) as error:
            if loop_started - last_notice_at >= 15:
                print(f"PC watt sender is waiting/retrying: {error}", flush=True)
                last_notice_at = loop_started

        elapsed = time.monotonic() - loop_started
        time.sleep(max(0.0, POLL_INTERVAL_SECONDS - elapsed))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nPC watt sender stopped.")
