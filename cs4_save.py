"""Offline inventory editing for Trails of Cold Steel IV (NISA Windows saves).

Layout checked against the public SAVE.pc regression fixture from
ItsAllAboutTheCode/save-converters. CRC follows SenPatcher Save.Checksum.Fix.
Only NISA PC GameData (3, 2) is supported.
No external libraries are required.

Edits preserve all bytes outside the active inventory and four-byte CRC field,
including the separate inventory stored for New Game Plus carryover.
The owner confirmed in-game loading and inventory correctness before v1.0.0.
"""
from __future__ import annotations

import hashlib
import struct
import zlib
from pathlib import Path
from dataclasses import dataclass
from catalog_visibility import NON_INVENTORY_ITEM_IDS

SAVE_SIZE = 0x1656A8  # 1,463,976 bytes, NISA PC GameData (3, 2)
TABLE_OFFSET = 0x36F1C
_RECORD = struct.Struct('<HH28s')
RECORD_SIZE = _RECORD.size
_EMPTY_TAIL = bytes(RECORD_SIZE - 4)
RECORD_COUNT = 2048
TABLE_END = TABLE_OFFSET + RECORD_SIZE * RECORD_COUNT  # 0x46F1C
INVENTORY_STORAGE_SLOTS = 6144  # Includes the additional stored inventories.
EMPTY_ID = 9999
MAX_QUANTITY = 99
MAX_ITEM_ID = 65535


def max_quantity(item_id: int | None) -> int:
    # U-Material (ID 60) stacks to 999 in CS4.
    return 999 if item_id == 60 else MAX_QUANTITY


def save_checksum(data: bytes | bytearray) -> int:
    """Falcom CRC32: seed = body length, with no initial/final complement.

    zlib uses both complements; convert between the two conventions explicitly.
    Source: SenPatcher native/sentools/save_checksum_fix/save_checksum_fix.cpp.
    """
    seed = (len(data) - 16) ^ 0xffffffff
    return (zlib.crc32(memoryview(data)[16:], seed) ^ 0xffffffff) & 0xffffffff


class SaveFormatError(ValueError):
    """A save doesn't match the measured Cold Steel IV inventory layout."""


@dataclass(frozen=True, slots=True)
class Item:
    slot: int
    item_id: int
    quantity: int


