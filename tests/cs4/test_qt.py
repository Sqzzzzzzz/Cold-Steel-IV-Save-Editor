import re
from unittest.mock import patch
import pytest
from PySide6.QtCore import Qt,QItemSelectionModel,QPoint,QTimer
from PySide6.QtTest import QTest
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication,QAbstractButton,QLabel,QMenu
from qt_window import MainWindow
from qt_backend import EditorCore
from qt_errors import error_text
from preview_demo import synthetic_demo_save


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app,tmp_path,monkeypatch):
    monkeypatch.setenv('APPDATA',str(tmp_path/'profile'))
    core=EditorCore();core.settings['auto_latest']=False
    core.base={20:{'id':20,'name':'Предмет','description':'Описание','category':'consumable','_locale':'ru'},
               60:{'id':60,'name':'Материал','description':'Материал','category':'material','_locale':'ru'}}
    core.english={20:{'id':20,'name':'Item','description':'Description','category':'consumable'},
                  60:{'id':60,'name':'Material','description':'Material','category':'material'}}
    core.rebuild_catalog();source=tmp_path/'save001.dat';source.write_bytes(synthetic_demo_save());core.open_file(source)
    with patch.object(MainWindow,'initial_load',lambda self:None):w=MainWindow(core)
    w.resize(1536,864);w.show();app.processEvents()
    yield w
    core.reset();w._quantity_user_edited=False;w.close();w.deleteLater();app.processEvents()


def test_real_widgets_edit_undo_and_language(window,app):
    w=window;before=w.core.save.bytes();w.show_section('catalog');w.show_item(20)
    w.qty.setValue(7);w.apply_single()
    assert w.core.quantity(20)==7
    w.undo();assert w.core.save.bytes()==before
    w.qty.setValue(25);w.lang.setCurrentIndex(1);app.processEvents()
    assert w.qty.value()==25 and w.core.save.bytes()==before
    assert 'Cold Steel IV' in w.windowTitle() and 'COLD STEEL IV' in w.subtitle.text()
    assert w.item_name.text()=='Item'
    assert w.cat_table.horizontalHeader().sectionsMovable() is False


def test_ng_plus_material_quantity_is_shown_and_editable(window, app, tmp_path, ng_plus_save_bytes):
    source = tmp_path / 'save002.dat'
    source.write_bytes(ng_plus_save_bytes)
    window.core.open_file(source)
    window.show_item(60)
    assert window.qty.maximum() == 999 and window.qty.value() == 268
    assert '999' in window.qty_caption.toolTip() and not window.has_pending_quantity()

    window.qty.setValue(812)
    window.lang.setCurrentIndex(1)
    app.processEvents()
    assert window.qty.value() == 812 and window.has_pending_quantity()
    assert window.qty_caption.toolTip() == 'Allowed quantity: 0 to 999'
    window.apply_single()
    assert window.core.quantity(60) == 812
    assert window.core.save.bytes()[0x46F1C:] == ng_plus_save_bytes[0x46F1C:]

    window.show_item(20)
    assert window.qty.maximum() == 99 and window.qty.value() == 15
    assert window.qty_caption.toolTip() == 'Allowed quantity: 0 to 99'


def test_bulk_quantity_uses_the_limit_for_all_selected_items(window, tmp_path, ng_plus_save_bytes):
    source = tmp_path / 'save002.dat'
    source.write_bytes(ng_plus_save_bytes)
    window.core.open_file(source)
    window.update_tables()
    table = window.cat_table
    rows = {table.item(row, 0).data(Qt.ItemDataRole.UserRole): table.model().index(row, 0)
            for row in range(table.rowCount())}
    selection = table.selectionModel()
    flags = QItemSelectionModel.SelectionFlag
    selection.select(rows[20], flags.Select | flags.Rows)
    selection.select(rows[60], flags.Select | flags.Rows)

    assert window.bulk_bar.isVisible()
    assert window.qty.value() == 268 and window.qty.maximum() == 999
    assert not window.add_bulk.isEnabled()
    assert '99' in window.selection_info.text()
    assert window.add_bulk.toolTip().endswith('99')
    window.add_bulk.click()
    assert window.core.save.bytes() == ng_plus_save_bytes

    window.add_one.click()
    assert window.core.quantity(20) == window.core.quantity(60) == 1
    window.undo()
    assert not window.add_bulk.isEnabled()

    window.qty.setValue(99)
    assert window.add_bulk.isEnabled()
    window.add_bulk.click()
    assert window.core.quantity(20) == window.core.quantity(60) == 99

    selection.select(rows[60], flags.ClearAndSelect | flags.Rows)
    assert window.qty.maximum() == 999 and not window.bulk_bar.isVisible()
    assert window.add_bulk.toolTip().endswith('999')
    window.qty.setValue(999)
    window.apply_btn.click()
    assert window.core.quantity(60) == 999 and window.core.quantity(20) == 99


