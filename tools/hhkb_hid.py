#!/usr/bin/env python3
"""HID access for the HHKB tools: finding the keyboard and exchanging reports.

Two backends implement the same interface:

  hidraw  Linux: sysfs + /dev/hidraw* (the path verified on hardware)
  hidapi  macOS: the libhidapi C library through ctypes. It also runs on Linux
          (--backend hidapi), which exercises the same code as on macOS.

Nothing in this file decides whether a write is allowed; flash.py does that.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import glob
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

VID = 0x04FE
# HHKB Professional HYBRID (English layout). Stock firmware, the PFU update mode
# and this repository's QMK all use 04fe:0021; no other model is supported.
PIDS = {0x0021}
UPDATE_MODE_PID = 0x0021
REPORT_SIZE = 64
# keyboards/hhkb_hybrid (QMK) answers on its Raw HID interface, whose reports
# are fixed at 32 bytes by QMK (RAW_EPSIZE). It uses the stock PID, so it is
# told apart by its product name ("HHKB Hybrid QMK").
QMK_NAME_MARK = "QMK"
QMK_REPORT_SIZE = 32

# Usage page of the first top-level collection of the interface to flash through.
STOCK_VENDOR_USAGE_PAGE = 0xFF00  # descriptor 06 00 ff: stock FW / update mode (interface 2)
QMK_RAW_USAGE_PAGE = 0xFF60  # descriptor 06 60 ff: QMK Raw HID (interface 1)
UPDATE_MODE_INTERFACE = 2


class HidOpenError(OSError):
    """The HID interface could not be opened (permissions, or another program holds it)."""


@dataclass
class Node:
    """One HID interface of an HHKB."""

    path: str
    name: str
    pid: int
    interface: int | None
    usage_page: int | None
    bus: str = "usb"  # usb / bluetooth / unknown
    descriptor: bytes = b""  # hidraw backend: first bytes of the report descriptor
    usb_dir: str = ""  # hidraw backend: sysfs directory of the USB device
    release: int | None = None  # hidapi backend: bcdDevice
    serial: str = ""  # hidapi backend

    @property
    def is_qmk(self) -> bool:
        return QMK_NAME_MARK in self.name

    @property
    def report_size(self) -> int:
        return QMK_REPORT_SIZE if self.is_qmk else REPORT_SIZE

    @property
    def is_flash_target(self) -> bool:
        if self.bus != "usb" or self.usage_page is None:
            return False
        return self.usage_page == (QMK_RAW_USAGE_PAGE if self.is_qmk else STOCK_VENDOR_USAGE_PAGE)

    @property
    def is_update_mode_target(self) -> bool:
        """The vendor interface of the stock firmware / PFU update mode (never QMK's)."""
        return (
            self.bus == "usb"
            and self.pid == UPDATE_MODE_PID
            and not self.is_qmk
            and self.interface == UPDATE_MODE_INTERFACE
            and self.usage_page == STOCK_VENDOR_USAGE_PAGE
        )


@dataclass
class UsbDevice:
    """One physical keyboard as far as the backend can tell, with its interfaces."""

    label: str
    product: str
    bcd_device: str
    serial: str
    nodes: list[Node] = field(default_factory=list)

    @property
    def is_qmk(self) -> bool:
        return QMK_NAME_MARK in self.product


# --------------------------------------------------------------------------
# Linux: sysfs + /dev/hidraw*
# --------------------------------------------------------------------------


def _sysfs_attr(directory: str, name: str) -> str:
    try:
        return Path(directory, name).read_text().strip()
    except OSError:
        return ""


def _uevent_value(uevent: str, key: str) -> str:
    for line in uevent.splitlines():
        if line.startswith(key + "="):
            return line.split("=", 1)[1]
    return ""


def _descriptor_usage_page(prefix: bytes) -> int | None:
    """Usage page of the first item of a report descriptor (06 lo hi, or 05 xx)."""
    if len(prefix) >= 3 and prefix[0] == 0x06:
        return prefix[1] | (prefix[2] << 8)
    if len(prefix) >= 2 and prefix[0] == 0x05:
        return prefix[1]
    return None


class _HidrawTransport:
    def __init__(self, path: str):
        self.fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)

    def write(self, report: bytes) -> None:
        os.write(self.fd, report)

    def read(self, size: int, timeout: float) -> bytes:
        """One input report, or b"" if none arrived within timeout seconds."""
        deadline = time.monotonic() + timeout
        while True:
            try:
                data = os.read(self.fd, size)
                if data:
                    return data
            except BlockingIOError:
                pass
            if time.monotonic() >= deadline:
                return b""
            time.sleep(0.01)

    def close(self) -> None:
        os.close(self.fd)


