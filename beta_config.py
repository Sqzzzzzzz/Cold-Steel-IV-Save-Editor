"""Separate beta profile: read stable resources once, never write to stable profile.

The beta works from existing installed-game data but is safe to test alongside
v7.0.1. No save game files are copied or modified during migration.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile

BETA_FOLDER = 'CS4InventoryEditor_BETA'
STABLE_FOLDER = 'CS4InventoryEditor'
CATALOG_FILES = ('settings.json','catalog_scanned.json','catalog_english.json','catalog_overrides.json')
MAX_CATALOG = 12 * 1024 * 1024


def user_root() -> Path:
    return Path(os.environ['APPDATA']) if os.environ.get('APPDATA') else Path.home()/'.config'


def beta_dir() -> Path:
    return user_root()/BETA_FOLDER


def _seed_file(source: Path, destination: Path, limit: int) -> None:
    if (destination.exists() or not source.is_file() or source.is_symlink()
            or source.stat().st_size > limit):
        return
    # Another instance can create settings between the existence check and
    # publication. Only publish a complete file, without replacing that edit.
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as stage:
        temporary = Path(stage.name)
    try:
        shutil.copyfile(source, temporary)
        try:
            if os.name == 'nt':
                temporary.rename(destination)
            else:
                os.link(temporary, destination)
        except FileExistsError:
            pass
    finally:
        temporary.unlink(missing_ok=True)


def seed_beta_profile() -> Path:
    """One-time selective copy of known settings/cache files from stable profile."""
    stable=user_root()/STABLE_FOLDER
    beta=beta_dir()
    beta.mkdir(parents=True,exist_ok=True)
    for name in CATALOG_FILES:
        _seed_file(stable/name, beta/name, MAX_CATALOG)
    old_icons=stable/'icons'/'original'
    new_icons=beta/'icons'/'original'
    if old_icons.is_dir():
        new_icons.mkdir(parents=True,exist_ok=True)
        for source in old_icons.glob('*.png'):
            _seed_file(source, new_icons/source.name, 2*1024*1024)
    return beta