def test_navigation_sorting_and_search_do_not_modify_save(window,app):
    w=window;before=w.core.save.bytes()
    for section in ('tools','inventory','catalog'):
        w.show_section(section);app.processEvents()
    w.cat_search.setText('Предмет');QTest.qWait(250);app.processEvents()
    assert w.cat_table.rowCount()==1
    w.cat_search.clear();w.cat_table.sortItems(0,Qt.SortOrder.DescendingOrder);app.processEvents()
    assert w.core.save.bytes()==before


@pytest.mark.parametrize('mode', ['manual','latest','silent'])
def test_opening_another_save_clears_previous_selections(window, app, tmp_path, ng_plus_save_bytes, mode):
    w = window
    w.initial_load_timer.stop()
    w.inv_table.selectAll()
    w.cat_table.selectAll()
    assert w.bulk_bar.isVisible() and len(w.selected_ids(w.cat_table)) == 2
    other = tmp_path / 'save002.dat'
    other.write_bytes(ng_plus_save_bytes)
    if mode == 'manual':
        with patch('qt_window.QFileDialog.getOpenFileName', return_value=(str(other), '')):
            w.open_save_dialog()
    else:
        with patch.object(w.core, 'latest', side_effect=lambda:w.core.open_file(other)):
            w.load_latest(silent=mode == 'silent')
    assert w.core.source == other
    assert not w.bulk_bar.isVisible() and not w.add_bulk.isEnabled()
    for table in (w.cat_table, w.inv_table):
        assert not w.selected_ids(table) and table.currentItem() is None
    assert w.active_item_id is None and not w.has_pending_quantity()
    assert not w.big_icon.toolTip() and not w.quantity_note.toolTip()
    w.add_bulk.click()
    assert w.core.save.bytes() == ng_plus_save_bytes
    app.processEvents()
    cell = w.cat_table.item(0,0)
    QTest.mouseClick(w.cat_table.viewport(),Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                     w.cat_table.visualItemRect(cell).center())
    assert w.active_item_id == cell.data(Qt.ItemDataRole.UserRole)
    assert w.apply_btn.isEnabled()


def test_cancel_invalid_file_and_deferred_startup_preserve_current_save(window, tmp_path):
    w = window
    w.cat_table.selectRow(0)
    w.qty.setValue(39)
    current = w.core.save
    w.core.settings['auto_latest'] = True
    with patch.object(w.core, 'latest') as latest:
        w.initial_load()
        latest.assert_not_called()
    from PySide6.QtWidgets import QMessageBox
    for path in ('', str(tmp_path/'not_a_save.dat')):
        with patch('qt_window.QMessageBox.question', return_value=QMessageBox.StandardButton.Yes), \
                patch('qt_window.QFileDialog.getOpenFileName', return_value=(path,'')), \
                patch('qt_window.QMessageBox.warning'):
            w.open_save_dialog()
        assert w.core.save is current and w.qty.value() == 39 and w.has_pending_quantity()
        assert w.selected_ids(w.cat_table) == [w.active_item_id]


