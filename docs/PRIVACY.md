# Privacy and data handling

SentinelFace runs on your computer. There is no account, no cloud upload and
no telemetry: face templates, recordings, snapshots and screen captures stay
under `%LOCALAPPDATA%\SentinelFace` (or the portable `SentinelFace` folder).
Activation is offline (see `docs/LICENSING.md`); the app does not phone home.

## What is stored, and where

| Data | Location | Purpose |
| --- | --- | --- |
| Owner face template (embedding) | `owner/owner_embedding.json` | Compare faces locally; never leaves the machine |
| Event snapshots | `snapshots/` | Still image of a confirmed stranger event |
| Session recordings | `recordings/<session>/` | Camera video, screen video and WAV audio for an alert session |
| Settings | `settings.json` | Your preferences (sensitivity, retention, etc.) |
| Logs | `guard.log`, `logs/` | Diagnostics; may contain file paths and event times |
| Media encryption key | `media.key` | Encrypts/decrypts stored recordings and snapshots |

`owner/`, `recordings/`, `snapshots/` and media files are created with a
user+SYSTEM-only ACL on Windows where the API is available. Other local user
accounts should not be able to read them; an administrator or any process
running as you *can*.

## Encryption at rest

Stored recordings, snapshots and audio can be encrypted with a locally
generated 256-bit key (`cryptography` Fernet, or a standard-library fallback
that encrypts the payload with AES-GCM when `cryptography` is available). The
key is stored next to the data in `media.key`.

This **limits casual access** to the files (e.g. when a backup leaks or
another program reads the folder); it is **not** protection against someone
with access to your Windows account, an administrator, or malware running as
you. Do not treat it as a substitute for full-disk encryption or for proper
legal handling of personal data.

Recordings are decrypted in memory only while you play them in the Review
tab. Export writes a decrypted copy to the location you choose — handle that
copy appropriately.

## Retention controls

Settings → *Recording storage* lets you cap how much media is kept (MiB) and
how old it may be (days). `0` disables a limit. Cleanup runs when a recording
session ends and when monitoring starts; the oldest recordings and snapshots
go first, with a short grace period so a session being written is not removed.

These are engineering controls, **not a legal retention guarantee**. You are
responsible for deciding what to keep, for notifying people and for obtaining
any consent required for audio/video recording in your jurisdiction. Deleting
the app folder removes all templates, media, logs and keys.

## Advisory liveness check

If enabled, the app computes weak blink/texture/motion cues and may downgrade
an otherwise matched owner after repeated low-evidence observations. It is not
face authentication and not presentation-attack protection. See
`docs/RESIDUAL_RISKS.md` before enabling it.

## Your choices

* Keep monitoring off when you do not need it.
* Set shorter retention limits and regularly use *Review → Delete*.
* Never enable microphone capture where recording conversations is illegal or
  would breach a workplace policy.
* The owner template is derived from your enrollment images. To revoke it,
  delete `owner/owner_embedding.json` and re-enroll, or delete the app folder.
