# Residual risks and limitations

This document is deliberately blunt. SentinelFace is a local, heuristic
camera monitor, not a security product or an authentication system.

## Face matching

* SFace similarity is probabilistic. Lighting, pose, age, glasses, masks,
  haircuts and low-resolution cameras cause false negatives; similar-looking
  people cause false positives.
* Enrolling one or two photos does not "teach" the system your face in the
  way a human recognises a friend. Re-enroll when appearance changes.
* The model files are loaded from disk without a signature check. If an
  attacker can replace them, detection results are untrustworthy.
* YuNet can miss real faces (especially at an angle, partially occluded or
  far away). A missed face produces no alert and no recording.

## Advisory liveness signal

The optional liveness cue is **not anti-spoofing and not authentication**:

* YuNet gives a single landmark per eye, so "blink" is a crude proxy.
* A replayed video of a real person blinks and has texture and motion.
* A printed photo, mask or a screen held in front of the camera can satisfy
  the texture and motion heuristics.
* A motionless real person may score low and be temporarily downgraded.

The implementation therefore only *downgrades* a matched owner when several
frames agree, stays neutral when evidence is insufficient, and never promotes
an unknown face. Thresholds are unvalidated heuristics: they need real-device
testing for your camera, lighting and users. If these limitations are not
acceptable, leave the option off.

## Media encryption and keys

Encryption at rest protects stored files from casual readers and leaked
backups, not from someone with your login, an administrator, or malware
running as you. The decryption key lives on the same machine (`media.key`).
If you lose it, encrypted media cannot be recovered. Exported media is
decrypted again and must be handled separately.

## Retention

The MiB/day caps remove old media, but media written within the limits is
kept. Cleanup is not a compliance guarantee: retention obligations, consent,
notification and signage requirements depend on where and how you use the
camera. On a machine that is off or where cleanup cannot run, old media
remains until the next cleanup.

## Licensing

The offline activation key is a *commercial honour-system check*, not a
security boundary. It can be bypassed by someone with local administrator
access or by modifying the app. It deliberately does not phone home, collect
identifiers from the network, or prevent offline use of already-downloaded
models. Do not rely on it to enforce access control or to protect data.

## Other

* Screen capture records whatever is on screen, which can include sensitive
  information from unrelated windows. Disable it or hide sensitive windows.
* Audio recording may be illegal without consent in your jurisdiction.
* Logs can contain paths and timestamps; review them before sharing.
* There are no signed updates and no tamper/anti-debugging protection.
* Running as a Windows service means no desktop is available; screen capture
  is skipped with a warning, while camera monitoring continues.
