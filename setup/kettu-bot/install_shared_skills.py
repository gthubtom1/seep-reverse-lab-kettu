#!/usr/bin/env python3
"""Install SEEP skills into a shared agent skills directory with backups."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import shutil
from datetime import datetime


def install(source: Path, target: Path, manifest: Path, backup_root: Path) -> dict:
    source, target = source.resolve(), target.resolve()
    if source == target or source in target.parents or target in source.parents:
        raise ValueError("source and shared skill target must be disjoint")
    entries = []
    for item in sorted(source.iterdir()):
        if not item.is_dir() or item.name == "update":
            continue
        children = sorted((p for p in item.iterdir() if p.is_dir()), key=lambda p: p.name) if item.name == "safe-skills" else []
        chosen = children if item.name == "safe-skills" else [item]
        for skill in chosen:
            entries.append((skill.name, skill))
    if len({name.casefold() for name, _ in entries}) != len(entries):
        raise ValueError("duplicate skill directory names after safe-skills flattening")
    target.mkdir(parents=True, exist_ok=True)
    backup = backup_root / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backed = []
    managed = []
    for name, src in entries:
        dst = target / name
        if dst.exists():
            backup.mkdir(parents=True, exist_ok=True)
            saved = backup / name
            if saved.exists():
                raise ValueError(f"backup collision: {saved}")
            shutil.move(str(dst), str(saved))
            backed.append(name)
        shutil.copytree(src, dst, symlinks=True)
        managed.append(name)
    result = {"schema": 1, "source": str(source), "target": str(target),
              "managed_directories": managed, "backup_directory": str(backup) if backed else None,
              "backed_up_directories": backed}
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--backup-root", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(install(args.source, args.target, args.manifest, args.backup_root), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
