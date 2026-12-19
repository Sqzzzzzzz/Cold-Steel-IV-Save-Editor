"""Discover and stage verified Windows releases without launching any code."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import tempfile
from time import monotonic
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zipfile


REPOSITORY = 'Sqzzzzzzz/Cold-Steel-IV-Save-Editor'
LATEST_API = f'https://api.github.com/repos/{REPOSITORY}/releases/latest'
RELEASES_URL = f'https://github.com/{REPOSITORY}/releases'
ARCHIVE_NAME = 'Cold_Steel_IV_Inventory_Editor_Windows_x64.zip'
CHECKSUM_NAME = 'SHA256SUMS.txt'
EXECUTABLE = 'CS4_Inventory_Editor.exe'
MAX_SIZE = 256 * 1024 * 1024
CHUNK_SIZE = 256 * 1024
METADATA_TIMEOUT = 30
DOWNLOAD_TIMEOUT = 15 * 60


@dataclass(frozen=True)
class Release:
    version: str
    notes: str
    size: int
    archive_name: str = ARCHIVE_NAME
    archive_digest: str | None = None
    checksum_digest: str | None = None
    checksum_size: int | None = None


class _ReleaseRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if (req.full_url == LATEST_API or target.scheme != 'https' or
                target.netloc not in ('release-assets.githubusercontent.com', 'objects.githubusercontent.com')):
            raise ValueError('Unexpected release redirect')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url):
    request = Request(url, headers={'User-Agent': 'Cold-Steel-IV-Inventory-Editor'})
    return build_opener(_ReleaseRedirects()).open(request, timeout=12)


def _check_transfer(deadline, cancelled):
    if cancelled is not None and cancelled():
        raise InterruptedError()
    if monotonic() >= deadline:
        raise TimeoutError('Update transfer deadline exceeded')


def _read_chunk(response, size, deadline, cancelled):
    # read() waits for the entire buffer as long as data keeps trickling in.
    # read1() returns after one underlying read, so cancellation stays responsive.
    _check_transfer(deadline, cancelled)
    chunk = response.read1(size)
    _check_transfer(deadline, cancelled)
    return chunk


def _read_small(url, limit, cancelled=None):
    deadline = monotonic() + METADATA_TIMEOUT
    data = bytearray()
    with _open(url) as response:
        while chunk := _read_chunk(response, limit + 1 - len(data), deadline, cancelled):
            data.extend(chunk)
            if len(data) > limit:
                raise ValueError('Release metadata exceeds size limit')
    return bytes(data)


def _version(value):
    if not re.fullmatch(r'(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}', value):
        raise ValueError('Invalid stable release version')
    return tuple(map(int, value.split('.')))


def _archive_name(version):
    if _version(version) < (1, 1, 0):
        return f'Cold_Steel_IV_Inventory_Editor_v{version}_Windows_x64.zip'
    return ARCHIVE_NAME


def _asset_url(version, name):
    return f'{RELEASES_URL}/download/v{version}/{name}'


def check_for_update(current_version: str) -> Release | None:
    metadata = json.loads(_read_small(LATEST_API, 512 * 1024))
    if not isinstance(metadata, dict) or any(type(metadata.get(key)) is not bool for key in ('draft', 'prerelease')):
        raise ValueError('Invalid release status')
    if metadata['draft'] or metadata['prerelease']:
        return None
    tag = metadata.get('tag_name')
    if not isinstance(tag, str) or not tag.startswith('v'):
        raise ValueError('Invalid release tag')
    version = tag[1:]
    if _version(version) <= _version(current_version):
        return None

    assets = metadata.get('assets')
    if not isinstance(assets, list) or not all(isinstance(item, dict) for item in assets):
        raise ValueError('Invalid release assets')

    def asset(name, limit):
        selected = [item for item in assets if item.get('name') == name]
        if len(selected) != 1 or selected[0].get('browser_download_url') != _asset_url(version, name):
            raise ValueError('Missing or unexpected release asset')
        size = selected[0].get('size')
        if type(size) is not int or not 0 < size <= limit:
            raise ValueError('Invalid release asset size')
        digest = selected[0].get('digest')
        if digest is not None and (not isinstance(digest, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', digest)):
            raise ValueError('Invalid release asset digest')
        return size, digest

    name = _archive_name(version)
    size, archive_digest = asset(name, MAX_SIZE)
    checksum_size, checksum_digest = asset(CHECKSUM_NAME, 4096)
    notes = metadata.get('body')
    if notes is None:
        notes = ''
    if not isinstance(notes, str):
        raise ValueError('Invalid release notes')
    return Release(version, notes, size, name, archive_digest, checksum_digest, checksum_size)


def release_notes(notes: str, language: str) -> str:
    """Render the project's bilingual release notes as plain text."""
    parts = re.split(r'^##[ \t]+(Русский|English)[ \t]*\r?$', notes, flags=re.MULTILINE)
    sections = dict(zip(parts[1::2], parts[2::2]))
    text = sections.get('Русский' if language == 'ru' else 'English') or notes
    text = text.replace('**', '').replace('`', '')
    return re.sub(r'^- ', '• ', text.strip(), flags=re.MULTILINE)


