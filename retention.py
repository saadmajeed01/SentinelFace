"""Bounded media retention for recordings and snapshots.

Two independently configurable limits:

* ``max_age_days`` -- delete media older than N days (0 disables).
* ``max_size_mib`` -- keep the combined size of each directory under N MiB
  by deleting oldest-event-first (0 disables).

Safety rules (fail closed):

* Only regular files *inside* the configured roots are ever considered.
  Paths that resolve outside a root are never deleted.
* A file that belongs to an active/mid-write session is skipped: callers
  pass ``active_paths`` (or an ``is_active`` predicate), and every file
  modified within ``GRACE_SECONDS`` is also treated as in-flight.
* Deletion is two-phase: the file is atomically renamed into a quarantine
  trash directory (same filesystem) before it is unlinked, so a crash can
  never leave a half-deleted media file.  ``purge_trash=False`` leaves the
  quarantined files for inspection.
* Every sweep is audited with counts only (no paths -- logging hygiene).
"""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

import config
import security

DEFAULT_MAX_SIZE_MIB = 2048   # 0 = disabled
DEFAULT_MAX_AGE_DAYS = 90     # 0 = disabled
GRACE_SECONDS = 300           # don't touch files modified in the last 5 min
TRASH_NAME = ".sf_retention_trash"

# Module-level defaults; callers (settings dialog) may override at runtime.
MAX_SIZE_MIB = DEFAULT_MAX_SIZE_MIB
MAX_AGE_DAYS = DEFAULT_MAX_AGE_DAYS

_TRASHES: set[Path] = set()


def _within(path: Path, root: Path) -> bool:
    """True when ``path`` resolves to a location inside ``root``."""
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def _iter_files(roots):
    """Yield regular files under ``roots`` (excluding quarantine dirs)."""
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            try:
                if not path.is_file():
                    continue
            except OSError:
                continue
            # Never treat quarantined files as live media.
            if TRASH_NAME in path.parts:
                continue
            yield path


def _trash_for(root: Path, trash_dir=None) -> Path:
    if trash_dir is not None:
        trash = Path(trash_dir)
    else:
        trash = root / TRASH_NAME
    # Keep the trash inside the configured root so the rename stays on the
    # same filesystem and can never delete outside the data directory.
    if not _within(trash, root):
        trash = root / TRASH_NAME
    return trash


def _quarantine(path: Path, root: Path, trash_dir=None) -> Path:
    """Atomically rename ``path`` into the quarantine trash; return new path."""
    trash = _trash_for(root, trash_dir)
    trash.mkdir(parents=True, exist_ok=True)
    security.harden(trash)
    destination = trash / path.name
    if destination.exists():
        # Avoid clobbering an earlier quarantine of the same name.
        destination = trash / f"{path.stem}_{int(time.time() * 1000)}{path.suffix}"
    os.replace(path, destination)
    _TRASHES.add(trash)
    return destination


def empty_trash(roots=None, trash_dir=None) -> int:
    """Permanently remove previously quarantined files.  Returns count."""
    roots = list(roots or [config.RECORD_DIR, config.SNAPSHOTS_DIR])
    removed = 0
    for root in roots:
        trash = _trash_for(Path(root), trash_dir)
        if not trash.is_dir():
            continue
        for item in trash.iterdir():
            try:
                if item.is_dir():
                    shutil.rmtree(item)
                else:
                    item.unlink()
                removed += 1
            except OSError:
                continue
        if not any(trash.iterdir()):
            shutil.rmtree(trash, ignore_errors=True)
            _TRASHES.discard(trash)
    if removed:
        security.audit("retention_trash_emptied", count=removed)
    return removed