class HidrawBackend:
    name = "hidraw"
    # Verified on hardware; flash.py does not require the restore rehearsal here.
    strict = False
    device_hint = "/dev/hidrawN"
    replug_settle = 2.0  # let udev apply the hidraw permissions

    def nodes(self) -> list[Node]:
        found = []
        for path in glob.glob("/dev/hidraw*"):
            base = f"/sys/class/hidraw/{os.path.basename(path)}/device"
            try:
                uevent = Path(base, "uevent").read_text()
            except OSError:
                continue
            if f"HID_ID=0003:{VID:08X}:" not in uevent:
                continue
            try:
                pid = int(_uevent_value(uevent, "HID_ID").rsplit(":", 1)[1], 16)
            except (IndexError, ValueError):
                continue
            if pid not in PIDS:
                continue
            try:
                descriptor = Path(base, "report_descriptor").read_bytes()[:3]
            except OSError:
                descriptor = b""
            phys = _uevent_value(uevent, "HID_PHYS").rsplit("/", 1)[-1]
            interface = int(phys[5:]) if phys.startswith("input") and phys[5:].isdigit() else None
            hid_dir = os.path.realpath(base)
            found.append(
                Node(
                    path=path,
                    name=_uevent_value(uevent, "HID_NAME"),
                    pid=pid,
                    interface=interface,
                    usage_page=_descriptor_usage_page(descriptor),
                    descriptor=descriptor,
                    # hidraw -> HID -> interface -> device
                    usb_dir=os.path.dirname(os.path.dirname(hid_dir)),
                )
            )
        return sorted(found, key=lambda node: int(node.path.rsplit("hidraw", 1)[1]))

    def usb_devices(self) -> list[UsbDevice]:
        """USB devices (not interfaces) with a supported VID/PID, from sysfs."""
        nodes = self.nodes()
        devices = []
        for directory in sorted(glob.glob("/sys/bus/usb/devices/*")):
            if ":" in os.path.basename(directory):
                continue
            try:
                vid = int(_sysfs_attr(directory, "idVendor"), 16)
                pid = int(_sysfs_attr(directory, "idProduct"), 16)
            except ValueError:
                continue
            if vid != VID or pid not in PIDS:
                continue
            real = os.path.realpath(directory)
            devices.append(
                UsbDevice(
                    label=f"USB {os.path.basename(real)}",
                    product=_sysfs_attr(real, "product"),
                    bcd_device=_sysfs_attr(real, "bcdDevice"),
                    serial=_sysfs_attr(real, "serial"),
                    nodes=[node for node in nodes if node.usb_dir == real],
                )
            )
        return devices

    def bluetooth_nodes(self) -> list[Node]:
        return []  # this backend only looks at USB (HID_ID bus 0003)

    def describe_node(self, node: Node) -> str:
        iface = f"input{node.interface}" if node.interface is not None else "input?"
        return f"{iface}  descriptor={node.descriptor.hex(' ') or '??'}"

    def can_access(self, node: Node) -> bool:
        return os.access(node.path, os.R_OK | os.W_OK)

    def no_nodes_text(self) -> str:
        return "no hidraw nodes (USB enumeration may have failed: replug the cable)"

    def open(self, node: Node):
        return _HidrawTransport(node.path)


# --------------------------------------------------------------------------
# libhidapi through ctypes (macOS; Linux with --backend hidapi)
# --------------------------------------------------------------------------


class _HidApiVersion(ctypes.Structure):
    _fields_ = [("major", ctypes.c_int), ("minor", ctypes.c_int), ("patch", ctypes.c_int)]


class _HidDeviceInfo(ctypes.Structure):
    pass


# struct hid_device_info of hidapi 0.13 and newer (bus_type was added in 0.13).
_HidDeviceInfo._fields_ = [
    ("path", ctypes.c_char_p),
    ("vendor_id", ctypes.c_ushort),
    ("product_id", ctypes.c_ushort),
    ("serial_number", ctypes.c_wchar_p),
    ("release_number", ctypes.c_ushort),
    ("manufacturer_string", ctypes.c_wchar_p),
    ("product_string", ctypes.c_wchar_p),
    ("usage_page", ctypes.c_ushort),
    ("usage", ctypes.c_ushort),
    ("interface_number", ctypes.c_int),
    ("next", ctypes.POINTER(_HidDeviceInfo)),
    ("bus_type", ctypes.c_int),
]

