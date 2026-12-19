import io
import json
import struct
import pytest
from catalog_core import parse_item_tbl, save_catalog_json,load_catalog_json
from catalog_visibility import is_visible_item
from game_icons import icon_key
from original_item_icons import original_icon_for_item


def native_table(*rows):
    groups={kind:sum(k==kind for k,_ in rows) for kind,_ in rows}
    return struct.pack('<HI',len(rows),len(groups))+b''.join(k.encode()+b'\0'+struct.pack('<I',v) for k,v in groups.items())+b''.join(k.encode()+b'\0'+struct.pack('<H',len(v))+v for k,v in rows)


def native_item(i=42,category=0x8c,name='CS4 Sword',description='Weapon description',quartz=False,stats=None,character=7):
    meta=bytearray(150);meta[:2]=b'\xee\x99';meta[2]=category
    struct.pack_into('<10i',meta,100,*(stats or [50000,-40000,0,0,0,0,0,0,0,0]))
    tail=bytes(8)+(struct.pack('<6H',1,2,0,65535,3,3) if quartz else b'')
    return struct.pack('<HH',i,character)+b'flags\0'+meta+name.encode()+b'\0'+description.encode()+b'\0'+tail


@pytest.mark.parametrize('code,category',[(0x87,'material'),(0x8c,'weapon'),(0xbe,'armor'),(0xbf,'shoes'),(0xc0,'accessory'),(0xc1,'costume'),(0xc9,'quartz_master'),(0xd3,'food'),(0xdc,'fish'),(0x86,'card')])
def test_native_cs4_category_is_read_after_d1(code,category):
    data=parse_item_tbl(native_table(('item',native_item(category=code))))
    assert data[42]['category']==category and data[42]['character']==7
    assert data[42]['type_code']==code and data[42]['stats']=={'STR':50000,'DEF':-40000}


def test_native_quartz_arts_no_cs3_effect_guessing():
    r=parse_item_tbl(native_table(('item_q',native_item(category=0xc8,quartz=True))))[42]
    assert r['arts']==[1,2,3] and r['kind']=='quartz'
    assert not {'element','effects','rarity'} & r.keys()


def test_localized_names_and_signed_int32_json_roundtrip(tmp_path):
    row=native_item(name='Меч CS4',description='Описание',stats=[2**31-1,-2**31]+[0]*8)
    records=parse_item_tbl(native_table(('item',row)))
    file=tmp_path/'catalog.json';save_catalog_json(file,records)
    assert load_catalog_json(file)==records


@pytest.mark.parametrize('tail',[-1,1])
def test_wrong_native_length_is_rejected(tail):
    body=native_item();body=body[:tail] if tail<0 else body+b'\0'
    with pytest.raises(ValueError):parse_item_tbl(native_table(('item',body)))


def test_cs3_layout_is_rejected():
    body=struct.pack('<HH',42,0)+b'\0'+bytes(127)+b'CS3 Name\0Description\0'+bytes(8)
    with pytest.raises(ValueError):parse_item_tbl(native_table(('item',body)))


def test_visibility_does_not_reuse_cs3_id_rules():
    assert is_visible_item({'id':249,'name':'Actual CS4 item'})
    assert is_visible_item({'id':2125,'name':'reserve','description':'◆'})
    assert not is_visible_item({'id':42,'name':'unused item'})


@pytest.mark.parametrize('category',['weapon','food','fish','quartz_master','material','quest','orbment'])
def test_cs3_numeric_ids_do_not_choose_cs3_specific_icons(category):
    for i in (60,249,1200,2100,2250,3150,3207,3350):
        assert icon_key({'category':category},i)==category
    icon=original_icon_for_item(3207,{'category':category})
    assert icon is not None and icon.match=='family' and not icon.verified


def test_explicit_item_png_overrides_family(tmp_path):
    from catalog_core import resource_path
    folder=tmp_path/'by_id';folder.mkdir()
    png=resource_path('icons/original/Armour (Sen III Item).png').read_bytes()
    (folder/'3207.png').write_bytes(png)
    result=original_icon_for_item(3207,{'category':'quartz_master'},cache=tmp_path,manual=tmp_path)
    assert result.match=='item' and result.path==folder/'3207.png' and not result.verified


@pytest.mark.parametrize('element',['water','Water','WATER'])
def test_explicit_quartz_element_is_case_insensitive(element):
    assert icon_key({'category':'quartz_normal','element':element},3350)=='quartz_water'


@pytest.mark.parametrize('character',[10,23])
def test_weapon_stances_with_localized_aliases_keep_first_record(character):
    first=native_item(name='Сокрушитель мечей',character=character)
    second=native_item(name='Мечелом',character=character,stats=[123]+[0]*9)
    rows=parse_item_tbl(native_table(('item',first),('item',second)))
    assert len(rows)==1 and rows[42]['name']=='Сокрушитель мечей'
    assert rows[42]['stats']['STR']==50000


