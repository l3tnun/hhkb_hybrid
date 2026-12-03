# 書き込み手順（HID 経由）

純正の更新と同じ HID 更新経路（E0/E1/E2/E3）で、STM32 のアプリ領域にファームを書き込みます。**分解は不要**です。初めての場合は [quickstart.md](quickstart.md) の流れに沿って進めてください。

## 前提

- [setup.md](setup.md) の準備が済んでいること（Linux なら udev ルール、macOS なら libhidapi。純正 HFB を `local/` に配置）
- macOS の場合は、下の「macOS で書き込む（安全確認と復元リハーサル）」を先に読むこと
- 書き込むキーボード 1 台だけを USB 接続していること
- VIA のページ（ブラウザのタブ）を閉じていること
- キーボードが純正 FW・QMK・更新モードのいずれかで USB に認識されていること（[device-state.md](device-state.md)）

## 1. ビルドと変換

```sh
./tools/build.sh via
python3 tools/qmk_to_hfb.py qmk_firmware/.build/hhkb_hybrid_via.bin local/HHKB800_FW_A048.hfb local/hhkb_hybrid_via.hfb
```

- default 版は `via` を `default` に読み替えます。詳細は [build.md](build.md)。
- `template: HHKB800_FW_A048.hfb (A0.48) (sha256 ok)` と `stored_crc=0x.... match=True` が出ることを確認します。
- `match=True` は、変換したファイルのファイル CRC が正しく設定されたことを示すだけです（ビルドの再現性の確認ではありません。[build.md](build.md) の「再現性」を参照）。

## 2. 書き込み先の確認

```sh
python3 tools/flash.py --list
```

`FLASH TARGET` の行の `/dev/hidrawN` を使います。見方と、純正 FW と更新モードの見分け方は [device-state.md](device-state.md)。

| 状態 | 書き込み先 | レポートディスクリプタの先頭 |
|---|---|---|
| 純正 FW / 更新モード | `input2`（ベンダー定義 raw HID、64 バイトレポート） | `06 00 ff` |
| QMK | `input1`（QMK の Raw HID、32 バイトレポート） | `06 60 ff` |

## 3. 書き込み

```sh
# 純正 FW または QMK が動いている場合
python3 tools/flash.py --device /dev/hidrawN local/hhkb_hybrid_via.hfb

# すでに更新モードに入っている場合（キー入力が効かない HHKB-Hybrid）
python3 tools/flash.py --resume --device /dev/hidrawN local/hhkb_hybrid_via.hfb
```

`flash.py` の動き：

1. HFB のファイル CRC を検査します（不一致なら中止）。
2. HHKB が 1 台だけ接続されていること、`--device` が書き込み先インターフェースであることを検査します。
3. （`--resume` でなければ）更新モードへの移行コマンドを送ります。
   - 純正 FW・QMK へは `AA AA E0`。QMK の VIA 対応版の設定は残ります。
   - **動作中の QMK に純正 HFB を書き込む場合は `AA AA F0`。** VIA 対応版は、設定を保存している純正キーマップ領域をゼロに戻してから更新モードに入ります（[restore-stock.md](restore-stock.md)）。
4. 10 秒待ち、再認識された更新モードの書き込み先（`input2`、`06 00 ff`）を自動で選び直します。見つからなければ、他のインターフェースは使わず、USB の抜き差しを案内して待ちます。
5. E1（開始）→ E2（57 バイトずつ 4,960 パケット）→ E3（終了）を送り、`done` で完了です。

