"""Serve the real app against a throwaway database, for browser-checking a page.

Every Phase 4 page has to be opened in a real browser before it ships — a page
that renders in tests can still be blank on screen. This exists because doing
that safely is not obvious:

  * `settings.db_path` is a frozen dataclass field with NO env override, so a
    plain `uvicorn oyorecon.web:app` writes into the dev `oyorecon.db`.
  * `storage`, `service` and `web` each hold their OWN reference to the settings
    singleton (`from .config import settings`), so patching one leaves the other
    two pointing at the real database. This is the same trap
    `tests/test_web.py::_tmp_output` documents.

Usage:

    .venv\\Scripts\\python.exe tools/smoke_serve.py            # temp dir, port 8899
    .venv\\Scripts\\python.exe tools/smoke_serve.py --port 9001 --dir C:\\tmp\\oyo

It seeds one admin (smoke / smoketest1234) so the account card has a name and a
role to show, and prints the credentials on startup. Nothing it touches is
inside the repo.
"""
from __future__ import annotations

import argparse
import dataclasses
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

USER, PASSWORD = "smoke", "smoketest1234"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--port", type=int, default=8899)
    ap.add_argument("--dir", default="",
                    help="data directory (default: a fresh temp dir)")
    args = ap.parse_args()

    tmp = Path(args.dir) if args.dir else Path(tempfile.mkdtemp(prefix="oyo-smoke-"))
    (tmp / "data").mkdir(parents=True, exist_ok=True)
    db = tmp / "smoke.db"

    import oyorecon.auth as auth
    import oyorecon.service as service
    import oyorecon.storage as storage
    import oyorecon.web as web

    storage.settings = dataclasses.replace(storage.settings, db_path=db)
    service.settings = dataclasses.replace(service.settings, db_path=db,
                                           data_dir=tmp / "data",
                                           output_dir=tmp)
    web.settings = dataclasses.replace(web.settings, db_path=db, output_dir=tmp)
    # The session secret would otherwise be written next to the app and shared
    # with the dev server, so a smoke run would silently invalidate real logins.
    auth._SECRET_FILE = tmp / ".oyorecon_secret"

    conn = storage.connect()
    if storage.user_count(conn) == 0:
        pass_hash, salt = auth.hash_password(PASSWORD)
        storage.create_user(conn, USER, pass_hash, salt, role="admin",
                            display_name="Smoke Tester")
    conn.close()

    print(f"data dir : {tmp}")
    print(f"database : {db}")
    print(f"sign in  : {USER} / {PASSWORD}")
    print(f"url      : http://127.0.0.1:{args.port}/", flush=True)

    import uvicorn
    uvicorn.run(web.app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