def test_layout_fits_desktop_and_preserves_selection(window, app):
    from PySide6.QtCore import QSize
    from PySide6.QtWidgets import QScrollArea
    w = window
    w.initial_load_timer.stop()
    w.cat_table.selectAll()
    w.qty.setValue(999)
    w.resize(1280,720)
    app.processEvents()
    assert w.cat_table.horizontalHeaderItem(3).text() == 'Кол-во'
    assert w.add_one.width() >= 70 and w.add_bulk.width() >= 120
    assert w.del_bulk.width() >= 210
    assert w.add_bulk.geometry().right() < w.bulk_bar.width()
    for bounds in [QSize(1092,582), QSize(910,485), QSize(1280,693)]:
        w.fit_desktop(bounds)
        app.processEvents()
        scroll = w.centralWidget()
        assert isinstance(scroll, QScrollArea) and scroll.widget() is w.canvas
        assert w.width() <= bounds.width() and w.height() <= bounds.height()
        assert scroll.verticalScrollBar().maximum() > 0
        assert w.qty.value() == 999 and len(w.selected_ids(w.cat_table)) == 2
        assert not w.canvas._scaled_wall.isNull()
        w.show_toast('Не удалось сохранить настройки.', 'Could not save preferences.')
        for at_end in (True,False):
            for bar in (scroll.verticalScrollBar(), scroll.horizontalScrollBar()):
                bar.setValue(bar.maximum() if at_end else 0)
            app.processEvents()
            assert w.notice.isVisible()
            assert w.notice.parentWidget() is scroll.viewport()
            assert scroll.viewport().rect().contains(w.notice.geometry())


def test_navigation_keeps_draft_with_previous_selection_and_collapsed_categories(window):
    w = window
    w.tabinv.click()
    row = next(i for i in range(w.inv_table.rowCount())
               if w.inv_table.item(i,0).data(Qt.ItemDataRole.UserRole)==20)
    w.inv_table.selectRow(row)
    w.tabcat.click()
    w.cat_table.selectRow(1)
    assert w.active_item_id == 60
    w.qty.setValue(997)
    w.tabinv.click()
    assert not w.selected_ids(w.inv_table)
    w.tabcat.click()
    assert w.active_item_id == 60 and w.qty.value() == 997 and w.has_pending_quantity()
    w.cat_tree.collapseAll()
    w.favorite_btn.click()
    w.lang.setCurrentIndex(1)
    assert all(not w.cat_tree.topLevelItem(n).isExpanded() for n in range(w.cat_tree.topLevelItemCount()))
    assert w.core.quantity(60) == 24


def test_partial_cache_failure_shows_warning_after_scan(window):
    window.core.persistence_warning = 'catalog_english.json'
    window._scan_succeeded = True
    window.on_scan_finished()
    assert 'не удалось сохранить' in window.notice.text()
    assert 'catalog_english.json' in window.notice.toolTip()


def test_long_file_label_and_quick_favorites_restore_selection(window, app):
    w = window
    w.core.source = w.core.source.with_name('save_' + 'X'*135 + '.dat')
    w.refresh_save_labels()
    app.processEvents()
    assert w.rail_file.toolTip() == w.core.source.name
    assert w.rail_file.text().endswith('.dat') and '…' in w.rail_file.text()
    original = w.cat_tree.currentItem()
    w.cat_quick_favorite.click()
    assert not w.cat_tree.selectedItems()
    w.cat_quick_favorite.click()
    assert w.cat_tree.selectedItems() == [original]


def test_demo_language_switch_does_not_scan_user_install(window,monkeypatch):
    window.core.english = {}
    monkeypatch.setattr(window.core, 'demo_mode', True, raising=False)
    with patch.object(window, 'scan_game') as scan:
        window.lang.setCurrentIndex(1)
        scan.assert_not_called()


def test_warnings_survive_language_and_favorite_changes(window):
    window.show_item(20)
    with patch('qt_backend.save_settings',side_effect=PermissionError('read-only')):
        window.favorite()
        assert 'Настройки не удалось' in window.notice.text()
        window.lang.setCurrentIndex(1)
        assert 'Preferences could not' in window.notice.text()
    window.favorite()
    assert not window.notice.toolTip()
    assert error_text('Повторяющийся ID 10 в TBL','en') == 'Duplicate item ID 10 in TBL'


