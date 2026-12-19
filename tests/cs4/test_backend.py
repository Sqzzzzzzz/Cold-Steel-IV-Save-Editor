from contextlib import contextmanager
import json
import os
import pytest
from catalog_core import user_catalog_path,save_catalog_json
from cs4_save import CS4Save
from game_scan import config_dir,find_game_install,APP_ID
from game_icons import icon_cache_dir
from preview_demo import synthetic_demo_save
from qt_backend import EditorCore
from save_scan import save_directories,newest_compatible_save
from edit_changes import EditChanges
from test_catalog import native_table,native_item


@pytest.fixture
def core(tmp_path,monkeypatch):
    monkeypatch.setenv('APPDATA',str(tmp_path/'appdata'))
    c=EditorCore();source=tmp_path/'русский путь/save003.dat';source.parent.mkdir()
    source.write_bytes(synthetic_demo_save());c.open_file(source)
    return c


def test_profile_catalog_settings_and_icons_are_isolated_from_cs3(tmp_path,monkeypatch):
    monkeypatch.setenv('APPDATA',str(tmp_path))
    old=tmp_path/'CS3InventoryEditor_BETA';old.mkdir()
    (old/'settings.json').write_text(json.dumps({'game_root':'CS3','language':'en'}))
    save_catalog_json(old/'catalog_scanned.json',{20:{'id':20,'name':'WRONG CS3 data'}})
    c=EditorCore()
    assert c.settings['game_root']=='' and c.language=='ru' and not c.catalog
    assert 'CS4' in str(config_dir()) and 'CS4' in str(user_catalog_path()) and 'CS4' in str(icon_cache_dir())
    assert not (config_dir()/'catalog_scanned.json').exists()


def test_malformed_character_cache_does_not_prevent_startup(core):
    path=config_dir()/'catalog_scanned.json'
    path.write_text(json.dumps({'items':[{'id':42,'name':'Weapon','category':'weapon','character':[]}]}),encoding='utf-8')
    recovered=EditorCore()
    assert recovered.base=={} and recovered.catalog=={}


def test_undo_edit_changes_and_reset(core):
    before=core.save.bytes();changes=EditChanges();changes.refresh(core.save)
    core.change({20:8,21:0,65000:2});changes.refresh(core.save)
    assert changes.counts()=={'added':1,'removed':1,'modified':1}
    assert core.undo() and core.save.bytes()==before
    changes.refresh(core.save);assert not changes.changes
    core.change({20:5});core.reset();assert core.save.bytes()==before


def test_copy_backup_overwrite_and_baseline(core):
    original=core.source.read_bytes();core.change({20:9});edited=core.save.bytes()
    copy=core.source.with_name('save004.dat');core.save_copy(copy)
    assert core.source.read_bytes()==original and copy.read_bytes()==edited
    with pytest.raises(FileExistsError):core.save_copy(copy)
    with pytest.raises(ValueError):core.save_copy(core.source)
    backup=core.overwrite_with_backup()
    assert backup.read_bytes()==original and core.source.read_bytes()==edited
    assert not core.save.changed and not core.undo_stack
    assert core.overwrite_with_backup() is None


def test_external_change_blocks_overwrite(core):
    other=CS4Save(core.source.read_bytes());other.set_quantity(20,33);core.source.write_bytes(other.bytes())
    core.change({20:9})
    with pytest.raises(RuntimeError):core.overwrite_with_backup()
    assert core.source.read_bytes()==other.bytes() and not list(core.source.parent.glob('*.bak'))


def test_change_during_staging_blocks_overwrite(core, monkeypatch):
    original = core.source.read_bytes()
    other = CS4Save(original)
    other.set_quantity(20, 34)
    core.change({20: 8})
    stage = core._staged_write

    @contextmanager
    def replace_before_capture(path, payload):
        with stage(path, payload) as staged:
            rival = path.with_suffix('.rival')
            rival.write_bytes(other.bytes())
            rival.replace(path)
            yield staged

    monkeypatch.setattr(core, '_staged_write', replace_before_capture)
    with pytest.raises(RuntimeError, match='modified after loading'):
        core.overwrite_with_backup()
    assert core.source.read_bytes() == other.bytes()
    assert core.save.changed
    assert not list(core.source.parent.glob('*.bak'))
    assert not list(core.source.parent.glob('.cs4-save-*.tmp'))


