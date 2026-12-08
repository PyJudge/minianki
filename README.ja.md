# miniAnki

[English](README.md) | [한국어](README.ko.md) | **日本語** | [简体中文](README.zh-CN.md) | [Español](README.es.md)

**小さな電子書籍リーダーを Anki 専用機に。**

miniAnki を使うと、Xteink の電子書籍リーダー（X3、X4、X4 Classic、X4 Pro）で Anki のデッキを学習できます。
パソコンの Anki と一度同期すれば、ネットにつながなくても好きなだけ学習できます。もう一度同期すると、リーダーでの
学習記録が Anki で学習したのとまったく同じように反映されます。

<p align="center"><img src="docs/media/study.gif" alt="X4 Pro で学習しているところ" width="260"></p>

## 特長

- **いつものデッキをそのまま。** Anki でデッキを選ぶと、カード、画像、復習スケジュールがそのまま移ります。
- **オフラインで学習。** Wi-Fi や USB ケーブルが必要なのは同期のときだけです。
- **Anki と同じスケジューラ。** Anki 26.09.5 のスケジューラ（FSRS 6.6.2 を含む）がリーダー上で動きます。
  復習間隔は Anki のエンジンと照合して検証しており、1日の上限やカードの順番も Anki のルールに従います。
- **安全な同期。** Anki の同期と同じルールで復習記録を統合し、その前にコレクションをバックアップします。
  その後の AnkiWeb 同期にも影響しません。
- **変更分だけ送信。** 最初の同期のあとは、変更のあったデッキだけをリーダーに送り直します。アドオンはリーダーの
  デッキのバックアップを残し、`Tools > miniAnki: Restore the reader from a backup...` で戻せます。

<p align="center"><img src="docs/media/sync.gif" alt="Anki と同期しているところ" width="640"></p>

## インストール

1. **ファームウェア**: [最新リリース](../../releases/latest)から、お使いのリーダー用のファイルをダウンロードします。

   | リーダー | ファイル |
   |---|---|
   | X4 Pro | `miniAnki-<version>-crosspoint<base>-x4pro.bin` |
   | X4 Classic (X4C) | `miniAnki-<version>-crosspoint<base>-x4c.bin` |
   | X4 | `miniAnki-<version>-crosspoint<base>-x4.bin` |
   | X3 | `miniAnki-<version>-crosspoint<base>-x3.bin` |

   `<base>` は miniAnki のもとになった CrossPoint Reader のバージョンです。Chrome または Edge で
   https://crosspointreader.com/#flash-tools を開き、リーダーを選んで `Custom .bin` からファイルを選びます。
   SD カードの本は消えません。
2. **Anki アドオン**: `minianki-<version>.ankiaddon` をダブルクリックするか、`Tools > Add-ons > Install from file...`
   からインストールし、Anki を再起動します。
3. **時計**: リーダーの `Settings > System > Clock` でタイムゾーンを設定し、`Sync Clock Now` を一度押します。

ファームウェアとアドオンは同じリリースのものを使います（同期のときにアドオンが確認します）。

## 使い方

1. リーダーで `miniAnki` > `Menu` > `Connect to computer` を開きます（Wi-Fi または USB ドライブ）。
2. Anki で `Tools > miniAnki: Sync with the reader...` を開きます。`Device` でリーダーの機種を選び、Wi-Fi か
   SD カードのフォルダを選びます。リーダーに入れたいデッキにチェックを入れて `Sync` を押します。
3. リーダーで学習します。好きなときにまた同期できます。

### リーダーでの学習

カード画面の下には `Menu · Undo · Again · Good` があり、Again と Good の上には次の復習までの間隔が表示されます。

| 操作 | X4 Pro（タッチ） | X3、X4、X4 Classic（ボタン） |
|---|---|---|
| 答えを見る | どちらかの側面ボタン、またはカードをタップ | `Again` か `Good` のボタン |
| Again | 左の側面ボタン、または `Again` をタップ | 下の3番目のボタン |
| Good | 右の側面ボタン、または `Good` をタップ | 下の4番目のボタン |
| 元に戻す | `Undo` をタップ | 下の2番目のボタン |
| メニュー（フラグ、ノート削除、デッキを閉じる） | `Menu` をタップ | 下の1番目のボタン |
| 長いカードのスクロール | 上下にスワイプ | 上・下の側面ボタン |

学習するカードがなくなると `Again` と `Good` はどちらも `Exit` になり、押すとデッキ一覧に戻ります。
`Menu` はメニュー（元に戻せる操作があれば元に戻す、デッキを閉じる）を開きます。

<p align="center"><img src="docs/media/buttons.gif" alt="X4 Classic でボタンを使って学習しているところ" width="260"></p>

ボタン式のリーダーでは、デッキ一覧で側面ボタンを使ってデッキを選び、`Confirm` で開きます。`Left` でメニュー
（パソコンとの接続、カードのフォントとサイズ、シャッフル、デッキ削除）が開き、`Back` でホームに戻ります。

### New and missed

デッキ一覧の `New and missed` では、今日のカードをもう一度練習できます。今日 Again を押したカードと、今日初めて
学習した新規カードが出てきます。同期の前に Anki で学習したカードも含まれます。練習は復習スケジュールに影響しません。
Again を押したカードはまた出てきて、Good を押したカードは外れます。どちらも Undo で元に戻せます。途中でやめても、
次は残りのカードから続けられます。`Menu > Shuffle new & missed` をオンにすると、ラウンドごとに順番をシャッフルします。

## 制限事項

- **音声と動画は再生されません。**
- 数式（MathJax）はUnicode 文字で近似表示されます。アラビア文字や、デーヴァナーガリー（ヒンディー語）、タイ文字、
  クメール文字のような複雑な文字は表示されません。
- フィルターデッキには対応していません。デッキのオプションはリーダーではなく Anki で変更します。
- リーダーは Anki の負荷分散（load balancer）を使わないため、復習日がファズ（fuzz）の範囲内で1〜2日ずれることがあります。
- リーダーの `Settings > OTA update` は使わないでください。miniAnki が元の CrossPoint Reader に置き換わります。

## ビルド

[docs/BUILD.md](docs/BUILD.md)（英語）をご覧ください。

## クレジットとライセンス

- ファームウェア（`firmware/`）は [CrossPoint Reader](https://github.com/crosspoint-reader/crosspoint-reader) のフォークで、
  [FreeInk SDK](https://github.com/Free-Ink/freeink-sdk) を使っています（どちらも MIT）。
- スケジューラは [Anki](https://github.com/ankitects/anki)（AGPL-3.0-or-later）から移植しました。
- miniAnki は独立したプロジェクトで、Anki や Xteink とは関係ありません。

---

miniAnki が学習の役に立ったら、GitHub で ⭐ を付けてください。ほかの人がこのプロジェクトを見つける助けになります。