_HIDAPI_BUS = {1: "usb", 2: "bluetooth"}
HIDAPI_MIN_VERSION = (0, 13, 0)


def _hidapi_library_candidates() -> list[str]:
    if sys.platform == "darwin":
        names = ["libhidapi.dylib", "/opt/homebrew/lib/libhidapi.dylib", "/usr/local/lib/libhidapi.dylib"]
        found = ctypes.util.find_library("hidapi")
        return ([found] if found else []) + names
    # Linux: only the hidraw flavour. The libusb flavour detaches the kernel
    # keyboard driver while a device is open, so it is never used.
    return ["libhidapi-hidraw.so.0", "libhidapi-hidraw.so"]


def _load_hidapi():
    env = os.environ.get("HHKB_HIDAPI_LIB")
    candidates = [env] if env else _hidapi_library_candidates()
    lib = None
    for candidate in candidates:
        try:
            lib = ctypes.CDLL(candidate)
            break
        except OSError:
            continue
    if lib is None:
        how = "brew install hidapi" if sys.platform == "darwin" else "install the hidapi package of your distribution"
        raise SystemExit(
            f"libhidapi not found ({how}; or set HHKB_HIDAPI_LIB to the library path). See docs/setup.md."
        )
    try:
        lib.hid_version.restype = ctypes.POINTER(_HidApiVersion)
        lib.hid_version.argtypes = []
        ver = lib.hid_version().contents
        version = (ver.major, ver.minor, ver.patch)
    except AttributeError:
        version = (0, 0, 0)
    if version < HIDAPI_MIN_VERSION:
        raise SystemExit(
            "libhidapi {}.{}.{} is too old: {}.{}.{} or newer is required (it reports whether a device is "
            "on USB or Bluetooth).".format(*version, *HIDAPI_MIN_VERSION)
        )
    lib.hid_init.restype = ctypes.c_int
    lib.hid_init.argtypes = []
    lib.hid_enumerate.restype = ctypes.POINTER(_HidDeviceInfo)
    lib.hid_enumerate.argtypes = [ctypes.c_ushort, ctypes.c_ushort]
    lib.hid_free_enumeration.restype = None
    lib.hid_free_enumeration.argtypes = [ctypes.POINTER(_HidDeviceInfo)]
    lib.hid_open_path.restype = ctypes.c_void_p
    lib.hid_open_path.argtypes = [ctypes.c_char_p]
    lib.hid_write.restype = ctypes.c_int
    lib.hid_write.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
    lib.hid_read_timeout.restype = ctypes.c_int
    lib.hid_read_timeout.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_int]
    lib.hid_close.restype = None
    lib.hid_close.argtypes = [ctypes.c_void_p]
    lib.hid_error.restype = ctypes.c_wchar_p
    lib.hid_error.argtypes = [ctypes.c_void_p]
    if lib.hid_init() != 0:
        raise SystemExit("libhidapi failed to initialise (hid_init)")
    return lib, version


class _HidapiTransport:
    def __init__(self, lib, path: str):
        self.lib = lib
        self.handle = lib.hid_open_path(path.encode())
        if not self.handle:
            detail = lib.hid_error(None) or "unknown error"
            hint = (
                "close the VIA page and any program that takes over keyboards (Karabiner-Elements and the "
                "like); if macOS asks for Input Monitoring, allow it for the terminal"
                if sys.platform == "darwin"
                else "check the udev rule (docs/setup.md) and close the VIA page"
            )
            raise HidOpenError(f"cannot open {path}: {detail} ({hint})")

    def _error(self, what: str) -> OSError:
        return OSError(f"{what}: {self.lib.hid_error(self.handle) or 'unknown error'}")

    def write(self, report: bytes) -> None:
        # report[0] is the report ID (0: the device has no numbered reports).
        written = self.lib.hid_write(self.handle, report, len(report))
        if written < 0:
            raise self._error("HID write failed")

    def read(self, size: int, timeout: float) -> bytes:
        """One input report, or b"" if none arrived within timeout seconds."""
        buffer = ctypes.create_string_buffer(size)
        got = self.lib.hid_read_timeout(self.handle, buffer, size, max(1, int(timeout * 1000)))
        if got < 0:
            raise self._error("HID read failed")
        return buffer.raw[:got]

    def close(self) -> None:
        if self.handle:
            self.lib.hid_close(self.handle)
            self.handle = None


