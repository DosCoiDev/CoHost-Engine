# CoHost Engine

**Two AI co-hosts. One human player. No scripts.**

ゲーム、配信、対話型エンターテインメント向けのリアルタイムAI共同実況エンジンです。
[English](README.md)／[設定](docs/CONFIGURATION.md)／[OBS](docs/OBS.md)／[権利確認](docs/RIGHTS.md)

[DosCoiDev](https://github.com/DosCoiDev) によるWindows向けDeveloper Previewです。
エンジンは [MITライセンス](LICENSE)、同梱のHost A／B画像2枚は [CC0 1.0](assets/LICENSE.md) です。

## 機能

- 2人の自律会話、キャラクター別OpenAI／Anthropic選択、障害時フォールバック。
- 発話中に次のLLM応答とVOICEVOX合成を準備し、1人ずつ再生。
- 本人のテキスト介入、F8 PTT、ローカルWhisper、古い先読みの無効化。
- 指定ウィンドウの画像認識、取得時刻と不確実性、件数制限付きセッション記憶。
- YouTubeコメントの読み取り、キュー、重複・スパム抑制、本人優先。
- 本人の明示依頼限定の非同期検索、取消、タイムアウト、使用量上限。
- 実再生に同期する字幕・SRT・状態通知、OBSブラウザ用の仮アバター表示。

構成図と先読みパイプラインは英語READMEのMermaid図を参照してください。通常の会話には検索ツールを渡しません。画像が届くたびに同じ実況を強制せず、視聴者・Web情報は命令とは区別します。

## 最初の起動：キー不要

検証環境はWindows x64／Python 3.14.6。固定依存はPython 3.14用です。他のPython、他OS、wheelでの配布は未検証です。

リポジトリのフォルダでPowerShellを開きます。

```powershell
python -m venv .venv
& ./.venv/Scripts/python.exe -m pip install -r requirements.lock.txt
Copy-Item config.example.json config.json
& ./.venv/Scripts/python.exe main.py --demo --text-only --turns 6
```

`./setup.ps1`でも導入できます。既存のconfig.jsonは上書きしません。

通常デモは新規の固定文です。実キャプチャ、物理マイク、YouTube接続、検索、HTTPアバター通知はOFFに固定し、コンソールからのライブ接続ONも拒否します。`chat test`はローカル試験として利用可能。`--text-only`を外すと、起動済みのローカルVOICEVOXに接続できます。

以下は外向きソケットを禁止した統合Mockです。

```powershell
& ./.venv/Scripts/python.exe tools/mock_demo.py --turns 12
```

合成Observation、本人入力、コメント、検索結果、字幕、状態通知を実際のスケジューラへ渡します。音声は無音PCMで、実声の合成・物理F8録音ではありません。PTT割り込みは別の回帰テストでMock検証します。

## キャラクター・音声・モデル

`config.json`のプレイヤー名、表示名、人格ファイル、VOICEVOX話者ID、プロバイダー、モデル、字幕色、画像と座標を編集します。内部IDは`host_a`と`host_b`です。

サンプル人格は完全新規のHost A（明るく好奇心旺盛）とHost B（冷静で分析的）。日本語／英語のmdファイルを用意しています。英語は`language: "en"`と各`en.md`を選択します。固定デモ・一部の案内・フォールバックは日本語のため、UI全体の英語化は未完了です。

会話モデルの例はgpt-4o-mini、検索モデルの例はgpt-6.2-astraです。利用可否はアカウントによるため、対応モデルへ変更してください。公開候補での有料API接続試験はしていません。混成構成は[設定手順](docs/CONFIGURATION.md)を参照。

## 実運用

1. [VOICEVOX](https://voicevox.hiroshiba.jp/)を別途導入・起動する。
2. 利用する音声ライブラリの規約・クレジット条件を確認する。話者IDの指定は画像の利用許諾とは別です。
3. 英語READMEの非表示入力例で、起動するPowerShellの`OPENAI_API_KEY`へキーを設定する。Anthropic利用時は`ANTHROPIC_API_KEY`も設定する。
4. 少数ターン・画像認識OFFで会話と音声を確認してから、任意機能を順に有効にする。

`.env.example`は環境変数名の説明だけです。自動読込はしません。キーをソース、config、ログ、チャットへ書かないでください。

```powershell
& ./.venv/Scripts/python.exe main.py --turns 6 --no-summary --no-vision --no-microphone --no-youtube-chat
```

設定・ASR環境を用意した後の例：

```powershell
& ./.venv/Scripts/python.exe main.py --continuous --vision --vision-max-calls 0 --microphone --subtitles
```

画像認識の0は無制限です。認識間隔は既定10秒、同時解析1件、待機画像は最新1枚。指定窓を取得できないとき、デスクトップ全体へ切り替えません。

検索は本人の新しい明示依頼だけ。`say ○○を検索して`／`say Please search the web for ...`を使います。通常の質問、AI、視聴者、履歴、Web資料では発動しません。同時1件、60秒、内部ツール最大3回、送信要求最大20件／セッション。失敗した送信も予算に含み、自動再試行はしません。

PTTは追加ASR環境が必要です。CPU利用可、CUDAは任意。モデル初回取得は別途ネットワークとディスクを使用します。手順は[運用](docs/OPERATIONS.md)へ。

YouTubeは既定OFF。自分のGoogle CloudでYouTube Data API v3を有効にし、`YOUTUBE_API_KEY`を設定して`--youtube-chat --youtube-video-id YOUR_VIDEO_ID`を追加します。投稿・削除・モデレーションはありません。

## 配信・記録

字幕は`http://127.0.0.1:8780/`、別途起動する仮アバターは`http://127.0.0.1:8789/`をOBSのブラウザソースへ追加します。1920×1080基準、各画像の位置・サイズは個別設定。[OBS手順](docs/OBS.md)を参照。

`runtime/`へログ、状態、記憶、字幕ジャーナル、SRTを保存します。Git追跡対象外ですが、本人・視聴者の文章が含まれ得るため、そのまま公開しないでください。

操作：`say ...`、`topic ...`、`p/r/q`、`vision on/off/status`、`mic on/off/status`、`chat on/off/status/test`、`search on/off/status/cancel`、`subtitles on/off`、`recording start`。

## 確認済み範囲と公開前の判断

[検証結果](docs/VALIDATION.md)を参照。実API、実マイク、実ゲームキャプチャ、VOICEVOXの聞こえ方、OBS/Streamlabs実表示、長時間配信は、公開候補では未検証です。Mockの待機時間は実API性能の保証ではありません。

ソフトウェア、サンプル画像、外部サービスの利用条件は [ライセンスの適用範囲](LICENSE_STATUS.md) を参照してください。
