"""Pure-Python Qt front-end controller for CS4 inventory edits.

Keep save IO and catalog logic separate from PySide6. Save files are staged
before publication, and overwrites preserve the exact file they displace.
No original game data is bundled in the public source distribution.
"""
from __future__ import annotations

from collections import deque
from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime
import csv
import hashlib
import io
import os
from pathlib import Path
import tempfile

from beta_config import seed_beta_profile
from catalog_core import load_catalog_json, save_catalog_json, user_catalog_path, parse_item_tbl, clear_codes
from catalog_locale import catalog_locale, english_catalog, CYRILLIC
from catalog_visibility import is_visible_item, NON_INVENTORY_ITEM_IDS
from categories import classify_record
from cs4_save import CS4Save, get_diff_summary
from dlc_translation import KNOWN_RUSSIAN_DLC
from game_scan import config_dir, find_game_install, load_settings, save_settings, scan_game_tables
from save_scan import newest_compatible_save, save_directories
from quartz_details import generated_help


class EditorCore:
    def __init__(self):
        self.persistence_warning = ''
        try:seed_beta_profile()
        except OSError as exc:self.persistence_warning=str(exc)
        self.settings = load_settings()
        self.language = self.settings.get('language', 'ru')
        self.favorites = {int(x) for x in self.settings.get('favorites', []) if str(x).isdigit()}
        self.recent = [int(x) for x in self.settings.get('recents', []) if str(x).isdigit()][:24]
        self.source: Path | None = None
        self.save: CS4Save | None = None
        self.undo_stack: deque[bytes] = deque(maxlen=20)
        self.base = self._read_catalog(config_dir() / 'catalog_scanned.json')
        self.english = self._read_catalog(config_dir() / 'catalog_english.json')
        if self.english and not english_catalog(self.english):self.english={}
        self.overrides = self._read_catalog(user_catalog_path())
        self.catalog: dict[int,dict] = {}
        self.rebuild_catalog()
        self.last_scan = None

    @staticmethod
    def _read_catalog(path):
        try: return load_catalog_json(path)
        except (OSError, ValueError, KeyError): return {}

    def _save_preferences(self):
        # A failed preference write must not turn a successful in-memory edit
        # or a successfully opened save into an apparent failed operation.
        try:
            save_settings(self.settings)
            self.persistence_warning=''
        except OSError as exc:self.persistence_warning=str(exc)

    def rebuild_catalog(self):
        # Older localized caches have no per-record locale. Detect their base
        # language once, rather than rescanning the whole catalog for every row.
        self._base_locale = catalog_locale(self.base)
        self.catalog = {i: dict(v) for i,v in self.base.items()}
        for record in self.catalog.values():
            if type(record.get('type_code')) is int and record.get('kind') in ('item','quartz'):
                record['category']=classify_record('item_q' if record['kind']=='quartz' else 'item',record['type_code'])
        for i,v in self.overrides.items():
            self.catalog[i] = {**self.catalog.get(i,{}), **v}
        # English fallback is always visible, but clearly marked when RU isn't present.
        for i,v in self.english.items():
            current=self.catalog.setdefault(i,dict(v))
            # Older translated caches contain names without native icon metadata.
            # Fill gaps from the same item's EN record, keeping RU text and any
            # explicit metadata or user overrides intact.
            for field in ('kind','category','type_code','character','element','rarity'):
                if field in v:current.setdefault(field,v[field])
            if v.get('name'):current['_english_name']=v['name']
        for i,record in self.catalog.items():
            translation=KNOWN_RUSSIAN_DLC.get(record.get('name'))
            if (translation and record.get('_source')=='dlc' and i not in self.overrides
                    and record.get('_locale')!='ru'):
                self.english.setdefault(i,{**record,'_locale':'en'})
                self.catalog[i]={**record,**translation,'_locale':'ru'}

    def set_language(self, language: str):
        if language not in ('ru','en'): raise ValueError('Invalid language')
        self.language=language
        self.settings['language']=language
        self._save_preferences()

    def set_auto_update_check(self, enabled: bool):
        self.settings['auto_update_check'] = enabled
        self._save_preferences()

    def needs_english_catalog(self):
        return any(CYRILLIC.search(str(record.get('name',''))+' '+str(record.get('description','')))
                   and (not self.english.get(i,{}).get('name') or
                        (record.get('description') and not self.english.get(i,{}).get('description')))
                   for i,record in self.visible().items())

    def item_name(self, i: int):
        ru=self.catalog.get(i, {})
        en=self.english.get(i, {})
        if self.language=='en':
            text=en.get('name') or ru.get('name') or f'ID {i}'
            locale=ru.get('_locale') or ('ru' if CYRILLIC.search(text) else 'unknown')
            if not en.get('name') and locale in ('ru','fr'):return '['+locale.upper()+'] '+text
            return text
        text=ru.get('name') or en.get('name') or f'ID {i}'
        if i not in self.overrides and ru.get('name') == en.get('name') and ru.get('name') and not any('А'<=c<='я' for c in text):
            # Names such as HP 1 may legitimately be identical in Russian and English;
            # an explicit locale tag on installed packs takes precedence.
            locale=ru.get('_locale') or (self._base_locale if i in self.base else 'unknown')
            if locale!='ru':
                return '[EN] '+text
        return text

    def description(self,i:int):
        ru=self.catalog.get(i, {})
        en=self.english.get(i,{})
        if self.language=='en':
            if en.get('description'):return en['description']
            text=ru.get('description') or ''
            locale=ru.get('_locale') or ('ru' if CYRILLIC.search(text) else 'unknown')
            return ('['+locale.upper()+']\n'+text) if text and locale in ('ru','fr') else text
        return ru.get('description') or en.get('description') or ''

    def details_text(self,i:int):
        if i in NON_INVENTORY_ITEM_IDS:
            return ('Эта запись из таблицы сепита не поддерживается как обычный предмет инвентаря. '
                    'Здесь можно удалить ранее добавленную запись. Счётчики ресурсов эта операция не изменяет.'
                    if self.language=='ru' else
                    'This sepith table entry is not supported as a regular inventory item. '
                    'An existing entry can be removed here. Resource balances are not changed by this operation.')
        text=clear_codes(self.description(i)).strip()
        if text not in ('','◆','◇','[RU]\n◆','[FR]\n◆'):return text
        localized=self.english.get(i,{}) if self.language=='en' else self.catalog.get(i,{})
        supplemental=generated_help(localized,self.language)
        if supplemental:return clear_codes(supplemental)
        # The game builds stat-only help from native ItemData fields. ◆ is a
        # placeholder, not proof that a legitimate item has no characteristics.
        stats=self.catalog.get(i,{}).get('stats',{})
        if stats:return '\n'.join(f'{key} {value:+d}' for key,value in stats.items())
        return 'Описание отсутствует в загруженном каталоге.' if self.language=='ru' else 'No description is available in the loaded catalog.'

    def import_english_catalog(self,path):
        path=Path(path)
        records=load_catalog_json(path) if path.suffix.lower()=='.json' else parse_item_tbl(path)
        if not english_catalog(records):
            raise ValueError('Select an original English catalog. This file contains Russian or another language.')
        # A names-only translation can reuse structural fields, never localized
        # Russian prose. Mixing languages would invalidate the entire EN cache.
        metadata = ('kind', 'category', 'type_code', 'character', 'element',
                    'rarity', 'stats', 'arts', 'effects', '_source')
        for i, record in records.items():
            native = self.catalog.get(i, {})
            inherited = {key: native[key] for key in metadata if key in native}
            if path.suffix.lower() == '.json':
                inherited.update(self.english.get(i, {}))
            else:
                # The native table already describes every stat for this item.
                inherited = {k:v for k,v in inherited.items() if k == '_source'}
            records[i] = {**inherited, **record, '_locale': 'en'}
        # A base-game table must not erase previously imported DLC translations.
        records={**self.english,**records}
        save_catalog_json(config_dir()/'catalog_english.json',records)
        self.english=records
        self.rebuild_catalog()
        return len(records)

    def visible(self):
        return {i:record for i,record in self.catalog.items() if is_visible_item(record)}

    def scan_game(self, path: Path|None=None):
        root=Path(path) if path is not None else find_game_install(self.settings.get('game_root',''))
        if root is None: raise FileNotFoundError('Cold Steel IV installation not found')
        result=scan_game_tables(root)
        return self.apply_scan_result(result)

    def apply_scan_result(self,result):
        if not result.files: raise ValueError('No readable item tables found')
        root=result.root
        detected_locale=catalog_locale(result.items)
        new_base={i:dict(v) for i,v in self.base.items()}
        for i,record in result.items.items():
            prior=new_base.get(i,{})
            current=dict(record)
            current.setdefault('_locale',detected_locale)
            old_name=str(prior.get('name',''))
            # An original English scan must not erase an existing localized RU entry.
            prior_locale=prior.get('_locale') or self._base_locale
            if (old_name and (prior_locale=='ru' or CYRILLIC.search(old_name))
                    and current['_locale']=='en'):
                current['name']=prior['name']
                current['description']=prior.get('description','')
                current['_locale']='ru'
            # Missing optional fields in a freshly scanned TBL mean that the
            # old stats/arts are gone. User overrides are applied separately.
            new_base[i]=current
        english_updates={i:record for i,record in result.items.items()
                         if record.get('_locale',detected_locale)=='en'}
        new_english={**self.english,**english_updates}
        # A readable game can still be used with a read-only profile. Keep the
        # current session consistent with all caches that could be written.
        caches = {'catalog_scanned.json':new_base}
        if english_updates:
            caches['catalog_english.json'] = new_english
        warnings = []
        for name, items in caches.items():
            try:
                save_catalog_json(config_dir()/name, items)
            except (OSError,ValueError) as error:
                warnings.append(f'{name}: {error}')
        self.base=new_base
        self.english=new_english
        self.rebuild_catalog()
        self.settings['game_root']=str(root)
        self._save_preferences()
        if warnings:
            self.persistence_warning = '\n'.join(filter(None,[*warnings,self.persistence_warning]))
        self.last_scan=result
        return result

    def latest(self):
        match,warnings=newest_compatible_save(save_directories(self.settings.get('save_directory')))
        if match is None: raise FileNotFoundError('No compatible save files found. '+'; '.join(warnings[:2]))
        self._accept_save(match.path,match.save)
        return match.path

    def open_file(self,path):
        path=Path(path).expanduser().resolve()
        save=CS4Save.from_file(path)
        self._accept_save(path,save)
        return path

    def _accept_save(self,path,save):
        self.source=Path(path)
        self.save=save
        self.undo_stack.clear()
        self.settings['save_directory']=str(self.source.parent)
        self._save_preferences()

    def quantity(self,item_id):
        return self.save.get_quantity(item_id) if self.save else 0

    def change(self,changes:dict[int,int]):
        if self.save is None: raise RuntimeError('Open a compatible save first')
        before=self.save.bytes()
        self.save.set_quantities(changes)
        if self.save.bytes()!=before:
            self.undo_stack.append(before)
            for item_id in changes:
                if item_id in self.recent:self.recent.remove(item_id)
                self.recent.insert(0,item_id)
            self.recent=self.recent[:24]
            self.persist_lists()
        return self.save.changed

    def undo(self):
        if not self.save or not self.undo_stack:return False
        self.save.restore(self.undo_stack[-1])
        self.undo_stack.pop()
        return True

    def reset(self):
        if not self.save:return
        self.save.reset()
        self.undo_stack.clear()

    def persist_lists(self):
        self.settings['favorites']=sorted(self.favorites)
        self.settings['recents']=self.recent[:24]
        self._save_preferences()

    def toggle_favorite(self,item_id):
        if item_id in self.favorites:self.favorites.remove(item_id)
        else:self.favorites.add(item_id)
        self.persist_lists()

    def save_copy(self, destination):
        if self.save is None or self.source is None:raise RuntimeError('Save not loaded')
        destination=Path(destination).resolve()
        if destination == self.source:raise ValueError('Use overwrite with backup for source file')
        if destination.exists():raise FileExistsError('The destination exists. Pick a different filename.')
        payload=self.save.bytes()
        CS4Save(payload)
        self._atomic_write(destination,payload,replace=False)
        # Do not clear unsaved state: original opened save hasn't changed.
        return destination

    def export_csv(self, destination):
        if self.save is None or self.source is None:raise RuntimeError('No save loaded')
        destination=Path(destination).expanduser()
        explicit_suffix = bool(destination.suffix)
        if not explicit_suffix:destination=destination.with_suffix('.csv')
        destination=destination.resolve()
        if (destination==self.source.resolve() or
                (destination.exists() and self.source.exists() and destination.samefile(self.source))):
            raise ValueError('CSV export cannot overwrite the opened save.')
        if destination.suffix.lower()!='.csv':
            raise ValueError('Choose a .csv file for inventory export.')
        stream=io.StringIO(newline='')
        writer=csv.writer(stream);writer.writerow(['ID','Name','Qty'])
        for entry in self.save.items():
            name = self.item_name(entry.item_id)
            # CSV quoting alone does not stop spreadsheets evaluating names
            # supplied by a custom catalog as formulas.
            if name.startswith(('\t', '\r', '\n')) or name.lstrip().startswith(('=', '+', '-', '@')):
                name = "'" + name
            writer.writerow([entry.item_id,name,entry.quantity])
        self._atomic_write(destination,stream.getvalue().encode('utf-8-sig'), replace=explicit_suffix)
        return destination

    def overwrite_with_backup(self):
        if self.save is None or self.source is None:raise RuntimeError('Save not loaded')
        path = self.source
        current = CS4Save.from_file(path).bytes()
        conflict = 'The original save was modified after loading; write cancelled'
        if hashlib.sha256(current).hexdigest() != self.save.original_sha256:
            raise RuntimeError(conflict)
        payload = self.save.bytes()
        if payload == current:
            return None
        saved = CS4Save(payload)
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
        backup = path.with_name(f'{path.stem}.{stamp}.bak')

        with self._verified_write(path, payload) as (staged, verified), ExitStack() as locks:
            locked = None
            if os.name == 'nt':
                from save_file_windows import locked_save
                # Deny writes and renames while comparing and moving the same file.
                locked = locks.enter_context(locked_save(path))
                if locked.read(len(current) + 1) != current:
                    raise RuntimeError(conflict)
                locked.rename(backup)
            else:
                # Check that no-clobber publication is supported before moving the original.
                link_probe = staged.with_suffix('.link')
                os.link(staged, link_probe)
                link_probe.unlink()
                # Capture the live name first so we check the file we displace.
                with backup.open('xb'):
                    pass
                try:
                    os.replace(path, backup)
                except OSError:
                    with suppress(OSError):
                        backup.unlink(missing_ok=True)
                    raise
            try:
                if locked is None:
                    with backup.open('rb') as captured:
                        if captured.read(len(current) + 1) != current:
                            raise RuntimeError(conflict)
                self._publish_new(staged, path, verified)
            except BaseException as error:
                try:
                    if locked is not None:
                        locked.rename(path)
                    else:
                        self._publish_new(backup, path)
                        with suppress(OSError):
                            backup.unlink(missing_ok=True)
                except OSError as restore_error:
                    raise RuntimeError(f'Write cancelled. Captured save preserved at {backup}') from restore_error
                if isinstance(error, FileExistsError):
                    raise RuntimeError(conflict) from error
                raise

        self.save = saved
        self.undo_stack.clear()
        return backup

    @staticmethod
    @contextmanager
    def _staged_write(path: Path, payload: bytes):
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix='.cs4-save-', suffix='.tmp', dir=path.parent)
        staged = Path(name)
        try:
            with os.fdopen(fd, 'wb') as out:
                out.write(payload)
                out.flush()
                os.fsync(out.fileno())
            yield staged
        finally:
            with suppress(OSError):
                staged.unlink(missing_ok=True)

    @staticmethod
    def _publish_new(staged: Path, path: Path, verified=None):
        if verified is not None:
            verified.rename(path)
        else:
            os.link(staged, path)

    @contextmanager
    def _verified_write(self, path: Path, payload: bytes):
        with self._staged_write(path, payload) as staged, ExitStack() as handles:
            if os.name == 'nt':
                # Keep the verified file locked through the rename.
                from save_file_windows import locked_save
                stream = handles.enter_context(locked_save(staged))
            else:
                stream = handles.enter_context(staged.open('rb'))
            if stream.read(len(payload) + 1) != payload:
                raise OSError('Temporary file verification failed. Write cancelled.')
            yield staged, stream if os.name == 'nt' else None

    def _atomic_write(self, path: Path, payload: bytes, *, replace=True):
        with self._verified_write(path, payload) as (staged, verified):
            if not replace:
                self._publish_new(staged, path, verified)
            elif verified is not None:
                verified.rename(path, replace=True)
            else:
                os.replace(staged, path)

    def compare(self,path):
        if self.save is None:raise RuntimeError('No save loaded')
        return get_diff_summary(self.save.bytes(),CS4Save.from_file(path).bytes())