def test_table_sorting_is_independent_and_matches_header(window):
    w=window;before=w.core.save.bytes()
    def ids(table):
        return [table.item(row,0).data(Qt.ItemDataRole.UserRole) for row in range(table.rowCount())]
    w.cat_table.horizontalHeader().sectionClicked.emit(1)
    catalog_ids=ids(w.cat_table)
    assert catalog_ids==sorted(catalog_ids,reverse=True)
    w.inv_table.horizontalHeader().sectionClicked.emit(3)
    w.inv_table.horizontalHeader().sectionClicked.emit(3)
    inventory_ids=ids(w.inv_table)
    w.show_section('inventory');w.show_section('catalog')
    assert ids(w.cat_table)==catalog_ids
    assert ids(w.inv_table)==inventory_ids
    assert w.cat_table.horizontalHeader().sortIndicatorOrder()==Qt.SortOrder.DescendingOrder
    assert w.inv_table.horizontalHeader().sortIndicatorOrder()==Qt.SortOrder.DescendingOrder
    w.cat_table.horizontalHeader().sectionClicked.emit(1)
    assert ids(w.cat_table)==sorted(catalog_ids)
    assert ids(w.inv_table)==inventory_ids
    assert w.core.save.bytes()==before


def test_language_keeps_pending_flag_for_default_quantity(window,app):
    w=window
    w.core.base[42]={'id':42,'name':'New item','category':'consumable'}
    w.core.rebuild_catalog();w.update_tables();w.show_item(42)
    before=w.core.save.bytes()
    w.qty.setValue(2);w.qty.setValue(1)
    assert w.has_pending_quantity()
    w.lang.setCurrentIndex(1);app.processEvents()
    assert w.qty.value()==1 and w.has_pending_quantity()
    from qt_changes_dialog import ChangesDialog
    dialog=ChangesDialog(w,'copy')
    assert 'has not been applied' in dialog.note.text()
    dialog.deleteLater()
    assert w.core.save.bytes()==before


def test_quantity_context_menu_opens(window):
    shown=[]
    def choose_quantity():
        menus=window.qty.findChildren(QMenu)
        for menu in menus:
            if menu.isVisible():
                shown.append([x.text() for x in menu.actions()])
                menu.actions()[-1].trigger()
                menu.close()
    QTimer.singleShot(50,choose_quantity)
    window.qty.customContextMenuRequested.emit(QPoint(0,0))
    assert shown==[['1','10','50','99']]
    assert window.qty.value()==99


def test_english_controls_and_crc_error_are_localized(window,app):
    window.lang.setCurrentIndex(1);app.processEvents()
    for obj in window.findChildren(QLabel)+window.findChildren(QAbstractButton)+window.findChildren(QAction):
        if obj in (window.rail_folder,window.save_line):continue
        value=(obj.text() if hasattr(obj,'text') else '')+' '+obj.toolTip()
        assert not re.search('[А-Яа-яЁё]',value),value
    assert 'checksum mismatch' in error_text('Контрольная сумма CS4 не совпадает; файл повреждён или изменён','en')


def test_all_category_icons_have_artwork_instead_of_diamond(window):
    from PySide6.QtWidgets import QTreeWidgetItemIterator
    from qt_hud_widgets import hud_icon
    from categories import CATEGORY_NAMES
    diamond=hud_icon('unknown',25).pixmap(25,25).toImage()
    seen=set()
    for tree in (window.cat_tree,window.inv_tree):
        iterator=QTreeWidgetItemIterator(tree)
        while iterator.value():
            item=iterator.value();seen.add(item.data(0,Qt.ItemDataRole.UserRole))
            assert not item.icon(0).isNull()
            assert item.icon(0).pixmap(25,25).toImage()!=diamond,item.text(0)
            iterator+=1
    assert set(CATEGORY_NAMES)<=seen