class CS4Save:
    def __init__(self, data: bytes):
        if not isinstance(data, bytes):
            raise TypeError('Expected raw .dat bytes')
        self._validate_header(data)
        self._validate_table(data)
        # Published snapshots are immutable. Edits build a private bytearray
        # first and replace the entire snapshot only after validation.
        self._original = self._data = data
        self._indexed_data: bytes | None = None

    @classmethod
    def from_file(cls, path: str | Path) -> 'CS4Save':
        path=Path(path);before=path.stat()
        if before.st_size!=SAVE_SIZE:raise cls._size_error(before.st_size)
        with path.open('rb') as stream:data=stream.read(SAVE_SIZE+1)
        after=path.stat()
        if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):
            raise SaveFormatError('Файл изменился во время чтения; повторите открытие')
        return cls(data)

    @staticmethod
    def _size_error(size):
        return SaveFormatError(f'Размер {size} байт вместо ожидаемых {SAVE_SIZE}. '
                               'Редактор поддерживает проверенный тип сохранений CS4 NISA для Windows.')

    @staticmethod
    def _validate_header(data: bytes) -> None:
        if len(data) != SAVE_SIZE:
            raise CS4Save._size_error(len(data))
        if data[:8] != bytes.fromhex('03 00 00 00 02 00 00 00'):
            raise SaveFormatError('Неизвестная версия или тип файла сохранения')
        if int.from_bytes(data[8:12], 'little') != len(data):
            raise SaveFormatError('Длина в заголовке не совпадает с длиной файла')
        if int.from_bytes(data[12:16], 'little') != save_checksum(data):
            raise SaveFormatError('Контрольная сумма CS4 не совпадает; файл повреждён или изменён')
        if TABLE_END > len(data):
            raise SaveFormatError('Таблица предметов выходит за конец сохранения')

    @staticmethod
    def _validate_table(data: bytes | bytearray) -> None:
        seen = set()
        empty_started = False
        empty_count = 0
        table = memoryview(data)[TABLE_OFFSET:TABLE_END]
        for slot, (item_id, qty, tail) in enumerate(_RECORD.iter_unpack(table)):
            if tail != _EMPTY_TAIL:
                raise SaveFormatError(f'Неизвестные данные в записи инвентаря №{slot}; запись отменена')
            if item_id == EMPTY_ID:
                if qty != 0:
                    raise SaveFormatError(f'Слот №{slot} помечен пустым, но содержит количество {qty}')
                empty_started = True
                empty_count += 1
                continue
            if empty_started:
                raise SaveFormatError('Обнаружены предметы после пустых слотов — неизвестная структура инвентаря')
            if not 1 <= qty <= max_quantity(item_id):
                raise SaveFormatError(f'Недопустимое количество {qty} для ID {item_id}, слот {slot}')
            if item_id in seen:
                raise SaveFormatError(f'Дублирующийся ID {item_id} — редактор остановлен')
            seen.add(item_id)
        if empty_count < 16:
            raise SaveFormatError('Не найдена достаточная область свободных слотов инвентаря')

    def _ensure_index(self) -> None:
        data = self._data
        if self._indexed_data is data:
            return
        table = memoryview(data)[TABLE_OFFSET:TABLE_END]
        rows = []
        for slot, (item_id, qty, _) in enumerate(_RECORD.iter_unpack(table)):
            if item_id == EMPTY_ID:
                break
            rows.append(Item(slot, item_id, qty))
        self._rows = tuple(rows)
        self._quantities = {row.item_id: row.quantity for row in rows}
        self._indexed_data = data if isinstance(data, bytes) else None

    @property
    def inventory(self) -> tuple[Item, ...]:
        """Immutable rows, shared across repeated reads of the same snapshot."""
        self._ensure_index()
        return self._rows

    def items(self) -> list[Item]:
        return list(self.inventory)

    def get_quantity(self, item_id: int) -> int:
        self._ensure_index()
        return self._quantities.get(item_id, 0)

    @property
    def occupied_count(self) -> int:
        return len(self.inventory)

    @property
    def changed(self) -> bool:
        return self._original != self._data

    @property
    def original_sha256(self) -> str:
        return hashlib.sha256(self._original).hexdigest()

    @property
    def changed_bytes(self) -> int:
        return _different_bytes(self._original, self._data, 0, SAVE_SIZE)

    def reset(self):
        self._data = self._original

    def restore(self, snapshot: bytes) -> None:
        """Restore an undo entry without changing the opened file's baseline."""
        if not isinstance(snapshot, bytes):
            raise TypeError('Expected raw .dat bytes')
        self._validate_header(snapshot)
        self._validate_table(snapshot)
        if (snapshot[16:TABLE_OFFSET] != self._original[16:TABLE_OFFSET] or
                snapshot[TABLE_END:] != self._original[TABLE_END:]):
            raise SaveFormatError('Undo snapshot belongs to another save.')
        self._data = snapshot

    def set_quantity(self, item_id: int, qty: int):
        # Use the same transactional validator for single and batch edits.
        # In particular, Python booleans must never become item IDs/quantities.
        if type(item_id) is not int:
            raise ValueError('ID предмета должен быть числом от 0 до 65535, кроме 9999')
        self.set_quantities({item_id: qty})

    def set_quantities(self, changes: dict[int, int]) -> None:
        """Apply many inventory edits in one verified, atomic operation.

        Existing item order is retained; new items are appended in caller order.
        Zero removes an item. On invalid input or insufficient capacity, the
        in-memory save remains byte-for-byte unchanged.
        """
        if not isinstance(changes, dict):
            raise TypeError('Expected an ID-to-quantity mapping')
        if not changes:
            return
        for item_id, qty in changes.items():
            if type(item_id) is not int or not 0 <= item_id <= MAX_ITEM_ID or item_id == EMPTY_ID:
                raise ValueError('ID предмета должен быть числом от 0 до 65535, кроме 9999')
            limit = max_quantity(item_id)
            if type(qty) is not int or not 0 <= qty <= limit:
                raise ValueError(f'Количество должно быть в диапазоне 0–{limit}')
            if item_id in NON_INVENTORY_ITEM_IDS and qty > 0:
                raise ValueError('ID 249 нельзя добавлять в обычный инвентарь; существующую запись можно удалить количеством 0')
        old = self.inventory
        old_ids = {entry.item_id for entry in old}
        kept = [(entry.item_id, changes.get(entry.item_id, entry.quantity))
                for entry in old if changes.get(entry.item_id, entry.quantity) > 0]
        kept.extend((item_id, qty) for item_id, qty in changes.items()
                    if item_id not in old_ids and qty > 0)
        if len(kept) > RECORD_COUNT - 16:
            raise ValueError('Недостаточно свободных слотов для добавления')
        if len(kept) == len(old) and all(
                (entry.item_id, entry.quantity) == kept[i]
                for i, entry in enumerate(old)):
            return
        candidate = bytearray(self._data)
        for slot, (item_id, qty) in enumerate(kept):
            pos = TABLE_OFFSET + slot * RECORD_SIZE
            candidate[pos:pos + RECORD_SIZE] = (
                item_id.to_bytes(2, 'little') + qty.to_bytes(2, 'little') + bytes(28))
        for slot in range(len(kept), len(old)):
            pos = TABLE_OFFSET + slot * RECORD_SIZE
            candidate[pos:pos + RECORD_SIZE] = (
                EMPTY_ID.to_bytes(2, 'little') + bytes(RECORD_SIZE - 2))
        self._validate_table(candidate)
        candidate[12:16] = save_checksum(candidate).to_bytes(4, 'little')
        self._data = bytes(candidate)

    def bytes(self) -> bytes:
        self._validate_header(self._data)
        self._validate_table(self._data)
        return bytes(self._data)


