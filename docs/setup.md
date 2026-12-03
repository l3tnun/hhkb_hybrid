# 環境構築

ビルドと書き込みの前に一度だけ行う準備です。終わったら [quickstart.md](quickstart.md) に進んでください。

## 必要なもの

| 項目 | 内容 |
|---|---|
| OS | 書き込みは **Linux**（`/dev/hidraw*` を使います。実機で確認済み）または **macOS**（libhidapi を使います。Apple シリコンの Mac 1 台で実機確認済み。下の「macOS の場合」）。ビルドは Docker が動く環境なら可能と考えられますが、確認しているのは Linux と Apple シリコンの Mac（Docker Desktop）だけです |
| git | submodule（QMK 本体）の取得に使います |
| Docker | ビルドは QMK 公式イメージの中で行います。**`sudo` なしで `docker run` できること**（`docker` グループに入るか、rootless Docker） |
| Python | 3.9 以上。`tools/` のスクリプトは標準ライブラリだけで動きます（追加パッケージ不要） |
| coreutils | `sha256sum` で純正 HFB やビルド結果を照合します（macOS では `shasum -a 256` に読み替えます） |
| ディスク | `qmk_firmware/`（QMK 本体と必要な submodule）約 710 MB、QMK ビルドイメージ約 3.7 GB |
| ネットワーク | 初回のみ：GitHub（submodule）、ghcr.io（ビルドイメージ）、PFU の配布サーバ（純正 HFB） |
| USB ケーブル | キーボードと PC を直接つなげるもの。USB ハブ経由でも書き込めた実績はありますが、問題の切り分けには直結がおすすめです |

動作確認した環境の例：Ubuntu 26.04 LTS、Docker 29.7、git 2.53、Python 3.14。

## 1. リポジトリの取得

```sh
git clone <このリポジトリの URL>
cd <clone したディレクトリ>
git submodule update --init qmk_firmware
```

- `qmk_firmware`（QMK 本体）はコミット単位で固定された submodule です。本体だけ取得すれば、ビルドに必要な下位の submodule（`lib/chibios` など）は `tools/build.sh` が自動で取得します。
- `git clone --recursive` でも取得できますが、QMK の全 submodule を取るため時間と容量が増えます。
- `qmk_firmware` 本体が無い状態で `tools/build.sh` を実行すると、上のコマンドを案内して終了します。

## 2. Docker の確認

```sh
docker run --rm hello-world
```

`permission denied` になる場合は、Docker の公式手順に従って自分のユーザーを `docker` グループに追加し、ログインし直してください。ビルドイメージ（`ghcr.io/qmk/qmk_cli`、ダイジェスト固定）は、初回の `tools/build.sh` 実行時に自動で取得されます。

## 3. キーボードへのアクセス権（udev ルール）

`tools/flash.py` と VIA（ブラウザの WebHID）は、キーボードの `/dev/hidraw*` を読み書きします。Linux の既定では root しかアクセスできないので、udev ルールで一般ユーザーに許可します。

### ルールを作る

`/etc/udev/rules.d/70-hhkb-hybrid.rules` を作成します（管理者権限が必要です）。

```
# HHKB Professional HYBRID: 純正 FW / PFU 更新モード / QMK はすべて 04fe:0021
SUBSYSTEM=="hidraw", ATTRS{idVendor}=="04fe", ATTRS{idProduct}=="0021", TAG+="uaccess"
```

- `TAG+="uaccess"` は、ログイン中のデスクトップユーザーにアクセス権を与えます（systemd-logind を使う一般的なデスクトップ環境）。ファイル名の番号は `73` より小さくしてください（`73-seat-late.rules` より前に読まれる必要があるため）。
- SSH 経由などログインセッションが無い環境では、代わりにグループで許可します。

  ```
  SUBSYSTEM=="hidraw", ATTRS{idVendor}=="04fe", ATTRS{idProduct}=="0021", GROUP="plugdev", MODE="0660"
  ```

  この場合は自分のユーザーを `plugdev` グループに入れ、ログインし直してください（グループ名はディストリビューションによって異なります）。

### 反映と確認

```sh
sudo udevadm control --reload-rules
```

反映後、**キーボードの USB ケーブルを抜き差し**します。そのうえで確認します。

```sh
python3 tools/flash.py --list
```

