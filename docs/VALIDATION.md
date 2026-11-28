# Validation record — 2026-11-28

This records actual checks, not a production-readiness or secrecy guarantee.
No live LLM, YouTube or vision API calls were made for this public candidate.

## Environment and regression

- Windows x64, Python 3.14.6, a newly created local virtual environment.
- Installed `requirements.txt`, recorded the resolved `requirements.lock.txt`;
  `pip check` reported no broken requirements. Optional ASR/model weights were
  not installed or downloaded for this validation.
- Public candidate: **380 tests passed**. These include 361 adapted engine tests
  and 19 new public configuration, persona, audit and HTTP regressions. Eight
  original private-persona-specific tests were replaced rather than copying their
  military/food/character prompts. The corresponding original suite still passed
  all **369 tests** without source edits.
- Original allowlisted 51 source-file hashes matched their pre-migration values.
  Neither original project was changed. The supplied images match their source
  bytes; PNG metadata is empty and their existing alpha channel is preserved.

The test logs in local `runtime/` are deliberately ignored, because stack traces
can reveal machine paths. Public counts are summarized here instead of publishing
raw logs. A final owner report outside this repository records the candidate list.

## Standalone and Mock behavior

- Separate keyless process: six fixed demo turns, normal exit.
- Relocated checkout under a different drive/directory: keyless six-turn demo
  succeeded with file access to both original projects explicitly denied. The
  public candidate's dependency environment was used; this was not a fresh second
  machine or a clean OS installation.
- Integrated twelve-turn Mock: no outgoing sockets, synthetic Observation, player
  console intervention, local comment adoption, one simulated search request and
  one result report, twelve silent-PCM plays, captions/SRT and avatar state files.
  The mock LLM can prepare unused turns; simulated generation count is not billed
  API usage. Audio is silent PCM, not voice synthesis or a physical PTT recording.
- Regression coverage includes PTT generation invalidation, reconnects, source-
  limited search authority, error/fallback recovery, stale observation/result
  rejection, comment queues, caption boundaries and bounded long-session mocks.

## Prefetch timing — Mock only

Twelve turns with artificial 80ms LLM delay, 10ms TTS delay, 150ms playback and
configured 200ms turn pause:

| Measurement | Result |
| --- | --- |
| Median playback gap | 0.2060 seconds |
| p95 playback gap | 0.2090 seconds |
| Syntheses for 12 played turns | 12 |
| Generation intervals overlapping playback | 11 |
| External API requests | 0 |

The interval test checks overlap of generation start/end with playback start/end;
generation can start immediately before playback and still overlap. Earlier
start-timestamp-only diagnostics were not used as overlap evidence. These numbers
describe this scheduler simulation, not live provider latency, real audio-device
behavior, account tiers, service cost or a guaranteed streaming tempo.

## Overlay and audit

- Loopback HTML/state return HTTP 200; arbitrary path traversal returns 404.
- Large owner-supplied PNG transfer initially timed out in this environment.
  Bounded 64KiB socket writes fixed transfer: complete images (1,344,225 and
  1,256,634 bytes) were received, approximately 8ms each in the local retest.
  A synthetic large-body HTTP regression covers the transfer path.
- Missing images and stale state fall back without stopping the engine.
- Independent `detect-secrets` scan of explicit candidate text files: zero secret
  findings. No online credential verification was allowed during scanning.
- Additional pattern/privacy/entropy scan: four reviewed synthetic test inputs
  (redaction/URL rejection/PII filtering), zero actual credentials identified.
  `AUDIT_REVIEW.json` binds each review to an exact line hash; changed content is
  a blocker again. Current environment credential matches cannot be reviewed away.
  Re-run with `tools/release_audit.py --staged` after any candidate change.
- The scanner reports paths/types/hashes only, not matching credential values.
  PNG metadata/binary allowlisting is separate from text checks. No single scan
  proves completeness; manual ownership/privacy review remains required.

## Still unverified / release decisions

- Actual OpenAI/Anthropic model availability, live conversation quality/latency,
  real provider outages, live web results and YouTube service behavior in this
  public configuration. These require separately authorized, bounded API trials.
- Physical microphone/F8, ASR hardware/weights/CUDA, real selected-game capture,
  VOICEVOX sound/credits, OBS/Streamlabs actual compositing and long recordings.
- Other operating systems/Python versions, installation on a second PC, fully
  localized English fixed templates and wheel packaging.
- Transitive binary notices and deployment privacy/retention policy.

The [license scope](../LICENSE_STATUS.md) documents the terms for code and images.
