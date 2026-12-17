import ctypes
from ctypes import wintypes
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

if sys.platform == "win32":
    from sidedock import windowing
    from sidedock.diagnostics import start_diagnostics
    from sidedock.main import SideDock, app_icon


@unittest.skipUnless(sys.platform == "win32", "SideDock uses Windows APIs")
class DockStabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setWindowIcon(app_icon())

    def setUp(self):
        self.addCleanup(lambda: QTest.qWait(1))
        root = Path(self.enterContext(TemporaryDirectory()))
        data = root / "SideDockData"
        data.mkdir()
        (data / "settings.json").write_text(
            json.dumps({"capture_paused": True, "shortcuts_enabled": False}), encoding="utf-8"
        )
        self.enterContext(patch.object(Path, "home", return_value=root))
        self.enterContext(patch.object(SideDock, "setup_tray"))
        self.cursor = self.enterContext(patch("sidedock.main.QCursor"))
        self.available = self.enterContext(patch("sidedock.main.edge_available", return_value=True))
        self.dock = SideDock()
        self.dock.clip_timer.stop()
        self.cursor.pos.return_value = self.dock.monitor.availableGeometry().center()
        self.addCleanup(self.dock.deleteLater)
        self.dock.show()
        self.addCleanup(self.dock.close)

    def at_edge(self):
        self.cursor.pos.return_value = QPoint(
            max(self.dock.x_hidden, self.dock.monitor.availableGeometry().left()), self.dock.y_pos + 50
        )

    def test_history_batches_finish_and_cancel_on_search(self):
        self.dock.saved_items = [
            {"type": "text", "content": f"fixture {n}"} for n in range(40)
        ]
        self.dock.refresh_list()
        self.assertTrue(self.dock.card_render_timer.isActive())
        self.assertEqual(len(self.dock._pending_cards), 32)
        self.dock.search_input.setText("fixture 39")
        self.assertFalse(self.dock.card_render_timer.isActive())
        self.assertEqual(self.dock.list_layout.count(), 2)  # one card and stretch
        self.dock.search_input.clear()
        for _ in range(100):
            if not self.dock.card_render_timer.isActive():
                break
            QTest.qWait(20)
        self.assertEqual(self.dock.list_layout.count(), 41)
        self.assertFalse(self.dock.card_render_timer.isActive())
        self.assertNotIn("LOADING", self.dock.history_status.text())
        self.assertNotIn("RESTORING", self.dock.history_status.text())

    def test_card_failure_keeps_other_cards_and_reports_problem(self):
        entries = [{"type": "text", "content": "first"},
                   {"type": "text", "content": "second"}]
        self.dock.saved_items = entries
        with patch.object(self.dock, "render_item", side_effect=[ValueError("fixture"), None]) as render:
            self.dock.refresh_list()
        self.assertEqual(render.call_count, 2)
        self.assertIn("1 DISPLAY FAILED (KEPT)", self.dock.history_status.text())
        self.assertEqual(self.dock.saved_items, entries)

    def test_unreadable_rows_and_missing_files_are_preserved(self):
        invalid = [None, {"type": "unknown", "payload": 123}]
        valid = [{"type": "note", "content": "saved note"},
                 {"type": "file", "name": "missing.txt", "path": str(self.dock.data_dir / "missing.txt")}]
        self.dock._unreadable_items = invalid
        self.dock.saved_items = valid.copy()
        self.dock.refresh_list()
        self.assertIn("2 UNREADABLE (KEPT)", self.dock.history_status.text())
        self.assertIn("1 UNAVAILABLE", self.dock.history_status.text())
        self.dock.record_new_item({"type": "text", "content": "new"}, rapid=False)
        persisted = json.loads(self.dock.index_file.read_text(encoding="utf-8"))
        self.assertEqual(persisted[1:], valid + invalid)
        self.assertEqual(persisted[0]["content"], "new")

    def test_timer_reveals_without_qt_enter_event(self):
        self.at_edge()
        # No mouse-move or enter event is injected into the dock.
        QTest.qWait(500)
        self.assertTrue(self.dock.is_expanded)
        self.assertFalse(self.dock.edge_watch.isActive())
        self.assertEqual(self.dock.x(), self.dock.x_shown)

    def test_edge_requires_consecutive_samples_and_respects_block(self):
        self.at_edge()
        self.dock.check_edge_hover()
        self.assertFalse(self.dock.is_expanded)
        self.available.return_value = False
        self.dock.check_edge_hover()
        self.assertFalse(self.dock.is_expanded)
        self.available.return_value = True
        self.dock.check_edge_hover()
        self.assertFalse(self.dock.is_expanded)
        self.dock.check_edge_hover()
        self.assertTrue(self.dock.is_expanded)

    def test_both_sides_keep_six_logical_pixels_at_the_work_area_edge(self):
        screen = self.dock.monitor.availableGeometry()
        for side in ("right", "left"):
            with self.subTest(side=side):
                self.dock.dock_side = side
                self.dock.on_monitor_geometry_changed()
                self.assertEqual(self.dock.geometry().intersected(screen).width(), 6)
                self.at_edge()
                self.dock.check_edge_hover()
                self.dock.check_edge_hover()
                self.assertTrue(self.dock.is_expanded)
                self.dock.collapse()
                self.dock.on_monitor_geometry_changed()

    def test_geometry_change_during_animation_settles_position_and_opacity(self):
        self.dock.expand()
        self.dock.y_pos = -99999
        self.dock.on_monitor_geometry_changed()
        self.assertEqual(self.dock.pos(), QPoint(self.dock.x_shown, self.dock.y_pos))
        self.assertTrue(self.dock.monitor.availableGeometry().contains(self.dock.geometry()))
        self.assertAlmostEqual(self.dock.windowOpacity(), 0.98, places=2)
        self.dock.collapse()
        self.dock.on_monitor_geometry_changed()
        self.assertAlmostEqual(self.dock.windowOpacity(), 0.06, places=2)

    def test_forced_collapse_requires_fresh_edge_entry_and_ocr_blocks_poll(self):
        self.at_edge()
        self.dock.expand()
        self.dock.collapse(force=True)
        self.dock.on_monitor_geometry_changed()
        self.dock.attempt_collapse()
        for _ in range(3):
            self.dock.check_edge_hover()
        self.assertFalse(self.dock.is_expanded)
        self.cursor.pos.return_value = self.dock.monitor.availableGeometry().center()
        self.dock.check_edge_hover()
        self.at_edge()
        self.dock._region_pending = True
        for _ in range(3):
            self.dock.check_edge_hover()
        self.assertFalse(self.dock.is_expanded)
        self.dock._region_pending = False
        self.dock.check_edge_hover()
        self.dock.check_edge_hover()
        self.assertTrue(self.dock.is_expanded)

    def test_deferred_layout_timers_cannot_outlive_dock(self):
        self.assertIs(self.dock.initial_load_timer.parent(), self.dock)
        self.assertIs(self.dock.list_width_timer.parent(), self.dock)
        self.dock.hide()
        self.dock.show()
        QTest.qWait(220)
        self.assertTrue(self.dock.isVisible())

    def test_watchdog_restores_hidden_dock_after_show_desktop(self):
        self.assertTrue(self.dock.visibility_watch.isActive())
        self.dock.hide()
        self.assertFalse(self.dock.isVisible())
        self.assertFalse(self.dock.edge_watch.isActive())
        # A real Show Desktop can omit a later Qt enter event.
        QTest.qWait(1050)
        self.assertTrue(self.dock.isVisible())
        self.assertFalse(self.dock.isMinimized())
        self.assertTrue(self.dock.edge_watch.isActive())

    def test_fullscreen_or_overlay_must_not_be_reopened_by_watchdog(self):
        self.dock.hide()
        self.available.return_value = False
        self.dock.ensure_dock_accessible()
        self.assertFalse(self.dock.isVisible())
        self.available.return_value = True
        self.dock._region_pending = True
        self.dock.ensure_dock_accessible()
        self.assertFalse(self.dock.isVisible())
        self.dock._region_pending = False
        self.dock.ensure_dock_accessible()
        self.assertTrue(self.dock.isVisible())

    def test_watchdog_rearms_polling_after_qt_hide_event(self):
        self.dock.hide()
        self.assertFalse(self.dock.edge_watch.isActive())
        self.dock.ensure_dock_accessible()
        self.assertTrue(self.dock.edge_watch.isActive())
        self.assertTrue(self.dock.visibility_watch.isActive())

    def test_only_note_cards_have_edit_button(self):
        from PySide6.QtWidgets import QPushButton
        self.dock.saved_items = [
            {"type": "note", "content": "review", "pinned": True},
            {"type": "text", "content": "clipboard"},
        ]
        self.dock.refresh_list()
        cards = [self.dock.list_layout.itemAt(i).widget() for i in range(2)]
        edits = [[btn for btn in card.findChildren(QPushButton)
                  if btn.accessibleName() == "Edit saved note"] for card in cards]
        self.assertEqual([len(group) for group in edits], [1, 0])
        edits[0][0].click()
        self.assertEqual(self.dock.note_composer.editor.toPlainText(), "review")
        self.assertEqual(self.dock.note_composer.title.text(), "Edit Note")

    def test_edit_preserves_note_position_metadata_and_favorite(self):
        note = {"type": "note", "content": "First point", "pinned": True, "extra": 7}
        identical = dict(note)
        self.dock.saved_items = [identical, note]
        self.dock.open_note_editor(item=note)
        self.dock.save_composed_note("First point\nSecond point", "note")
        self.assertEqual(len(self.dock.saved_items), 2)
        self.assertEqual(self.dock.saved_items[0], identical)
        self.assertEqual(self.dock.saved_items[1], dict(note, content="First point\nSecond point"))
        disk = json.loads(self.dock.index_file.read_text(encoding="utf-8"))
        self.assertEqual(disk, self.dock.saved_items)

    def test_edit_failure_keeps_original_note_and_draft(self):
        note = {"type": "note", "content": "Original", "pinned": True}
        self.dock.saved_items = [note]
        self.dock.open_note_editor(item=note)
        self.dock.note_composer.editor.setPlainText("Changed")
        with patch.object(self.dock, "save_json", side_effect=OSError("fixture")):
            self.dock.save_composed_note("Changed", "note")
        self.assertEqual(self.dock.saved_items, [note])
        self.assertEqual(self.dock.note_composer.editor.toPlainText(), "Changed")
        self.assertTrue(self.dock._editing)

    def test_note_draft_survives_auto_collapse_and_reveal(self):
        self.dock.open_note_editor("Unfinished review")
        self.assertTrue(self.dock.hover_watch.isActive())
        self.cursor.pos.return_value = self.dock.monitor.availableGeometry().center()
        with patch.object(self.dock.note_composer, "stop_dictation") as stop:
            self.dock.attempt_collapse()
            self.assertFalse(self.dock.is_expanded)
            stop.assert_called()
        self.assertTrue(self.dock._editing)
        self.assertEqual(self.dock.pages.currentIndex(), 2)
        self.assertEqual(self.dock.note_composer.editor.toPlainText(), "Unfinished review")
        self.dock.expand()
        self.assertEqual(self.dock.pages.currentIndex(), 2)
        self.assertEqual(self.dock.note_composer.editor.toPlainText(), "Unfinished review")
        self.dock.cancel_note_editor()
        self.assertFalse(self.dock._editing)
        self.assertEqual(self.dock.saved_items, [])

    def test_pin_keeps_note_editor_open(self):
        self.dock.open_note_editor("Draft")
        self.dock.is_pinned = True
        self.dock.attempt_collapse()
        self.assertTrue(self.dock.is_expanded)
        self.dock.is_pinned = False
        self.dock.cancel_note_editor()

    def test_notes_restore_non_activation_and_collapse_watch(self):
        self.dock.open_note_editor("disposable note")
        self.assertTrue(self.dock._editing)
        self.assertFalse(self.dock.edge_watch.isActive())
        self.dock.cancel_note_editor()
        self.assertFalse(self.dock._editing)
        self.assertTrue(self.dock.hover_watch.isActive())
        self.assertTrue(self.dock.testAttribute(Qt.WA_ShowWithoutActivating))

    def test_native_reveal_restores_topmost_without_foreground_change(self):
        if self.app.platformName() != "windows":
            self.skipTest("requires the native Windows Qt platform")
        hwnd = int(self.dock.winId())
        user32 = windowing.user32
        flags = windowing.SWP_NOSIZE | windowing.SWP_NOMOVE | windowing.SWP_NOACTIVATE
        self.assertTrue(user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, flags))
        self.assertFalse(windowing.is_topmost(hwnd))
        foreground = user32.GetForegroundWindow()
        self.dock.expand()
        self.assertTrue(windowing.is_topmost(hwnd))
        self.assertTrue(user32.GetWindowLongW(hwnd, windowing.GWL_EXSTYLE) & windowing.WS_EX_NOACTIVATE)
        self.assertEqual(user32.GetForegroundWindow(), foreground)

    def test_native_hidden_window_recovers_without_focus_change(self):
        if self.app.platformName() != "windows":
            self.skipTest("requires native Windows Qt platform")
        hwnd = int(self.dock.winId())
        before = windowing.user32.GetForegroundWindow()
        self.dock.hide()
        self.assertFalse(windowing.user32.IsWindowVisible(hwnd))
        self.dock.ensure_dock_accessible()
        QTest.qWait(100)
        self.assertTrue(windowing.user32.IsWindowVisible(hwnd))
        self.assertTrue(self.dock.edge_watch.isActive())
        self.assertEqual(windowing.user32.GetForegroundWindow(), before)

    def test_native_minimized_window_recovers_without_focus_change(self):
        if self.app.platformName() != "windows":
            self.skipTest("requires native Windows Qt platform")
        hwnd = int(self.dock.winId())
        self.dock.showMinimized()
        QTest.qWait(60)
        before = windowing.user32.GetForegroundWindow()
        self.dock.ensure_dock_accessible()
        QTest.qWait(160)
        self.assertFalse(windowing.user32.IsIconic(hwnd))
        self.assertTrue(windowing.user32.IsWindowVisible(hwnd))
        # The GitHub runner can focus other system windows asynchronously;
        # the invariant is that recovering SideDock must NOT focus SideDock.
        if before != hwnd:
            self.assertNotEqual(windowing.user32.GetForegroundWindow(), hwnd)

    def test_log_redacts_exception_details_but_keeps_stack_and_shutdown(self):
        finish = start_diagnostics(self.dock.data_dir, "test")
        self.assertIsNotNone(finish)
        try:
            try:
                raise ValueError("PRIVATE_CONTENT")
            except ValueError:
                sys.excepthook(*sys.exc_info())
            self.dock.log_heartbeat()
        finally:
            finish(0)
        log = (self.dock.data_dir / "sidedock.log").read_text(encoding="utf-8")
        self.assertIn("startup version=test", log)
        self.assertIn("type=ValueError", log)
        self.assertIn("event loop interval=", log)
        self.assertIn("shutdown exit_code=0", log)
        self.assertNotIn("PRIVATE_CONTENT", log)


