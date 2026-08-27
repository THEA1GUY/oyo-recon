"""Survive ephemeral hosting (Render free wipes the disk on every restart).

Strategy: after anything important changes, zip the whole state — database,
input files, outputs — and push it to a Supabase Storage bucket (free tier).
On boot, if the disk looks fresh (no database), pull the last backup down.
A platform restart then costs ~30 seconds, not the records.

Off by default: without SUPABASE_URL + SUPABASE_KEY in the environment this
module does nothing, so local use is unchanged.
"""
from __future__ import annotations

import io
import os
import threading
import zipfile
from pathlib import Path

from .config import settings

_OUTPUT_KEEP = ("_last_reconcile.json", "_last_plan.txt",
                "oyo_reconciliation.xlsx", "accountant_report.txt")


def available() -> bool:
    return bool(os.getenv("SUPABASE_URL") and os.getenv("SUPABASE_KEY"))


def _object_url() -> str:
    base = os.getenv("SUPABASE_URL", "").rstrip("/")
    bucket = os.getenv("SUPABASE_BUCKET", "oyorecon")
    return f"{base}/storage/v1/object/{bucket}/backup.zip"


def _headers() -> dict:
    return {"Authorization": f"Bearer {os.getenv('SUPABASE_KEY')}"}


def make_zip() -> bytes:
    """The whole state as one zip: db + data files + the kept outputs.

    Per-user folders (data/<username>/, output/<username>/) are walked
    recursively, so a backup taken on a multi-user box restores everyone's
    uploads and caches — not just the top level.
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        if settings.db_path.exists():
            z.write(settings.db_path, "oyorecon.db")
        if settings.data_dir.exists():
            for f in sorted(settings.data_dir.rglob("*")):
                if f.is_file():
                    rel = f.relative_to(settings.data_dir)
                    z.write(f, f"data/{rel.as_posix()}")
        for name in _OUTPUT_KEEP:
            p = settings.output_dir / name
            if p.exists():
                z.write(p, f"output/{name}")
    return buf.getvalue()


def apply_zip(blob: bytes) -> int:
    """Unpack a backup onto disk. Only the three known locations are written —
    a hostile zip cannot place files anywhere else."""
    n = 0
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        for member in z.namelist():
            if member == "oyorecon.db":
                dest = settings.db_path
            elif member.startswith("data/"):
                # keep the per-user subfolder structure: data/<username>/file
                rel = Path(member).relative_to("data")
                if any(part in ("..", "") or part.startswith("..")
                       for part in rel.parts):
                    continue
                dest = settings.data_dir / rel
            elif member.startswith("output/") and Path(member).name in _OUTPUT_KEEP:
                dest = settings.output_dir / Path(member).name
            else:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(z.read(member))
            n += 1
    return n


def backup_now() -> bool:
    """Push the state to the bucket. Never raises — a failed backup is logged,
    not fatal (the app keeps working on its local copy)."""
    if not available():
        return False
    import httpx
    try:
        blob = make_zip()
        r = httpx.post(_object_url(), content=blob,
                       headers={**_headers(), "Content-Type": "application/zip",
                                "x-upsert": "true"},
                       timeout=120)
        ok = r.status_code in (200, 201)
        print(f"[backup] push {'ok' if ok else r.status_code} "
              f"({len(blob) // 1024} KB)")
        return ok
    except Exception as e:  # noqa: BLE001 — backup must never kill the app
        print(f"[backup] push failed: {type(e).__name__}: {e}")
        return False


def backup_async() -> None:
    """Fire-and-forget backup so requests never wait on the upload."""
    if available():
        threading.Thread(target=backup_now, daemon=True).start()


def restore_if_fresh() -> bool:
    """On boot with an empty disk (no database), pull the last backup down.
    A machine that already has its database is left strictly alone."""
    if not available() or settings.db_path.exists():
        return False
    import httpx
    try:
        r = httpx.get(_object_url(), headers=_headers(), timeout=120)
        if r.status_code != 200:
            print(f"[backup] no backup to restore ({r.status_code})")
            return False
        n = apply_zip(r.content)
        print(f"[backup] restored {n} file(s) from the bucket")
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[backup] restore failed: {type(e).__name__}: {e}")
        return False
