"""Exercise the real Windows entry points offline in disposable directories."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import venv

import pytest


pytestmark = pytest.mark.skipif(os.name != 'nt', reason='Windows batch launchers')
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def project(tmp_path):
    root = tmp_path / 'Проект CS4'
    (root / 'tools').mkdir(parents=True)
    shutil.copyfile(ROOT / 'tools/prepare_venv.bat', root / 'tools/prepare_venv.bat')
    return root


def run_batch(project, name):
    return subprocess.run(
        [os.environ['ComSpec'], '/d', '/c', name], cwd=project, input=b'\n',
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30,
        env={**os.environ, 'PATH': str(Path(os.environ['SystemRoot']) / 'System32'),
             'TEST_PYTHON': sys.executable, 'PIP_NO_INDEX': '1'})


@pytest.mark.parametrize('name', ['Run_Qt_Preview.bat', 'Check_CS4.bat', 'Build_Qt_Preview_EXE.bat'])
def test_launchers_reuse_existing_venv_without_py(project, name):
    shutil.copyfile(ROOT / name, project / name)
    venv.create(project / '.qt-preview-venv', with_pip=False)
    # Keep package installs, test recursion, builds and the GUI out of this check.
    for path in ('pip.py', 'pytest.py', 'qt_window.py', 'tools/build_release.py'):
        (project / path).write_text(
            'import sys\nfrom pathlib import Path\n'
            'assert Path(sys.prefix) == Path.cwd() / ".qt-preview-venv"\n'
            'Path(Path(__file__).stem + ".ran").touch()\n', encoding='ascii')
    result = run_batch(project, name)
    if name.startswith('Build') and sys.version_info[:2] != (3,14):
        assert result.returncode == 1 and b'Python 3.14' in result.stdout
        assert not list(project.glob('*.ran'))
        return
    assert result.returncode == 0, result.stdout
    expected = {'pip.ran', 'build_release.ran' if name.startswith('Build') else 'qt_window.ran'}
    if name.startswith('Check'):
        expected.add('pytest.ran')
    assert {file.name for file in project.glob('*.ran')} == expected


@pytest.mark.parametrize('tag', ['-V:3.14[-64]', '-V:3.14', '-3.14-64'])
def test_first_launch_selects_installed_version_despite_newer_default(project, tag):
    # Emulate both py.exe formats. Use the actual test interpreter to create
    # the disposable environment; no additional Python installation is needed.
    (project / 'py.cmd').write_text(
        '@echo off\n'
        'if "%1"=="-0" (\n'
        '  echo -V:3.15[-64] * Python 3.15\n'
        '  echo -V:3.12 Python 3.12\n'
        f'  echo {tag} Python 3.14\n'
        '  exit /b 0\n'
        ')\n'
        'echo %1 >> selectors.txt\n'
        'if not "%1"=="-3.14" exit /b 1\n'
        'if "%3"=="-m" "%TEST_PYTHON%" -I -m venv --without-pip "%~5"\n'
        'exit /b %errorlevel%\n', encoding='ascii')
    result = run_batch(project, r'tools\prepare_venv.bat')
    assert result.returncode == 0, result.stdout
    assert (project / 'selectors.txt').read_text().split() == ['-3.14', '-3.14']
    assert (project / '.qt-preview-venv/Scripts/python.exe').is_file()


def test_incompatible_default_and_incomplete_environment_are_not_overwritten(project):
    (project / 'py.cmd').write_text(
        '@echo off\nif not "%1"=="-0" echo Unexpected call > unexpected.txt\n'
        'echo -V:3.15[-64] * Python 3.15\n', encoding='ascii')
    assert run_batch(project, r'tools\prepare_venv.bat').returncode == 1
    assert not (project / 'unexpected.txt').exists()
    directory = project / '.qt-preview-venv'
    assert not directory.exists()
    directory.mkdir()
    (directory / 'keep').write_bytes(b'data')
    assert run_batch(project, r'tools\prepare_venv.bat').returncode == 1
    assert (directory / 'keep').read_bytes() == b'data'


def test_release_does_not_create_legacy_environment(project):
    shutil.copyfile(ROOT / 'Build_Qt_Preview_EXE.bat', project / 'Build_Qt_Preview_EXE.bat')
    (project / 'py.cmd').write_text(
        '@echo off\nif not "%1"=="-0" echo Unexpected call > unexpected.txt\n'
        'echo -V:3.10[-64] * Python 3.10\n', encoding='ascii')
    result = run_batch(project, 'Build_Qt_Preview_EXE.bat')
    assert result.returncode == 1 and b'Python 3.14' in result.stdout
    assert not (project/'unexpected.txt').exists()
    assert not (project/'.qt-preview-venv').exists()