def test_concurrent_publication_keeps_both_versions(core, monkeypatch):
    original = core.source.read_bytes()
    other = CS4Save(original)
    other.set_quantity(20, 34)
    core.change({20: 8})
    publish = core._publish_new

    def publish_after_rival(staged, destination, verified=None):
        if staged.suffix == '.tmp':
            with destination.open('xb') as rival:
                rival.write(other.bytes())
        publish(staged, destination, verified)

    monkeypatch.setattr(core, '_publish_new', publish_after_rival)
    with pytest.raises(RuntimeError, match='Captured save preserved at') as error:
        core.overwrite_with_backup()
    assert core.source.read_bytes() == other.bytes()
    backup, = core.source.parent.glob('*.bak')
    assert backup.read_bytes() == original
    assert str(backup) in str(error.value)
    assert core.save.changed and core.undo_stack
    assert not list(core.source.parent.glob('.cs4-save-*.tmp'))


def test_publish_error_restores_original(core, monkeypatch):
    original = core.source.read_bytes()
    core.change({20: 8})
    publish = core._publish_new

    def fail_publication(staged, destination, verified=None):
        if staged.suffix == '.tmp':
            raise OSError('simulated publish error')
        publish(staged, destination, verified)

    monkeypatch.setattr(core, '_publish_new', fail_publication)
    with pytest.raises(OSError, match='simulated publish error'):
        core.overwrite_with_backup()
    assert core.source.read_bytes() == original
    assert core.save.changed and core.undo_stack
    assert not list(core.source.parent.glob('*.bak'))
    assert not list(core.source.parent.glob('.cs4-save-*.tmp'))


@pytest.mark.skipif(os.name != 'nt', reason='Requires Windows file sharing')
@pytest.mark.parametrize('overwrite', [True, False])
def test_staged_save_stays_locked_until_rename(core, monkeypatch, overwrite):
    original = core.source.read_bytes()
    core.change({20: 8})
    expected = core.save.bytes()
    publish = core._publish_new
    attempts = []

    def interfere(staged, destination, verified):
        with pytest.raises(PermissionError):
            staged.write_bytes(b'faulted')
        with pytest.raises(PermissionError):
            staged.rename(staged.with_suffix('.moved'))
        attempts.append(destination)
        publish(staged, destination, verified)

    monkeypatch.setattr(core, '_publish_new', interfere)
    if overwrite:
        backup = core.overwrite_with_backup()
        assert backup.read_bytes() == original
        destination = core.source
    else:
        destination = core.save_copy(core.source.with_name('new.dat'))
        assert core.source.read_bytes() == original
    assert attempts == [destination]
    assert destination.read_bytes() == expected


@pytest.mark.skipif(os.name != 'nt', reason='Requires Windows file sharing')
def test_overwrite_refuses_live_writer_that_allows_rename(core):
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    original = core.source.read_bytes()
    core.change({20: 8})
    # GENERIC_WRITE, all share modes (including delete), OPEN_EXISTING.
    writer = kernel.CreateFileW(str(core.source), 0x40000000, 7, None, 3, 0x80, None)
    if writer == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        assert CS4Save.from_file(core.source).bytes() == original
        with pytest.raises(OSError) as exc:
            core.overwrite_with_backup()
        assert exc.value.winerror == 32  # ERROR_SHARING_VIOLATION
    finally:
        kernel.CloseHandle(writer)
    assert core.source.read_bytes() == original
    assert core.save.changed
    assert not list(core.source.parent.glob('*.bak'))


