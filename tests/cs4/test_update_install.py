"""Use real Windows file operations on expendable files, without launching a process."""
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import update_install as installer
from update_client import Release


RELEASE = Release('1.2.0', 'Release notes', 123)
PAYLOAD = b'next editor'
WINDOWS_ONLY = pytest.mark.skipif(os.name != 'nt', reason='Requires the Windows update lock')


@pytest.fixture
def editor(tmp_path, monkeypatch):
    directory = tmp_path / 'Редактор CS4'
    directory.mkdir()
    target = directory / 'My editor.exe'
    target.write_bytes(b'current editor')
    monkeypatch.setattr(installer, 'sys', SimpleNamespace(executable=str(target), frozen=True))
    monkeypatch.setattr(installer, 'subprocess', SimpleNamespace(run=Mock(), Popen=Mock()))
    monkeypatch.delenv('CS4_PREVIOUS_BUILD', raising=False)

    def download(release, path, progress, cancelled):
        assert release == RELEASE and path.parent.parent == directory
        path.write_bytes(PAYLOAD)
        return hashlib.sha256(PAYLOAD).hexdigest()

    def self_test(args, *, env, cwd, check, timeout):
        assert Path(args[0]).read_bytes() == PAYLOAD
        assert args[1:3] == ['--self-test', '--self-test-report']
        assert check and timeout > 0
        assert env['PYINSTALLER_RESET_ENVIRONMENT'] == '1'
        assert env['QT_QPA_PLATFORM'] == 'windows'
        report = Path(args[3])
        assert report.parent == Path(cwd) == Path(env['APPDATA'])
        result = {'status': 'passed', 'version': RELEASE.version, 'frozen': True}
        report.write_text(json.dumps(result), encoding='utf-8')

    monkeypatch.setattr(installer, 'download_update', download)
    installer.subprocess.run.side_effect = self_test
    return target


def prepare(cancelled=lambda: False):
    return installer.prepare_update(RELEASE, lambda received, total: None, cancelled)


def assert_original_only(editor):
    assert editor.read_bytes() == b'current editor'
    assert list(editor.parent.iterdir()) == [editor]


def test_source_mode_never_overwrites_python(editor):
    installer.sys.frozen = False
    with pytest.raises(RuntimeError):
        prepare()
    installer.subprocess.run.assert_not_called()
    assert_original_only(editor)


@WINDOWS_ONLY
def test_install_restarts_verified_editor_and_cleans_up_predecessor(editor, monkeypatch):
    baseline = editor.stat()
    update = prepare()
    installer.subprocess.run.assert_called_once()
    assert editor.read_bytes() == b'current editor'
    update.install(baseline)
    update.discard()
    assert editor.read_bytes() == PAYLOAD
    installer.subprocess.Popen.assert_called_once()
    args, kwargs = installer.subprocess.Popen.call_args
    assert args == ([str(editor)],) and Path(kwargs['cwd']) == editor.parent
    assert kwargs['env']['PYINSTALLER_RESET_ENVIRONMENT'] == '1'
    previous, = editor.parent.glob('*.previous')
    assert previous.read_bytes() == b'current editor'
    monkeypatch.setenv('CS4_PREVIOUS_BUILD', kwargs['env']['CS4_PREVIOUS_BUILD'])
    installer.cleanup_previous()
    assert list(editor.parent.iterdir()) == [editor]


@WINDOWS_ONLY
def test_cleanup_retries_on_exit_when_previous_executable_was_busy(editor, monkeypatch):
    token = 'a' * 32
    previous = editor.with_name(f'.{editor.name}.{token}.previous')
    previous.write_bytes(b'old editor')
    monkeypatch.setenv('CS4_PREVIOUS_BUILD', token)
    with previous.open('rb'):
        installer.cleanup_previous()
        assert previous.exists()
    installer.cleanup_previous()
    assert 'CS4_PREVIOUS_BUILD' not in os.environ
    assert_original_only(editor)


@WINDOWS_ONLY
def test_cleanup_ignores_invalid_tokens_and_unrelated_backups(editor, monkeypatch):
    previous = editor.with_name(f'.{editor.name}.unrelated.previous')
    previous.write_bytes(b'keep this file')
    monkeypatch.setenv('CS4_PREVIOUS_BUILD', 'unrelated')
    installer.cleanup_previous()
    assert previous.read_bytes() == b'keep this file'
    assert editor.read_bytes() == b'current editor'


