"""Swap the data folder between available datasets.

The app reads whatever is in `data/` (flat). This script moves the current
contents of `data/` into a named backup slot and loads another dataset's files
into `data/` — so you can switch between the real OYO files and the synthetic
Golden Harvest ideal set with one command, without the two sets ever clashing
(two bank statements + two cashbooks would confuse the role detection).

USAGE
    python -m oyorecon.swap_data list
        Show the available datasets and which one is currently loaded.

    python -m oyorecon.swap_data load synthetic
        Put the synthetic (Golden Harvest) ideal set into data/.

    python -m oyorecon.swap_data load real
        Put the real OYO set back into data/.

Datasets live in `datasets/<name>/`; `data/` always holds the ACTIVE set.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DATA = BASE / "data"
DATASETS = BASE / "datasets"

# The real OYO files were moved here when the synthetic set was loaded.
REAL_BACKUP = BASE / "data_real_backup"


def _known_sets() -> list[str]:
    names = sorted(p.name for p in DATASETS.glob("*") if p.is_dir()) if DATASETS.exists() else []
    if REAL_BACKUP.exists() and any(REAL_BACKUP.iterdir()):
        names.append("real")
    return names


def list_sets() -> None:
    active = sorted(p.name for p in DATA.glob("*")) if DATA.exists() else []
    print("Datasets available:")
    for name in _known_sets():
        print(f"  {name}")
    print(f"\nCurrently in data/ ({len(active)} files): {', '.join(active[:5])}{'...' if len(active) > 5 else ''}")


def load(name: str) -> None:
    if name == "real":
        src = REAL_BACKUP
        if not src.exists() or not any(src.iterdir()):
            print(f"No real dataset found at {src}")
            return
    else:
        src = DATASETS / name
        if not src.exists() or not any(src.iterdir()):
            print(f"Dataset {name!r} not found under {DATASETS}")
            list_sets()
            return
    # clear the active folder
    if DATA.exists():
        for f in DATA.iterdir():
            if f.is_file():
                f.unlink()
    else:
        DATA.mkdir(parents=True, exist_ok=True)
    for f in src.iterdir():
        if f.is_file():
            shutil.copy2(f, DATA / f.name)
    print(f"Loaded {name!r} into data/ ({len(list(DATA.glob('*')))} files). Restart the app server to pick it up.")


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if not argv or argv[0] == "list":
        list_sets()
        return 0
    if argv[0] == "load":
        if len(argv) < 2:
            print("usage: python -m oyorecon.swap_data load <name>")
            return 1
        load(argv[1])
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
