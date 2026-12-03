"""Unchecked items must never reach scanners or input, including priority/IF."""
import unittest
from unittest.mock import patch
from src.auto_clicker import AutoClicker
from src.click_script import ClickAction, ClickScript, ClickType


class DisabledActionsTests(unittest.TestCase):
    def engine(self, *actions):
        engine = AutoClicker()
        engine.current_script = ClickScript()
        for action in actions:
            engine.current_script.add_action(action)
        engine.is_running = True
        return engine

    def test_disabled_priority_image_is_neither_scanned_nor_clicked(self):
        for kind in (ClickType.IMAGE, ClickType.IMAGE_DIRECT):
            with self.subTest(kind=kind):
                action = ClickAction(kind, priority_level=1, __normal_enabled=False)
                engine = self.engine(action)
                engine._priority_rows = {0: action}
                with patch.object(engine.image_matcher, "capture_match_frame") as capture, \
                     patch.object(engine, "_execute_image_click") as image, \
                     patch.object(engine, "_execute_image_direct_click") as direct, \
                     patch.object(engine._priority_stop, "wait", side_effect=lambda _: engine._priority_stop.set()):
                    engine._scan_priority_loop(engine._priority_stop, engine._priority_rows)
                    engine._dispatch_priority_match()
                capture.assert_not_called()
                image.assert_not_called()
                direct.assert_not_called()

    def test_if_queue_cannot_force_an_unchecked_action(self):
        action = ClickAction(ClickType.IMAGE_DIRECT, __normal_enabled=False, __invokable_enabled=True)
        engine = self.engine(action)
        engine._pending_runtime_indices = [0]
        engine._pending_runtime_forced_counts = {0: 1}
        with patch.object(engine, "_execute_image_direct_click") as click:
            engine._execute_once()
        click.assert_not_called()
        self.assertEqual(engine._action_execution_totals, {})

    def test_disabled_ocr_is_not_polled(self):
        engine = self.engine(ClickAction(ClickType.IMAGE_RECOGNITION, __normal_enabled=False))
        with patch.object(engine, "_execute_image_recognition") as ocr:
            engine._poll_image_recognition_actions()
        ocr.assert_not_called()

    def test_uncheck_during_priority_scan_prevents_the_following_click(self):
        action = ClickAction(ClickType.IMAGE_DIRECT, priority_level=1, __normal_enabled=True)
        engine = self.engine(action)
        engine._priority_rows = {0: action}

        def match(*_):
            action.data['__normal_enabled'] = False
            return (5, 5)

        with patch.object(engine.image_matcher, 'capture_match_frame', return_value=(None, (0, 0, 10, 10))), \
             patch.object(engine, '_match_image_direct', side_effect=match) as scan, \
             patch.object(engine, '_execute_image_direct_click') as click, \
             patch.object(engine._priority_stop, 'wait', side_effect=lambda _: engine._priority_stop.set()):
            engine._scan_priority_loop(engine._priority_stop, engine._priority_rows)
            engine._dispatch_priority_match()
        scan.assert_called_once()
        click.assert_not_called()
