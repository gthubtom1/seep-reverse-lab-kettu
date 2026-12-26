#!/usr/bin/env python3
"""Install SEEP skills into a shared agent skills directory with backups."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import runpy


def install(source: Path, target: Path, manifest: Path, backup_root: Path) -> dict:
    helper = Path(__file__).resolve().parents[1] / 'install_receipt.py'
    return runpy.run_path(str(helper))['install_shared'](source, target, manifest, backup_root)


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
