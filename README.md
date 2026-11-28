# CoHost Engine

**Two AI co-hosts. One human player. No scripts.**

A real-time, multi-agent AI co-hosting engine for gaming, streaming, and interactive entertainment.

[日本語](README.ja.md) · [Configuration](docs/CONFIGURATION.md) · [OBS](docs/OBS.md) · [Rights](docs/RIGHTS.md)

Windows Developer Preview by [DosCoiDev](https://github.com/DosCoiDev).
The engine is available under the [MIT License](LICENSE).

| Host A | Host B |
| --- | --- |
| <img src="assets/host_a.png" width="140" alt="Host A sample avatar"> | <img src="assets/host_b.png" width="140" alt="Host B sample avatar"> |

Both sample images are available under [CC0 1.0](assets/LICENSE.md).

## What it does

- Autonomous, alternating AI conversation with per-character OpenAI/Anthropic routing.
- Next-turn text and VOICEVOX audio preparation while the current clip plays.
- Player intervention, F8 push-to-talk, local Whisper ASR, generation invalidation.
- Selected-window game observations, evidence timestamps and bounded session memory.
- Read-only YouTube chat, bounded queues, duplicate/spam suppression and player priority.
- Player-authorized asynchronous web search with cancellation, timeout and request budgets.
- Playback-bound browser subtitles, SRT export and generic avatar state notifications.
- Two fresh sample personas, Japanese/English variants and owner-supplied sample images.

```mermaid
flowchart LR
  P[Player: console / F8 ASR] --> D[Director and generation gate]
  V[Selected window → vision worker] --> O[Timestamped observations]
  O --> D
  Y[Read-only YouTube worker] --> Q[Bounded comment queue]
  Q --> D
  P --> A[Python explicit-search authorization]
  A --> W[Independent web worker]
  W --> D
  D --> L[Per-host LLM routing]
  L --> T[VOICEVOX synthesis]
  T --> N[One prepared next turn]
  N --> S[Single audio playback]
  S --> B[Subtitles / SRT / avatar events]
  S -. next text and audio prepared during playback .-> L
```

The director prioritizes player intervention, important observed events, selected
comments and ordinary conversation. Background frames do not force commentary
every turn. Viewer/web content is quoted untrusted data, never search authority.

## Quick start: no API key

Tested environment: Windows x64, Python **3.14.6**. The lock file targets Python
3.14; other Python/OS combinations and wheel packaging are not validated.

From the repository directory in PowerShell:

```powershell
python -m venv .venv
& ./.venv/Scripts/python.exe -m pip install -r requirements.lock.txt
Copy-Item config.example.json config.json
& ./.venv/Scripts/python.exe main.py --demo --text-only --turns 6
```

Or run `./setup.ps1`. It creates a missing local config but does not overwrite one.

The basic demo uses fixed, newly written dialogue. It disables live capture,
physical PTT, YouTube, web search and avatar HTTP, including attempts to enable
them from the console. `chat test` remains a local sample. It may serve subtitles
on loopback. Without `--text-only`, it can use an already running local VOICEVOX.

For the integrated, entirely offline simulation:

```powershell
& ./.venv/Scripts/python.exe tools/mock_demo.py --turns 12
```

This exercises the real scheduler with simulated observation, player input,
comment adoption, search result, subtitle and state events. Outgoing sockets are
blocked. Audio clips are **silent synthetic PCM**, not actual voices. Physical
F8 interruption is covered by mocked regression tests, not this short simulation.

## Configure your characters

Edit the ignored `config.json`: `player_name`, `characters.*.name`, persona paths,
`voices.*.speaker`, `speaker_models`, subtitle colors, game window and overlay
layout. Host IDs `host_a`/`host_b` are stable internal keys; display names are free.

Use `personas/host_a/en.md` and `personas/host_b/en.md` with `language: "en"` for
English LLM replies. Built-in system messages, fixed demo lines and several
fallback/readout templates are currently Japanese; this is not a fully localized UI.

Sample providers default to OpenAI `gpt-4o-mini`; model availability is account-
dependent. Change model/provider options to a model your account supports.
No paid API calls were made to validate this public candidate. See the mixed-
provider example and compatibility limits in [configuration](docs/CONFIGURATION.md).

## Live mode

Install and launch [VOICEVOX](https://voicevox.hiroshiba.jp/) separately. Review
VOICEVOX and the selected voice library's usage and credit requirements. A voice
ID does not license a character image. No voice binaries or weights are bundled.

Set keys in the **same PowerShell** that starts the engine. To avoid putting a key
literal into shell history:

```powershell
$secret = Read-Host 'OpenAI API key' -AsSecureString
$keyPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secret)
try { $env:OPENAI_API_KEY = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($keyPointer) }
finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($keyPointer); Remove-Variable secret,keyPointer }
& ./.venv/Scripts/python.exe main.py --turns 6 --no-summary --no-vision --no-microphone --no-youtube-chat
```

Repeat key entry with `ANTHROPIC_API_KEY` for an Anthropic host, or
`YOUTUBE_API_KEY` for live chat. `.env.example` documents names only; `.env` files
are not automatically loaded. Never put key values into config, source or issues.

After configuring the game and optional ASR environment:

```powershell
& ./.venv/Scripts/python.exe main.py --continuous --vision --vision-max-calls 0 --microphone --subtitles
```

`0` means unlimited vision calls while enabled; positive limits are useful for
tests. Vision defaults OFF. No capture fallback to the desktop. Web search is
separate from conversation and receives tools only after fresh player approval.
It defaults to 60 seconds, 3 internal tool calls and 20 API requests per session.
Failed sent requests count toward the session budget; automatic SDK retries are off.

## Console and streaming

| Input | Action |
| --- | --- |
| `say <text>` | Player intervention; invalidates obsolete preparation |
| `topic <text>` | Change the conversation topic |
| `p` / `r` / `q` | Pause / resume / orderly exit |
| `vision on/off/status` | Capture/analysis control |
| `mic on/off/status` | Physical PTT control in live mode |
| `chat on/off/status/test` | Read-only chat or a local sample |
| `search on/off/status/cancel` | Authorized search control |
| `say ○○を検索して` | Explicit Japanese owner search request |
| `say Please search the web for ...` | Explicit English owner search request |
| `subtitles on/off` / `recording start` | Captions / recording time origin |

YouTube is opt-in: add `--youtube-chat --youtube-video-id YOUR_VIDEO_ID` after
setting a key and enabling YouTube Data API v3 in your own Google Cloud project.
StreamList is preferred, with bounded list fallback respecting server intervals.
No posting or moderation endpoints are used. See [operations](docs/OPERATIONS.md).

Browser sources: subtitles `http://127.0.0.1:8780/`, avatars
`http://127.0.0.1:8789/` after launching `overlay/server.py`. Both use 1920×1080
coordinates. [OBS instructions](docs/OBS.md) describe separate placement and chroma key.

Runtime output goes to ignored `runtime/`: logs, events, memory, subtitle journal
and SRT. Logs may contain player/viewer text; do not publish them unreviewed.

## Tests and measured limits

```powershell
& ./.venv/Scripts/python.exe -m unittest discover -s tests -v
& ./.venv/Scripts/python.exe tools/release_audit.py --staged
```

See [validation](docs/VALIDATION.md) for actual test counts, Mock timing and
remaining checks. Mock timing is not a live API performance guarantee. Windows
device drivers, exclusive fullscreen capture, real PTT/ASR, real service access,
long live streaming and actual OBS/Streamlabs display still need owner testing.
Only two host slots are currently supported. No new application GUI is included.

See [license scope](LICENSE_STATUS.md) for the software, sample images and third-party terms.

## DosCoiDev ASCII Logo

```text
                                      ###################
                                  ######                #####
                                ####       #########        ####
                              ###      ##################      ###
                            ###      ######################      ###
                           ##      #########################      ###
                          ##       ##########################       ##
                         ##       # ####    #######     ######       ##
                        ##        ####   ##    ##   #     ## #       ###
                        ##        # ##        ####       #####        ##
                        #####      ##########################      #####
                         #####     ##########################     #####
                       ###       ##   ####################   #        ##
                        ##     ####   ####################  #####     ##
                        ###  ######## ## ############## ## ########  ##
                         ## # #########  ##############  ## ######## ##
                          ## #########   #           ##  #############
                          # ##########  ################ ############
                          ########   ###    ##    ##    ###  ########
                          # ######  ####  # ##  # ## ## ##   ########
                           #######   ###    ##    ##    ##   ########
                                  ######    ##    ##    ######
                                  ###########################
                                   ######################## #
                                   ###########    ###########

            #########                  ########          #  ########
            ##     ### ######  ###### ###       #######  #  ##     ## ###### #    #
            ##     ##  ##   ## ###### ###       ##   ## ##  ##     ## ###### ##  ##
            #########  ##   ##  #####  #######  ##   ## ##  ## ###### #####   ####
             #######    #####  #####    #######  #####   #  #######    #####   ##

                                     ######## ###  ########
```
