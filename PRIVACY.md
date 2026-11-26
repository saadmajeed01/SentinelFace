# SentinelFace — Privacy and local data retention

Updated 2026-11-26 for continuous unknown-face monitoring. This document
supersedes earlier duty-cycle and automatic-pose descriptions.

## What runs and when

The camera remains **on continuously while monitoring**. Detection and
recognition run on-device. Positively recognized enrolled faces do not
create unknown-face alerts. Confirmed unknown faces can automatically start
**camera video, screen recording and microphone audio**, when available.
One snapshot is stored per event, with confirmation/tracking/cooldown rules
to avoid frame-by-frame duplicates. Stop monitoring to release the camera.

Enrollment requires consent before camera startup. Add Face captures one
person's actual face and stores real SFace embeddings. The preview contains
only that face crop or the actual camera capture; no synthetic sample faces
are used. Enrollment is optional; without enrolled people, every sufficiently
confirmed detected face is unknown.

Use only on equipment you are authorized to monitor and obtain all consent
required by local law, including recording bystanders, screen contents and
conversations. Enrollment consent is not a substitute for recording consent.

## Local data

All data is under `%LOCALAPPDATA%\SentinelFace` for the account running the
process. There is no cloud account, telemetry, biometric upload or backend.

| Data | Location | Protection |
|---|---|---|
| Face embeddings, names, person IDs and model identifier | `owner.npz` | Windows per-user DPAPI encryption plus ACL |
| Enrollment face crops | `faces/person_<id>.png` | User/SYSTEM file ACL; **not encrypted** |
| Unknown-event camera snapshots | `snapshots/` | ACL; **not encrypted** |
| Camera/screen video and microphone audio | `Recordings/` | ACL; **not encrypted** |
| Recognition/camera/theme/startup preferences | `settings.json` | Validated, atomic writes and ACL |
| Audit/lifecycle/diagnostic information | `audit.log`, `guard.log`, `sentinel.log`, `state.json`, PID files | Local files, ACL hardening |

Recordings contain screen contents even though screen capture is not used
for recognition. Audio/video muxing uses the bundled local ffmpeg process;
failed muxing retains originals. The audio buffer has a 15-minute memory cap.

Biometric save fails if DPAPI encryption fails; there is no plaintext save
fallback. Compatible legacy NPZ data is retained and migration to encryption
is attempted. Legacy pickle/object labels are never unpickled: unsafe labels
may be dropped while usable embeddings are retained. Existing embeddings
from the earlier synthetic-landmark implementation remain readable, but may
need replacement if they do not recognize reliably; no data format can
repair incorrectly captured facial landmarks retroactively.

DPAPI ties data to the Windows account. A LocalSystem service does not use
the interactive user's profile/keys automatically. Microsoft Store Python
path virtualization can prevent external ACL tooling from verifying files;
DPAPI remains required for saves.

## Retention and deletion

There is **no automatic media retention deadline or disk-space cleanup**.
Recordings, snapshots, face crops and logs remain until removed by the user.
Monitor available space. Disabling alerts does not disable event recording;
stop monitoring to stop capture.

- **Manage Faces → Remove Selected / Remove All** removes enrollment and
  associated optional thumbnails, while retaining recordings.
- **Rename** changes the encrypted display label without replacing samples.
- **Erase All Data…** requests deletion of enrollment, thumbnails, recordings,
  snapshots, logs and runtime state after two confirmations. Models and
  non-biometric preferences are retained. A fresh minimal erasure audit event
  may be created; locked files or incomplete cleanup are reported.
- Windows backups, external copies and filesystem recovery are outside this
  application's control. File deletion is not a guarantee of secure wiping.

The GUI stops monitoring before face management or erasure to avoid racing
open files. Separately running service/CLI instances must also be stopped.

## Logs and network

Application code does not log face embeddings, images, raw audio or face
names. Audit fields are short scalar event metadata; Path objects are reduced
to basenames and strings truncated. Diagnostic errors may include local code
or recording paths. Logs are local and are **not tamper-proof** against an
attacker using the same Windows account.

Network activity is limited to allowlisted prerequisite/model downloads.
Model files are SHA-256-pinned before loading and at packaging time. Missing
models block monitoring rather than falling back to body-triggered alerts.
No personal capture is transmitted by the application.

## Limits

Recognition can make mistakes. Unknown tracks use short-lived spatial
association, not persistent identification; detection failures, occlusion,
re-entry, crossings and lighting changes may affect events. There is no
liveness/anti-spoofing guarantee. See [RESIDUAL_RISKS.md](RESIDUAL_RISKS.md)
and [AUDIT.md](AUDIT.md) before deployment.