def test_compare_export_and_write_protection(core):
    raw=core.save.bytes();core.change({20:1})
    report=core.compare(core.source)
    assert report['modified']==[(20,1,15)] and report['other_changed_bytes']==0
    exported=core.export_csv(core.source.with_suffix('.csv'))
    assert exported.read_bytes().startswith(b'\xef\xbb\xbf')
    with pytest.raises(ValueError):core.export_csv(core.source)
    assert core.source.read_bytes()==raw


def test_csv_treats_imported_formulas_as_text_and_keeps_catalog(core, tmp_path):
    import csv
    names = {20: '=1+2', 21: ' +4', 60: 'U-Material', 3200: '-7', 3201: '@test', 3202: '\tvalue'}
    path = tmp_path / 'translation.json'
    save_catalog_json(path, {i:{'id':i,'name':name} for i,name in names.items()})
    core.import_english_catalog(path)
    core.set_language('en')
    destination = core.export_csv(tmp_path/'inventory')
    with destination.open(encoding='utf-8-sig', newline='') as stream:
        rows = {int(row['ID']):row['Name'] for row in csv.DictReader(stream)}
    for iid,name in names.items():
        assert core.item_name(iid) == name
        assert rows[iid] == (name if iid == 60 else "'" + name)


def test_csv_implicit_extension_never_overwrites_another_file(core, tmp_path):
    destination = tmp_path / 'inventory.csv'
    destination.write_bytes(b'previous report')
    with pytest.raises(FileExistsError):
        core.export_csv(tmp_path / 'inventory')
    assert destination.read_bytes() == b'previous report'
    assert core.export_csv(destination) == destination
    assert destination.read_bytes().startswith(b'\xef\xbb\xbf')


@pytest.mark.parametrize('overwrite', [True, False])
def test_corrupt_staged_write_is_rejected_before_publication(core, monkeypatch, overwrite):
    original = core.source.read_bytes()
    core.change({20: 8})
    stage = core._staged_write
    destination = core.source.with_name('copy.dat')

    @contextmanager
    def truncate(path, payload):
        with stage(path, payload) as staged:
            staged.write_bytes(payload[:127])
            yield staged

    monkeypatch.setattr(core, '_staged_write', truncate)
    with pytest.raises(OSError, match='verification failed'):
        core.overwrite_with_backup() if overwrite else core.save_copy(destination)
    assert list(core.source.parent.iterdir()) == [core.source]
    assert core.source.read_bytes() == original
    assert core.save.changed and core.undo_stack


def test_partial_english_import_survives_restart_without_russian_descriptions(core, tmp_path):
    core.base = {i:{'id':i,'name':'Предмет','description':'Описание','category':'material'}
                 for i in (20,60)}
    core.english = {20:{'id':20,'name':'Old name','description':'Restores HP'}}
    core.rebuild_catalog()
    catalog = tmp_path / 'translation.json'
    save_catalog_json(catalog, {20:{'id':20,'name':'New name'},60:{'id':60,'name':'U-Material'}})
    assert core.import_english_catalog(catalog) == 2
    restarted = EditorCore()
    assert restarted.english[20]['name'] == 'New name'
    assert restarted.english[20]['description'] == 'Restores HP'
    assert restarted.english[60].get('description','') == ''
    assert restarted.english[60]['category'] == 'material'


def test_rescan_removes_obsolete_stats_and_arts(core, tmp_path):
    from game_scan import ScanResult
    item = {'id':60, 'name':'U-Material', 'category':'material', 'description':'', '_locale':'en'}
    core.base = {60:{**item,'stats':{'STR':25},'arts':[3],'generated_description':'Old stats'}}
    core.rebuild_catalog()
    core.apply_scan_result(ScanResult(tmp_path, {60:item}, [tmp_path/'t_item_en.tbl']))
    for catalog in (core.base, EditorCore().base):
        assert catalog[60] == item