def _expected_digest(release, cancelled):
    url = _asset_url(release.version, CHECKSUM_NAME)
    data = _read_small(url, 4096, cancelled)
    if release.checksum_size is not None and len(data) != release.checksum_size:
        raise ValueError('Checksum file size mismatch')
    if release.checksum_digest and release.checksum_digest != 'sha256:' + hashlib.sha256(data).hexdigest():
        raise ValueError('Checksum file digest mismatch')
    match = re.fullmatch(rb'([0-9a-fA-F]{64}) [ *](.+?)\r?\n?', data)
    if not match or match[2] != release.archive_name.encode('ascii'):
        raise ValueError('Unexpected checksum entry')
    expected = match[1].decode('ascii').lower()
    if release.archive_digest and release.archive_digest != 'sha256:' + expected:
        raise ValueError('Release digests disagree')
    return expected


def _validate_executable(header):
    # PyInstaller puts the DOS and PE32+ headers in the first chunk. Check the
    # AMD64 machine field and the GUI subsystem used by tools/build_release.py.
    if len(header) < 64 or not header.startswith(b'MZ'):
        raise ValueError('Invalid Windows executable')
    offset = struct.unpack_from('<I', header, 60)[0]
    optional = offset + 24
    if (offset < 64 or optional + 70 > len(header)
            or header[offset:offset + 4] != b'PE\x00\x00'
            or struct.unpack_from('<H', header, offset + 4)[0] != 0x8664
            or struct.unpack_from('<H', header, optional)[0] != 0x20b
            or struct.unpack_from('<H', header, optional + 68)[0] != 2):
        raise ValueError('Expected an x64 Windows GUI executable')


def _extract(archive, destination, version, cancelled):
    names = archive.namelist()
    if names.count(EXECUTABLE) != 1 or names.count('VERSION.txt') != 1:
        raise ValueError('Ambiguous or incomplete update archive')
    if archive.getinfo('VERSION.txt').file_size > 64 or archive.read('VERSION.txt').strip() != version.encode('ascii'):
        raise ValueError('Archive version mismatch')
    info = archive.getinfo(EXECUTABLE)
    if not 0 < info.file_size <= MAX_SIZE:
        raise ValueError('Unexpected executable size')
    digest = hashlib.sha256()
    created = False
    try:
        with archive.open(info) as source, destination.open('xb') as output:
            created = True
            while chunk := source.read(CHUNK_SIZE):
                if cancelled():
                    raise InterruptedError()
                if output.tell() == 0:
                    _validate_executable(chunk)
                digest.update(chunk)
                output.write(chunk)
            if output.tell() != info.file_size:
                raise ValueError('Incomplete executable')
            output.flush()
            os.fsync(output.fileno())
    except BaseException:
        if created:
            destination.unlink(missing_ok=True)
        raise
    return digest.hexdigest()


def download_update(release: Release, destination: Path, progress, cancelled) -> str:
    """Write only a new EXE after checking the exact tagged ZIP and its checksum."""
    if release.archive_name != _archive_name(release.version) or not 0 < release.size <= MAX_SIZE:
        raise ValueError('Unexpected archive metadata')
    deadline = monotonic() + DOWNLOAD_TIMEOUT
    _check_transfer(deadline, cancelled)
    expected = _expected_digest(release, cancelled)
    _check_transfer(deadline, cancelled)
    url = _asset_url(release.version, release.archive_name)
    with tempfile.TemporaryFile() as staging:
        digest = hashlib.sha256()
        last_percent = -1
        with _open(url) as response:
            while chunk := _read_chunk(response, CHUNK_SIZE, deadline, cancelled):
                if staging.tell() + len(chunk) > release.size:
                    raise ValueError('Archive exceeds expected size')
                digest.update(chunk)
                staging.write(chunk)
                percent = staging.tell() * 100 // release.size
                if percent != last_percent:
                    progress(staging.tell(), release.size)
                    last_percent = percent
        if staging.tell() != release.size or digest.hexdigest() != expected:
            raise ValueError('Archive size or SHA-256 mismatch')
        with zipfile.ZipFile(staging) as archive:
            return _extract(archive, destination, release.version, cancelled)