@unittest.skipUnless(sys.platform == "win32", "SideDock uses Windows APIs")
class EdgeGuardTests(unittest.TestCase):
    def setUp(self):
        self.api = self.enterContext(patch.object(windowing, "user32", Mock()))
        self.api.GetCursorPos.return_value = True
        self.api.GetAsyncKeyState.return_value = 0
        self.api.GetForegroundWindow.return_value = 20
        self.api.GetWindowLongW.return_value = 0
        self.api.IsZoomed.return_value = False
        self.api.MonitorFromPoint.return_value = 30
        self.api.GetMonitorInfoW.side_effect = self.monitor_info
        self.api.GetWindowRect.side_effect = self.window_rect
        self.foreground = wintypes.RECT(0, 0, 1920, 1200)

    @staticmethod
    def monitor_info(_monitor, info):
        info._obj.rcMonitor = wintypes.RECT(0, 0, 1920, 1200)
        return True

    def window_rect(self, _hwnd, rect):
        ctypes.memmove(rect, ctypes.byref(self.foreground), ctypes.sizeof(self.foreground))
        return True

    def test_fullscreen_blocks_but_snapped_and_other_monitor_allow(self):
        self.assertFalse(windowing.edge_available(10))
        self.foreground = wintypes.RECT(960, 0, 1920, 1160)
        self.assertTrue(windowing.edge_available(10))
        self.foreground = wintypes.RECT(-1920, 0, 0, 1200)
        self.assertTrue(windowing.edge_available(10))

    def test_captioned_maximized_window_allows_even_with_hidden_taskbar(self):
        self.api.IsZoomed.return_value = True
        self.api.GetWindowLongW.return_value = windowing.WS_CAPTION
        self.assertTrue(windowing.edge_available(10))

    def test_input_desktop_unavailable_and_active_mouse_drag_block_poll(self):
        self.api.GetCursorPos.return_value = False
        self.assertFalse(windowing.edge_available(10, polling=True))
        self.api.GetCursorPos.return_value = True
        self.api.GetAsyncKeyState.return_value = -32768
        self.api.GetForegroundWindow.return_value = None
        self.assertFalse(windowing.edge_available(10, polling=True))
        self.assertTrue(windowing.edge_available(10))

    def test_explorer_desktop_is_not_mistaken_for_fullscreen_application(self):
        self.api.GetShellWindow.return_value = 20
        self.assertTrue(windowing.edge_available(10, polling=True))
        self.api.GetShellWindow.return_value = 50

        def get_class(_hwnd, buffer, _length):
            buffer.value = "WorkerW"
            return len(buffer.value)

        self.api.GetClassNameW.side_effect = get_class

        def get_pid(_hwnd, output):
            output._obj.value = 900
            return 1

        self.api.GetWindowThreadProcessId.side_effect = get_pid
        self.assertTrue(windowing.edge_available(10, polling=True))
        self.api.GetWindowThreadProcessId.side_effect = (
            lambda hwnd, output: setattr(output._obj, "value", 900 if hwnd == 50 else 901) or 1
        )
        self.assertFalse(windowing.edge_available(10, polling=True))

    def test_restore_native_window_without_activating_it(self):
        self.api.IsWindow.return_value = True
        self.api.IsIconic.return_value = True
        self.api.IsWindowVisible.return_value = False
        self.assertTrue(windowing.restore_window_without_activation(42))
        self.api.ShowWindowAsync.assert_called_once_with(42, windowing.SW_SHOWNOACTIVATE)
        self.api.IsIconic.return_value = False
        self.api.IsWindowVisible.return_value = True
        self.assertFalse(windowing.restore_window_without_activation(42))
        self.api.IsWindow.return_value = False
        self.assertFalse(windowing.restore_window_without_activation(42))

    def test_second_launch_wakes_existing_dock_not_a_new_instance(self):
        self.api.FindWindowW.return_value = 42
        self.api.IsWindow.return_value = True
        self.assertTrue(windowing.wake_existing_instance())
        self.api.ShowWindowAsync.assert_called_once_with(42, windowing.SW_SHOWNOACTIVATE)
        self.api.SetWindowPos.assert_called_once_with(
            42, windowing.HWND_TOPMOST, 0, 0, 0, 0,
            windowing.SWP_NOSIZE | windowing.SWP_NOMOVE | windowing.SWP_NOACTIVATE,
        )
        self.api.FindWindowW.return_value = 0
        self.assertFalse(windowing.wake_existing_instance())

    def test_hit_diagnostics_distinguish_dock_children_from_obstruction(self):
        self.api.WindowFromPoint.return_value = 11
        self.api.GetAncestor.return_value = 10
        self.assertTrue(windowing.pointer_hits_dock(10))
        self.api.GetAncestor.return_value = 20
        self.assertFalse(windowing.pointer_hits_dock(10))
        self.api.WindowFromPoint.return_value = None
        self.assertIsNone(windowing.pointer_hits_dock(10))