@pytest.mark.parametrize('changes',[{'character':11},{'category':0xc1},{'description':'Other item'}])
def test_conflicting_items_are_not_mistaken_for_weapon_stances(changes):
    first=native_item(name='First',character=10)
    second=native_item(**{'name':'Second','character':10,**changes})
    with pytest.raises(ValueError,match='Конфликтующие'):
        parse_item_tbl(native_table(('item',first),('item',second)))


def test_icons_follow_cs4_character_metadata_and_master_names(tmp_path):
    for item_id in (42,3207,65000):
        weapon=original_icon_for_item(item_id,{'category':'weapon','character':11},cache=tmp_path,manual=tmp_path)
        assert weapon.path.name=='Twin Swords Kurt (Sen III Weapon).png'
        for name in ('Калейдо','Калейдо EX','Kaleido EX'):
            master=original_icon_for_item(item_id,{'category':'quartz_master','name':name},cache=tmp_path,manual=tmp_path)
            assert master.path.name=='Kaleido (Sen IV MQ).png' and master.verified
    unknown=original_icon_for_item(3207,{'category':'quartz_master','name':'Unknown CS4 quartz'},cache=tmp_path,manual=tmp_path)
    assert unknown.path.name=='Lost (Sen III Quartz).png'


def test_all_31_master_names_and_ex_variants_resolve_to_native_art(tmp_path):
    from game_icons import CS4_MASTER_NAMES
    paths=set()
    for name in CS4_MASTER_NAMES:
        for suffix in ('',' EX'):
            found=original_icon_for_item(65000,{'category':'quartz_master','name':name+suffix},cache=tmp_path,manual=tmp_path)
            assert found and found.verified and found.match=='item',name+suffix
            assert found.path.name==f'{name} (Sen IV MQ).png'
            paths.add(found.path)
    assert len(paths)==31
    for name in ('Эрда','Эрда EX','Воден','Воден EX','София','Динамис'):
        assert original_icon_for_item(42,{'category':'quartz_master','name':name},cache=tmp_path,manual=tmp_path).verified
    translated=original_icon_for_item(42,{'category':'quartz_master','name':'Другое имя','_english_name':'Erda'},cache=tmp_path,manual=tmp_path)
    assert translated.path.name=='Erda (Sen IV MQ).png'


def test_master_texture_extraction_rejects_invalid_data():
    from tools.extract_cs4_master_icons import decode_lz4,decode_texture
    assert decode_lz4(b'\x50hello',5)==b'hello'
    assert decode_lz4(b'\x10a\x01\x00',5)==b'aaaaa'
    for data,size in [(b'\xf0',1),(b'\x20a',2),(b'\x00\x00\x00',4),(b'\x50hello',4)]:
        with pytest.raises(ValueError):decode_lz4(data,size)
    with pytest.raises(ValueError):decode_texture(b'wrong texture')


def test_small_stock_dlc_tables_are_recognized_as_english():
    from catalog_locale import catalog_locale
    assert catalog_locale({3805:{'name':'Qilin Dress','description':'Eastern-style outfit.'}})=='en'
    assert catalog_locale({3805:{'name':'Qilin Dress','description':'Платье в восточном стиле.'}})=='ru'
@pytest.mark.parametrize('character',[[],{},'10',True,-1,65536])
def test_invalid_json_character_is_rejected(tmp_path,character):
    path=tmp_path/'catalog.json'
    path.write_text(json.dumps({'items':[{'id':42,'name':'Weapon','category':'weapon','character':character}]}),encoding='utf-8')
    with pytest.raises(ValueError,match='персонаж'):load_catalog_json(path)


@pytest.mark.parametrize('code,category', [(0x88, 'material'), (0xd8, 'ingredient')])
def test_ore_and_special_ingredients_follow_both_installed_tables(code, category):
    row = native_item(category=code, name='Different translation', character=65535)
    assert parse_item_tbl(native_table(('item', row)))[42]['category'] == category


def test_localized_stance_descriptions_do_not_change_weapon_stats():
    first = native_item(i=1231, character=10, description='Положение 1', stats=[1290, 104]+[0]*8)
    second = native_item(i=1231, character=10, description='Положение 2', stats=[1265]+[0]*9)
    parsed = parse_item_tbl(native_table(('item', first), ('item', second)))
    assert parsed[1231]['description'] == 'Положение 1'
    assert parsed[1231]['stats'] == {'STR': 1290, 'DEF': 104}


def test_unrelated_duplicate_cannot_silently_replace_same_named_item():
    rows = native_table(('item', native_item()), ('item', native_item(category=0xc1)))
    with pytest.raises(ValueError, match='Повторяющийся ID'):
        parse_item_tbl(rows)


