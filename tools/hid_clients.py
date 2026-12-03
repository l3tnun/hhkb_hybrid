#!/usr/bin/env python3
"""macOS: show which programs have the HHKB's HID interfaces open, and how to stop them.

libhidapi opens the keyboard without exclusive access, so flash.py cannot notice
another program on the same interface. Every program that has an interface open
receives all of its input reports, and a program that also sends something during
a transfer makes flash.py see an answer it did not expect and abort.

This script only reads the I/O Registry (ioreg). It sends nothing to the keyboard
and stops nothing itself: it prints the commands for you to run.

Exit status: 0 = the flash-target interface is free, 1 = another program has it open.
"""
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

VID = 0x04FE
PID = 0x0021
FLASH_USAGE_PAGES = {0xFF00, 0xFF60}  # stock firmware / update mode, QMK Raw HID
SYSTEM_PREFIXES = ("/System/", "/usr/libexec/", "/usr/sbin/", "/usr/bin/", "/sbin/")
LAUNCHD_DIRS = [
    (Path.home() / "Library/LaunchAgents", False),
    (Path("/Library/LaunchAgents"), False),
    (Path("/Library/LaunchDaemons"), True),
]


@dataclass
class Client:
    pid: int
    short_name: str
    interface: int | None  # None: opened the USB device itself, not a HID interface
    usage_page: int | None
    kind: str  # IOObjectClass of the user client
    exe: str = ""

    @property
    def on_flash_target(self) -> bool:
        return self.usage_page in FLASH_USAGE_PAGES

    @property
    def is_system(self) -> bool:
        return self.exe.startswith(SYSTEM_PREFIXES) or self.kind == "IOHIDEventServiceUserClient"

    @property
    def name(self) -> str:
        return app_name(self.exe) or os.path.basename(self.exe) or self.short_name


def app_name(exe: str) -> str:
    """Name of the outermost .app bundle the executable is in, or ''."""
    for part in Path(exe).parts:
        if part.endswith(".app"):
            return part[:-4]
    return ""


def _walk(entry: dict, interface, usage_page, found: list[Client]) -> None:
    if "bInterfaceNumber" in entry and entry.get("IOObjectClass") == "IOUSBHostInterface":
        interface = entry["bInterfaceNumber"]
    if "PrimaryUsagePage" in entry:
        usage_page = entry["PrimaryUsagePage"]
    creator = entry.get("IOUserClientCreator")
    if isinstance(creator, str) and creator.startswith("pid "):
        head, _, short_name = creator.partition(", ")
        try:
            found.append(Client(int(head[4:]), short_name, interface, usage_page, entry.get("IOObjectClass", "")))
        except ValueError:
            pass
    for child in entry.get("IORegistryEntryChildren", []):
        _walk(child, interface, usage_page, found)


def find_clients() -> tuple[int, list[Client]]:
    """(number of HHKBs on USB, programs that have one of their interfaces open)."""
    raw = subprocess.run(
        ["/usr/sbin/ioreg", "-a", "-r", "-l", "-c", "IOUSBHostDevice"], capture_output=True, check=True
    ).stdout
    devices = plistlib.loads(raw) if raw.strip() else []
    keyboards = [d for d in devices if d.get("idVendor") == VID and d.get("idProduct") == PID]
    found: list[Client] = []
    for keyboard in keyboards:
        _walk(keyboard, None, None, found)
    for client in found:
        result = subprocess.run(["/bin/ps", "-o", "comm=", "-p", str(client.pid)], capture_output=True, text=True)
        client.exe = result.stdout.strip()
    return len(keyboards), found


def blocking_clients() -> list[Client]:
    """Programs other than macOS itself that have the flash-target interface open."""
    return [c for c in find_clients()[1] if c.on_flash_target and not c.is_system]


def launchd_job(exe: str):
    """(plist path, needs sudo) of the launchd job that starts exe, if one is installed."""
    for directory, system in LAUNCHD_DIRS:
        for plist in sorted(directory.glob("*.plist")):
            try:
                job = plistlib.loads(plist.read_bytes())
            except Exception:
                continue
            program = job.get("Program") or (job.get("ProgramArguments") or [""])[0]
            if program and os.path.realpath(program) == os.path.realpath(exe):
                return plist, system
    return None


def stop_commands(client: Client) -> list[str]:
    job = launchd_job(client.exe) if client.exe else None
    if job:
        plist, system = job
        domain = "system" if system else f"gui/{os.getuid()}"
        sudo = "sudo " if system else ""
        return [
            f"{sudo}launchctl bootout {domain} '{plist}'    # stop (launchd would restart it after a plain kill)",
            f"{sudo}launchctl bootstrap {domain} '{plist}'  # start again after flashing",
        ]
    bundle = app_name(client.exe)
    nested = sum(part.endswith(".app") for part in Path(client.exe).parts) > 1
    if bundle and nested:
        # A background service inside an app (for example Karabiner's): quitting the
        # window does not stop it, and whatever started it may restart it after a kill.
        return [f"# background service of {bundle}: use {bundle}'s own Quit (menu bar icon or settings), then run this again"]
    if bundle:
        return [f"osascript -e 'quit app \"{bundle}\"'    # or quit it from its menu; reopen it after flashing"]
    return [f"kill {client.pid}    # if it comes back, quit the program it belongs to"]


def main() -> int:
    if sys.platform != "darwin":
        raise SystemExit("hid_clients.py is for macOS only.")
    count, clients = find_clients()
    if count == 0:
        print(f"no HHKB ({VID:04x}:{PID:04x}) on USB.")
        return 0
    flash_pids = {c.pid for c in clients if c.on_flash_target}
    groups = [
        ("ON THE FLASH-TARGET INTERFACE: stop these before flashing", [c for c in clients if c.on_flash_target and not c.is_system]),
        ("on the keyboard interfaces only: stopping them is recommended", [c for c in clients if c.interface is not None and c.pid not in flash_pids and not c.is_system]),
        ("USB device handle only (no HID interface open): no action needed", [c for c in clients if c.interface is None and not c.is_system]),
        ("macOS itself: leave these alone", [c for c in clients if c.is_system]),
    ]
    printed: set[int] = set()
    for title, members in groups:
        if not members:
            continue
        print(f"{title}:")
        by_pid: dict[int, list[Client]] = {}
        for client in members:
            by_pid.setdefault(client.pid, []).append(client)
        for pid, entries in by_pid.items():
            where = sorted({f"interface {c.interface}" for c in clients if c.pid == pid and c.interface is not None})
            print(f"  {entries[0].name} (pid {pid}){'  ' + ', '.join(where) if where else ''}")
            print(f"    {entries[0].exe or '(process has exited)'}")
            if title.startswith(("ON THE", "on the")) and pid not in printed:
                printed.add(pid)
                for command in stop_commands(entries[0]):
                    print(f"      {command}")
        print()
    blocking = [c for c in clients if c.on_flash_target and not c.is_system]
    if blocking:
        print("result: the flash-target interface is NOT free. Stop the programs above and run this again.")
        return 1
    print("result: OK, no other program has the flash-target interface open.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
