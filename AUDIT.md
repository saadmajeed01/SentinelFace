# SentinelFace application audit and implementation record

**Date:** 2026-11-26  
**Scope:** desktop UI, monitoring/recognition, enrollment and persistence,
recording, settings/startup, service integration, packaging, tests and privacy documentation.

## Result

Implemented the redesign and functional fixes described below. The source
application launches and exits normally in Qt's offscreen event loop, the
regression suite is green, real local AVI/MP4 media workflows are exercised,
and a Linux development bundle builds and launches. This is **not a claim
that all possible bugs are eliminated or that Windows/hardware production
certification is complete**. The explicit remaining gates are in GONOGO.md.

## Main findings and implemented changes

| Area | Finding | Implemented resolution |
|---|---|---|
| Navigation | Separate Enroll Faces and Manage Faces paths, unused retrain/about actions, duplicated/dead UI | Dashboard and Manage Faces are the two page destinations. Add Face lives only in Manage Faces; recordings and settings each have one location. Old capture UI/logic and unused components were removed. |
| Monitoring | GUI/CLI used separate duty-cycled loops; fallback bodies could trigger events | One continuous `MonitorEngine` shared by GUI, CLI and service. Only detected, unrecognized faces are candidates. Verified face models are mandatory for monitoring. |
| Event flooding | Snapshots saved per detected frame; no durable visible-person event identity | Three-observation confirmation, one-to-one spatial tracking, gap grace, visible-track suppression and scene cooldown. One snapshot per event. |
| Recognition | Scaled boxes but unscaled landmarks corrupted alignment; two inference passes per frame | One bounded-resolution pass; transform box and all five landmarks consistently before SFace alignment. Each face is independently matched with normalized vectors. |
| Enrollment | Artificial affine poses with fabricated landmarks fed into SFace | Removed synthetic pose generation. Use genuine live detector landmarks and the original image; reject ambiguous/multi-face/poor-quality captures. Capture 24 real samples and explicitly save. |
| Add Face UX | Overcomplicated capture and unreliable cancellation | One actual preview, one name, concise prompts, progress and quality feedback, camera setup worker, explicit save, visible errors and camera cleanup on rejection/close. |
| Persistence | Stale in-memory embeddings; names could be misaligned; bad values were accepted | Update matching immediately after successful saves; reload changed disk data. Validate finite/nonzero vectors, IDs, parallel names and thresholds. Preserve compatible legacy data and migrate legacy location. Never silently replace unreadable enrollment. |
| Deletion | Reindexing thumbnails could overwrite/delete another person's image; names were not per-sample | Stable person IDs and per-sample names retained on removal. Primary enrollment is saved before optional thumbnail cleanup. Explicit unreadable-enrollment reset is available. |
| Atomic writes | Fixed temporary filenames could collide; settings writes failed silently | Shared unique temporary-file + flush/fsync + atomic replacement helper. Biometric payloads are sealed before writing. Settings errors are visible. Tests verify old data survives failed replacement/encryption. |
| Resource cleanup | Duplicate recording-stop signals; leaked screen/camera/partially opened writer resources; timed worker destruction | One recording lifecycle finalizer; lazy screen capture; cooperative Qt shutdown; explicit cleanup on setup, device and inference failures. |
| Recording correctness | Short/capped microphone audio plus `-shortest` could trim longer video and delete the original | Pad audio with silence before shortest-stream muxing. A real ffmpeg regression checks that a 2-second video with 0.2-second audio retains the video duration. Failed mux retains originals. |
| Storage | Disk exhaustion could leave capture appearing healthy | Check available storage during recording and stop with a visible error below 64 MiB free. Verify writer creation and snapshot saves. |
| Settings/startup | Alert options not applied consistently; obsolete sample interval; fallback startup command remained after disable | Wire alert preferences into engine/UI, remove sample-interval control/data, persist camera index, scrollable settings, disable both shortcut and fallback command. |
| Service | Separate behavior and unquoted executable command path | Shared engine, quoted service command line, updated continuous-monitor description. Account/profile/DPAPI/Session 0 limitations are explicitly documented. |
| Packaging | Bundled icon omitted; model verification existed only as a comment in the spec | Bundle icon and reject any unverified ONNX model at packaging time; preserve optional model-free development builds. Model search includes source and frozen `models/` directories. |
| Startup | Model download/inference initialization happened at import | Explicit worker initialization; dashboard startup and tests do not require network/models/camera. |
| Dependencies | pywin32 blocked non-Windows installation; native version assumptions | Platform-marker pywin32, supported core version bounds, MSS minimum aligned with the used API; dependency consistency/advisory checks. |
| Documentation | Privacy notice incorrectly excluded automatic screen capture and promised duty cycling | Rewritten README/privacy/release-risk documents disclose continuous camera and event-triggered screen/audio capture, retained media, spoofing and validation limitations. Earlier reports marked historical. |

