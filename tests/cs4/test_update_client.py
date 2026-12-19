"""Exercise the update protocol offline, including interrupted and untrusted downloads."""
from dataclasses import replace
import hashlib
import io
import json
import struct
from urllib.request import Request
import zipfile

import pytest

import update_client as client


def windows_header():
    header = bytearray(256)
    header[:2] = b'MZ'
    struct.pack_into('<I', header, 60, 128)
    struct.pack_into('<4sH', header, 128, b'PE\0\0', 0x8664)
    struct.pack_into('<H', header, 128 + 24, 0x20b)
    struct.pack_into('<H', header, 128 + 24 + 68, 2)
    return bytes(header)


@pytest.fixture
def github(monkeypatch):
    files = {}

    def release(version='1.10.0', packaged_version=None, executable=None):
        name = client._archive_name(version)
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as archive:
            archive.writestr('VERSION.txt', (packaged_version or version) + '\n')
            archive.writestr(client.EXECUTABLE, executable or windows_header())
            archive.writestr('../outside.exe', 'never extract any other member')
        archive_data = data.getvalue()
        checksum = f'{hashlib.sha256(archive_data).hexdigest()}  {name}\r\n'.encode('ascii')
        assets = []
        for filename, payload in ((name, archive_data), (client.CHECKSUM_NAME, checksum)):
            url = client._asset_url(version, filename)
            files[url] = payload
            assets.append({'name': filename, 'browser_download_url': url, 'size': len(payload),
                           'digest': 'sha256:' + hashlib.sha256(payload).hexdigest()})
        return {'tag_name': 'v' + version, 'draft': False, 'prerelease': False, 'assets': assets,
                'body': '## Русский\r\n\r\n- **Новое**\r\n\r\n## English\r\n\r\n- **New**'}

    metadata = release()

    def open_url(url):
        if url == client.LATEST_API:
            return io.BytesIO(json.dumps(metadata).encode())
        return io.BytesIO(files[url])

    monkeypatch.setattr(client, '_open', open_url)
    return metadata, files, release


def download(release, path):
    return client.download_update(release, path, lambda received, total: None, lambda: False)


def test_stable_release_comparison_and_localized_notes(github):
    metadata, _, _ = github
    result = client.check_for_update('1.9.9')
    assert result.version == '1.10.0'
    assert client.release_notes(result.notes, 'ru') == '• Новое'
    assert client.release_notes(result.notes, 'en') == '• New'
    assert client.release_notes('Fallback notes', 'ru') == 'Fallback notes'
    assert client.check_for_update('1.10.0') is None
    assert client.check_for_update('2.0.0') is None
    metadata['prerelease'] = True
    assert client.check_for_update('1.0.0') is None
    metadata.update(draft=True, prerelease=False)
    assert client.check_for_update('1.0.0') is None


@pytest.mark.parametrize('bad_notes', [{'bad': 'data'}, [], 0, False])
def test_malformed_notes_rejected_before_ui(github, bad_notes):
    metadata, _, _ = github
    metadata['body'] = bad_notes
    with pytest.raises(ValueError, match='notes'):
        client.check_for_update('1.0.0')


@pytest.mark.parametrize('field,value', [
    ('draft', None), ('prerelease', 0), ('draft', 'false'), ('tag_name', 123),
    ('assets', None), ('assets', [None]), ('assets', [{}]),
])
def test_unknown_release_schema_is_not_treated_as_stable(github, field, value):
    metadata, _, _ = github
    metadata[field] = value
    with pytest.raises(ValueError):
        client.check_for_update('1.0.0')


def test_null_release_notes_remain_optional(github):
    metadata, _, _ = github
    metadata['body'] = None
    assert client.check_for_update('1.0.0').notes == ''


@pytest.mark.parametrize('bad_url', [
    'https://github.com/other/project/releases/download/v1.10.0/fake.zip',
    'http://release-assets.githubusercontent.com/fake',
    'https://release-assets.githubusercontent.com.example.org/fake',
])
def test_wrong_release_url_and_unsafe_redirects_rejected(github, bad_url):
    metadata, _, _ = github
    asset = metadata['assets'][0]
    original = Request(asset['browser_download_url'])
    asset['browser_download_url'] = bad_url
    with pytest.raises(ValueError):
        client.check_for_update('1.0.0')
    with pytest.raises(ValueError):
        client._ReleaseRedirects().redirect_request(original, None, 302, '', {}, bad_url)


