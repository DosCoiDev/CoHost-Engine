# OBS / Streamlabs browser sources

All services bind to `127.0.0.1`. Do not expose them to the internet.

1. Start the engine with subtitles enabled. The example caption URL is
   `http://127.0.0.1:8780/`.
2. In a second PowerShell, from the repository:

   ```powershell
   & ./.venv/Scripts/python.exe overlay/server.py
   ```

3. Add two browser sources to OBS/Streamlabs, each at 1920×1080: the caption URL
   above and avatar URL `http://127.0.0.1:8789/`.
4. Keep custom browser CSS transparent; place the sources above the game capture.
5. In `config.json`, adjust `overlay.host_a` and `overlay.host_b` x/y/width/height
   independently. Restart the avatar server after changes.

The owner-supplied sample images are displayed unchanged. Their actual PNG alpha
is preserved; any dark artwork inside the images is not automatically removed.
There is no rig, head/arm segmentation, lip sync or original-show animation here.
A speaking host receives a border/glow; its body image stays static. Missing images
show labels only and cannot stop conversation or captions. Custom assets must be
inside the repository folder for the avatar HTTP server to serve them.

Avatar state older than three seconds is considered stale and goes idle. If a
state file remains locked, speech still continues but its visual state can lag.
The generic `/state` HTTP receiver option is separate and not required for this
browser overlay. This repository does not launch or depend on an external avatar app.

If chroma key is needed, set `overlay.chroma_key` to a six-digit color such as
`"#00ff00"` and apply a matching OBS filter. This changes the page background,
not pixels inside the supplied images.

## Recording subtitles

SRT/journal output is under `runtime/subtitles/`. Type `recording start` when the
recorder starts, or set `subtitles.offset_seconds` / `--subtitle-offset` for a known
offset. Real playback start/end drive AI cues; one ASR result is shared with
conversation and player captions, with PTT recording times used where available.
Interrupted speech uses the played interval; text coverage is an estimate without
word-level alignment. SRT does not reliably preserve speaker colors.

`tools/export_subtitles.py --help` describes journal/log export. Missing original
playback times must be treated as estimated reconstruction, not exact alignment.

Actual OBS/Streamlabs capture, hardware audio alignment and long recordings are
not verified for this public candidate. Loopback HTTP and Mock caption paths are
tested separately.
