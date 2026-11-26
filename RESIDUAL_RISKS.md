# Residual risks and deployment limits

Updated 2026-11-26. These are disclosures, **not blanket risk acceptances**.
See [GONOGO.md](GONOGO.md) for required release gates.

| Risk | Current mitigation / required follow-up |
|---|---|
| No physical camera or Windows host in this workspace | Automated camera/model observations and real local AVI writing are tested; run Windows/physical-camera gates before release. No accuracy, CPU/FPS or false-accept benchmark is claimed. |
| Pinned ONNX model bytes unavailable on this restricted-network host | Import/startup and missing-model errors are tested. Actual YuNet/SFace end-to-end inference needs verified model files. Do not treat mocked inference as model validation. |
| Earlier enrollment used artificial landmarks | Existing encrypted SFace data remains readable, but incorrectly captured vectors cannot be repaired automatically. Replace unreliable identities through Manage Faces; new capture uses genuine landmarks. |
| False recognition and missed faces | Configurable cosine threshold, real aligned samples, quality gates, detector threshold and temporal confirmation. Validate under actual lighting, pose, occlusion and camera conditions. No biometric method is error-free. |
| Photos/video replay can spoof a trusted face | YuNet/SFace provide no liveness or presentation-attack detection. Do not use as authentication or the sole security control. |
| Spatial track loss/crossings | One-to-one IoU tracking, three-second gap grace and scene cooldown. Long gaps, rapid movement or crossings may produce a new track; a different person occupying the same box may be associated with an existing track. Unknown tracks are not persistent biometric identities. |
| Scene cooldown delays new arrivals | Twenty-second event cooldown groups events globally. A new person entering during cooldown may be delayed, although analysis continues and confirmed unknowns sustain an existing recording. |
| Continuous camera changes privacy expectations | Camera/LED remain on during monitoring; dashboard, README and privacy notice disclose it. Stop explicitly when not authorized to capture. |
| Screen/audio capture and bystander consent | Starting monitoring automatically permits event-triggered screen/microphone recording when available. Obtain required consent; enrollment consent alone is insufficient. |
| Media at rest is not encrypted | Embeddings/names use per-user DPAPI; media and thumbnails use owner/SYSTEM ACLs only. Consider BitLocker; a same-account attacker can read media or stop the GUI. |
| Unbounded recording disk retention | Media is user-managed, without automatic cleanup. Audio memory is capped at 15 minutes, but long video sessions consume disk. Monitor space and establish retention policy; failed writers/snapshot saves surface errors. |
| Windows service separation | LocalSystem cannot automatically use interactive-user DPAPI/profile data. Session 0 screen capture may be unavailable. Prefer per-user startup; never let separate processes fight for one camera. |
| Driver and encoder shutdown latency | Cooperative cancellation avoids destroying live threads. Driver opens/reads and ffmpeg finalization may delay completion; GUI stop stays asynchronous, quit waits for safety. ffmpeg calls are bounded to 120 seconds. |
| Missing microphone/desktop/encoder | Camera monitoring continues without screen access (black screen stream) or microphone. Failed mux retains AVI/WAV. Validate actual packaged media playback. |
| No signed Windows release produced here | Linux development bundle is not a Windows installer or Authenticode-signed artifact. Build/sign/test on Windows and publish hashes before distribution. |
| Local logs are not tamper-proof | Audit metadata is sanitized; same-account attackers can modify/delete local logs. Diagnostic logs may expose local paths, but not face vectors/media. |
| Dependency resolution is not fully reproducible | OpenCV is exactly pinned and core libraries have major/minor bounds; there is no full transitive hash lockfile. Advisory scanning should be repeated for every release and Windows-specific dependencies. |
| MSIX Python filesystem virtualization | ACL tooling may not see virtualized paths; DPAPI saves remain mandatory. Validate ACLs with the actual Windows runtime/installer. |

Historical `REPORT_01`–`REPORT_06` describe earlier work and are retained for
traceability. Their old test counts, performance results, duty-cycle claims
and launch conclusions are not evidence for the current source revision.