@pytest.mark.parametrize('version', ['1.0.1', '1.1.0'])
def test_update_accepts_old_and_stable_filenames_and_only_writes_new_exe(github, tmp_path, version):
    metadata, _, make_release = github
    metadata.update(make_release(version))
    result = client.check_for_update('1.0.0')
    expected_name = ('Cold_Steel_IV_Inventory_Editor_v1.0.1_Windows_x64.zip' if version == '1.0.1'
                     else 'Cold_Steel_IV_Inventory_Editor_Windows_x64.zip')
    assert result.archive_name == expected_name
    output = tmp_path / 'сборка' / 'new.exe'
    output.parent.mkdir()
    progress = []
    digest = client.download_update(result, output, lambda n, total: progress.append((n, total)), lambda: False)
    assert progress[-1] == (result.size, result.size)
    assert digest == hashlib.sha256(windows_header()).hexdigest()
    assert output.read_bytes() == windows_header()
    assert not (tmp_path / 'outside.exe').exists()
    output.write_bytes(b'keep existing file')
    with pytest.raises(FileExistsError):
        download(result, output)
    assert output.read_bytes() == b'keep existing file'


@pytest.mark.parametrize('invalid', ['truncated', 'oversized', 'corrupted', 'checksum', 'checksum-size', 'wrong-name',
                                    'digest', 'version', 'executable'])
def test_invalid_download_leaves_no_executable(github, tmp_path, invalid):
    metadata, files, make_release = github
    if invalid == 'version':
        metadata.update(make_release(packaged_version='0.1.0'))
    if invalid == 'executable':
        metadata.update(make_release(executable=b'MZ' + bytes(254)))
    release = client.check_for_update('1.1.0')
    archive, checksum = (asset['browser_download_url'] for asset in metadata['assets'])
    if invalid == 'truncated':
        files[archive] = files[archive][:-1]
    if invalid == 'oversized':
        files[archive] += b'x'
    if invalid == 'corrupted':
        files[archive] = b'!' + files[archive][1:]
    if invalid == 'checksum':
        files[checksum] = b'!' + files[checksum][1:]
    if invalid == 'checksum-size':
        files[checksum] += b'\n'
    if invalid == 'wrong-name':
        release = replace(release, checksum_digest=None)
        files[checksum] = files[checksum].replace(b'.zip', b'.rar')
    if invalid == 'digest':
        release = replace(release, archive_digest='sha256:' + '0' * 64)
    output = tmp_path / 'new.exe'
    with pytest.raises(ValueError):
        download(release, output)
    assert not output.exists()


def test_cancel_after_final_download_chunk_removes_staged_exe(github, tmp_path):
    release = client.check_for_update('1.0.0')
    output = tmp_path / 'new.exe'
    progress = []
    with pytest.raises(InterruptedError):
        client.download_update(release, output, lambda n, total: progress.append(n), lambda: bool(progress))
    assert not output.exists()


class SlowStream(io.BytesIO):
    """Model a connection that delivers one small packet per underlying read."""
    def __init__(self, data):
        super().__init__(data)
        self.reads = 0

    def readinto(self, buffer):
        self.reads += 1
        return super().readinto(memoryview(buffer)[:4])


@pytest.mark.parametrize('asset', [client.ARCHIVE_NAME, client.CHECKSUM_NAME])
def test_cancel_during_one_socket_read_stops_immediately(github, tmp_path, monkeypatch, asset):
    _, files, _ = github
    release = client.check_for_update('1.0.0')
    url = client._asset_url(release.version, asset)
    slow = SlowStream(files[url])
    monkeypatch.setattr(client, '_open', lambda u: io.BufferedReader(slow) if u == url else io.BytesIO(files[u]))
    output = tmp_path / 'new.exe'
    progress = []
    with pytest.raises(InterruptedError):
        client.download_update(release, output, lambda n, total: progress.append(n), lambda: slow.reads > 0)
    assert slow.reads == 1
    assert not progress and not output.exists()


@pytest.mark.parametrize('asset', [client.ARCHIVE_NAME, client.CHECKSUM_NAME])
def test_continuous_trickle_times_out_even_with_no_idle_time(github, tmp_path, monkeypatch, asset):
    _, files, _ = github
    release = client.check_for_update('1.0.0')
    url = client._asset_url(release.version, asset)
    slow = SlowStream(files[url])
    monkeypatch.setattr(client, '_open', lambda u: io.BufferedReader(slow) if u == url else io.BytesIO(files[u]))
    monkeypatch.setattr(client, 'monotonic', lambda: slow.reads * 10)
    with pytest.raises(TimeoutError):
        download(release, tmp_path / 'new.exe')
    deadline = client.DOWNLOAD_TIMEOUT if asset == client.ARCHIVE_NAME else client.METADATA_TIMEOUT
    assert slow.reads == deadline // 10
    assert not (tmp_path / 'new.exe').exists()


def test_progress_emitted_once_per_percent(github, tmp_path, monkeypatch):
    _, files, _ = github
    release = client.check_for_update('1.0.0')
    monkeypatch.setattr(client, '_open', lambda u: io.BufferedReader(SlowStream(files[u])))
    percents = []
    client.download_update(release, tmp_path / 'new.exe', lambda n, total: percents.append(n * 100 // total),
                           lambda: False)
    assert percents == sorted(set(percents))
    assert percents[-1] == 100