def test_readable_scan_survives_unwritable_english_cache(core, tmp_path):
    from game_scan import ScanResult
    (config_dir()/'catalog_english.json').mkdir()
    core.base = {60:{'id':60,'name':'Материал','description':'Описание','_locale':'ru'}}
    core.rebuild_catalog()
    item = {'id':60,'name':'U-Material','category':'material','description':'','_locale':'en'}
    result = ScanResult(tmp_path, {60:item}, [tmp_path/'t_item_en.tbl'])
    assert core.apply_scan_result(result) is result
    assert 'catalog_english.json' in core.persistence_warning
    assert core.english[60]['name'] == 'U-Material'
    restarted = EditorCore()
    assert restarted.base == core.base and restarted.base[60]['name'] == 'Материал'
    assert restarted.base[60]['category'] == 'material'
    assert restarted.settings['game_root'] == str(tmp_path)


def test_auto_latest_skips_wrong_game_and_bad_crc(tmp_path,monkeypatch):
    home=tmp_path/'user';folder=home/'Saved Games/FALCOM/ed8_psv4';folder.mkdir(parents=True)
    old=home/'Saved Games/FALCOM/ed8_psv3';old.mkdir()
    good=folder/'save001.dat';good.write_bytes(synthetic_demo_save())
    bad=folder/'save002.dat';bad.write_bytes(b'bad')
    assert save_directories(home=home)==[folder]
    match,warnings=newest_compatible_save([folder])
    assert match.path==good.resolve() and warnings


def test_latest_opens_ng_plus_autosave(core, tmp_path, monkeypatch, ng_plus_save_bytes):
    folder = tmp_path / 'autosaves'
    folder.mkdir()
    valid = folder / 'autosave04.dat'
    newest_invalid = folder / 'autosave05.dat'
    sidecar = folder / 'autosave05_t.dat'
    valid.write_bytes(ng_plus_save_bytes)
    sidecar.write_bytes(ng_plus_save_bytes)
    corrupt = bytearray(ng_plus_save_bytes)
    corrupt[-1] ^= 1
    newest_invalid.write_bytes(corrupt)
    for path, mtime in ((valid, 1000), (newest_invalid, 2000), (sidecar, 3000)):
        os.utime(path, (mtime, mtime))
    monkeypatch.setattr('qt_backend.save_directories', lambda _: [folder])

    assert core.latest() == valid.resolve()
    assert core.quantity(20) == 15 and core.quantity(60) == 268
    core.change({20: 25})
    copy = core.save_copy(tmp_path / 'edited.dat')
    assert CS4Save.from_file(copy).get_quantity(20) == 25
    assert copy.read_bytes()[0x46F1C:] == ng_plus_save_bytes[0x46F1C:]
    assert valid.read_bytes() == ng_plus_save_bytes


def test_actual_cs4_install_and_localized_table_scan(tmp_path,core,monkeypatch):
    steam=tmp_path/'steam';common=steam/'steamapps/common';game=common/'The Legend of Heroes Trails of Cold Steel IV'
    base=game/'data/text/dat_en';base.mkdir(parents=True)
    (base/'t_item.tbl').write_bytes(native_table(('item',native_item(name='CS4 Sword',description='Increases the strength of the equipped character'))))
    dlc=game/'data/dlc/text/0001/dat_en';dlc.mkdir(parents=True)
    (dlc/'t_item.tbl').write_bytes(native_table(('item',native_item(i=65000,category=0xc1,name='CS4 Outfit',description='Outfit for the equipped character'))))
    (steam/'steamapps'/f'appmanifest_{APP_ID}.acf').write_text('"installdir" "The Legend of Heroes Trails of Cold Steel IV"')
    assert APP_ID=='1198090' and find_game_install(steam_roots=[steam])==game.resolve()
    monkeypatch.setenv('USERPROFILE', str(tmp_path/'redirected'))
    assert find_game_install('~missing-user/missing', steam_roots=[steam]) == game.resolve()
    result=core.scan_game(game)
    assert result.base_count==1 and result.added_by_dlc==1
    assert core.catalog[42]['name']=='CS4 Sword' and core.english[65000]['name']=='CS4 Outfit'


