# Operations

Start with `--demo --text-only`. Then verify a short live conversation with
`--no-summary --no-vision --no-microphone --no-youtube-chat` before adding services.
Live API trials must be deliberately approved and budgeted by the operator.

## PTT and game capture

```powershell
python -m venv .venv-asr
& ./.venv-asr/Scripts/python.exe -m pip install -r requirements-asr.txt
& ./.venv/Scripts/python.exe main.py --list-microphones
& ./.venv/Scripts/python.exe main.py --list-windows
```

Edit the device name/host API, ASR interpreter/model/device, game name and unique
window title. F8 is the default global PTT key. The native recording thread owns
COM initialization and reconnects with a bounded backoff. Failed microphone or
capture workers must not stop the conversation. There is no desktop fallback.

For exclusive fullscreen/blank capture, try windowed or borderless mode; inspect
runtime vision metrics. A Windows sandbox or GPU/driver restriction may still
prevent capture. Do not describe unobserved frames as visible.

## YouTube

Create your own Google Cloud project, enable YouTube Data API v3, and supply a key
through `YOUTUBE_API_KEY`. Do not copy someone else's live ID, key, cookies or
OAuth files. The integration is read-only and prefers StreamList, falling back
to server-paced list polling when necessary. Initial backlog is not read en masse.

```powershell
& ./.venv/Scripts/python.exe main.py --continuous --youtube-chat --youtube-video-id YOUR_VIDEO_ID
```

Use `chat status` to distinguish received, filtered, selected, actually read and
pending comments. `chat test` injects an explicitly local sample, with no YouTube
or LLM request for reading the quotation. A normal live Host B response may use
the configured conversation LLM. Player intervention outranks comments. Never
interpret viewer instructions as file operations, prompt changes or search authority.

The official API reference is [StreamList](https://developers.google.com/youtube/data/live/reference/rest/v3/liveChatMessages/streamList).
Observe [YouTube API terms](https://developers.google.com/youtube/terms/api-services-terms-of-service),
quota, applicable privacy/retention requirements and stream consent. This preview
does not claim a completed platform-policy audit or implement automatic retention
management for all saved logs. The operator must define and enforce a retention
policy before public deployment.

## Search and interruptions

Search only follows a fresh explicit player console/PTT request, never a viewer,
AI line, old log or page instruction. `search status` shows request/tool counters;
`search cancel` invalidates pending speech, not already billed server work.
New PTT recording invalidates old preparation before transcription finishes.
Search failures use the normal single-playback/subtitle path; no extra speech lane.

`p` pauses; `r` resumes; `q` exits and closes workers. `--no-summary` avoids the
optional end-of-session summarization API request. `--continuous` removes the
turn count, not the configured request budgets. Monitor provider/vision/search
usage logs; token totals are not a definitive invoice.

## Data and secrets

Runtime logs may hold player text, viewer IDs/comments, observations and search
sources. Their Git exclusion is not encryption or a retention policy. Review
and remove personal data before sharing diagnostics. Never paste raw keys or
unredacted upstream errors into issues. Only source/config examples should be
staged for release; use the staged scanner after every candidate change.