一覧の各行に `(no read/write permission: see docs/setup.md)` が出なければ設定できています。

### 注意

- **`sudo chmod` による一時的な許可は使えません。** 書き込み中にキーボードが更新モードへ切り替わると USB が再認識され、hidraw の番号が変わるため、新しいノードには権限が付きません。
- `sudo python3 tools/flash.py ...` でも書き込み自体はできますが、トレースログなどが root 所有になります。udev ルールの利用をおすすめします。
- Chrome / Edge の VIA も同じルールで接続できるようになります。Flatpak や Snap で入れたブラウザは、サンドボックスの制限で hidraw にアクセスできない場合があります（未確認）。

### macOS の場合

macOS では udev ルールは不要です。代わりに libhidapi（0.13 以上）を入れます。

```sh
brew install hidapi
python3 tools/flash.py --list
```

- `tools/flash.py` は libhidapi を ctypes で直接呼び出すので、Python の追加パッケージは不要です。ライブラリが見つからないときは、環境変数 `HHKB_HIDAPI_LIB` に `libhidapi.dylib` のパスを指定します。
- libhidapi はキーボードを排他的に開かないので、ほかのソフトが同じインターフェースを開いていても気付けません。`python3 tools/hid_clients.py` で、キーボードを開いているソフトと、その止め方（コマンド）を表示できます（I/O レジストリを読むだけで、キーボードには何も送りません）。書き込み先のインターフェースをほかのソフトが開いている間、`flash.py` は書き込みません。書き込む前に、VIA のページ、純正の Keymap Tool、キーボードを扱う常駐ソフト（Karabiner-Elements、Logi Options+ など）を止めます。
- デバイスを開けないときに macOS が「入力監視」の許可を求めたら、ターミナルに許可します。
- 書き込む前に [flashing.md](flashing.md#macos-で書き込む安全確認と復元リハーサル) の安全確認と復元リハーサルを行います（済ませるまで `flash.py` は QMK を書き込みません）。
- **QMK を初めて書き込んだ直後は、macOS が「アクセサリの接続を許可しますか？」と尋ねます**（製品名とシリアル番号が変わり、新しい機器として扱われるため）。許可するまでキー入力は効かず、`--list` にも `no HHKB` と表示されます。ダイアログがほかのウインドウの裏に隠れていることがあります。
- 確認した環境の例：Apple シリコンの Mac、macOS 27、Homebrew の hidapi 0.16.0、Python 3.13、Docker Desktop。この環境で `./tools/build.sh via` の `.bin` の sha256 は [build.md](build.md) の表と一致しました。

## 4. 純正 HFB の用意

変換のテンプレートと、純正へ戻すときに使います。PFU の公式配布ファイルです。**このリポジトリでは配布しません**（PFU 製バイナリを含み、再配布できないため）。

```sh
mkdir -p local
curl -fL -o local/HHKB800_FW_A048.hfb https://origin.pfultd.com/downloads/hhkb/HHKB800_FW_A048.hfb
sha256sum local/HHKB800_FW_A048.hfb
python3 tools/hfb_crc.py local/HHKB800_FW_A048.hfb
```

期待値：

```
635b995eb5a15aa50c2cedc60da7d8998fcca8285a09d41d984c07fffcaf9d43  local/HHKB800_FW_A048.hfb
```

```
stored=0x3b01
computed=0x3b01
match=True
type=AHUX01
version_bytes=0a000408
```

- サイズは 282,672 バイトです。
- sha256 が違うファイルは使わないでください。`tools/qmk_to_hfb.py` も、既知の A0.48 以外のテンプレートでは変換を中止します。

## `local/` フォルダ

リポジトリ直下の `local/` は `.gitignore` の対象です（ディレクトリ自体は `.gitkeep` で保持され、clone 直後から使えます）。次のような、コミットしてはいけないファイルを置く場所として使います。

| ファイル | 例 |
|---|---|
| 純正 HFB | `local/HHKB800_FW_A048.hfb` |
| 変換した HFB | `local/hhkb_hybrid_default.hfb`、`local/hhkb_hybrid_via.hfb` |
| 書き込みのトレース | `local/flash_<日付>.jsonl` |

HFB には PFU 製の Bluetooth（nRF）ファームが含まれるため、**変換した HFB も配布できません**。