def test_master_category_and_items_do_not_use_empty_slot(window):
    from PySide6.QtWidgets import QTreeWidgetItemIterator
    from catalog_core import resource_path
    from PySide6.QtGui import QIcon
    empty=QIcon(str(resource_path('icons/original/Master (Sen III Slot).png'))).pixmap(25,25).toImage()
    iterator=QTreeWidgetItemIterator(window.cat_tree)
    while iterator.value():
        item=iterator.value()
        if item.data(0,Qt.ItemDataRole.UserRole)=='quartz_master':
            assert item.icon(0).pixmap(25,25).toImage()!=empty
            assert item.icon(0).pixmap(25,25).toImage()==window._icon(None,{'category':'quartz_master','name':'Emblem'}).pixmap(25,25).toImage()
            assert window._icon_sources[None].path.name=='Emblem (Sen IV MQ).png'
            assert item.icon(0).pixmap(25,25,QIcon.Mode.Selected).toImage()==item.icon(0).pixmap(25,25,QIcon.Mode.Normal).toImage()
            break
        iterator+=1
    else:pytest.fail('Master category is missing')
    for item_id,name in [(3228,'Эрда'),(3268,'Эрда EX'),(3230,'Воден'),(3270,'Воден EX')]:
        icon=window._icon(item_id,{'category':'quartz_master','name':name})
        rendered=icon.pixmap(90,90).toImage()
        assert not rendered.isNull() and rendered.pixelColor(0,0).alpha()==0
        assert rendered.pixelColor(45,45).alpha()>0
        assert window._icon_sources[item_id].verified


def test_switching_to_english_refreshes_partial_cache(window,app):
    window.core.english={}
    with patch.object(window,'scan_game') as scan:
        window.lang.setCurrentIndex(1);app.processEvents()
        scan.assert_called_once_with(None,silent=True)


def test_idle_refresh_reuses_cells_and_preserves_pending_selection(window):
    from PySide6.QtTest import QSignalSpy
    w=window;table=w.cat_table
    selection=table.selectionModel()
    flags=QItemSelectionModel.SelectionFlag.Select|QItemSelectionModel.SelectionFlag.Rows
    for row in range(table.rowCount()):selection.select(table.model().index(row,0),flags)
    selection.setCurrentIndex(table.model().index(0,0),QItemSelectionModel.SelectionFlag.NoUpdate)
    w.show_item(20);w.qty.setValue(23)
    cells=[table.item(r,c) for r in range(table.rowCount()) for c in range(4)]
    changed=QSignalSpy(table.model().dataChanged)
    for _ in range(5):w.update_tables()
    assert changed.count()==0
    assert cells==[table.item(r,c) for r in range(table.rowCount()) for c in range(4)]
    assert set(w.selected_ids(table))=={20,60}
    assert table.currentRow()==0 and w.qty.value()==23 and w.has_pending_quantity()


def test_sort_filter_and_language_preserve_selected_ids_and_current(window,app):
    w=window;table=w.cat_table;sel=table.selectionModel()
    flags=QItemSelectionModel.SelectionFlag.Select|QItemSelectionModel.SelectionFlag.Rows
    for row in range(2):sel.select(table.model().index(row,0),flags)
    sel.setCurrentIndex(table.model().index(0,0),QItemSelectionModel.SelectionFlag.NoUpdate)
    w.show_item(20);w.qty.setValue(23)
    inventory_cells=[w.inv_table.item(r,0) for r in range(w.inv_table.rowCount())]
    for column in (0,1,2,3):
        w.sort_rows('catalog',column)
        assert set(w.selected_ids(table))=={20,60}
        assert table.item(table.currentRow(),0).data(Qt.ItemDataRole.UserRole)==20
    assert inventory_cells==[w.inv_table.item(r,0) for r in range(w.inv_table.rowCount())]
    w.cat_search.setText('Предмет');w.search_debounce.stop();w.update_tables()
    assert w.selected_ids(table)==[20]
    w.cat_search.clear();w.search_debounce.stop();w.update_tables()
    assert w.selected_ids(table)==[20]  # Removed selections do not reappear.
    w.lang.setCurrentIndex(1);app.processEvents()
    assert w.selected_ids(table)==[20] and w.qty.value()==23 and w.has_pending_quantity()


