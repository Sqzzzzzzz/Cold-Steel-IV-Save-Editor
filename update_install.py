"""Install a verified one-file Windows release next to the running editor."""
from __future__ import annotations

from contextlib import contextmanager, suppress
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import uuid

from update_client import EXECUTABLE, download_update


def windows_build() -> bool:
    return os.name == 'nt' and bool(getattr(sys, 'frozen', False))


@contextmanager
def running_archive():
    """Keep the one-file archive at its original path for late PyInstaller imports."""
    if not windows_build():
        yield None
        return
    # A regular Windows file handle denies rename/delete until the last editor
    # closes its handle. Each instance releases its own only after the UI exits.
    with open(sys.executable, 'rb') as archive:
        yield os.fstat(archive.fileno())


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _environment():
    # A new one-file process must extract its own Python and Qt runtime.
    return {**os.environ, 'PYINSTALLER_RESET_ENVIRONMENT': '1'}


def _verify_build(path: Path, version: str):
    with tempfile.TemporaryDirectory(prefix='cs4-verify-') as folder:
        report = Path(folder) / 'check.json'
        env = _environment()
        # Windows font rendering is part of the packaged editor's self-test.
        env.update(APPDATA=folder, QT_QPA_PLATFORM='windows')
        subprocess.run([str(path), '--self-test', '--self-test-report', str(report)],
                       env=env, cwd=folder, timeout=90, check=True)
        result = json.loads(report.read_text(encoding='utf-8'))
        if (not isinstance(result, dict) or result.get('version') != version
                or result.get('frozen') is not True or result.get('status') != 'passed'):
            raise ValueError('The downloaded editor failed its self-test')


def _previous_path(executable: Path, token: str):
    return executable.with_name(f'.{executable.name}.{token}.previous')


def cleanup_previous():
    """Only the restarted editor removes its uniquely named predecessor."""
    token = os.environ.get('CS4_PREVIOUS_BUILD', '')
    if windows_build() and re.fullmatch('[a-f0-9]{32}', token):
        with suppress(OSError):
            _previous_path(Path(sys.executable), token).unlink(missing_ok=True)
            os.environ.pop('CS4_PREVIOUS_BUILD', None)


@dataclass
class PreparedUpdate:
    path: Path
    digest: str

    def discard(self):
        with suppress(OSError):
            self.path.unlink(missing_ok=True)
            self.path.parent.rmdir()

    def install(self, original: os.stat_result):
        """Run only after Qt exits. The old PyInstaller archive supplies lazy imports."""
        target = Path(sys.executable)
        if not windows_build() or self.path.parent.parent != target.parent:
            raise RuntimeError('Expected a portable Windows installation')
        token = uuid.uuid4().hex
        previous = _previous_path(target, token)
        env = _environment()
        env['CS4_PREVIOUS_BUILD'] = token
        # Exclusive, delete-on-close lock also covers other open editor instances.
        lock_path = target.with_name(target.name + '.update.lock')
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_TEMPORARY
        lock = os.open(lock_path, flags)
        try:
            current = target.stat()
            if (not os.path.samestat(original, current) or original.st_size != current.st_size
                    or original.st_mtime_ns != current.st_mtime_ns or _digest(self.path) != self.digest):
                raise ValueError('Editor changed during update')
            # Windows permits renaming a running EXE. Its name must never be
            # overwritten if another application creates a file in the gap.
            target.rename(previous)
            try:
                self.path.rename(target)
                try:
                    subprocess.Popen([str(target)], cwd=target.parent, env=env)
                except Exception:
                    target.rename(self.path)
                    raise
            except Exception:
                try:
                    previous.rename(target)
                except OSError as error:
                    raise RuntimeError(f'Previous EXE: {previous}') from error
                raise
        finally:
            os.close(lock)


def prepare_update(release, progress, cancelled) -> PreparedUpdate:
    if not windows_build():
        raise RuntimeError('Installation requires the Windows EXE')
    folder = Path(tempfile.mkdtemp(prefix='.cs4-update-', dir=Path(sys.executable).parent))
    path = folder / EXECUTABLE
    downloaded = False
    try:
        digest = download_update(release, path, progress, cancelled)
        downloaded = True
        if cancelled():
            raise InterruptedError()
        if _digest(path) != digest:
            raise ValueError('The staged file changed')
        _verify_build(path, release.version)
        if cancelled():
            raise InterruptedError()
        return PreparedUpdate(path, digest)
    except BaseException:
        with suppress(OSError):
            # The downloader cleans up its own partial writes. On a collision
            # the path belongs to another writer and must be left alone.
            if downloaded:
                path.unlink(missing_ok=True)
            folder.rmdir()
        raise
