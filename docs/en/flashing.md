# Flashing procedure (over HID)

> English translation of [../flashing.md](../flashing.md). If the two differ, the Japanese version is authoritative.

This flashes firmware to the STM32 application area over the same HID update path (E0/E1/E2/E3) as a stock update. **No disassembly is needed.** If this is your first time, follow the flow in [quickstart.md](quickstart.md).

## Prerequisites

- The preparation in [setup.md](setup.md) is done (the udev rule on Linux, libhidapi on macOS; stock HFB placed in `local/`)
- On macOS, read "Flashing from macOS (safety checks and the restore rehearsal)" below first
- Only the one keyboard you are flashing is connected by USB
- The VIA page (browser tab) is closed
- The keyboard is recognized on USB in one of these states: stock firmware, QMK, or update mode ([device-state.md](device-state.md))

## 1. Build and convert

```sh
./tools/build.sh via
python3 tools/qmk_to_hfb.py qmk_firmware/.build/hhkb_hybrid_via.bin local/HHKB800_FW_A048.hfb local/hhkb_hybrid_via.hfb
```

- For the default version, read `via` as `default`. Details are in [build.md](build.md).
- Check that `template: HHKB800_FW_A048.hfb (A0.48) (sha256 ok)` and `stored_crc=0x.... match=True` appear.
- `match=True` only shows that the file CRC of the converted file was set correctly (it does not confirm the reproducibility of the build. See "Reproducibility" in [build.md](build.md)).

## 2. Check the flash target

```sh
python3 tools/flash.py --list
```

Use the `/dev/hidrawN` on the `FLASH TARGET` line. How to read the output, and how to tell the stock firmware and the update mode apart, are in [device-state.md](device-state.md).