def test_dlc_fallback_translates_names_and_descriptions_without_changing_english(core):
    core.base={3808:{'id':3808,'name':"Altina's Millium Hat",'description':'Original hat description','_source':'dlc','_locale':'en'},
               4200:{'id':4200,'name':"Rean's Casuals",'description':'Original clothes description','_source':'dlc','_locale':'en'},
               3803:{'id':3803,'name':'Magical Girl ☆ Allie','description':'Original magic description','_source':'dlc','_locale':'unknown'}}
    core.english={};core.rebuild_catalog()
    assert core.item_name(3808)=='Шапка Миллиум для Альтины'
    assert core.item_name(4200)=='Повседневная одежда Рина'
    assert 'Лехтер' in core.description(3803)
    assert core.base[4200]['name']=="Rean's Casuals"
    core.set_language('en')
    assert core.item_name(4200)=="Rean's Casuals" and core.description(4200)=='Original clothes description'
    assert core.item_name(3803)=='Magical Girl ☆ Allie'
    core.set_language('ru');core.rebuild_catalog()
    assert core.item_name(3803)=='Девочка-волшебница ☆ Элли'


def test_dlc_translation_respects_local_text_overrides_and_unrelated_ids(core):
    core.base={42:{'id':42,'name':"Rean's Casuals",'_source':'dlc','_locale':'ru'},
               43:{'id':43,'name':"Rean's Casuals",'_source':'dlc','_locale':'en'},
               44:{'id':44,'name':"Rean's Casuals",'_source':'base','_locale':'en'},
               4200:{'id':4200,'name':'Different mod item','_source':'dlc','_locale':'en'}}
    core.overrides={43:{'id':43,'name':'Мой перевод','description':'Моё описание'}}
    core.english={};core.rebuild_catalog()
    assert core.catalog[42]['name']=="Rean's Casuals"
    assert core.catalog[43]['name']=='Мой перевод' and core.description(43)=='Моё описание'
    assert core.catalog[44]['name']=="Rean's Casuals"
    assert core.catalog[4200]['name']=='Different mod item'


def test_cached_native_categories_are_refreshed_without_losing_user_override(core):
    core.base={60:{'id':60,'name':'U-материал','kind':'item','category':'other','type_code':0x87}}
    core.rebuild_catalog()
    assert core.catalog[60]['category']=='material'
    core.overrides={60:{'id':60,'name':'Мой предмет','category':'other'}};core.rebuild_catalog()
    assert core.catalog[60]['category']=='other'


def test_english_scan_fills_partial_cache_and_preserves_russian(core,tmp_path):
    core.base={0:{'id':0,'name':'Снадобье Тиа','description':'Лечит HP.','_locale':'ru'},
               3228:{'id':3228,'name':'Моя Эрда','description':'Мой перевод.','category':'quartz_master','_locale':'ru'}}
    core.english={3808:{'id':3808,'name':"Altina's Millium Hat",'description':'An English hat.'}}
    core.rebuild_catalog();assert core.needs_english_catalog()
    game=tmp_path/'CS4';folder=game/'data/text/dat_en';folder.mkdir(parents=True)
    (folder/'t_item_en.tbl').write_bytes(native_table(
        ('item',native_item(i=0,category=0x81,name='Tear Balm',description='Restores HP.')),
        ('item',native_item(i=3228,category=0xc9,name='Erda',description='Master quartz.'))))
    core.scan_game(game)
    assert not core.needs_english_catalog()
    core.set_language('en')
    assert core.item_name(0)=='Tear Balm' and core.description(0)=='Restores HP.'
    assert core.item_name(3228)=='Erda' and core.catalog[3228]['_english_name']=='Erda'
    assert core.item_name(3808)=="Altina's Millium Hat"
    core.set_language('ru')
    assert core.item_name(0)=='Снадобье Тиа' and core.description(0)=='Лечит HP.'
    assert core.item_name(3228)=='Моя Эрда'