def test_reused_cells_clear_change_markers_after_undo_and_filtering(window):
    w=window;before=w.core.save.bytes()
    w.show_item(20);w.qty.setValue(7);w.apply_single()
    row=next(r for r in range(w.cat_table.rowCount()) if w.cat_table.item(r,0).data(Qt.ItemDataRole.UserRole)==20)
    assert all(w.cat_table.item(row,c).data(Qt.ItemDataRole.UserRole+1) for c in range(4))
    w.undo()
    assert all(w.cat_table.item(row,c).data(Qt.ItemDataRole.UserRole+1) is None for c in range(4))
    w.cat_table.sortItems(0,Qt.SortOrder.DescendingOrder)
    w.cat_search.setText('no match');w.search_debounce.stop();w.update_tables()
    assert w.cat_table.rowCount()==0
    w.cat_search.clear();w.search_debounce.stop();w.update_tables()
    assert w.cat_table.rowCount()==2 and w.core.save.bytes()==before


def test_search_cache_refreshes_after_catalog_and_language_change(window,app):
    w=window
    def search(text):
        w.cat_search.setText(text);w.search_debounce.stop();w.update_tables()
        return w.cat_table.rowCount()
    assert search('Описание')==1
    w.core.base[20]['description']='Новая подсказка'
    w.core.base[20]['name']='Новое название'
    w.core.rebuild_catalog();w.populate_categories()
    assert search('Описание')==0 and search('подсказка')==1
    assert w.cat_table.item(0,0).text()=='Новое название'
    w.core.english={**w.core.english,20:{'name':'Replacement','description':'Updated help'}}
    w.lang.setCurrentIndex(1);app.processEvents()
    assert search('подсказка')==0 and search('updated help')==1
    assert w.cat_table.item(0,0).text()=='Replacement'
    assert len(w._search_details)<=len(w.core.catalog)+w.inv_table.rowCount()


def test_categories_reuse_nodes_and_counts_follow_edits(window):
    from categories import item_in_category
    w=window
    nodes={kind:dict(items) for kind,items in w._category_nodes.items()}
    w.core.change({60:0,65000:1});w.populate_categories();w.update_tables()
    for kind,items in nodes.items():
        assert items==w._category_nodes[kind]
        records=(list(w.core.visible().values()) if kind=='catalog' else
                 [w.core.catalog.get(e.item_id,{'id':e.item_id,'category':'other'}) for e in w.core.save.items()])
        for key,node in items.items():
            if key not in ('favorites','recent'):
                assert int(node.text(1))==sum(item_in_category(record,key) for record in records)
    assert w._category_nodes['inventory']['other'].text(1)!='0'


def test_shared_icons_keep_per_item_provenance_and_refresh(window):
    from original_item_icons import OriginalIcon
    from catalog_core import resource_path
    w=window
    same=resource_path('icons/original/Accessory (Sen III Item).png')
    w._icon_pixmaps.clear();w._artwork_icons.clear()
    with patch('qt_window.original_icon_for_item',side_effect=[OriginalIcon(same,'family',False),OriginalIcon(same,'item',True)]):
        first=w._icon(20,{});second=w._icon(60,{})
    assert first.cacheKey()==second.cacheKey()
    assert w._icon_sources[20].match=='family' and w._icon_sources[60].match=='item'
    w.refresh_catalog()
    assert w._icon_sources[20].path!=same


def test_update_failure_restores_signals_and_painting_and_can_retry(window):
    w=window;w.core.change({20:7})
    with patch.object(w,'_icon',side_effect=RuntimeError('image failure')):
        with pytest.raises(RuntimeError,match='image failure'):w.update_tables()
    assert not w.cat_table.signalsBlocked() and w.cat_table.updatesEnabled()
    w.update_tables()
    row=next(r for r in range(w.cat_table.rowCount()) if w.cat_table.item(r,0).data(Qt.ItemDataRole.UserRole)==20)
    assert w.cat_table.item(row,3).text()=='7'
    w.cat_table.blockSignals(True);w.cat_table.setUpdatesEnabled(False)
    try:
        w.core.change({20:8});w.update_tables()
        assert w.cat_table.signalsBlocked() and not w.cat_table.updatesEnabled()
    finally:
        w.cat_table.blockSignals(False);w.cat_table.setUpdatesEnabled(True)