## Runtime parameters

Defaults are centralized in config.py:

- Analysis: maximum 8 Hz; one YuNet pass, long side at most 960 pixels.
- Candidate detector confidence > 0.5 (YuNet floor 0.5); face minimum side
  32 pixels. Owner exclusion is independent of detection confidence.
- Enrollment: one face, confidence >= 0.9, minimum side 80 pixels,
  brightness/sharpness gates; 24 live samples.
- Unknown confirmation: 3 consecutive observations.
- Track grace: 3 seconds; scene-event cooldown: 20 seconds.
- Stale recording timeout: default 10 seconds, configurable 3–120.
- Camera reconnect delay: 5 seconds after failure; 10 failed reads before reconnect.
- Snapshot: once per event, not per frame.
- Activity list: maximum 100 entries; ephemeral tracks expire.
- OpenCV worker thread count capped at 2; camera remains open until stop.

These are engineering defaults, **not measured accuracy guarantees**. The
scene cooldown can delay a distinct new arrival; IoU tracks can split/merge
under difficult motion. SFace has no liveness capability. See residual risks.

## Validation evidence

Final automated run:

```text
python -m unittest discover -s tests -v
Ran 162 tests
OK (skipped=8)
```

**154 passed, 8 skipped, 0 failures/errors.** The suite was rerun repeatedly
through implementation, including after persistence/resource/media fixes.

Coverage includes:

- Known-only frames produce no alerts or recordings.
- Mixed known/unknown frames are classified independently.
- Continuously visible unknown produces one event/snapshot/recording.
- Single-frame false detections, short gaps, confirmation, cooldown and re-entry.
- Unknown departure stops recording; known faces do not sustain it.
- Camera reconnect, inference/start failure, missing screen, low disk and final cleanup.
- Correct box/landmark scaling, invalid embeddings and incompatible feature dimensions.
- Append/rename/delete primitives, missing names, corrupt enrollment, stable thumbnails.
- Consent/cancel handling, multi-face enrollment rejection and real landmark usage.
- Atomic write failures and encryption failures preserve existing data.
- Real OpenCV AVI writing/reopening; real ffmpeg short-audio/long-video muxing.
- Responsive dashboard/face management, themes and layout bounds.
- Existing model-pinning, audit/log hygiene, corruption and permission-helper regressions.

The eight skips are Windows service/integration checks and an ACL check not
available on this host. Windows tests use real DPAPI. **Linux tests use an
explicit test-only authenticated DPAPI adapter** in tests/support.py; it is
never imported by the application. Tests isolate personal data in temporary
folders and do not enroll real people.

Additional executed checks:

| Check | Result |
|---|---|
| `ruff check --select F --exclude tests .` | No production undefined-name/unused-import findings |
| `python -m compileall` (excluding generated environments/builds) | Passed |
| `python -m pip check` | No broken installed requirements |
| Bandit over production modules, medium/high severity | No medium/high findings |
| `pip-audit -r requirements.txt --vulnerability-service pypi` | No known advisories in dependencies resolved for this Linux environment; Windows-only packages are not certified by this run |
| Qt offscreen source startup, dashboard, faces, Add Face, settings and graceful event-loop exit | Passed; screenshots inspected during development |
| PyInstaller development build | Succeeded on Linux with a matching dynamically linked CPython 3.11.2 runtime |
| Packaged desktop launch/restart smoke | Two launches remained alive for six seconds each with empty stderr; smoke processes were then explicitly terminated |

