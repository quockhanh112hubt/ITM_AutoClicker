import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from src.auto_clicker import AutoClicker
from src.click_script import ClickAction, ClickType


class ImageRecognitionTests(unittest.TestCase):
    def test_if_image_detection_is_independent_of_value_and_rearms_on_absence(self):
        engine = AutoClicker()
        engine.is_running = True
        source = ClickAction(ClickType.IMAGE_RECOGNITION, last_recognition_status="OCR: no text recognized")
        rule = ClickAction(ClickType.IF, __if_source_runtime_index=0, then_action="run_action",
                           __run_action_runtime_index=2, if_cooldown_ms=0)
        actions = [source, rule, ClickAction(ClickType.POSITION, __normal_enabled=False)]
        for visible, expected in ((True, [2]), (True, []), (False, []), (True, [2])):
            engine._recognition_visibility[source] = visible
            engine._process_if_triggers(actions)
            self.assertEqual(engine._pending_runtime_indices, expected)
            engine._pending_runtime_indices.clear()
        source.type = ClickType.IMAGE_DIRECT
        engine._if_latched.clear()
        engine._process_if_triggers(actions)
        self.assertEqual(engine._pending_runtime_indices, [])

    def test_if_compares_current_ocr_value(self):
        engine = AutoClicker()
        engine.is_running = True
        source = ClickAction(ClickType.IMAGE_RECOGNITION, last_recognition_status="ok",
                             last_recognized_at=1.0, last_recognized_value="120")
        rule = ClickAction(ClickType.IF, __if_source_runtime_index=0, then_action="run_action",
                           __run_action_runtime_index=2, if_condition_type="ocr_compare",
                           if_ocr_operator="gte", if_ocr_compare_value="100")
        engine._process_if_triggers([source, rule, ClickAction(ClickType.POSITION)])
        self.assertEqual(engine._pending_runtime_indices, [2])

    def test_reads_captured_pixels_and_reuses_value_until_they_change(self):
        engine = AutoClicker(ocr_language="eng")
        engine.is_running = True
        rng = np.random.default_rng(54)
        frame = rng.integers(0, 256, (300, 500, 3), dtype=np.uint8)
        updated = frame.copy()
        updated[30:50, 50:80] = 231
        captured = frame, (-500, 15, 0, 315)
        changed_capture = updated, (10, 40, 510, 340)  # Window moved; use the relative recording area.
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "template.png")
            self.assertTrue(cv2.imwrite(path, frame[30:50, 50:80]))
            row = ClickAction(
                ClickType.IMAGE_RECOGNITION, image_path=path, target_hwnd=123,
                region_x1=-450, region_y1=45, region_x2=-420, region_y2=65,
                region_window_center=(65, 40),
            )
            with patch.object(engine, "_validate_target_window", return_value=(True, "")), \
                 patch.object(engine.image_matcher, "capture_match_frame",
                              side_effect=(captured, captured, changed_capture)) as capture, \
                 patch.object(engine, "_ocr_region_text", side_effect=((True, "123"), (True, "456"))) as read:
                self.assertEqual(engine._execute_image_recognition(row, 0), (True, True))
                self.assertEqual(engine._execute_image_recognition(row, 0), (False, True))
                self.assertEqual(engine._execute_image_recognition(row, 0), (True, True))
            self.assertEqual(row.data["last_recognized_value"], "456")
            self.assertEqual(capture.call_count, 3)
            self.assertEqual(read.call_count, 2)
            np.testing.assert_array_equal(read.call_args_list[0].args[0], frame[30:50, 50:80])
            np.testing.assert_array_equal(read.call_args_list[1].args[0], updated[30:50, 50:80])

    def test_if_not_waits_until_ocr_has_a_valid_value(self):
        engine = AutoClicker()
        engine.is_running = True
        source = ClickAction(ClickType.IMAGE_RECOGNITION, last_recognition_status="OCR: no text recognized")
        rule = ClickAction(
            ClickType.IF, if_mode="if_not", if_condition_type="ocr_compare",
            __if_source_runtime_index=0, if_ocr_compare_value="123", then_action="stop",
        )
        engine._process_if_triggers([source, rule])
        self.assertTrue(engine.is_running)