正常時の出力例と所要時間（約 3 分）は [quickstart.md](quickstart.md#正常時の出力qmk-から-qmk-へ書き込む例) を参照してください。

## オプション

| オプション | 用途 |
|---|---|
| `--list` | 接続中の HHKB の状態と書き込み先を表示する（HFB の指定は不要。キーボードには何も送らない） |
| `--device /dev/hidrawN` | 書き込み先。省略すると、書き込み先がちょうど 1 つのときだけ自動で選ぶ（省略できますが、`--list` で確認して明示することをおすすめします） |
| `--dry-run` | HFB の CRC、種類（`hfb_kind=QMK` / `hfb_kind=stock (no QMK)`）、パケット数を表示して終了する（キーボードには触れない） |
| `--resume` | すでに更新モードのときに使う。移行コマンドを送らず E1 から始める（QMK が動いていると中止） |
| `--trace-log <ファイル>` | 送受信の記録を JSON Lines で追記する（例：`--trace-log local/flash_$(date +%Y%m%d_%H%M).jsonl`） |
| `--replug-timeout <秒>` | 更新モードの書き込み先が現れないときに、USB の抜き差しを待つ時間（既定 180） |
| `--preflight` | 指定した HFB を書き込む前の安全確認をすべて行い、**書き込まずに**終了する。QMK が動いているときだけ、VIA のバージョン問い合わせ（`0x01`、読み出しのみ）を 1 回送る |
| `--confirm-restore` | 復元リハーサルで純正 HFB を書き込んだ後、キー入力できることを人が確認して記録する（端末での対話が必要） |
| `--stock-hfb <ファイル>` | 安全確認で復元イメージとして使う純正 HFB（既定 `local/HHKB800_FW_A048.hfb`） |
| `--backend hidraw\|hidapi` | HID へのアクセス方法。既定は Linux が `hidraw`、macOS が `hidapi`。Linux で `--backend hidapi` を指定すると、macOS と同じコード経路（安全確認を含む）で動く |
| `--allow-crc-mismatch` | 診断用。**通常の書き込みでは使わないでください**（`hidapi` では使えません） |

## macOS で書き込む（安全確認と復元リハーサル）

macOS では libhidapi 経由で同じ更新コマンド（E0〜E3）を送ります。この経路は Apple シリコンの Mac 1 台で実機確認しただけ（下の「実機で確認した範囲」）なので、`flash.py` は次の安全確認を強制し、1 つでも通らなければ何も送らずに中止します（Linux で `--backend hidapi` を指定したときも同じ）。Linux の `hidraw` 経路の動作は変わりません。

### バックアップについて

**キーボードのフラッシュを USB 経由で読み出してバックアップすることはできません。** HID の更新プロトコルに読み出しコマンドは見つかっておらず（ブートローダが受け付ける未解析のコマンドを実機で試すことはしません）、全体を読み出せるのは分解が必要な DFU だけです。その代わりに次のことを利用します。

- 書き換えるのは STM32 のアプリ領域と Bluetooth（nRF）ファームだけで、どちらも公式の純正 HFB（A0.48）に入っています。sha256 を照合した純正 HFB が**復元イメージ**です。
- PFU ブートローダと、EEPROM にある個体ごとの補正値は書き換えません。
- 復元イメージから実際に戻せることは、**その Mac から純正 HFB を書き込んで確かめます（復元リハーサル）**。これが済むまで QMK は書き込めません。

### 手順

```sh
# 1. 書き込まずに安全確認（何度実行してもよい）
python3 tools/flash.py --preflight local/HHKB800_FW_A048.hfb

# 2. 復元リハーサル：純正 HFB をこの Mac から書き込む（約 3 分）
python3 tools/flash.py --list
python3 tools/flash.py --device '<FLASH TARGET>' local/HHKB800_FW_A048.hfb

# 3. 再起動を待ち、キーが刻印どおりに入力できることを確かめてから記録する
python3 tools/flash.py --confirm-restore

# 4. QMK の安全確認と書き込み
python3 tools/flash.py --preflight local/hhkb_hybrid_via.hfb
python3 tools/flash.py --device '<FLASH TARGET>' local/hhkb_hybrid_via.hfb
```

- `<FLASH TARGET>` は `--list` の `FLASH TARGET` の行の先頭にあるパスです（macOS では `DevSrvsID:...` のような文字列。再接続のたびに変わります）。
- 手順 2 は、純正 FW が動いているキーボードにそのまま行えます（純正から純正への書き込み）。QMK が動いている場合も同じコマンドで純正に戻ります。更新モードなら `--resume` を付けます。
- リハーサルで確かめられるのは「更新モードへの移行（E0）と転送（E1〜E3）がこの Mac からできること」です。QMK を書き込んだ後に純正へ戻すときは、QMK の Raw HID へ `F0` / `E0` を送ります。そこで失敗しても、bootmagic（Esc を押しながら USB 接続）で更新モードに入れば、`--resume` で戻せます（[restore-stock.md](restore-stock.md) の手順 B）。
- 書き込みの間、`flash.py` は `caffeinate` を起動して Mac のスリープを防ぎます。ふたを閉じることによるスリープは防げないので、ふたは開けたままにします（外部ディスプレイと電源をつないだクラムシェルモードでは、どちらも抜かないでください）。
- QMK を初めて書き込んだ直後は、macOS の「アクセサリの接続を許可しますか？」に答えるまでキーボードが認識されません（[setup.md](setup.md) の「macOS の場合」）。
- 確認の記録は `local/restore_rehearsal.json` に保存されます（Mac ごと。リポジトリには含まれません）。

### 確認する内容

| 確認 | 内容 |
|---|---|
| 復元イメージ | `local/HHKB800_FW_A048.hfb` があり、sha256 が公式の A0.48 と一致する |
| 書き込む HFB | 純正なら sha256 が公式と一致する。QMK なら、アプリ領域より後ろ（nRF ファームとフッタ）が公式の HFB と同一である（出どころ不明の HFB を弾く） |
| ベクタテーブル | アプリの初期スタックが RAM 内、リセットベクタがアプリ領域（`0x08010000`〜）内にある。ブートローダの CRC は通るのに起動できないファームは DFU でしか直せないため |
| 接続 | USB の HHKB がちょうど 1 台。書き込み先のインターフェースが 1 つに決まる |
| Bluetooth | このキーボードが Bluetooth の HID としてこの PC に見えていない（見えていたらペアリングを削除する。接続していないペアリングは検出できないので、Bluetooth の設定も確認する） |
| ほかのソフト（macOS のみ） | 書き込み先のインターフェースを、macOS 自身以外のソフトが開いていない（`python3 tools/hid_clients.py` で、開いているソフトと止め方を表示できる） |
| 復元リハーサル | QMK を書き込むときだけ必要。純正 HFB をこの PC から書き込み、`--confirm-restore` で確認済みであること |

### 実機で確認した範囲

Apple シリコンの Mac 1 台（macOS 27、hidapi 0.16.0）と、純正 A0.48 の Type-S（`PD-KB800WNS`）1 台で、次のことを確認しています。

- `--list`、`--preflight`、`tools/hid_clients.py` の表示
- 純正 → 純正（復元リハーサル）、純正 → QMK（VIA 版）、QMK（VIA 版）→ 純正（`F0`）。どれも USB の抜き差しなしで約 3 分で完了
- 更新モードへ移行した後、同じプロセスが新しいパスのインターフェースを見つけ直せること

次のことは macOS では未確認です。

- `--resume`（更新モードからの書き込み直し）と、bootmagic で入った更新モードからの書き込み
- 転送の途中で失敗した後の再開、USB の認識に失敗して抜き差しが必要になった場合
- Intel の Mac、ほかの版の macOS・libhidapi、USB ハブ経由の接続

### macOS で止まったとき

- 進行状況（`sent N/4960`）の表示が 1 分ほど止まったままのときは、USB ケーブルを抜きます。libhidapi の書き込みにはタイムアウトがなく、Ctrl+C が効かないことがあります。抜くと `transfer failed` と表示されて終了するので、挿し直して次の項目へ進みます。

- 途中で止まっても、キーボードは更新モードのまま待機します。`--list` で `FLASH TARGET` を確認し、`--resume` でやり直します。
- Mac からの転送がどうしても通らない場合は、**Linux の PC で `--resume` して書き込めます**（実機で確認済みの経路）。最初の数回は Linux の PC を用意しておくと安心です。
- 先に Linux で `python3 tools/flash.py --backend hidapi --preflight <HFB>` を実行すると、macOS と同じコード経路を Linux 上で試せます。

## 4. 書き込み後の確認

- `python3 tools/flash.py --list` で、QMK なら `product='HHKB Hybrid QMK' bcdDevice=0020`、純正 FW なら `product='HHKB-Hybrid' bcdDevice=0001` と表示されること
- USB でキー入力できること、USB を抜いて Bluetooth で入力できること
- VIA 対応版なら、[via.md](via.md) の読み出しで `protocol 0x000d` と表示されること（VIA に接続できること）

## 途中で止まった場合

- 更新モードに入った後に止まっても、キーボードは更新モードのまま待機しています。**`--resume` で何度でもやり直せます。**
- 更新モードへの再接続時に USB の認識が失敗することがあります（カーネルログに `error -71`）。このとき `flash.py` は `unplug and replug the USB cable` と表示して待つので、**USB ケーブルを抜き差し**してください。認識されれば自動で書き込みを続けます。
- エラーメッセージ別の対処は [troubleshooting.md](troubleshooting.md) にまとめています。

## 注意

- 書き込むのは STM32 のアプリ領域（`0x08010000`〜、64 KiB）と、純正の更新処理も書き込む EEPROM のアドレスだけです。PFU ブートローダは変更しません。
- HFB には純正の Bluetooth（nRF）ファームも含まれ、書き込みのたびに一緒に送られます。
- 書き込みの仕組み（HFB 形式、E0〜E3、F0）は [reverse-engineering/implementation.md](reverse-engineering/implementation.md)。
- USB に `04fe:0021` がまったく表示されなくなった場合の最終手段は DFU（分解が必要）です（[recovery.md](recovery.md)）。その前に [troubleshooting.md](troubleshooting.md) のチェックを試してください。