def test_magic_help_with_zero_effect_flag_group(tmp_path):
    from quartz_details import enrich_english_descriptions
    # Match the group order and the empty magic_effflag group used by CS4 PC.
    body = struct.pack('<HH', 42, 65535) + b'BEDN\0' + bytes(103) + b'Ani\0Spell\0Restores HP.\0'
    header = struct.pack('<HI', 1, 3) + b'magic\0' + struct.pack('<I', 1)
    header += b'magic_effflag\0' + bytes(4) + b'btcalc\0' + bytes(4)
    (tmp_path/'t_magic.tbl').write_bytes(header + b'magic\0' + struct.pack('<H', len(body)) + body)
    catalog = {22: {'kind': 'quartz', 'name': 'English quartz', 'description': '◆', 'arts': [42]}}
    enrich_english_descriptions(catalog, tmp_path)
    assert catalog[22]['generated_description'] == 'Spell\nRestores HP.'
    assert catalog[22]['description'] == '◆'


@pytest.mark.parametrize('file', ['catalog_scanned.json', 'catalog_english.json',
                                  'catalog_overrides.json', 'settings.json'])
def test_deeply_nested_json_never_prevents_startup(tmp_path, monkeypatch, file):
    from game_scan import config_dir
    from qt_backend import EditorCore
    monkeypatch.setenv('APPDATA', str(tmp_path))
    config_dir().mkdir()
    path = config_dir()/file
    raw = b'['*50000 + b']'*50000
    path.write_bytes(raw)
    core = EditorCore()
    assert core.catalog == {} and core.language == 'ru'
    assert path.read_bytes() == raw


def test_invalid_profile_paths_dont_break_preferences(tmp_path, monkeypatch):
    from game_scan import config_dir, load_settings
    from qt_backend import EditorCore
    monkeypatch.setenv('APPDATA', str(tmp_path))
    config_dir().mkdir()
    path = config_dir()/'settings.json'
    path.write_text(json.dumps({'game_root': '\ud800', 'save_directory': 'dir\0name',
                                'favorites': [12, 12, 9999, '20', True, -1],
                                'recents': ['14', 12, 14], 'auto_update_check': False}),
                    encoding='utf-8-sig')
    core = EditorCore()
    core.set_language('en')
    settings = load_settings()
    assert settings['game_root'] == settings['save_directory'] == ''
    assert settings['favorites'] == [12, 20] and settings['recents'] == [14, 12]
    assert settings['language'] == 'en' and not settings['auto_update_check']


@pytest.mark.parametrize('field', ['name', 'description', 'generated_description', 'note'])
def test_cache_rejects_unpaired_surrogates_before_merge(tmp_path, field):
    path = tmp_path/'catalog.json'
    row = {'id': 42, 'name': 'Item', 'generated_description_locale': 'en', field: '\ud800'}
    path.write_text(json.dumps([row]), encoding='utf-8')
    with pytest.raises(ValueError, match='Неверная запись'):
        load_catalog_json(path)


def test_semicolon_csv_with_commas_in_description(tmp_path):
    from catalog_core import parse_csv
    path = tmp_path/'items.csv'
    path.write_text('ID;Item;Description\n"42";Sword;STR, ATS, HP\n', encoding='utf-8-sig')
    assert parse_csv(path)[42] == {'id': 42, 'name': 'Sword', 'description': 'STR, ATS, HP'}


@pytest.mark.parametrize('bad_url', [
    'https://example.invalid/x.png', 'http://kiseki.fandom.com/x.png',
    'https://user@kiseki.fandom.com/x.png', 'https://kiseki.fandom.com:2222/x.png',
])
def test_icon_requests_and_redirects_use_the_same_allowlist(bad_url):
    from urllib.request import Request
    from game_icons import API_URL, _IconRedirects, _read_url
    with pytest.raises(ValueError):
        _read_url(bad_url, opener=lambda *args, **kwargs: pytest.fail('Unexpected network request'))
    handler = _IconRedirects()
    with pytest.raises(ValueError):
        handler.redirect_request(Request(API_URL), None, 302, '', {}, bad_url)
    allowed = 'https://static.wikia.nocookie.net/item.png'
    assert handler.redirect_request(Request(API_URL), None, 302, '', {}, allowed).full_url == allowed


@pytest.mark.parametrize('response', [None, {'query': None}, {'query': {'pages': [None]}},
                                      {'query': {'pages': [{'title': 'File:X.png', 'imageinfo': [None]}]}}])
def test_malformed_wiki_response_keeps_cache_untouched(tmp_path, response):
    from game_icons import download_original_icons
    def opener(request, timeout):
        return io.BytesIO(json.dumps(response).encode())
    added, errors = download_original_icons(tmp_path, opener=opener, mapping={'test': 'X.png'})
    assert not added and errors and not list(tmp_path.iterdir())