| State | Flash target | Start of the report descriptor |
|---|---|---|
| Stock firmware / update mode | `input2` (vendor-defined raw HID, 64-byte reports) | `06 00 ff` |
| QMK | `input1` (QMK's Raw HID, 32-byte reports) | `06 60 ff` |

## 3. Flash

```sh
# When the stock firmware or QMK is running
python3 tools/flash.py --device /dev/hidrawN local/hhkb_hybrid_via.hfb

# When it is already in the update mode (an HHKB-Hybrid whose keys do nothing)
python3 tools/flash.py --resume --device /dev/hidrawN local/hhkb_hybrid_via.hfb
```

What `flash.py` does:

1. It checks the HFB's file CRC (aborts on a mismatch).
2. It checks that exactly one HHKB is connected and that `--device` is the flash-target interface.
3. (Unless `--resume` is given) it sends the command to switch to the update mode.
   - To the stock firmware and to QMK it sends `AA AA E0`. The settings of the QMK VIA version remain.
   - **When flashing the stock HFB to a running QMK it sends `AA AA F0`.** The VIA version resets the stock keymap area, where it saves its settings, to zero before entering the update mode ([restore-stock.md](restore-stock.md)).
4. It waits 10 seconds and automatically re-selects the re-enumerated update-mode flash target (`input2`, `06 00 ff`). If it is not found, it does not use any other interface; it tells you to unplug and replug USB and waits.
5. It sends E1 (start) → E2 (4,960 packets of 57 bytes each) → E3 (end), and finishes with `done`.

See [quickstart.md](quickstart.md#output-in-the-normal-case-example-of-flashing-from-qmk-to-qmk) for an example of the output in the normal case and the time it takes (about 3 minutes).

## Options

| Option | Use |
|---|---|
| `--list` | Display the state and flash target of the connected HHKB (no HFB needs to be given. Nothing is sent to the keyboard) |
| `--device /dev/hidrawN` | The flash target. If omitted, it is chosen automatically only when there is exactly one flash target (it can be omitted, but checking with `--list` and giving it explicitly is recommended) |
| `--dry-run` | Display the HFB's CRC, kind (`hfb_kind=QMK` / `hfb_kind=stock (no QMK)`) and packet count, then exit (does not touch the keyboard) |
| `--resume` | Use when already in the update mode. Starts from E1 without sending the switch command (aborts if QMK is running) |
| `--trace-log <file>` | Append a record of what is sent and received as JSON Lines (e.g. `--trace-log local/flash_$(date +%Y%m%d_%H%M).jsonl`) |
| `--replug-timeout <seconds>` | How long to wait for USB to be unplugged and replugged when the update-mode flash target does not appear (default 180) |
| `--preflight` | Run every safety check for writing the given HFB and exit **without writing**. Only when QMK is running, it sends the VIA version query (`0x01`, read only) once |
| `--confirm-restore` | After flashing the stock HFB as the restore rehearsal, a person confirms that keys type and it is recorded (needs an interactive terminal) |
| `--stock-hfb <file>` | The stock HFB the safety checks use as the restore image (default `local/HHKB800_FW_A048.hfb`) |
| `--backend hidraw\|hidapi` | How HID is accessed. The default is `hidraw` on Linux and `hidapi` on macOS. With `--backend hidapi` on Linux, the same code path as on macOS (including the safety checks) is used |
| `--allow-crc-mismatch` | For diagnostics. **Do not use it for normal flashing** (not available with `hidapi`) |

## Flashing from macOS (safety checks and the restore rehearsal)

On macOS the same update commands (E0–E3) are sent through libhidapi. This path has been verified on hardware with only one Apple silicon Mac ("What has been verified on hardware" below), so `flash.py` enforces the following safety checks and aborts without sending anything if any of them fails (the same applies with `--backend hidapi` on Linux). The behavior of the Linux `hidraw` path is unchanged.

### About a backup

**The keyboard's flash cannot be read out over USB to make a backup.** No read command has been found in the HID update protocol (unanalysed commands that the bootloader accepts are not tried on hardware), and only DFU, which requires disassembly, can read the whole flash. The following is used instead.

- Only the STM32 application area and the Bluetooth (nRF) firmware are rewritten, and both are contained in the official stock HFB (A0.48). The stock HFB, checked by sha256, is the **restore image**.
- The PFU bootloader and the per-unit calibration values in the EEPROM are not rewritten.
- That the keyboard can really be brought back from the restore image is checked by **flashing the stock HFB from that Mac (the restore rehearsal)**. QMK cannot be written until this is done.

### Procedure

```sh
# 1. Safety checks without writing (can be run any number of times)
python3 tools/flash.py --preflight local/HHKB800_FW_A048.hfb

# 2. Restore rehearsal: flash the stock HFB from this Mac (about 3 minutes)
python3 tools/flash.py --list
python3 tools/flash.py --device '<FLASH TARGET>' local/HHKB800_FW_A048.hfb

# 3. Wait for the restart, check that keys type what their legends say, then record it
python3 tools/flash.py --confirm-restore

# 4. Safety checks for QMK, then flash
python3 tools/flash.py --preflight local/hhkb_hybrid_via.hfb
python3 tools/flash.py --device '<FLASH TARGET>' local/hhkb_hybrid_via.hfb
```

- `<FLASH TARGET>` is the path at the start of the `FLASH TARGET` line of `--list` (on macOS a string like `DevSrvsID:...`; it changes on every reconnect).
- Step 2 can be done as is on a keyboard running the stock firmware (stock to stock). If QMK is running, the same command returns it to stock. In the update mode, add `--resume`.
- What the rehearsal confirms is that the switch to the update mode (E0) and the transfer (E1–E3) work from this Mac. When you go back to stock after flashing QMK, `F0` / `E0` is sent to QMK's Raw HID. Even if that fails, entering the update mode with bootmagic (connect USB while holding Esc) lets you go back with `--resume` (Procedure B in [restore-stock.md](restore-stock.md)).
- While it writes, `flash.py` runs `caffeinate` to keep the Mac from sleeping. It cannot prevent the sleep caused by closing the lid, so keep the lid open (in clamshell mode with an external display and power connected, do not unplug either of them).
- Right after QMK is flashed for the first time, the keyboard is not recognized until you answer the macOS "Allow accessory to connect?" dialog ("On macOS" in [setup.md](setup.md)).
- The record of the confirmation is saved in `local/restore_rehearsal.json` (per Mac; not part of the repository).

### What is checked

| Check | Details |
|---|---|
| Restore image | `local/HHKB800_FW_A048.hfb` exists and its sha256 matches the official A0.48 |
| HFB to write | For stock, the sha256 matches the official file. For QMK, everything after the application area (the nRF firmware and the footer) is identical to the official HFB (rejects an HFB of unknown origin) |
| Vector table | The application's initial stack is in RAM and its reset vector is in the application area (from `0x08010000`). A firmware that passes the bootloader's CRC but cannot start can only be fixed with DFU |
| Connection | Exactly one HHKB on USB, and exactly one flash-target interface |
| Bluetooth | This keyboard is not visible to this computer as a Bluetooth HID device (if it is, remove the pairing. A pairing that is not connected cannot be detected, so check the Bluetooth settings too) |
| Other programs (macOS only) | No program other than macOS itself has the flash-target interface open (`python3 tools/hid_clients.py` shows the programs that have it open and how to stop them) |
| Restore rehearsal | Needed only for writing QMK. The stock HFB has been flashed from this computer and confirmed with `--confirm-restore` |

### What has been verified on hardware

The following has been verified with one Apple silicon Mac (macOS 27, hidapi 0.16.0) and one Type-S unit (`PD-KB800WNS`) on stock A0.48.

- The output of `--list`, `--preflight` and `tools/hid_clients.py`
- Stock → stock (the restore rehearsal), stock → QMK (VIA version) and QMK (VIA version) → stock (`F0`). Each finished in about 3 minutes without unplugging USB
- After the switch to the update mode, the same process finds the interface again under its new path

The following is unverified on macOS.

- `--resume` (flashing again from the update mode), and flashing from the update mode entered with bootmagic
- Resuming after a transfer failed partway, and the case where USB enumeration fails and a replug is needed
- Intel Macs, other versions of macOS and libhidapi, and a connection through a USB hub

### If it stops on macOS

- If the progress output (`sent N/4960`) stays stopped for about a minute, unplug the USB cable. A libhidapi write has no timeout, and Ctrl+C may not work. Unplugging makes it exit with `transfer failed`; plug it back in and go on to the next item.

- Even if it stops partway, the keyboard stays waiting in the update mode. Check the `FLASH TARGET` with `--list` and redo it with `--resume`.
- If the transfer from the Mac does not get through at all, **you can flash with `--resume` from a Linux PC** (the path verified on hardware). Having a Linux PC at hand for the first few times is reassuring.
- Running `python3 tools/flash.py --backend hidapi --preflight <HFB>` on Linux first lets you try the same code path as on macOS.

## 4. Verify after flashing

- `python3 tools/flash.py --list` displays `product='HHKB Hybrid QMK' bcdDevice=0020` for QMK, or `product='HHKB-Hybrid' bcdDevice=0001` for the stock firmware
- Keys work over USB, and you can type over Bluetooth with USB unplugged
- For the VIA version, the read-out in [via.md](via.md) displays `protocol 0x000d` (and you can connect to VIA)

## If it stops partway

- Even if it stops after entering the update mode, the keyboard stays waiting in the update mode. **You can redo it with `--resume` as many times as needed.**
- USB enumeration sometimes fails when reconnecting into the update mode (`error -71` in the kernel log). In this case `flash.py` displays `unplug and replug the USB cable` and waits, so **unplug and replug the USB cable**. Once it is recognized, flashing continues automatically.
- What to do for each error message is collected in [troubleshooting.md](troubleshooting.md).

## Notes

- Only the STM32 application area (from `0x08010000`, 64 KiB) and the EEPROM addresses that the stock update process also writes are written. The PFU bootloader is not modified.
- The HFB also contains the stock Bluetooth (nRF) firmware, which is sent along with it on every flash.
- How flashing works (the HFB format, E0–E3, F0) is in [reverse-engineering/implementation.md](reverse-engineering/implementation.md).
- If `04fe:0021` no longer appears on USB at all, the last resort is DFU (requires disassembly) ([recovery.md](recovery.md)). Before that, try the checks in [troubleshooting.md](troubleshooting.md).