class HidapiBackend:
    name = "hidapi"
    # Not verified on hardware as widely as hidraw: flash.py requires the
    # restore rehearsal before it writes QMK through this backend.
    strict = True
    device_hint = "'<FLASH TARGET path>'"
    replug_settle = 2.0

    def __init__(self):
        self.lib, self.version = _load_hidapi()

    def _entries(self) -> list[Node]:
        """One Node per HID interface (path), described by its first usage page."""
        head = self.lib.hid_enumerate(VID, 0)
        nodes: dict[str, Node] = {}
        try:
            entry = head
            while entry:
                info = entry.contents
                entry = info.next
                if info.vendor_id != VID or info.product_id not in PIDS or not info.path:
                    continue
                path = info.path.decode(errors="replace")
                if path in nodes:
                    # Further top-level collections of the same interface: the
                    # first one decides, as with the report descriptor prefix.
                    continue
                nodes[path] = Node(
                    path=path,
                    name=info.product_string or "",
                    pid=info.product_id,
                    interface=info.interface_number if info.interface_number >= 0 else None,
                    usage_page=info.usage_page or None,
                    bus=_HIDAPI_BUS.get(info.bus_type, "unknown"),
                    release=info.release_number,
                    serial=info.serial_number or "",
                )
        finally:
            self.lib.hid_free_enumeration(head)
        return sorted(nodes.values(), key=lambda node: (node.interface is None, node.interface or 0, node.path))

    def nodes(self) -> list[Node]:
        return [node for node in self._entries() if node.bus == "usb"]

    def bluetooth_nodes(self) -> list[Node]:
        """Entries of this keyboard that are not on USB (paired over Bluetooth, or bus unknown)."""
        return [node for node in self._entries() if node.bus != "usb"]

    def usb_devices(self) -> list[UsbDevice]:
        nodes = self.nodes()
        if not nodes:
            return []
        # hidapi does not expose the USB topology and the stock firmware has no
        # serial number, so keyboards are counted by repeated interface numbers:
        # every keyboard has each interface number once.
        per_interface: dict[int | None, int] = {}
        for node in nodes:
            per_interface[node.interface] = per_interface.get(node.interface, 0) + 1
        count = max(per_interface.values())
        if None in per_interface:
            count = max(count, per_interface[None])
        if count == 1:
            first = nodes[0]
            return [
                UsbDevice(
                    label="USB",
                    product=first.name,
                    bcd_device=f"{first.release:04x}" if first.release is not None else "????",
                    serial=first.serial,
                    nodes=nodes,
                )
            ]
        # Several keyboards: the interfaces cannot be assigned to one of them.
        return [
            UsbDevice(
                label=f"USB (keyboard {index + 1} of {count}; interfaces cannot be told apart)",
                product=nodes[0].name,
                bcd_device="????",
                serial="",
                nodes=nodes if index == 0 else [],
            )
            for index in range(count)
        ]

    def describe_node(self, node: Node) -> str:
        iface = f"interface{node.interface}" if node.interface is not None else "interface?"
        page = f"{node.usage_page:04x}" if node.usage_page is not None else "????"
        return f"{iface}  usage_page={page}"

    def can_access(self, node: Node) -> bool:
        return True  # only known by opening, which --list never does

    def no_nodes_text(self) -> str:
        return "no HID interfaces (USB enumeration may have failed: replug the cable)"

    def open(self, node: Node):
        return _HidapiTransport(self.lib, node.path)


def get_backend(name: str = "auto"):
    if name == "auto":
        if sys.platform.startswith("linux"):
            name = "hidraw"
        elif sys.platform == "darwin":
            name = "hidapi"
        else:
            raise SystemExit(f"unsupported platform {sys.platform}: flashing works on Linux and macOS only")
    if name == "hidraw":
        if not sys.platform.startswith("linux"):
            raise SystemExit("the hidraw backend is Linux only")
        return HidrawBackend()
    if name == "hidapi":
        return HidapiBackend()
    raise SystemExit(f"unknown backend {name}")