@WINDOWS_ONLY
@pytest.mark.parametrize('bad_status', [
    {'status': 'failed'}, {'version': '1.0.0'}, {'frozen': False}, {'frozen': 'false'}, {'frozen': 1},
])
def test_unverified_build_discarded_before_restart(editor, bad_status):
    def failed_report(args, **kwargs):
        result = {'status': 'passed', 'version': RELEASE.version, 'frozen': True, **bad_status}
        Path(args[-1]).write_text(json.dumps(result), encoding='utf-8')

    installer.subprocess.run.side_effect = failed_report
    with pytest.raises(ValueError):
        prepare()
    installer.subprocess.Popen.assert_not_called()
    assert_original_only(editor)


@WINDOWS_ONLY
def test_exclusive_download_collision_does_not_remove_another_file(editor, monkeypatch):
    def collision(release, path, progress, cancelled):
        path.write_bytes(b'other writer')
        with path.open('xb'):
            pytest.fail('exclusive open unexpectedly succeeded')

    monkeypatch.setattr(installer, 'download_update', collision)
    with pytest.raises(FileExistsError):
        prepare()
    candidate, = editor.parent.glob('.cs4-update-*/*.exe')
    assert candidate.read_bytes() == b'other writer'
    assert editor.read_bytes() == b'current editor'
    installer.subprocess.run.assert_not_called()
    installer.subprocess.Popen.assert_not_called()


@WINDOWS_ONLY
@pytest.mark.parametrize('during_self_test', [False, True])
def test_cancel_before_or_after_self_test_cleans_up(editor, during_self_test):
    def cancelled():
        return not during_self_test or installer.subprocess.run.called

    with pytest.raises(InterruptedError):
        prepare(cancelled)
    assert installer.subprocess.run.called == during_self_test
    installer.subprocess.Popen.assert_not_called()
    assert_original_only(editor)


@WINDOWS_ONLY
def test_replaced_candidate_blocked_at_install(editor):
    update = prepare()
    update.path.write_bytes(b'different editor')
    with pytest.raises(ValueError):
        update.install(editor.stat())
    update.discard()
    installer.subprocess.Popen.assert_not_called()
    assert_original_only(editor)


@WINDOWS_ONLY
@pytest.mark.parametrize('error', [OSError, ValueError])
def test_restart_failure_restores_old_executable_and_releases_lock(editor, error):
    installer.subprocess.Popen.side_effect = error('restart failed')
    update = prepare()
    with pytest.raises(error, match='restart failed'):
        update.install(editor.stat())
    update.discard()
    assert_original_only(editor)


@WINDOWS_ONLY
def test_blocked_rollback_preserves_competing_file_and_reports_backup(editor, monkeypatch):
    baseline = editor.stat()
    update = prepare()
    rename = Path.rename

    def publish_after_rival(source, destination):
        if source == update.path:
            with editor.open('xb') as rival:
                rival.write(b'competing file')
        return rename(source, destination)

    monkeypatch.setattr(Path, 'rename', publish_after_rival)
    with pytest.raises(RuntimeError) as error:
        update.install(baseline)
    update.discard()
    previous, = editor.parent.glob('*.previous')
    assert str(previous) in str(error.value)
    assert previous.read_bytes() == b'current editor'
    assert editor.read_bytes() == b'competing file'
    installer.subprocess.Popen.assert_not_called()


@WINDOWS_ONLY
def test_second_running_editor_keeps_its_archive_until_exit(editor):
    with installer.running_archive() as original:
        update = prepare()
        with pytest.raises(PermissionError):
            update.install(original)
        assert editor.read_bytes() == b'current editor'
        installer.subprocess.Popen.assert_not_called()
    update.install(original)
    update.discard()
    assert editor.read_bytes() == PAYLOAD


@WINDOWS_ONLY
def test_concurrent_instance_cannot_replace_active_or_newly_updated_editor(editor):
    baseline = editor.stat()
    first, second = prepare(), prepare()

    def race(*args, **kwargs):
        with pytest.raises(FileExistsError):
            second.install(baseline)
        assert editor.read_bytes() == PAYLOAD

    installer.subprocess.Popen.side_effect = race
    first.install(baseline)
    first.discard()
    second.discard()
    # A still-open copy of the old editor may try again once the lock is free.
    retry = prepare()
    with pytest.raises(ValueError):
        retry.install(baseline)
    retry.discard()
    assert editor.read_bytes() == PAYLOAD
    installer.subprocess.Popen.assert_called_once()
    assert not list(editor.parent.glob('.cs4-update-*'))
    assert not list(editor.parent.glob('*.lock'))
