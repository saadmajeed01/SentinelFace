# Release readiness — current source revision

Updated 2026-11-26. **Not an unconditional production GO.** Earlier v2.0
sign-off claims do not certify this refactor, Windows packaging, or physical
camera accuracy. Automated validation is recorded in [AUDIT.md](AUDIT.md).

## Gates completed in this workspace

- Continuous shared monitoring engine with known-face exclusion and tested
  unknown-face confirmation, tracking, cooldown and duplicate suppression.
- Focused Add Face workflow; no duplicated enrollment navigation or
  synthetic pose/landmark generation.
- Encrypted-store compatibility, corruption refusal, stable deletion IDs,
  name alignment, settings validation and resource-cleanup regression tests.
- Offscreen Qt startup, navigation, responsive layouts and event-loop exit.
- Local PyInstaller development build (Linux, without bundled face models).
- Static undefined-name/import checks, Bandit medium/high checks and
  dependency advisory checks, with environment limitations documented.

## Required before a production release

1. **Windows target tests:** run the full suite on Python 3.11–3.13, including
   real DPAPI encryption/decryption, ACL assertions and service registration.
   The Linux test adapter does not certify Windows encryption or ACLs.
2. **Verified model build:** fetch and verify both pinned OpenCV models;
   produce the Windows GUI/service executables and installer. Test the
   packaged app without a source checkout or developer Python environment.
3. **Physical webcam QA:** capture actual forward/left/right samples, save,
   restart, rename, delete, and re-enroll. Test bright/dim/backlit conditions,
   multiple known/unknown people, partial occlusion, re-entry and crossings.
   Measure false-accept/false-reject behavior before choosing thresholds.
4. **Monitoring QA:** recognized-only feed creates zero events; a confirmed
   unknown creates one event during continuous presence; a brief detection
   creates none. Check cooldown grouping, stale timeout, snapshots, camera
   unplug/reconnect, camera privacy denial, no microphone, no desktop, full
   disk and application quit during recording/finalization.
5. **Session/account QA:** do not run GUI and service on the same camera.
   Validate the actual service account's profile, DPAPI and Session 0 limits.
   Normal interactive use should prefer login startup.
6. **Operational/security QA:** establish retention/disk-space policy, obtain
   required recording consents, review dependencies, sign Windows artifacts
   and publish artifact hashes. Do not imply liveness or anti-spoof security.

## Block release if

- Any known face reproducibly generates unknown alerts under the approved
  validation conditions, or an enrolled/unknown mixed frame is mishandled.
- Model or enrollment failure is presented as healthy monitoring.
- Camera/microphone remains open after completed stop/cancel/quit.
- Enrollment is silently overwritten, data is written unencrypted, a
  mismatched model is loaded, or media saving fails without visible feedback.
- Windows packaging, service account behavior or consent requirements have
  not been validated for the intended deployment.