The minimal sandbox initially lacked native Qt/GL libraries and CPython's
shared library. Native test/build dependencies were provisioned outside the
tracked source. An initial bundle built against mismatched Python builtin
module metadata failed (`_struct`); rebuilding with a matching dynamic
interpreter resolved it. No sandbox libraries, models, captured data or
large build outputs are included in the commit.

CI retains Windows test/security/build jobs and adds Ubuntu Python 3.11/3.13
checks. Remote CI was configured, **not observed running** in this session.

## Not validated here / release gates

- No physical webcam, microphone, interactive Windows desktop or Windows SCM
  is present. Actual model/camera enrollment, recognition accuracy, driver
  behavior, permissions, ACLs, per-user DPAPI and service startup/shutdown
  need target-device testing.
- The permitted network environment excludes the official model-media host;
  pinned model artifacts were not available. No unverified model was loaded.
  Mocked inference is not an accuracy or model-performance benchmark.
- The successful bundle is a **Linux development smoke artifact**, not a
  Windows installer or a signed release. Some optional Linux desktop/audio
  plugin libraries are absent in this headless host; offscreen UI works.
- Recognition accuracy, realistic CPU/FPS, long-duration memory/thermal usage,
  dark/backlit/occluded faces and photo/video spoofing are not certified.
- Existing vectors created by the previous fabricated-landmark implementation
  are preserved, but unreliable identities may require explicit re-enrollment.
- Media retention remains manual, media/thumbnails are not encrypted, and
  a same-account attacker can modify local logs. No blanket production
  security or bug-free guarantee is made.

See GONOGO.md for the concrete target-device validation checklist.

## Git delivery

All implementation, tests and documentation are committed on the assigned
working branch `arena/9b0492fd-sentinelface`. This workspace does not permit
switching or committing directly to main. No unrelated work was overwritten,
no force push was used, and generated artifacts remain untracked/ignored.

## Follow-up: Windows executable delivery (2026-11-26)

The first remote Windows run exposed a platform-font layout regression:
Manage Faces could force a minimum window width of 1119 pixels despite the
720-pixel layout requirement. Face management now has the same scrollable
page containment as the dashboard, and status messages wrap. The assertion
was preserved, not relaxed. The regression runner also publishes individual
failures as GitHub check annotations for easier diagnosis.

Validated source commit: `5e8f880ad5b5f54dec5683ddf1d272091c0b72d5`.
[Windows build and checks](https://github.com/saadmajeed01/SentinelFace/actions/runs/45803674242)
completed successfully:

- Windows Python 3.13 regression test job, Bandit, Semgrep, pip-audit and
  secret/history scanning all passed.
- Ubuntu Python 3.11 and 3.13 regression jobs passed.
- Both official pinned models were fetched and verified on the Windows runner.
- Windows PyInstaller GUI and service builds succeeded and were uploaded.

Download the `sentinelface-build` artifact:
https://github.com/saadmajeed01/SentinelFace/actions/runs/45803674242/artifacts/15107464533

The ZIP contains the desktop `SentinelFace.exe` and the service directory.
It is approximately 310 MB, expires 2027-02-24, and its artifact SHA-256 is
`e2809a6a69178fcb7a6f166f278ace124d985be2ef6cb606d445dba81c597129`.
No Python installation is needed to use the extracted desktop executable.

This supersedes the earlier *remote CI not observed / Windows build not
produced* limitations for the validated commit. It does not certify actual
webcam accuracy, liveness, or interactive service sessions. The v2.1 installer
is published as a GitHub Release with `SHA256SUMS.txt`; it is unsigned until a
code-signing certificate is configured in repository secrets, at which point CI
also verifies the downloaded installer's Authenticode signature on a clean
machine before publishing.
