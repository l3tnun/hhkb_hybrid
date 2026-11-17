#!/usr/bin/env python3
"""Generate the VIA (v3) definition for the via keymap from keyboard.json.

The key layout (KLE rows) comes from keyboards/hhkb_hybrid/keyboard.json; the
custom keycodes and the "JIS" settings menu mirror keyboards/hhkb_hybrid/
hhkb_hybrid.h and hhkb_hybrid.c. Load the output in usevia.app (Settings ->
Show Design tab -> Design -> Load draft definition).

Without options this writes one definition per label language:
via/hhkb_hybrid.json (Japanese) and via/hhkb_hybrid.en.json (English). They
differ only in the labels.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEYBOARD_JSON = ROOT / "keyboards" / "hhkb_hybrid" / "keyboard.json"
OUTPUTS = {"ja": ROOT / "via" / "hhkb_hybrid.json", "en": ROOT / "via" / "hhkb_hybrid.en.json"}


class T:
    """A label in each language of OUTPUTS."""

    def __init__(self, ja: str, en: str):
        self.text = {"ja": ja, "en": en}


def localize(node, lang: str):
    if isinstance(node, T):
        return node.text[lang]
    if isinstance(node, dict):
        return {k: localize(v, lang) for k, v in node.items()}
    if isinstance(node, list):
        return [localize(v, lang) for v in node]
    return node


# Array position n is QK_KB_n: keep in sync with enum hhkb_keycodes (append only).
CUSTOM_KEYCODES = [
    {"name": "JIS_TOG", "title": T("JIS/US 補正の ON/OFF", "Toggle the JIS/US correction"), "shortName": "JIS"},
    {"name": "BT_SLOT1", "title": T("Bluetooth スロット 1 に切替（ペアリング中は登録）", "Switch to Bluetooth slot 1 (registers it while pairing)"), "shortName": "BT1"},
    {"name": "BT_SLOT2", "title": T("Bluetooth スロット 2 に切替（ペアリング中は登録）", "Switch to Bluetooth slot 2 (registers it while pairing)"), "shortName": "BT2"},
    {"name": "BT_SLOT3", "title": T("Bluetooth スロット 3 に切替（ペアリング中は登録）", "Switch to Bluetooth slot 3 (registers it while pairing)"), "shortName": "BT3"},
    {"name": "BT_SLOT4", "title": T("Bluetooth スロット 4 に切替（ペアリング中は登録）", "Switch to Bluetooth slot 4 (registers it while pairing)"), "shortName": "BT4"},
    {"name": "BT_PAIR", "title": T("Bluetooth ペアリング開始", "Start Bluetooth pairing"), "shortName": "Pair"},
    {"name": "BT_CANCEL", "title": T("Bluetooth ペアリング取消", "Cancel Bluetooth pairing"), "shortName": "PCan"},
    {"name": "OUT_AUTO", "title": T("出力を自動（USB 優先）に戻す", "Return the output to automatic (USB first)"), "shortName": "USB"},
    {"name": "BT_DEL1", "title": T("Bluetooth スロット 1 の登録削除（ペアリングモード中のみ）", "Delete the registration of Bluetooth slot 1 (only in pairing mode)"), "shortName": "BDel1"},
    {"name": "BT_DEL2", "title": T("Bluetooth スロット 2 の登録削除（ペアリングモード中のみ）", "Delete the registration of Bluetooth slot 2 (only in pairing mode)"), "shortName": "BDel2"},
    {"name": "BT_DEL3", "title": T("Bluetooth スロット 3 の登録削除（ペアリングモード中のみ）", "Delete the registration of Bluetooth slot 3 (only in pairing mode)"), "shortName": "BDel3"},
    {"name": "BT_DEL4", "title": T("Bluetooth スロット 4 の登録削除（ペアリングモード中のみ）", "Delete the registration of Bluetooth slot 4 (only in pairing mode)"), "shortName": "BDel4"},
]

# Channel 0 value ids: keep in sync with enum hhkb_via_value_id (hhkb_hybrid.c).
# Auto-sleep values are minutes (the firmware maps them to its stored code).
# Never use 0 as a dropdown value: usevia.app turns an option value of 0 into
# the option's index ("value || idx"), so it would send a different value.
MENUS = [
    {
        "label": "HHKB",
        "content": [
            {
                "label": T("JIS/US 補正", "JIS/US correction"),
                "content": [
                    {
                        "label": T("JIS/US 補正（JIS 配列の OS で US 刻印どおりに入力）。キー操作で切り替えた状態は、ページを再読み込みすると表示に反映されます", "JIS/US correction (type what the US legends show on an OS set to the JIS layout). A change made with the key combination shows here after you reload the page"),
                        "type": "toggle",
                        "content": ["id_hhkb_jis_mode", 0, 1],
                    },
                    {
                        "label": T("Ctrl+Alt+Shift+J で補正を切替", "Toggle the correction with Ctrl+Alt+Shift+J"),
                        "type": "toggle",
                        "content": ["id_hhkb_jis_combo", 0, 2],
                    },
                ],
            },
            {
                "label": T("自動スリープ", "Auto-sleep"),
                "content": [
                    {
                        "label": T("無操作で自動スリープするまでの時間（電池駆動時のみ。DIP SW6 が ON なら無効）", "Idle time before auto-sleep (on battery power only; disabled when DIP SW6 is ON)"),
                        "type": "dropdown",
                        "options": [[T("1 分", "1 min"), 1], [T("5 分", "5 min"), 5], [T("10 分", "10 min"), 10], [T("30 分（既定）", "30 min (default)"), 30], [T("60 分", "60 min"), 60]],
                        "content": ["id_hhkb_autosleep", 0, 3],
                    },
                ],
            },
            {
                "label": T("Bluetooth キー操作", "Bluetooth key operations"),
                "content": [
                    {
                        "label": T("純正互換のキー操作（Fn+Ctrl+1〜4 / Fn+Ctrl+0 / Fn+Q / Fn+X / Fn+Q の後 Fn+Ctrl+Del+数字）。OFF にすると VIA で割り当てた BT キーだけで操作します", "Stock-compatible key operations (Fn+Ctrl+1-4 / Fn+Ctrl+0 / Fn+Q / Fn+X / Fn+Ctrl+Del+number after Fn+Q). When OFF, only the BT keys assigned in VIA are used"),
                        "type": "toggle",
                        "content": ["id_hhkb_stock_combos", 0, 4],
                    },
                ],
            },
            {
                "label": T("設定の初期化", "Reset settings"),
                "content": [
                    {
                        "label": T("キーマップ・マクロ・この画面の設定を初期状態に戻す（JIS/US 補正の ON/OFF は保持）。キーボードが再起動するので、ページを再読み込みして再接続してください", "Return the keymap, macros and the settings on this screen to the initial state (the JIS/US correction ON/OFF is kept). The keyboard restarts, so reload the page and connect again"),
                        "type": "button",
                        "content": ["id_hhkb_reset", 0, 5],
                    },
                ],
            },
        ],
    }
]


def kle_rows(layout: list[dict]) -> list[list]:
    rows: dict[float, list[dict]] = {}
    for key in layout:
        rows.setdefault(key["y"], []).append(key)

    result = []
    for y in sorted(rows):
        row: list = []
        x = 0.0
        for key in sorted(rows[y], key=lambda k: k["x"]):
            props = {}
            if key["x"] != x:
                props["x"] = key["x"] - x
            width = key.get("w", 1)
            if width != 1:
                props["w"] = width
            if props:
                row.append(props)
            row.append(f"{key['matrix'][0]},{key['matrix'][1]}")
            x = key["x"] + width
        result.append(row)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate the VIA definition JSON.")
    parser.add_argument("--lang", choices=sorted(OUTPUTS), help="label language (default: write every language)")
    parser.add_argument("-o", "--output", type=Path, help="output file (needs --lang)")
    args = parser.parse_args()
    if args.output and not args.lang:
        parser.error("--output needs --lang")

    kb = json.loads(KEYBOARD_JSON.read_text())
    layout = kb["layouts"]["LAYOUT_60_hhkb"]["layout"]
    rows = max(k["matrix"][0] for k in layout) + 1
    cols = max(k["matrix"][1] for k in layout) + 1

    for lang in [args.lang] if args.lang else OUTPUTS:
        definition = {
            "name": kb["keyboard_name"],
            "vendorId": kb["usb"]["vid"],
            "productId": kb["usb"]["pid"],
            "matrix": {"rows": rows, "cols": cols},
            "layouts": {"keymap": kle_rows(layout)},
            "menus": localize(MENUS, lang),
            "customKeycodes": localize(CUSTOM_KEYCODES, lang),
        }
        output = args.output or OUTPUTS[lang]
        output.parent.mkdir(parents=True, exist_ok=True)
        # ASCII only (non-ASCII as \uXXXX): usevia.app does not decode a loaded
        # definition as UTF-8, so raw Japanese labels showed up garbled.
        output.write_text(json.dumps(definition, ensure_ascii=True, indent=2) + "\n")
        print(f"wrote {output}")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