def sweep(record_dir=None, snapshots_dir=None, *,
          max_size_mib=None, max_age_days=None,
          active_paths=None, is_active=None, now=None,
          dry_run=False, grace_seconds=None,
          purge_trash=True, trash_dir=None, audit=True) -> dict:
    """Apply retention limits to recordings and snapshots.

    Returns a report dict with ``deleted``, ``kept``, ``skipped``,
    ``freed_bytes``, ``dry_run`` and ``errors`` keys.  ``deleted`` entries
    are dicts ``{"name": ..., "bytes": ..., "reason": ...}`` (names only,
    no absolute paths).  The function is idempotent: a second sweep with no
    newly aged files deletes nothing.
    """
    records = Path(record_dir or config.RECORD_DIR)
    snapshots = Path(snapshots_dir or config.SNAPSHOTS_DIR)
    roots = [records, snapshots]
    if max_size_mib is None:
        max_size_mib = MAX_SIZE_MIB
    if max_age_days is None:
        max_age_days = MAX_AGE_DAYS
    if grace_seconds is None:
        grace_seconds = GRACE_SECONDS
    current = time.time() if now is None else float(now)

    active = set()
    for candidate in (active_paths or ()):
        try:
            active.add(Path(candidate).resolve())
        except OSError:
            continue

    report = {"deleted": [], "kept": [], "skipped": [], "freed_bytes": 0,
              "dry_run": bool(dry_run), "errors": []}

    candidates = []
    for path in _iter_files(roots):
        resolved = None
        try:
            resolved = path.resolve()
            if not any(_within(path, root) for root in roots):
                report["skipped"].append({"name": path.name, "reason": "outside_root"})
                continue
            if resolved in active or (is_active is not None and is_active(path)):
                report["skipped"].append({"name": path.name, "reason": "active"})
                continue
            stat = path.stat()
        except OSError as exc:
            report["errors"].append({"name": path.name,
                                     "reason": type(exc).__name__})
            continue
        age = current - stat.st_mtime
        if age < grace_seconds:
            report["skipped"].append({"name": path.name, "reason": "recent"})
            continue
        owner_root = records if _within(path, records) else snapshots
        candidates.append({
            "path": path, "root": owner_root, "size": stat.st_size,
            "mtime": stat.st_mtime, "age_days": age / 86400.0,
        })

    to_delete = {}
    # 1) Age-based deletions.
    if max_age_days and max_age_days > 0:
        for item in candidates:
            if item["age_days"] >= max_age_days:
                to_delete[item["path"]] = "age"

    # 2) Size-based deletions (oldest event first), per root.
    if max_size_mib and max_size_mib > 0:
        limit = max_size_mib * 1024 * 1024
        for root in roots:
            group = [i for i in candidates if i["root"] == root]
            # Age-doomed files are already going away; don't charge their
            # bytes against the size budget (that would delete extra files).
            total = sum(i["size"] for i in group if i["path"] not in to_delete)
            if total <= limit:
                continue
            # Process the oldest files first, skipping ones already doomed by
            # age (they don't help reduce the remaining footprint twice).
            for item in sorted(group, key=lambda i: (i["mtime"], str(i["path"]))):
                if total <= limit:
                    break
                if item["path"] in to_delete:
                    continue
                to_delete[item["path"]] = "size"
                total -= item["size"]

    # 3) Apply deletions via two-phase quarantine.
    for item in sorted(candidates, key=lambda i: (i["mtime"], str(i["path"]))):
        path = item["path"]
        reason = to_delete.get(path)
        if reason is None:
            report["kept"].append({"name": path.name, "bytes": item["size"]})
            continue
        entry = {"name": path.name, "bytes": item["size"], "reason": reason}
        if dry_run:
            report["deleted"].append(dict(entry, dry_run=True))
            report["freed_bytes"] += 0
            continue
        try:
            quarantined = _quarantine(path, item["root"], trash_dir)
            if purge_trash:
                if quarantined.is_dir():
                    shutil.rmtree(quarantined)
                else:
                    quarantined.unlink()
            report["deleted"].append(entry)
            report["freed_bytes"] += item["size"]
        except OSError as exc:
            report["errors"].append({"name": path.name,
                                     "reason": type(exc).__name__})
            # The original file is still present (rename/unlink failed) --
            # report it as kept rather than silently losing it.
            report["kept"].append({"name": path.name, "bytes": item["size"]})

    if audit:
        security.audit("retention_sweep", deleted=len(report["deleted"]),
                       kept=len(report["kept"]),
                       skipped=len(report["skipped"]),
                       freed=report["freed_bytes"],
                       dry_run=bool(dry_run),
                       max_age_days=max_age_days,
                       max_size_mib=max_size_mib)
    return report


__all__ = [
    "DEFAULT_MAX_SIZE_MIB", "DEFAULT_MAX_AGE_DAYS", "MAX_SIZE_MIB",
    "MAX_AGE_DAYS", "GRACE_SECONDS", "TRASH_NAME", "sweep", "empty_trash",
]
