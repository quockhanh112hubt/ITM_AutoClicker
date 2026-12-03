"""Profile UI contracts without accessing game processes or loading helpers."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtWidgets import QApplication, QComboBox, QDialog, QLabel, QLineEdit, QMenu
from PyQt6.QtGui import QColor, QPixmap
from PyQt6.QtCore import QPoint
from PyQt6.QtTest import QTest
from src.main_window import MainWindow
from src.config import Config
from src.unity_profiles import ProfileStore
from src.window_picker import Window
from src.click_script import ClickAction, ClickType
from PyQt6.QtCore import Qt
from pynput.keyboard import Key
from test_unity_profiles import candidate


class UnityProfileUITests(unittest.TestCase):
    def test_quick_drag_button_uses_toolbar_drop_as_start_then_saves_second_click(self):
        w = self.window
        w.selected_target_window = Window(123, "Test", "TestWindow")
        w.script_tree.setCurrentItem(w.script_tree.topLevelItem(0))
        with patch.object(w, "_ensure_target_selected", return_value=True), \
             patch("src.window_region_selector.win32gui.GetWindowRect", return_value=(100, 100, 600, 500)), \
             patch("src.main_window.win32gui.IsWindow", return_value=True), \
             patch("src.main_window.win32gui.ScreenToClient",
                   side_effect=lambda _, point: (point[0] - 100, point[1] - 100)), \
             patch("src.main_window.choose_advanced_action_by_choice") as old_chooser:
            w.on_advanced_toolbar_drop("Drag Drop", 145, 165)
            overlay = w._quick_drag_overlay
            self.assertEqual(overlay._drag_anchor, QPoint(45, 65))
            self.assertEqual(w.script_groups[0]["actions"], [])
            QTest.mouseMove(overlay, QPoint(180, 155))
            self.app.processEvents()
            self.assertEqual(overlay._drop_pointer, QPoint(180, 155))
            self.assertEqual(overlay._drag_anchor, QPoint(45, 65))
            QTest.mouseClick(overlay, Qt.MouseButton.LeftButton, pos=QPoint(180, 155))
            [entry] = w.script_groups[0]["actions"]
            action = entry["action"]
            self.assertEqual(action.type, ClickType.POSITION)
            self.assertEqual(action.data["action_mode"], "mouse_drag")
            self.assertEqual((action.data["client_x"], action.data["client_y"]), (45, 65))
            self.assertEqual((action.data["drag_client_x"], action.data["drag_client_y"]), (180, 155))
            self.assertIsNone(w._quick_drag_overlay)
            old_chooser.assert_not_called()

            w.on_advanced_toolbar_drop("Drag Drop", 145, 165)
            QTest.keyClick(w._quick_drag_overlay, Qt.Key.Key_Escape)
            self.assertIsNone(w._quick_drag_overlay)
            self.assertEqual(len(w.script_groups[0]["actions"]), 1)

    def test_if_creation_is_only_available_on_image_recognition(self):
        w = self.window
        w._add_action_to_selected_branch(ClickAction(ClickType.POSITION))
        w._add_action_to_selected_branch(ClickAction(ClickType.IMAGE_RECOGNITION))
        w.update_table()
        w.show()
        self.app.processEvents()
        branch = w.script_tree.topLevelItem(0)
        menus = []
        with patch.object(QMenu, "exec", new=lambda menu, *_: menus.append([item.text() for item in menu.actions()])):
            for item in (branch, branch.child(0), branch.child(1)):
                w.on_script_tree_context_menu_requested(w.script_tree.visualItemRect(item).center())
        self.assertNotIn("Add IF", menus[0])
        self.assertNotIn("Add IF", menus[1])
        self.assertIn("Add IF", menus[2])
        self.assertNotIn("Quick IF", menus[2])

        def accept(dialog):
            combos = dialog.findChildren(QComboBox)
            condition = next(combo for combo in combos if combo.findData("image_visible") >= 0)
            self.assertEqual(condition.count(), 2)
            then = next(combo for combo in combos if combo.findData("run_branch") >= 0)
            self.assertEqual(then.count(), 2)
            target = next(combo for combo in combos if combo.findData(w.script_groups[0]["id"]) >= 0)
            target.setCurrentIndex(0)
            return QDialog.DialogCode.Accepted

        with patch.object(QDialog, "exec", new=accept):
            w.on_add_if(branch.child(1))
        actions = w.script_groups[0]["actions"]
        self.assertEqual(actions[2]["action"].type, ClickType.IF)
        self.assertEqual(actions[2]["action"].data["source_action_id"], actions[1]["id"])
        row = w.script_tree.topLevelItem(0).child(1)
        self.assertIs(row.child(0), w._tree_action_items[(0, 2)])
        script, _ = w._build_runtime_script_and_key_map()
        self.assertEqual(script.actions[2].data["__parent_runtime_index"], 1)
        with patch("src.auto_clicker.threading.Thread"):
            w.auto_clicker.execute_script(script)
            self.assertIn(1, w.auto_clicker._background_ocr_rows)
        w.auto_clicker.is_running = False

    def test_if_follows_its_source_across_branches(self):
        w = self.window
        w.script_groups.append({"name": "Other", "actions": []})
        for branch in (0, 1):
            w._add_action_to_selected_branch(ClickAction(ClickType.IMAGE_RECOGNITION), branch_index=branch)
        first = w.script_groups[0]["actions"][0]
        second = w.script_groups[1]["actions"][0]
        rule = ClickAction(ClickType.IF, source_action_id=first["id"])
        w._add_action_to_selected_branch(rule, branch_index=1)
        w.update_table()
        self.assertEqual(w.script_groups[0]["actions"][1]["parent_id"], first["id"])
        item = w.script_tree.topLevelItem(0).child(0).child(0)
        with patch.object(w, "_show_if_dialog", return_value={"source_action_id": second["id"]}):
            w.on_edit_if(item)
        self.assertEqual(w.script_groups[1]["actions"][1]["parent_id"], second["id"])
        self.assertIs(w.script_tree.topLevelItem(1).child(0).child(0), w._tree_action_items[(1, 1)])
        self.assertEqual(len(w.script_groups[0]["actions"]), 1)

    def test_if_branch_target_survives_reorder_and_includes_unchecked_rows(self):
        w = self.window
        w._add_action_to_selected_branch(ClickAction(ClickType.IMAGE_RECOGNITION))
        source_entry = w.script_groups[0]["actions"][0]
        w._add_action_to_selected_branch(ClickAction(
            ClickType.IF, source_action_id=source_entry["id"], then_action="run_branch", target_branch_index=1
        ))
        w.script_groups.append({"name": "Called", "enabled": False, "actions": []})
        w._add_action_to_selected_branch(ClickAction(ClickType.POSITION, x=42), branch_index=1)
        w.script_groups[1]["actions"][0]["enabled"] = False
        w.update_table()
        moved = w.script_tree.takeTopLevelItem(1)
        w.script_tree.insertTopLevelItem(0, moved)
        w._rebuild_groups_from_tree()
        w.update_table()
        script, _ = w._build_runtime_script_and_key_map()
        target = script.actions[0]
        self.assertFalse(target.data["__normal_enabled"])
        self.assertEqual(target.data["x"], 42)
        self.assertEqual(script.actions[2].data["__run_branch_runtime_indices"], [0])
        saved = w._serialize_grouped_script()
        w._load_grouped_script_data(saved)
        w.update_table()
        script, _ = w._build_runtime_script_and_key_map()
        self.assertEqual(script.actions[2].data["__run_branch_runtime_indices"], [0])

    def test_image_direct_hotkey_adds_one_capture_then_exits(self):
        self._check_single_image_capture("record_image_direct")

    def test_image_recognition_hotkey_adds_one_capture_then_exits(self):
        self._check_single_image_capture("record_image_recognition")

    def test_image_based_records_left_click_or_advanced_action_and_exits(self):
        w = self.window
        w.selected_target_window = Window(123, "Test", "TestWindow")
        w.script_tree.setCurrentItem(w.script_tree.topLevelItem(0))
        for button, expected in ((Qt.MouseButton.LeftButton, "left"), (Qt.MouseButton.RightButton, "middle")):
            with self.subTest(button=button):
                with patch.object(w, "_ensure_target_selected", return_value=True), \
                     patch("src.image_recording_manager.ImageRecordingManager._show_region_selector") as selector, \
                     patch("src.image_recording_manager.ImageMatcher.capture_region", return_value=True), \
                     patch("src.image_recording_manager.ImageConfirmationDialog") as confirmation, \
                     patch("src.window_region_selector.win32gui.GetWindowRect", return_value=(100, 100, 600, 500)), \
                     patch("src.image_recording_manager.win32gui.ScreenToClient", return_value=(27, 42)) as client, \
                     patch("src.image_recording_manager.choose_advanced_action",
                           side_effect=[None, {"action_mode": "mouse_click", "mouse_button": "middle"}]) as choose:
                    action_count = len(w.script_groups[0]["actions"])
                    w.on_toolbar_add_action(ClickType.IMAGE, w.btn_tool_image)
                    manager = w.image_recording_manager
                    manager._on_region_selected(110, 120, 140, 150)
                    confirmation.assert_not_called()
                    overlay = manager.click_position_overlay
                    dialog = manager.image_dialogs[-1]
                    self.assertTrue(dialog.isVisible())
                    point = QPoint(27, 42)
                    global_point = overlay.mapToGlobal(point)
                    if button == Qt.MouseButton.RightButton:
                        QTest.mouseClick(overlay, button, pos=point)
                        self.assertTrue(manager.is_recording)
                        self.assertTrue(overlay.isVisible())
                        self.assertTrue(dialog.isVisible())
                    QTest.mouseClick(overlay, button, pos=point)
                    if button == Qt.MouseButton.RightButton:
                        choose.assert_called_with(w, global_point.x(), global_point.y(), deferred_drag=True)
                        self.assertEqual(choose.call_count, 2)
                    else:
                        choose.assert_not_called()
                    client.assert_called_once_with(123, (global_point.x(), global_point.y()))
                    actions = w.script_groups[0]["actions"]
                    self.assertEqual(len(actions), action_count + 1)
                    self.assertEqual(actions[-1]["action"].data["mouse_button"], expected)
                    self.assertEqual(actions[-1]["action"].data["click_client_x"], 27)
                    self.assertFalse(manager.is_recording)
                    self.assertFalse(w.btn_tool_image.isChecked())
                    self.assertFalse(dialog.isVisible())
                    self.assertFalse(overlay.isVisible())
                    selector.assert_called_once()

    def test_image_based_drag_keeps_start_fixed_until_drop_click(self):
        w = self.window
        w.selected_target_window = Window(123, "Test", "TestWindow")
        w.script_tree.setCurrentItem(w.script_tree.topLevelItem(0))
        with patch.object(w, "_ensure_target_selected", return_value=True), \
             patch("src.image_recording_manager.ImageRecordingManager._show_region_selector"), \
             patch("src.image_recording_manager.ImageMatcher.capture_region", return_value=True), \
             patch("src.window_region_selector.win32gui.GetWindowRect", return_value=(100, 100, 600, 500)), \
             patch("src.image_recording_manager.win32gui.ScreenToClient",
                   side_effect=lambda _, point: (point[0] - 100, point[1] - 100)), \
             patch("src.image_recording_manager.choose_advanced_action",
                   return_value={"action_mode": "mouse_drag", "mouse_button": "left"}) as choose:
            w.on_toolbar_add_action(ClickType.IMAGE, w.btn_tool_image)
            manager = w.image_recording_manager
            manager._on_region_selected(110, 120, 140, 150)
            overlay = manager.click_position_overlay
            dialog = manager.image_dialogs[-1]
            start = QPoint(45, 65)
            drop = QPoint(180, 155)
            start_screen = overlay.mapToGlobal(start)
            drop_screen = overlay.mapToGlobal(drop)
            QTest.mouseClick(overlay, Qt.MouseButton.RightButton, pos=start)
            choose.assert_called_once_with(w, start_screen.x(), start_screen.y(), deferred_drag=True)
            self.assertEqual(overlay._drag_anchor, start)
            self.assertFalse(dialog.isVisible())
            self.assertEqual(w.script_groups[0]["actions"], [])
            QTest.mouseMove(overlay, drop)
            self.app.processEvents()
            self.assertEqual(overlay._drop_pointer, drop)
            self.assertEqual(overlay._drag_anchor, start)
            QTest.mouseClick(overlay, Qt.MouseButton.LeftButton, pos=drop)

        [entry] = w.script_groups[0]["actions"]
        action = entry["action"]
        self.assertEqual(action.data["action_mode"], "mouse_drag")
        self.assertEqual((action.data["click_x"], action.data["click_y"]), (start_screen.x(), start_screen.y()))
        self.assertEqual((action.data["drag_to_x"], action.data["drag_to_y"]), (drop_screen.x(), drop_screen.y()))
        self.assertEqual((action.data["click_client_x"], action.data["click_client_y"]), (45, 65))
        self.assertEqual((action.data["drag_client_x"], action.data["drag_client_y"]), (180, 155))
        self.assertFalse(manager.is_recording)
        self.assertFalse(overlay.isVisible())
        self.assertFalse(w.btn_tool_image.isChecked())

    def _check_single_image_capture(self, hotkey):
        w = self.window
        w.selected_target_window = Window(123, "Test", "TestWindow")
        w.script_tree.setCurrentItem(w.script_tree.topLevelItem(0))
        key = getattr(Key, w.hotkey_bindings[hotkey])
        _, _, expected_type, button_attr = w.ACTION_TOOL_HOTKEYS[hotkey]
        with patch.object(w, "_ensure_target_selected", return_value=True), \
             patch("src.image_recording_manager.ImageRecordingManager._show_region_selector") as overlay, \
             patch("src.image_recording_manager.ImageMatcher.capture_region", return_value=True), \
             patch("src.image_recording_manager.ImageConfirmationDialog") as confirmation:
            w.keyboard_listener.on_press(key)
            self.app.processEvents()
            manager = w.image_recording_manager
            self.assertTrue(manager.is_recording)
            manager._on_region_selected(20, 30, 60, 70)
            manager._on_region_selected(20, 30, 60, 70)
            confirmation.assert_not_called()
            overlay.assert_called_once()
            actions = w.script_groups[0]["actions"]
            self.assertEqual(len(actions), 1)
            self.assertEqual(actions[0]["action"].type, expected_type)
            self.assertFalse(manager.is_recording)
            self.assertFalse(getattr(w, button_attr).isChecked())
            w.keyboard_listener.on_release(key)

    def test_double_click_image_column_displays_larger_preview(self):
        w = self.window
        path = str(Path(self.temp.name) / "preview.png")
        pixmap = QPixmap(32, 20)
        pixmap.fill(QColor("blue"))
        self.assertTrue(pixmap.save(path))
        w._add_action_to_selected_branch(ClickAction(ClickType.IMAGE_DIRECT, image_path=path))
        w.update_table()
        w.show()
        tree = w.script_tree
        row = tree.topLevelItem(0).child(0)
        self.app.processEvents()
        x = tree.columnViewportPosition(2) + tree.columnWidth(2) // 2
        point = QPoint(x, tree.visualItemRect(row).center().y())
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=point)
        QTest.mouseDClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=point)
        self.app.processEvents()
        dialog = next(d for d in w.findChildren(QDialog) if d.windowTitle().startswith("Image preview"))
        preview = dialog.findChild(QLabel).pixmap()
        self.assertEqual((preview.width(), preview.height()), (128, 80))
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        self.app.processEvents()

    def test_action_tool_hotkeys_toggle_once_per_key_press(self):
        w = self.window
        listener = w.keyboard_listener
        for logical, (_, _, click_type, button_attr) in w.ACTION_TOOL_HOTKEYS.items():
            with self.subTest(logical=logical):
                button = getattr(w, button_attr)
                key = getattr(Key, w.hotkey_bindings[logical])
                with patch.object(w, "_start_add_action_flow") as start, \
                     patch.object(w, "_is_recording_active", return_value=False) as active, \
                     patch.object(w, "_cancel_recording_for_action_switch",
                                  side_effect=w._release_active_action_tool_button) as finish:
                    listener.on_press(key)
                    listener.on_press(key)  # auto-repeat while held
                    self.app.processEvents()
                    start.assert_called_once_with(click_type, from_hotkey=True)
                    self.assertTrue(button.isChecked())
                    active.return_value = True
                    listener.on_release(key)
                    listener.on_press(key)
                    self.app.processEvents()
                    finish.assert_called_once()
                    self.assertFalse(button.isChecked())
                    listener.on_release(key)

    def test_screen_record_hotkey_starts_directly_and_ignores_its_own_key(self):
        w = self.window
        w._full_screen_target = True
        w.script_tree.setCurrentItem(w.script_tree.topLevelItem(0))
        w.action_hotkey_combos["record_position"].setCurrentText("F10")
        self.assertEqual(w.action_hotkey_combos["record_position"].currentText(), "F6")
        w.hotkey_record_combo.setCurrentText("F4")
        listener = w.keyboard_listener
        with patch("src.main_window.ScreenActionRecorder") as recorder, \
             patch("src.main_window.QMessageBox.information") as dialog:
            recorder.return_value.stop.return_value = []
            listener.on_press(Key.f4)
            self.app.processEvents()
            self.assertTrue(w._screen_recording_active)
            recorder.assert_called_once_with(toggle_key="f4")
            listener.on_release(Key.f4)
            listener.on_press(Key.f4)
            self.app.processEvents()
            self.assertFalse(w._screen_recording_active)
            recorder.return_value.stop.assert_called_once()
            dialog.assert_not_called()

    def test_collapsed_branch_stays_collapsed_after_rebuild_and_reorder(self):
        w = self.window
        w._add_action_to_selected_branch(ClickAction(ClickType.POSITION))
        w.script_groups.append({"name": "Other branch", "actions": []})
        w.update_table()
        tree = w.script_tree
        tree.topLevelItem(0).setExpanded(False)
        w.update_table()
        self.assertFalse(tree.topLevelItem(0).isExpanded())
        moved = tree.takeTopLevelItem(0)
        tree.addTopLevelItem(moved)
        w._rebuild_groups_from_tree()
        w.update_table()
        self.assertEqual(tree.topLevelItem(1).text(0), "Branch 1")
        self.assertFalse(tree.topLevelItem(1).isExpanded())

    def test_inline_rename_updates_model_and_if_references(self):
        w = self.window
        w._add_action_to_selected_branch(ClickAction(ClickType.POSITION))
        first = w.script_groups[0]["actions"][0]
        rule = ClickAction(ClickType.IF, source_action_id=first["id"], source_action_name=first["name"])
        w._add_action_to_selected_branch(rule)
        w.update_table()
        w.show()
        tree = w.script_tree
        group = tree.topLevelItem(0)
        row = group.child(0)

        def rename(item, text, key=Qt.Key.Key_Return):
            tree.setCurrentItem(item)
            self.app.processEvents()
            point = tree.visualItemRect(item).center()
            point.setX(tree.visualItemRect(item).left() + 50)
            QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=point)
            QTest.mouseDClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=point)
            self.app.processEvents()
            editor = next(e for e in tree.findChildren(QLineEdit)
                          if e.isVisible() and e.parent() is tree.viewport())
            editor.setText(text)
            QTest.keyClick(editor, key)
            self.app.processEvents()

        rename(group, "  Build steps  ")
        self.assertEqual(w.script_groups[0]["name"], "Build steps")
        rename(row, "Click Start")
        self.assertEqual(first["name"], "Click Start")
        self.assertEqual(rule.data["source_action_name"], "Click Start")
        rename(row, "Discarded", key=Qt.Key.Key_Escape)
        self.assertEqual(row.text(0), "Click Start")
        rename(row, group.child(1).text(0))
        self.assertEqual(row.text(0), "Click Start")

    def test_mono_detection_selects_separate_profile_and_enables_save(self):
        w = self.window
        info = candidate()
        info.runtime = "mono"
        info.fingerprints = {"UnityPlayer.dll": "a" * 64, "mono-2.0-bdwgc.dll": "b" * 64}
        w._unity_scan_token = 3
        w._unity_scan_identity = (123, 456)
        w._on_unity_scan_completed({"token": 3, "identity": (123, 456), "info": info})
        self.assertIn("Mono", w.unity_profile_status_label.text())
        self.assertIn("Runtime: mono", w.unity_client_info_label.text())
        self.assertTrue(w.unity_save_button.isEnabled())
        self.assertTrue(w.unity_tested_button.isEnabled())

    def test_unchecking_branch_and_action_updates_running_snapshot(self):
        w = self.window
        w._add_action_to_selected_branch(ClickAction(ClickType.IMAGE_DIRECT, priority_level=1))
        w._add_action_to_selected_branch(ClickAction(ClickType.POSITION, x=1, y=2))
        w.update_table()
        script, keys = w._build_runtime_script_and_key_map()
        w.auto_clicker.current_script = script
        w._running_action_key_map = keys
        w.auto_clicker.is_running = True
        try:
            group = w.script_tree.topLevelItem(0)
            group.setCheckState(0, Qt.CheckState.Unchecked)
            self.assertTrue(all(not a.data['__normal_enabled'] for a in script.actions))
            group.setCheckState(0, Qt.CheckState.Checked)
            self.assertTrue(all(a.data['__normal_enabled'] for a in script.actions))
            w._tree_action_items[(0, 0)].setCheckState(0, Qt.CheckState.Unchecked)
            self.assertFalse(script.actions[0].data['__normal_enabled'])
            self.assertTrue(script.actions[1].data['__normal_enabled'])
        finally:
            w.auto_clicker.is_running = False

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = Config(str(Path(self.temp.name) / "settings.json"))
        self.enterContext(patch("src.main_window.Config", return_value=self.config))
        self.enterContext(patch("src.main_window.KeyboardListener.start"))
        self.enterContext(patch.object(MainWindow, "_setup_system_tray"))
        self.enterContext(patch.object(MainWindow, "_apply_always_on_top_to_main"))
        self.enterContext(patch("src.main_window.QTimer.singleShot"))
        self.window = MainWindow()
        self.addCleanup(self.window.close)

    def test_profile_preference_persists_and_cannot_change_while_running(self):
        w = self.window
        index = w.unity_profile_combo.findData("unity6-legacy-x64")
        w.unity_profile_combo.setCurrentIndex(index)
        w.unity_allow_experimental_checkbox.setChecked(True)
        saved = Config(self.config.config_file)
        self.assertEqual(saved.get("unity_profile_id"), "unity6-legacy-x64")
        self.assertTrue(saved.get("allow_experimental_unity_profiles"))
        w.auto_clicker.is_running = True
        try:
            w.unity_profile_combo.setCurrentIndex(0)
            w.unity_allow_experimental_checkbox.setChecked(False)
            self.assertEqual(w.unity_profile_combo.currentData(), "unity6-legacy-x64")
            self.assertTrue(w.unity_allow_experimental_checkbox.isChecked())
        finally:
            w.auto_clicker.is_running = False

    def test_stale_scan_is_ignored_and_full_screen_clears_client(self):
        w = self.window
        w._unity_scan_token = 2
        w._unity_scan_identity = (123, 456)
        w._on_unity_scan_completed({"token": 1, "identity": (123, 456), "info": candidate()})
        self.assertIsNone(w._unity_client_info)
        w._on_unity_scan_completed({"token": 2, "identity": (123, 456), "info": candidate()})
        self.assertIn("experimental", w.unity_profile_status_label.text())
        w._full_screen_target = True
        w._queue_unity_scan()
        self.assertIsNone(w._unity_client_info)
        self.assertFalse(w.unity_tested_button.isEnabled())

    def test_async_detection_does_not_load_a_helper(self):
        w = self.window
        w.selected_target_window = Window(123, "Other game", "CustomUnityWindowClass")
        with patch("src.main_window.win32process.GetWindowThreadProcessId", return_value=(1, 456)), \
             patch("src.main_window.inspect_client", return_value=candidate()), \
             patch("src.unity_bridge._load_helper") as load:
            w._queue_unity_scan(force=True)
            deadline = time.monotonic() + 2
            while w._unity_client_info is None and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.005)
        self.assertIsNotNone(w._unity_client_info)
        self.assertIn("Other Unity game", w.unity_client_info_label.text())
        load.assert_not_called()

    def test_mark_tested_saves_exact_build_and_selects_it(self):
        w = self.window
        w._unity_client_info = candidate()
        with patch("src.main_window.inspect_client", return_value=candidate()), \
             patch("src.main_window.QInputDialog.getText", return_value=("My client", True)):
            w._save_unity_client_profile(tested=True)
        saved = ProfileStore(w.unity_profile_store.path).custom
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["status"], "user-tested")
        self.assertEqual(saved[0]["fingerprints"], candidate().fingerprints)
        self.assertEqual(w.unity_profile_combo.currentData(), saved[0]["id"])

    def test_export_report_includes_profile_and_build_identity(self):
        w = self.window
        w._unity_client_info = candidate()
        output = Path(self.temp.name) / "report.json"
        with patch("src.main_window.QFileDialog.getSaveFileName", return_value=(str(output), "JSON")):
            w._export_unity_detection_report()
        report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(report["selection"]["status"], "experimental")
        self.assertEqual(report["client"]["fingerprints"], candidate().fingerprints)


if __name__ == "__main__":
    unittest.main()
