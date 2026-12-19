"""Behavior regressions for the rebuilt Qt shell; synthetic saves only."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM','windows' if os.name=='nt' else 'offscreen')
from PySide6.QtCore import Qt, QItemSelectionModel
from PySide6.QtWidgets import QApplication
from preview_demo import create_demo_window, DemoCore


class ReferenceHUD(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.win=create_demo_window();self.win.show();self.app.processEvents()

    def tearDown(self):
        self.win.core.reset();self.win._quantity_user_edited=False;self.win.close();self.win.core.cleanup()
        self.win.deleteLater();self.app.processEvents()

    def test_resize_and_navigation_preserve_bounds_and_pending_quantity(self):
        original=self.win.core.save.bytes();self.win.qty.setValue(17)
        for width,height in [(1536,864),(1320,760),(1650,920),(1280,720),(1536,864)]:
            self.win.resize(width,height);self.app.processEvents()
            for section in ('tools','inventory','catalog'):
                self.win.show_section(section);self.app.processEvents()
                if section!='tools':
                    self.assertLessEqual(self.win.detail_shell.geometry().right(),width-16)
                    self.assertGreaterEqual(self.win.description.height(),110)
                    self.assertGreaterEqual(self.win.cat_table.columnWidth(0),175)
                    self.assertTrue(self.win.detail.rect().contains(self.win.apply_btn.geometry()))
                self.assertEqual(self.win.qty.value(),17)
        self.assertEqual(self.win.core.save.bytes(),original)

    def test_catalog_and_inventory_filters_are_independent(self):
        self.win.filter_group='weapon';self.win.update_tables()
        self.win.show_section('inventory')
        self.assertEqual(self.win.inv_table.rowCount(),self.win.core.save.occupied_count)
        self.win.inv_filter_group='quartz_master';self.win.update_tables()
        ids=self.win.selected_ids(self.win.inv_table)
        self.assertEqual(len(ids),0)
        self.assertEqual(self.win.inv_table.rowCount(),11)
        self.win.show_section('catalog')
        self.assertEqual(self.win.cat_table.rowCount(),3)

    def test_bulk_actions_appear_for_multiple_rows_and_wait_for_apply(self):
        before=self.win.core.save.bytes();table=self.win.cat_table
        table.clearSelection()
        for row in (0,1):
            table.selectionModel().select(table.model().index(row,0),
                QItemSelectionModel.SelectionFlag.Select|QItemSelectionModel.SelectionFlag.Rows)
        self.app.processEvents()
        self.assertTrue(self.win.bulk_bar.isVisible())
        self.assertEqual(self.win.core.save.bytes(),before)
        self.win.qty.setValue(9);self.win.apply_bulk()
        self.assertEqual(self.win.core.quantity(3200),9)
        self.assertEqual(self.win.core.quantity(3201),9)
        self.win.undo();self.assertEqual(self.win.core.save.bytes(),before)

    def test_language_change_keeps_inventory_filter_and_pending_edit(self):
        original=self.win.core.save.bytes()
        self.win.show_section('inventory');self.win.inv_filter_group='quartz_master'
        self.win.populate_categories();self.win.update_tables();self.win.show_item(3207)
        self.win.qty.setValue(23);self.win.lang.setCurrentIndex(1);self.app.processEvents()
        self.assertEqual(self.win.qty.value(),23)
        self.assertEqual(self.win.inv_table.rowCount(),11)
        self.assertEqual(self.win.item_name.text(),'Kaleido')
        self.assertEqual(self.win.core.save.bytes(),original)

    def test_long_unbroken_item_names_are_elided_and_available_in_full(self):
        title=self.win.item_name
        self.win.resize(1280,720)
        self.app.processEvents()
        for name in ('LongName'*19,'Название '+'Ж'*160+' EX'):
            with self.subTest(name=name):
                title.setText(name)
                self.app.processEvents()
                self.assertIn('…',title.text())
                for line in title.text().splitlines():
                    self.assertLessEqual(title.fontMetrics().horizontalAdvance(line),title.width())
                self.assertEqual(title.toolTip(),name)
                self.assertEqual(title.accessibleName(),name)
        title.setText('Kaleido')
        self.assertEqual(title.text(),'Kaleido')

    def test_review_keeps_long_filename_and_unapplied_quantity_warning_readable(self):
        from qt_changes_dialog import ChangesDialog
        filename='save_'+'copy_'*36+'007.dat'
        name='Ж'*150
        self.win.core.source=self.win.core.source.with_name(filename)
        self.win.show_item(3207)
        self.win.qty.setValue(12)
        with patch.object(self.win.core,'item_name',return_value=name):
            dialog=ChangesDialog(self.win,'copy')
        try:
            dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            dialog.resize(650,380)
            dialog.show()
            self.app.processEvents()
            self.assertIn('…',dialog.destination.text())
            self.assertTrue(dialog.destination.text().endswith('007.dat'))
            self.assertIn(filename,dialog.destination.toolTip())
            self.assertLessEqual(dialog.destination.fontMetrics().horizontalAdvance(dialog.destination.text()),
                                 dialog.destination.width())
            self.assertIn('не будет записан',dialog.note.text())
            self.assertIn(name,dialog.note.toolTip())
            self.assertNotIn(name,dialog.note.text())
            self.assertLessEqual(dialog.minimumSizeHint().width(),dialog.width())
        finally:
            dialog.reject()
            dialog.deleteLater()

    def test_focus_is_painted_for_tabs_and_icon_only_buttons(self):
        for button in (self.win.tabcat,self.win.tabinv,self.win.help_button,self.win.favorite_btn):
            with self.subTest(button=button):
                with patch.object(button,'hasFocus',return_value=False):
                    normal=button.grab().toImage()
                with patch.object(button,'hasFocus',return_value=True):
                    self.assertNotEqual(normal,button.grab().toImage())


class DemoIsolation(unittest.TestCase):
    def test_preview_never_writes_user_profile_or_exports_synthetic_save(self):
        with tempfile.TemporaryDirectory() as td,patch.dict(os.environ,{'APPDATA':td}):
            core=DemoCore()
            try:
                core.change({3207:5});core.set_language('en');core.toggle_favorite(3207)
                with self.assertRaises(RuntimeError):core.save_copy(Path(td)/'save001.dat')
                with self.assertRaises(RuntimeError):core.overwrite_with_backup()
                self.assertEqual(list(Path(td).iterdir()),[])
            finally:core.cleanup()


if __name__=='__main__':unittest.main()