def test_exclusive_owned_filters_update_once(window):
    w=window;w.present.setChecked(True)
    with patch.object(w,'update_tables',wraps=w.update_tables) as refresh:
        w.missing.setChecked(True)
        assert refresh.call_count==1
    assert w.missing.isChecked() and not w.present.isChecked() and not w.owned_action.isChecked()
    with patch.object(w,'update_tables',wraps=w.update_tables) as refresh:
        w.owned_action.setChecked(True)
        assert refresh.call_count==1
    assert w.present.isChecked() and not w.missing.isChecked()


def test_scan_runs_off_thread_and_applies_on_gui_thread_without_leaking_threads(window,app,tmp_path):
    import time
    from types import SimpleNamespace
    from PySide6.QtCore import QThread,QCoreApplication,QEvent
    w=window;worker_threads=[];apply_threads=[];ticks=[]
    result=SimpleNamespace(root=tmp_path,files=[tmp_path/'t_item_en.tbl'],items=w.core.english,errors=[])
    def scan(root):
        worker_threads.append(QThread.currentThread())
        time.sleep(.06)
        return result
    original_apply=w.core.apply_scan_result
    def apply(value):
        apply_threads.append(QThread.currentThread())
        return original_apply(value)
    timer=QTimer(w);timer.setInterval(5);timer.timeout.connect(lambda:ticks.append(1));timer.start()
    with patch('qt_window.scan_game_tables',side_effect=scan),patch.object(w.core,'apply_scan_result',side_effect=apply):
        for _ in range(3):
            w.scan_game(tmp_path,silent=True)
            deadline=time.monotonic()+5
            while w.scan_thread is not None and time.monotonic()<deadline:QTest.qWait(10)
            assert w.scan_thread is None and w._scan_succeeded
            QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
            assert not w.findChildren(QThread)
    timer.stop()
    assert len(worker_threads)==len(apply_threads)==3 and len(ticks)>=3
    assert all(thread!=app.thread() for thread in worker_threads)
    assert all(thread==app.thread() for thread in apply_threads)


def test_scan_worker_snapshots_settings(window):
    from qt_window import ScanWorker
    window.core.settings['game_root']='first'
    worker=ScanWorker(window.core)
    window.core.settings['game_root']='second'
    with patch('qt_window.find_game_install',return_value=None) as find:
        worker.run()
    find.assert_called_once_with('first')


def test_transient_menus_and_review_dialogs_are_deleted(window):
    from PySide6.QtCore import QCoreApplication,QEvent
    from qt_changes_dialog import ChangesDialog
    def close_menu():
        for menu in window.qty.findChildren(QMenu):menu.close()
    def close_review():
        for dialog in window.findChildren(ChangesDialog):dialog.reject()
    for _ in range(8):
        QTimer.singleShot(0,close_menu)
        window.qty.customContextMenuRequested.emit(QPoint(0,0))
        QTimer.singleShot(0,close_review)
        assert not window.show_changes()
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        assert not window.qty.findChildren(QMenu)
        assert not window.findChildren(ChangesDialog)


def test_initial_load_is_cancelled_when_window_is_deleted(window):
    from PySide6.QtCore import QCoreApplication,QEvent
    with patch.object(MainWindow,'initial_load') as initial:
        temporary=MainWindow(window.core)
        temporary.close();temporary.deleteLater()
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        QTest.qWait(400)
        initial.assert_not_called()


def wait_until(predicate, timeout_ms):
    from time import monotonic
    deadline = monotonic() + timeout_ms / 1000
    while not predicate() and monotonic() < deadline:
        QTest.qWait(10)
    return predicate()


