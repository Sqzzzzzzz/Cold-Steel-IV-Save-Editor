"""Read and move a Windows save while holding its original file handle."""

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import errno
import os


_GENERIC_READ = 0x80000000
_DELETE = 0x00010000
_FILE_SHARE_READ = 0x00000001
_OPEN_EXISTING = 3
_FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
_FILE_ATTRIBUTE_DIRECTORY = 0x00000010
_NAME_SURROGATE_TAG = 0x20000000
_FILE_RENAME_INFO = 3
_FILE_ATTRIBUTE_TAG_INFO = 9
_INVALID_HANDLE = ctypes.c_void_p(-1).value


class _AttributeTagInfo(ctypes.Structure):
    _fields_ = [('attributes', wintypes.DWORD), ('reparse_tag', wintypes.DWORD)]


class _RenameInfo(ctypes.Structure):
    _fields_ = [
        ('replace_if_exists', wintypes.DWORD),
        ('root_directory', wintypes.HANDLE),
        ('file_name_length', wintypes.DWORD),
        ('file_name', wintypes.WCHAR * 1),
    ]


if os.name == 'nt':
    _kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _create_file = _kernel32.CreateFileW
    _create_file.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    _create_file.restype = wintypes.HANDLE

    _get_info = _kernel32.GetFileInformationByHandleEx
    _get_info.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    _get_info.restype = wintypes.BOOL

    _read_file = _kernel32.ReadFile
    _read_file.argtypes = (
        wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
    )
    _read_file.restype = wintypes.BOOL

    _set_info = _kernel32.SetFileInformationByHandle
    _set_info.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    _set_info.restype = wintypes.BOOL

    _close_handle = _kernel32.CloseHandle
    _close_handle.argtypes = (wintypes.HANDLE,)
    _close_handle.restype = wintypes.BOOL


def _extended_path(path):
    absolute = os.path.abspath(path)
    if absolute.startswith('\\\\?\\'):
        return absolute
    if absolute.startswith('\\\\'):
        return '\\\\?\\UNC\\' + absolute[2:]
    return '\\\\?\\' + absolute


class _LockedSave:
    def __init__(self, handle):
        self._handle = handle

    def _open_handle(self):
        if self._handle is None:
            raise ValueError('The save handle is closed')
        return self._handle

    def read(self, limit):
        if not 0 <= limit <= 0xFFFFFFFF:
            raise ValueError('The read limit must fit in a Windows DWORD')
        buffer = ctypes.create_string_buffer(limit)
        count = wintypes.DWORD()
        if not _read_file(self._open_handle(), buffer, limit, ctypes.byref(count), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return buffer[:count.value]

    def rename(self, destination, *, replace=False):
        name = _extended_path(destination).encode('utf-16-le', errors='surrogatepass')
        buffer = ctypes.create_string_buffer(ctypes.sizeof(_RenameInfo) + len(name))
        # Only an explicitly named CSV report can replace an existing file.
        info = _RenameInfo.from_buffer(buffer)
        info.replace_if_exists = int(replace)
        info.file_name_length = len(name)
        ctypes.memmove(ctypes.addressof(buffer) + _RenameInfo.file_name.offset, name, len(name))
        if not _set_info(self._open_handle(), _FILE_RENAME_INFO, buffer, len(buffer)):
            raise ctypes.WinError(ctypes.get_last_error())


@contextmanager
def locked_save(path):
    """Prevent new writes and deletes while reading or moving the selected file."""
    if os.name != 'nt':
        raise NotImplementedError('Windows file sharing is unavailable on this system')
    handle = _create_file(
        _extended_path(path), _GENERIC_READ | _DELETE, _FILE_SHARE_READ, None,
        _OPEN_EXISTING, _FILE_FLAG_OPEN_REPARSE_POINT, None,
    )
    if handle == _INVALID_HANDLE:
        raise ctypes.WinError(ctypes.get_last_error())
    locked = None
    try:
        info = _AttributeTagInfo()
        if not _get_info(handle, _FILE_ATTRIBUTE_TAG_INFO, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        if info.attributes & _FILE_ATTRIBUTE_DIRECTORY or info.reparse_tag & _NAME_SURROGATE_TAG:
            raise OSError(errno.EINVAL, 'The original save must be a regular file', path)
        locked = _LockedSave(handle)
        yield locked
    finally:
        if locked is not None:
            locked._handle = None
        _close_handle(handle)
