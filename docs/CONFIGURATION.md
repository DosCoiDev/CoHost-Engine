# Configuration

Copy `config.example.json` to ignored `config.json`, or pass `--config path.json`.
The example itself works for demos if a local config is absent. Keep stable IDs
`host_a`, `host_b`, `host`; change their display names independently.

| Setting | Purpose |
| --- | --- |
| project_name / language / player_name | Display title, generated reply language, player label |
| characters.*.name / persona | Host display name and UTF-8 text persona file |
| model / max_output_tokens / reasoning_effort | Base OpenAI chat/summary options |
| speaker_models.* | Per-host provider, model, max_tokens, timeout, retry policy, optional fallback |
| voices.* | VOICEVOX speaker ID and synthesis parameters |
| voicevox_url / audio_output_device | Local voice engine and output device |
| prefetch_next / prefetch_audio / pause_seconds | Next-turn preparation and configured turn gap |
| data_dir | Runtime output root, default relative `runtime` |
| microphone | PTT key, named input device + host API, ASR interpreter/model/device/language |
| vision | Game/window, image model, interval, size, timeout, concurrency, session budget |
| session_memory | Bounded event/context counts and byte limits |
| youtube_chat | Opt-in read-only chat, video ID, TTL, queue/adoption/quota limits |
| web_search | Independent model, optional reasoning effort, timeout, tool and request budgets |
| subtitles | Enable/live/SRT, offset, layout, colors and loopback port |
| overlay | Per-host image/position/size, chroma key and loopback port |
| motion_lab_url | Optional generic HTTP avatar receiver implementing `/state` |

Persona paths load plain text, not executable code. Built-in persona packages
provide fresh defaults only. Set `language: "en"` and each `en.md` for English
LLM conversation. Fixed demo and fallback templates are not fully localized.

Configuration rejects credential-bearing field names, including nested API keys,
passwords and access tokens. Runtime environment variables provide credentials.
Do not embed them indirectly in URLs or persona files either.

## Mixed providers

The example defaults to two OpenAI hosts. A representative mixed block is:

```json
{
  "speaker_models": {
    "enabled": true,
    "host_a": {
      "provider": "anthropic",
      "model": "claude-sonnet-5-5",
      "max_tokens": 300,
      "thinking": {"type": "between_tools"},
      "output_config": {"effort": "low"},
      "timeout_seconds": 8,
      "sdk_max_retries": 0,
      "fallback": {
        "provider": "openai",
        "model": "gpt-4o-mini",
        "max_tokens": 180,
        "reasoning_effort": null
      }
    },
    "host_b": {
      "provider": "openai",
      "model": "gpt-4o-mini",
      "max_tokens": 180,
      "reasoning_effort": null
    }
  }
}
```

These are configurable examples, not a guarantee of account access or current
service availability. The root OpenAI client is also used for optional summaries
and search; this preview requires `OPENAI_API_KEY` in live mode, even with two
Anthropic host plans. Set `ANTHROPIC_API_KEY` for an Anthropic primary.

For compatible older Anthropic models, omit modern thinking/output fields or
configure model-supported thinking explicitly. Sonnet 5.5 keeps its between-tools
requirement. Do not send sampling parameters. API 400/configuration failures are
reported rather than hidden behind transient-error fallback. Check the
[Anthropic model documentation](https://platform.claude.com/docs/en/build-with-claude/extended-thinking).

OpenAI chat uses `max_completion_tokens`; `reasoning_effort: null` omits that field
for models that do not support it. Per-host generation remains outside the audio
thread. A late result cannot bypass generation invalidation after player input.

## Search

Search is a separate Responses API route. The example model follows the
[official web-search guide](https://developers.openai.com/api/docs/guides/tools-web-search?api-mode=responses).
Select a web-tool-compatible model available to your account. For non-reasoning
models, set search `reasoning_effort` to null to omit the parameter.

- New explicit player input only; AI/viewer/history/observations cannot authorize it.
- One owner request → one Responses request. Up to three hosted tool invocations
  may occur inside that response. Session budget defaults to 20 sent requests.
- 60-second timeout, no automatic retry, one inflight request. A canceled HTTP
  request may still finish and consume usage; late data is discarded.
- Failure is reported on a suitable Host B turn unless canceled/shutdown. Once
  transport finishes, a fresh player request can retry the same query.
- Short Japanese requests can refer to recent owner/conversation context. Missing
  subjects ask for clarification. ASR aliases are conservative reference matches
  in `search_context.py`, not an unrestricted transcription correction system.

No key means no live search. A normal question is not authorization.

## Voice and ASR

IDs 3 and 2 are configurable VOICEVOX example IDs, not bundled voices. Confirm
voice names through the installed engine and follow their current terms.
`microphone.input_device` can be `default` or a device-name substring together
with `input_hostapi`. Do not depend on one PC's device index.

Create a separate `.venv-asr` and install `requirements-asr.txt` there. Point
`asr_python` to that environment. CPU mode is available; CUDA requires compatible
drivers/libraries and is optional. Optional ASR dependencies and model downloads
were not installed/exercised as part of the public candidate's validation.