@pytest.fixture
def available_update(window, monkeypatch):
    from update_client import Release
    release = Release('2.0.0', '## Русский\n- Новая версия\n## English\n- New version', 1024)
    window.initial_load_timer.stop()
    monkeypatch.setattr('qt_updates.windows_build', lambda: True)
    monkeypatch.setattr('qt_updates.check_for_update', lambda current: release)
    window.show_section('tools')
    yield release
    if window.updates.dialog:
        window.updates.dialog.reject()
        wait_until(lambda: window.updates.dialog is None, 3000)


@pytest.mark.parametrize('language,notes', [('ru', '• Новая версия'), ('en', '• New version')])
def test_update_shows_localized_changes_before_consent(window, available_update, language, notes):
    from game_scan import load_settings
    window.lang.setCurrentIndex(int(language == 'en'))
    with patch('qt_updates.prepare_update') as prepare:
        window.updates.check(automatic=True)
        assert wait_until(lambda: window.updates.dialog is not None, 3000)
        dialog = window.updates.dialog
        assert dialog.notes.toPlainText() == notes
        assert available_update.version in dialog.findChild(QLabel, 'reviewHeading').text()
        dialog.later.click()
        assert window.updates.dialog is None and window.isVisible()
        window.auto_check.setChecked(False)
        assert not load_settings()['auto_update_check']
        window.update_button.click()
        assert wait_until(lambda: window.updates.dialog is not None, 3000)
        window.updates.dialog.reject()
        prepare.assert_not_called()


def test_update_preference_write_failure_is_visible(window, available_update):
    with patch('qt_backend.save_settings', side_effect=PermissionError('read-only')):
        window.auto_check.setChecked(False)
    assert window.core.persistence_warning == 'read-only'
    assert 'Настройки не удалось сохранить' in window.notice.text()
    with patch('qt_updates.Thread') as thread:
        window.updates.check(automatic=True)
        thread.assert_not_called()
        assert not window.updates.poll.isActive()


@pytest.mark.parametrize('apply', [True, False])
def test_update_cannot_discard_pending_edits(window, available_update, apply):
    window.show_item(60)
    window.qty.setValue(101)
    if apply:
        window.apply_single()
    before = window.core.save.bytes()
    window.update_button.click()
    assert wait_until(lambda: window.updates.dialog is not None, 3000)
    dialog = window.updates.dialog
    assert not dialog.install.isEnabled()
    dialog.later.click()
    assert window.core.save.bytes() == before and window.qty.value() == 101
    assert window.isVisible() and window.updates.pending is None


def test_update_cancel_during_verification_cannot_restart(window, available_update):
    from threading import Event
    from unittest.mock import Mock
    started, finish = Event(), Event()
    prepared = Mock()

    def prepare(release, progress, cancelled):
        progress(1024, 1024)
        started.set()
        finish.wait(3)
        return prepared

    with patch('qt_updates.prepare_update', prepare):
        window.update_button.click()
        assert wait_until(lambda: window.updates.dialog is not None, 3000)
        dialog = window.updates.dialog
        dialog.install.click()
        assert wait_until(started.is_set, 3000)
        dialog.later.click()
        finish.set()
        assert wait_until(lambda: window.updates.dialog is None, 3000)
    prepared.discard.assert_called_once()
    assert window.isVisible() and window.updates.pending is None


def test_update_offline_and_retry(window, available_update):
    with patch('qt_updates.check_for_update', side_effect=OSError), patch('qt_updates.QMessageBox.warning') as warn:
        window.updates.check(automatic=True)
        assert wait_until(window.update_button.isEnabled, 3000)
        warn.assert_not_called()
        window.update_button.click()
        assert wait_until(window.update_button.isEnabled, 3000)
        warn.assert_called_once()
    with patch('qt_updates.prepare_update', side_effect=ValueError('bad checksum')):
        window.update_button.click()
        assert wait_until(lambda: window.updates.dialog is not None, 3000)
        dialog = window.updates.dialog
        dialog.install.click()
        assert wait_until(dialog.install.isEnabled, 3000)
        assert window.isVisible() and window.updates.pending is None
    with patch('qt_updates.prepare_update') as prepare:
        dialog.install.click()
        assert wait_until(lambda: not window.isVisible(), 3000)
        assert window.updates.pending is prepare.return_value
