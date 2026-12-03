#!/usr/bin/env python3
"""Write an HHKB .hfb over HID (Linux: hidraw, macOS: libhidapi).

See docs/flashing.md. --list, --dry-run and --preflight do not write anything.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hfb_crc import crc16_reflected_ccitt  # noqa: E402
from hhkb_hid import VID, HidOpenError, Node, get_backend  # noqa: E402

CHUNK_SIZE = 57

REPO_ROOT = Path(__file__).resolve().parent.parent
# The official stock HFB (A0.48). It is the restore image: the HID update
# protocol has no known read-back command, so the keyboard's own flash cannot
# be saved over USB. The stock application in flash is the one in this file.
STOCK_HFB_SHA256 = "635b995eb5a15aa50c2cedc60da7d8998fcca8285a09d41d984c07fffcaf9d43"
DEFAULT_STOCK_HFB = REPO_ROOT / "local" / "HHKB800_FW_A048.hfb"
# Written after the stock HFB was flashed through a backend that requires the
# restore rehearsal (macOS), and confirmed by a person with --confirm-restore.
REHEARSAL_RECORD = REPO_ROOT / "local" / "restore_rehearsal.json"
APP_OFFSET = 4
APP_SIZE = 0x10000
APP_BASE = 0x08010000
RAM_BASE = 0x20000000
RAM_SIZE = 20 * 1024


def hex_bytes(data: bytes) -> str:
    return " ".join(f"{byte:02x}" for byte in data)


def describe_state(is_qmk: bool) -> str:
    if is_qmk:
        return "QMK (this repository)"
    return "stock firmware or PFU update mode (keys work = stock, keys do nothing = update mode)"


def print_device_list(backend) -> None:
    usb_devices = backend.usb_devices()
    bluetooth = backend.bluetooth_nodes()
    if not usb_devices:
        print(f"no HHKB ({VID:04x}:0021) found. Check the cable and USB port.")
    for device in usb_devices:
        print(
            f"{device.label}: product='{device.product}' "
            f"bcdDevice={device.bcd_device} serial={device.serial or '-'}"
        )
        print(f"  state: {describe_state(device.is_qmk)}")
        if not device.nodes:
            if backend.name == "hidraw" or len(usb_devices) == 1:
                print(f"  {backend.no_nodes_text()}")
            continue
        for node in device.nodes:
            role = "FLASH TARGET" if node.is_flash_target else "not a flash target"
            access = "" if backend.can_access(node) else "  (no read/write permission: see docs/setup.md)"
            print(f"  {node.path}  {backend.describe_node(node)}  {role}{access}")
        if not any(node.is_flash_target for node in device.nodes):
            print("  WARNING: no FLASH TARGET (USB enumeration may have partly failed: replug the cable)")
    if len(usb_devices) > 1:
        print(f"WARNING: {len(usb_devices)} HHKBs connected. Connect only the keyboard to flash.")
    for node in bluetooth:
        print(
            f"WARNING: {node.path} is an HHKB entry on {node.bus} (not USB): never a flash target. "
            "Remove the Bluetooth pairing with this computer before flashing."
        )


def find_update_mode_target(backend):
    """The vendor interface (interface 2, usage page 0xFF00) of the update mode, if exactly one."""
    candidates = [node for node in backend.nodes() if node.is_update_mode_target]
    return candidates[0] if len(candidates) == 1 else None


def hfb_is_qmk(hfb: bytes) -> bool:
    """True if the HFB's STM32 application is a QMK build (USB product string
    "HHKB Hybrid QMK", stored as UTF-16LE in the descriptor)."""
    app = hfb[4:4 + 0x10000]
    return "QMK".encode("utf-16-le") in app


def wait_for_update_mode_replug(backend, timeout: float):
    """Wait for the update-mode interface after a failed re-enumeration.

    The PFU bootloader's enumeration sometimes fails on the host (Linux kernel
    log: usbhid ... -71) and then no HID interface appears; a USB replug
    recovers it. The keyboard stays in update mode (E0 cleared the boot flag),
    so the transfer can continue from E1 once the interface shows up.
    """
    print("update-mode HID interface not found (USB enumeration may have failed).")
    print(f"unplug and replug the USB cable; waiting up to {int(timeout)}s ...")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = find_update_mode_target(backend)
        if found is not None:
            time.sleep(backend.replug_settle)
            print(f"update-mode interface found: {found.path}")
            return found
        time.sleep(0.5)
    return None


class HHKBUpdater:
    def __init__(self, backend, node: Node, trace=None):
        self.path = node.path
        self.trace = trace
        self.report_size = node.report_size
        self.io = backend.open(node)

    def close(self):
        self.io.close()

    def _read(self, timeout=60.0):
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("timed out waiting for HHKB response")
            data = self.io.read(self.report_size + 1, min(remaining, 0.5))
            if data:
                if len(data) == self.report_size + 1 and data[0] == 0:
                    return data[1:]
                return data[: self.report_size]

    def _write(self, payload: bytes):
        # Leading 0: report ID of a device without numbered reports.
        self.io.write(b"\x00" + payload.ljust(self.report_size, b"\x00"))

    def send(self, payload: bytes, expect_prefix: bytes, timeout=60.0, label="cmd", packet_no=None):
        if len(payload) > self.report_size:
            raise ValueError("payload too large")
        self._write(payload)
        response = self._read(timeout)
        if self.trace is not None:
            self.trace.write(
                json.dumps(
                    {
                        "time": time.time(),
                        "device": self.path,
                        "label": label,
                        "packet_no": packet_no,
                        "tx": payload.hex(),
                        "rx": response.hex(),
                        "rx_prefix": response[:16].hex(),
                        "rx_status": response[3] if len(response) > 3 else None,
                    },
                    sort_keys=True,
                )
                + "\n"
            )
            self.trace.flush()
        if not response.startswith(expect_prefix):
            status = response[3] if len(response) > 3 else None
            suffix = "" if status is None else f" status=0x{status:02x}"
            if label == "E3" and len(response) >= 19 and response[:3] == b"\x55\x55\xe3":
                suffix += f" e3_detail={hex_bytes(response[3:19])}"
            raise RuntimeError(f"unexpected {label} response: {response[:16].hex()}{suffix}")
        return response

    def firmup_mode_change(self):
        self.send(bytes([0xAA, 0xAA, 0xE0]), bytes([0x55, 0x55, 0xE0, 0, 0, 0]), label="E0")

    def stock_revert_mode_change(self) -> bool:
        """QMK (VIA build) only: clear the stock keymap window, then enter the update mode.

        Returns False when the running firmware does not know the command
        (answer 55 55 F0 01); the caller then falls back to E0.
        """
        response = self.send(bytes([0xAA, 0xAA, 0xF0, 0, 0]), bytes([0x55, 0x55, 0xF0]), label="F0")
        return response[3] == 0

    def is_via_build(self, timeout=1.0) -> bool:
        """True if the running QMK answers the VIA protocol-version query (0x01, read only)."""
        self._write(bytes([0x01]))
        try:
            response = self._read(timeout)
        except TimeoutError:
            return False
        return response[:1] == b"\x01"

    def firmup_start(self, firm_size: int, crc: bytes):
        payload = bytearray([0xAA, 0xAA, 0xE1, 0, 8])
        payload.extend(struct.pack("<I", firm_size))
        payload.extend(crc)
        self.send(payload, bytes([0x55, 0x55, 0xE1, 0, 0, 0]), label="E1")

    def firmup_send(self, hfb: bytes):
        body = hfb[2:]
        packets = (len(body) + CHUNK_SIZE - 1) // CHUNK_SIZE
        for packet_no in range(packets):
            chunk = body[packet_no * CHUNK_SIZE:(packet_no + 1) * CHUNK_SIZE]
            payload = bytearray([0xAA, 0xAA, 0xE2, 0, len(chunk) + 2])
            payload.extend(struct.pack("<H", packet_no))
            payload.extend(chunk)
            response = self.send(
                payload,
                bytes([0x55, 0x55, 0xE2, 0, 0, 2]),
                label="E2",
                packet_no=packet_no,
            )
            got = response[6] | (response[7] << 8)
            if got != packet_no:
                raise RuntimeError(f"packet ack mismatch: sent={packet_no} got={got}")
            if packet_no % 128 == 0:
                print(f"sent {packet_no}/{packets}")

    def firmup_end(self):
        self.send(bytes([0xAA, 0xAA, 0xE3]), bytes([0x55, 0x55, 0xE3, 0, 0, 0]), label="E3")


# --------------------------------------------------------------------------
# Safety checks (--preflight; enforced before a write on backends that are
# marked strict, i.e. macOS)
# --------------------------------------------------------------------------


@dataclass
class Check:
    ok: bool | None  # None: information only
    text: str


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_rehearsal_record() -> dict:
    try:
        record = json.loads(REHEARSAL_RECORD.read_text())
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def rehearsal_matches(record: dict, backend) -> bool:
    return (
        record.get("backend") == backend.name
        and record.get("platform") == sys.platform
        and record.get("stock_sha256") == STOCK_HFB_SHA256
    )


def file_checks(data: bytes, stock_path: Path) -> list[Check]:
    """Checks on the files alone: the restore image and the HFB to write."""
    checks = []
    stock = None
    try:
        stock = stock_path.read_bytes()
    except OSError:
        checks.append(Check(False, f"restore image: {stock_path} not found (docs/setup.md, 'Prepare the stock HFB')"))
    if stock is not None:
        if sha256_hex(stock) == STOCK_HFB_SHA256:
            checks.append(Check(True, f"restore image: {stock_path} is the official A0.48 HFB (sha256 ok)"))
        else:
            checks.append(Check(False, f"restore image: {stock_path} is not the official A0.48 HFB (sha256 differs)"))
            stock = None

    if hfb_is_qmk(data):
        if stock is None:
            checks.append(Check(False, "HFB to write: QMK, but it cannot be compared with the official HFB"))
        elif len(data) == len(stock) and data[APP_OFFSET + APP_SIZE:] == stock[APP_OFFSET + APP_SIZE:]:
            checks.append(
                Check(True, "HFB to write: QMK; its Bluetooth (nRF) section and footer are those of the official HFB")
            )
        else:
            checks.append(
                Check(
                    False,
                    "HFB to write: QMK, but everything after the application differs from the official HFB "
                    "(convert again with tools/qmk_to_hfb.py)",
                )
            )
    elif sha256_hex(data) == STOCK_HFB_SHA256:
        checks.append(Check(True, "HFB to write: the official stock A0.48 HFB (sha256 ok)"))
    else:
        checks.append(Check(False, "HFB to write: not QMK and not the official stock A0.48 HFB (sha256 differs)"))

    # A firmware that passes the bootloader's CRC but cannot start is the case
    # that needs DFU (disassembly), so look at the vector table as well.
    app = data[APP_OFFSET:APP_OFFSET + APP_SIZE]
    if len(app) == APP_SIZE:
        stack, reset = struct.unpack_from("<II", app)
        stack_ok = RAM_BASE < stack <= RAM_BASE + RAM_SIZE and stack % 4 == 0
        reset_ok = reset & 1 == 1 and APP_BASE <= reset < APP_BASE + APP_SIZE
        checks.append(
            Check(
                stack_ok and reset_ok,
                f"application vector table: initial SP 0x{stack:08x}, reset 0x{reset:08x} "
                + ("(in RAM / in the application area)" if stack_ok and reset_ok else "(NOT a 0x08010000 application)"),
            )
        )
    else:
        checks.append(Check(False, "HFB to write: too small to hold the 64 KiB application"))
    return checks


def device_checks(backend, device_path, resume: bool) -> tuple[list[Check], Node | None]:
    """Checks on what is connected. Enumeration only: nothing is opened or sent."""
    checks = []
    usb_devices = backend.usb_devices()
    checks.append(
        Check(
            len(usb_devices) == 1,
            "exactly one HHKB on USB" if len(usb_devices) == 1 else f"expected exactly one HHKB on USB, found {len(usb_devices)}",
        )
    )
    if backend.name == "hidraw":
        checks.append(
            Check(None, "Bluetooth pairing with this computer: not visible to this backend; remove the pairing yourself")
        )
    else:
        other = backend.bluetooth_nodes()
        if other:
            checks.append(
                Check(
                    False,
                    f"{len(other)} HHKB HID entr{'y' if len(other) == 1 else 'ies'} not on USB "
                    "(paired with this computer over Bluetooth?): remove the pairing first",
                )
            )
        else:
            checks.append(
                Check(
                    True,
                    "no Bluetooth HID entry of this keyboard on this computer "
                    "(a pairing that is not connected is not visible: check the Bluetooth settings too)",
                )
            )
    node = None
    if len(usb_devices) == 1:
        nodes = backend.nodes()
        if device_path is None:
            targets = [n for n in nodes if n.is_flash_target]
            node = targets[0] if len(targets) == 1 else None
            text = f"flash target: {node.path}" if node else f"flash target: {len(targets)} candidates (replug the cable, see --list)"
        else:
            node = next((n for n in nodes if n.path == device_path and n.is_flash_target), None)
            text = f"flash target: {device_path}" if node else f"flash target: {device_path} is not the FLASH TARGET of --list"
        if node is not None:
            text += f" ({backend.describe_node(node)}, {describe_state(node.is_qmk)})"
            if resume and node.is_qmk:
                checks.append(Check(False, "--resume is only for the PFU update mode, but QMK is running"))
        checks.append(Check(node is not None, text))
    return checks, node


def rehearsal_check(backend, data: bytes) -> Check:
    record = load_rehearsal_record()
    done = rehearsal_matches(record, backend) and bool(record.get("confirmed_at"))
    if not backend.strict:
        return Check(None, f"restore rehearsal: not required with the {backend.name} backend (verified on hardware)")
    if done:
        return Check(True, f"restore rehearsal: the stock HFB was restored from this computer and confirmed ({record['confirmed_at']})")
    if not hfb_is_qmk(data):
        return Check(None, "restore rehearsal: not done yet; flashing this stock HFB is the rehearsal")
    if rehearsal_matches(record, backend):
        return Check(False, "restore rehearsal: stock HFB flashed, but not confirmed (check that keys type, then run --confirm-restore)")
    return Check(
        False,
        "restore rehearsal: not done. Flash the official stock HFB from this computer first, check that the "
        "keyboard works, and run --confirm-restore. Only then can QMK be written (docs/flashing.md)",
    )


def other_program_check() -> Check | None:
    """macOS: libhidapi opens the interface without exclusive access, so another
    program on the flash-target interface goes unnoticed unless it is looked for."""
    if sys.platform != "darwin":
        return None
    try:
        import hid_clients

        blocking = hid_clients.blocking_clients()
    except Exception as exc:  # ioreg missing or its output unreadable
        return Check(False, f"other programs on the flash-target interface: could not be checked ({exc})")
    if blocking:
        names = ", ".join(sorted({f"{c.name} (pid {c.pid})" for c in blocking}))
        return Check(
            False,
            f"other programs have the flash-target interface open: {names}. "
            "Stop them (python3 tools/hid_clients.py prints the commands)",
        )
    return Check(True, "no other program has the flash-target interface open")


def keep_awake() -> None:
    """macOS: keep the computer from idle-sleeping until this process exits."""
    if sys.platform != "darwin":
        return
    try:
        subprocess.Popen(
            ["/usr/bin/caffeinate", "-i", "-m", "-s", "-w", str(os.getpid())],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        print("sleep prevention: caffeinate runs until this command ends (keep the lid open)")
    except OSError as exc:
        print(f"WARNING: could not start caffeinate ({exc}); keep the computer awake yourself")


def print_checks(checks: list[Check]) -> bool:
    for check in checks:
        mark = "info" if check.ok is None else "ok" if check.ok else "FAIL"
        print(f"  [{mark:>4}] {check.text}")
    return not any(check.ok is False for check in checks)


def run_preflight(backend, data: bytes, args) -> int:
    print(f"preflight ({backend.name} backend); nothing is written:")
    checks = file_checks(data, args.stock_hfb)
    found, node = device_checks(backend, args.device, args.resume)
    checks += found
    checks.append(rehearsal_check(backend, data))
    other = other_program_check()
    if other is not None:
        checks.append(other)
    if node is not None and node.is_qmk:
        # The only exchange of --preflight: the VIA protocol-version query
        # (0x01), which changes nothing on the keyboard.
        try:
            updater = HHKBUpdater(backend, node)
            try:
                answered = updater.is_via_build()
            finally:
                updater.close()
            checks.append(
                Check(True, "HID round trip: QMK answered the VIA version query (read only)")
                if answered
                else Check(None, "HID round trip: no answer to the VIA version query (default build, or the VIA page is open)")
            )
        except OSError as exc:
            checks.append(Check(False, f"HID round trip: {exc}"))
    elif node is not None:
        checks.append(
            Check(
                None,
                "HID round trip: not tried. No read-only command is known for the stock firmware / update mode, "
                "so the first exchange is the write itself",
            )
        )
    passed = print_checks(checks)
    print("preflight passed" if passed else "preflight FAILED: do not write")
    return 0 if passed else 1


def confirm_restore(backend) -> int:
    """Record that a person saw the keyboard work on the stock firmware after the rehearsal."""
    record = load_rehearsal_record()
    if not rehearsal_matches(record, backend):
        raise SystemExit(
            "no restore rehearsal to confirm: flash the official stock HFB from this computer first (docs/flashing.md)"
        )
    if record.get("confirmed_at"):
        print(f"already confirmed ({record['confirmed_at']})")
        return 0
    if not sys.stdin.isatty():
        raise SystemExit("--confirm-restore must be run by a person in a terminal (it asks about the key input)")
    usb_devices = backend.usb_devices()
    if len(usb_devices) != 1 or usb_devices[0].is_qmk or not any(n.is_flash_target for n in usb_devices[0].nodes):
        print_device_list(backend)
        raise SystemExit("expected exactly one HHKB on USB showing as 'HHKB-Hybrid' (stock) with a FLASH TARGET")
    print("The keyboard shows as 'HHKB-Hybrid'. The stock firmware and the update mode look the same over USB,")
    print("so only key input tells them apart. Type a few keys on the HHKB over USB (if the blue LED stays lit,")
    print("press Fn + Ctrl + 0 first) and check that each key types its legend.")
    answer = input('Do the keys type their legends? Type "restored" to confirm: ').strip().lower()
    if answer != "restored":
        raise SystemExit("not confirmed. If keys do nothing, the keyboard is in the update mode: flash the stock HFB with --resume")
    record["confirmed_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    REHEARSAL_RECORD.write_text(json.dumps(record, indent=2) + "\n")
    print(f"restore rehearsal confirmed: {REHEARSAL_RECORD}")
    return 0


def main(argv=None, backend=None) -> int:
    parser = argparse.ArgumentParser(description="HHKB .hfb updater over HID (Linux: hidraw, macOS: libhidapi).")
    parser.add_argument("hfb", type=Path, nargs="?", help="HFB to write (not needed with --list / --confirm-restore)")
    parser.add_argument(
        "--device",
        help="path of the flash target as shown by --list, for example /dev/hidraw3; "
        "if omitted, the only FLASH TARGET is used",
    )
    parser.add_argument("--list", action="store_true", help="show connected HHKBs, their state and the flash target")
    parser.add_argument("--dry-run", action="store_true", help="check the HFB CRC and packet count, then exit")
    parser.add_argument(
        "--preflight",
        action="store_true",
        help="run every safety check for writing this HFB and exit without writing "
        "(sends only the read-only VIA version query, and only to QMK)",
    )
    parser.add_argument(
        "--confirm-restore",
        action="store_true",
        help="after flashing the stock HFB as the restore rehearsal: record that the keyboard works (asks a person)",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="keyboard is already in the PFU update mode: skip the mode change and start from E1",
    )
    parser.add_argument("--trace-log", type=Path, help="write JSONL HID command/response trace")
    parser.add_argument(
        "--replug-timeout",
        type=float,
        default=180.0,
        help="seconds to wait for a USB replug when the update-mode interface does not appear after E0",
    )
    parser.add_argument(
        "--stock-hfb",
        type=Path,
        default=DEFAULT_STOCK_HFB,
        help="official stock HFB used as the restore image by the safety checks (default: local/HHKB800_FW_A048.hfb)",
    )
    parser.add_argument(
        "--backend",
        choices=["auto", "hidraw", "hidapi"],
        default="auto",
        help="HID access: hidraw (Linux default) or hidapi (macOS default; on Linux it runs the macOS code path)",
    )
    parser.add_argument(
        "--allow-crc-mismatch",
        action="store_true",
        help="allow stored/computed HFB CRC mismatch for explicit diagnostic probes",
    )
    args = parser.parse_args(argv)

    if args.list:
        print_device_list(backend or get_backend(args.backend))
        return 0
    if args.confirm_restore:
        return confirm_restore(backend or get_backend(args.backend))
    if args.hfb is None:
        parser.error("the HFB file is required (except with --list / --confirm-restore)")

    data = args.hfb.read_bytes()
    stored = int.from_bytes(data[:2], "little")
    computed = crc16_reflected_ccitt(data[2:])
    if stored != computed and not args.allow_crc_mismatch:
        raise SystemExit(f"CRC mismatch: stored=0x{stored:04x} computed=0x{computed:04x}")

    body_size = len(data) - 2
    packets = (body_size + CHUNK_SIZE - 1) // CHUNK_SIZE
    header_word = int.from_bytes(data[2:4], "little") if len(data) >= 4 else 0
    print(f"size={len(data)} crc=0x{stored:04x} computed_crc=0x{computed:04x} match={stored == computed}")
    print(f"header_word=0x{header_word:04x} e2_body_size={body_size} e2_packets={packets}")
    print(f"hfb_kind={'QMK' if hfb_is_qmk(data) else 'stock (no QMK)'}")
    if args.dry_run:
        return 0

    if backend is None:
        backend = get_backend(args.backend)
    if args.preflight:
        return run_preflight(backend, data, args)
    if backend.strict and args.allow_crc_mismatch:
        raise SystemExit(f"--allow-crc-mismatch is not available with the {backend.name} backend")

    usb_devices = backend.usb_devices()
    if len(usb_devices) != 1:
        raise SystemExit(
            f"expected exactly one HHKB connected, found {len(usb_devices)}. "
            "Disconnect the other keyboards (or connect the one to flash) and run --list."
        )

    nodes = backend.nodes()
    if args.device is None:
        targets = [node for node in nodes if node.is_flash_target]
        if len(targets) != 1:
            raise SystemExit("specify --device; use --list to find the FLASH TARGET")
        node = targets[0]
    else:
        node = next((candidate for candidate in nodes if candidate.path == args.device), None)
        if node is None:
            noun = "hidraw node" if backend.name == "hidraw" else "HID interface"
            raise SystemExit(f"{args.device} is not an HHKB {noun}; use --list")
    if not node.is_flash_target:
        detail = f"descriptor {node.descriptor.hex(' ')}" if backend.name == "hidraw" else backend.describe_node(node)
        raise SystemExit(
            f"{node.path} is not the flash target interface ({detail}); "
            "use the FLASH TARGET shown by --list"
        )
    if args.resume and node.is_qmk:
        raise SystemExit(
            "--resume is only for a keyboard already in the PFU update mode; "
            "this one is running QMK, so run without --resume"
        )
    if not backend.can_access(node):
        raise SystemExit(f"no read/write permission for {node.path}; set up the udev rule (docs/setup.md)")

    if backend.strict:
        # The same checks as --preflight, enforced.
        print(f"safety checks ({backend.name} backend):")
        checks = file_checks(data, args.stock_hfb)
        checks += device_checks(backend, node.path, args.resume)[0]
        checks.append(rehearsal_check(backend, data))
        other = other_program_check()
        if other is not None:
            checks.append(other)
        if not print_checks(checks):
            raise SystemExit("safety checks failed. Nothing was written.")

    keep_awake()

    device = node.path
    hint = backend.device_hint
    print(f"device={device}")

    trace = args.trace_log.open("a") if args.trace_log is not None else None
    updater = None
    in_update_mode = args.resume
    try:
        try:
            if not args.resume:
                updater = HHKBUpdater(backend, node, trace=trace)
                # Going from QMK back to the stock firmware: the VIA build keeps its
                # settings in the stock keymap table B, which the stock firmware
                # would read as its keymap. Ask QMK to clear it first (F0).
                if node.is_qmk and not hfb_is_qmk(data):
                    print("stock HFB on a QMK keyboard: clearing the stock keymap window (F0)")
                    if not updater.stock_revert_mode_change():
                        if updater.is_via_build():
                            raise SystemExit(
                                "this QMK VIA build cannot clear the stock keymap window (no F0); "
                                "the stock firmware would read its VIA data as the keymap. "
                                "Flash a newer QMK build first, or enter the update mode with "
                                "bootmagic on a build that clears it."
                            )
                        print("F0 not supported (non-VIA QMK build, window unused); using E0")
                        updater.firmup_mode_change()
                else:
                    updater.firmup_mode_change()
                in_update_mode = True
                updater.close()
                updater = None
                for count in range(10, 0, -1):
                    print(f"waiting for firmware-update mode... {count}s")
                    time.sleep(1.0)
                # Only the update-mode vendor interface (interface 2, 06 00 ff) is used. A
                # partly failed enumeration (-71) can leave other interfaces, possibly
                # under the old path: never fall back to them.
                update_node = find_update_mode_target(backend)
                if update_node is None:
                    update_node = wait_for_update_mode_replug(backend, args.replug_timeout)
                    if update_node is None:
                        raise SystemExit(
                            "update-mode interface did not appear; replug the keyboard, find the FLASH TARGET "
                            f"with --list, then rerun: python3 tools/flash.py --resume --device {hint} {args.hfb}"
                        )
                if update_node.path != device:
                    print(f"device changed after entering update mode: {update_node.path}")
                node = update_node
                device = node.path
            updater = HHKBUpdater(backend, node, trace=trace)
            updater.firmup_start(len(data), data[:2])
            updater.firmup_send(data)
            updater.firmup_end()
        except (OSError, TimeoutError, RuntimeError) as exc:
            if not in_update_mode:
                raise SystemExit(
                    f"mode change failed: {exc}. Nothing was written. Check --list: if it shows "
                    "'HHKB-Hybrid' and keys do nothing, the keyboard is already in the update mode, so "
                    "rerun with --resume; otherwise retry."
                )
            if args.resume:
                raise SystemExit(
                    f"transfer failed: {exc}\n"
                    "If keys still work, the keyboard is running the stock firmware, not the update mode: "
                    "rerun without --resume. If keys do nothing, replug the USB cable if needed, find the "
                    "FLASH TARGET with --list, then rerun:\n"
                    f"  python3 tools/flash.py --resume --device {hint} {args.hfb}"
                )
            raise SystemExit(
                f"transfer failed: {exc}\n"
                "The keyboard stays in the PFU update mode (keys do nothing). Replug the USB cable if needed, "
                "find the FLASH TARGET with --list, then rerun:\n"
                f"  python3 tools/flash.py --resume --device {hint} {args.hfb}"
            )
        finally:
            if updater is not None:
                updater.close()
    finally:
        if trace is not None:
            trace.close()
    print("done")

    if backend.strict and sha256_hex(data) == STOCK_HFB_SHA256:
        record = load_rehearsal_record()
        if not (rehearsal_matches(record, backend) and record.get("confirmed_at")):
            REHEARSAL_RECORD.parent.mkdir(exist_ok=True)
            REHEARSAL_RECORD.write_text(
                json.dumps(
                    {
                        "backend": backend.name,
                        "platform": sys.platform,
                        "stock_sha256": STOCK_HFB_SHA256,
                        "flashed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "confirmed_at": None,
                    },
                    indent=2,
                )
                + "\n"
            )
            print(
                "restore rehearsal: the stock HFB was written. Wait for the restart, check that keys type, "
                "then run: python3 tools/flash.py --confirm-restore"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