def read_catalog(path: str | Path) -> dict[int, str]:
    """Compatibility API: returns item names from a verified TBL or CSV parser."""
    from catalog_core import load_external_catalog
    return {item_id: item['name'] for item_id, item in load_external_catalog(path).items()}


def _different_bytes(a: bytes, b: bytes, start: int, end: int) -> int:
    """Skip identical pages before counting differences byte by byte."""
    count = 0
    for pos in range(start, end, 4096):
        stop = min(pos + 4096, end)
        left, right = a[pos:stop], b[pos:stop]
        if left != right:
            count += sum(x != y for x, y in zip(left, right, strict=True))
    return count


def get_diff_summary(a: bytes, b: bytes) -> dict[str, object]:
    x = CS4Save(a)
    y = CS4Save(b)
    amap = {entry.item_id: entry.quantity for entry in x.items()}
    bmap = {entry.item_id: entry.quantity for entry in y.items()}
    return {
        'added': [(i, bmap[i]) for i in sorted(bmap.keys() - amap.keys())],
        'removed': [(i, amap[i]) for i in sorted(amap.keys() - bmap.keys())],
        'modified': [(i, amap[i], bmap[i]) for i in sorted(amap.keys() & bmap.keys()) if amap[i] != bmap[i]],
        'other_changed_bytes': (_different_bytes(a, b, 0, 12) +
                                _different_bytes(a, b, 16, TABLE_OFFSET) +
                                _different_bytes(a, b, TABLE_END, SAVE_SIZE)),
    }