def test_large_icon_import_stops_before_decoding(tmp_path, monkeypatch):
    import game_icons
    (tmp_path/'42.png').write_bytes(bytes(1025))
    monkeypatch.setattr(game_icons, 'MAX_DOWNLOAD_BYTES', 1024)
    monkeypatch.setattr(game_icons, '_ensure_png', lambda data: pytest.fail('Oversized file decoded'))
    assert game_icons.import_original_icons(tmp_path, tmp_path/'cache') == (0, ['42.png'])


def test_escaped_surrogate_pair_survives_utf8_roundtrip(tmp_path):
    row = {'id': 42, 'name': 'Special \U0001f48e'}
    path = tmp_path/'catalog.json'
    path.write_text(json.dumps([row]), encoding='utf-8')
    save_catalog_json(path, load_catalog_json(path))
    assert load_catalog_json(path) == {42: row}


def test_merging_catalog_cannot_publish_an_unreadable_cache(tmp_path, monkeypatch):
    path = tmp_path/'catalog.json'
    path.write_bytes(b'[]')
    monkeypatch.setattr('catalog_core.MAX_CATALOG_BYTES', 80)
    with pytest.raises(ValueError, match='Каталог слишком большой'):
        save_catalog_json(path, {1: {'id': 1, 'name': 'Я'*40}})
    assert path.read_bytes() == b'[]'


@pytest.mark.parametrize('interrupted', [False, True])
def test_profile_migration_cannot_overwrite_concurrent_edits_or_publish_partial_files(
        tmp_path, monkeypatch, interrupted):
    from beta_config import STABLE_FOLDER, beta_dir, seed_beta_profile
    monkeypatch.setenv('APPDATA', str(tmp_path))
    original = tmp_path/STABLE_FOLDER/'settings.json'
    original.parent.mkdir()
    original.write_bytes(b'{"language":"ru"}')
    target = beta_dir()/original.name

    def copy(source, stage):
        stage.write_bytes(b'{"lang')
        if interrupted:
            raise OSError('Interrupted migration')
        target.write_bytes(b'{"language":"en","favorites":[42]}')
        stage.write_bytes(source.read_bytes())

    monkeypatch.setattr('beta_config.shutil.copyfile', copy)
    if interrupted:
        with pytest.raises(OSError, match='Interrupted migration'):
            seed_beta_profile()
        assert not list(beta_dir().iterdir())
    else:
        seed_beta_profile()
        assert target.read_bytes() == b'{"language":"en","favorites":[42]}'
        assert list(beta_dir().iterdir()) == [target]
    assert original.read_bytes() == b'{"language":"ru"}'


def test_game_data_audit_reads_utf8_manifest_on_western_windows(tmp_path, monkeypatch):
    from pathlib import Path
    from tools import audit_game_data

    table = tmp_path/'t_item.tbl'
    table.write_bytes(native_table(('item', native_item())))
    manifest = audit_game_data.ROOT/'icons/original/sources.json'
    read_text = Path.read_text

    def western_default(path, encoding=None, *args, **kwargs):
        if path == manifest and encoding is None:
            encoding = 'cp1252'
        return read_text(path, encoding, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', western_default)
    monkeypatch.setattr('sys.argv', ['audit', '--table', str(table), '--output', str(tmp_path)])
    audit_game_data.main()
    report = json.loads((tmp_path/'CS4_GAME_DATA_CHECK.json').read_text(encoding='utf-8'))
    assert report['checks']['original_asset_hashes']['status'] == 'PASS'


@pytest.mark.parametrize('full', [False, True])
def test_game_data_audit_handles_clear_data_and_full_inventory(tmp_path, monkeypatch, full, ng_plus_save_bytes):
    from cs4_save import CS4Save, RECORD_COUNT
    from tools import audit_game_data
    monkeypatch.setenv('APPDATA', str(tmp_path/'profile'))
    table = tmp_path/'t_item.tbl'
    table.write_bytes(native_table(('item', native_item())))
    source = tmp_path/'save001.dat'
    save = CS4Save(ng_plus_save_bytes)
    save.set_quantities({entry.item_id: 0 for entry in save.items()})
    if full:
        save.set_quantities({3000+i: 1 for i in range(RECORD_COUNT-16)})
    before = save.bytes()
    source.write_bytes(before)
    output = tmp_path/'report'
    monkeypatch.setattr('sys.argv', ['audit', '--table', str(table), '--save', str(source), '--output', str(output)])
    audit_game_data.main()
    report = json.loads((output/'CS4_GAME_DATA_CHECK.json').read_text(encoding='utf-8'))
    assert report['saves'][0]['random_batches'] == 100
    assert report['saves'][0]['copy_backup_reopen'] == 'PASS'
    assert source.read_bytes() == before
