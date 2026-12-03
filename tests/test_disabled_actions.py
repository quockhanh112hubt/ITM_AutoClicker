"""Unchecked items are skipped normally and can still be called explicitly by IF."""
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

    def test_if_calls_unchecked_action_and_branch_then_resumes_original_cursor(self):
        source = ClickAction(ClickType.IMAGE_RECOGNITION)
        rule = ClickAction(ClickType.IF, __if_source_runtime_index=0, then_action="run_branch",
                           __run_branch_runtime_indices=[2, 3], if_cooldown_ms=0)
        first = ClickAction(ClickType.POSITION, __normal_enabled=False, delay_ms=0)
        second = ClickAction(ClickType.POSITION, __normal_enabled=False, __parent_runtime_index=2, delay_ms=0)
        next_normal = ClickAction(ClickType.POSITION, delay_ms=0)
        engine = self.engine(source, rule, first, second, next_normal)
        engine._next_action_index = 4
        engine._recognition_visibility[source] = True
        with patch.object(engine, "_execute_position_click", return_value=True) as click:
            for _ in range(3):
                engine._execute_once()
        self.assertEqual([call.args[0] for call in click.call_args_list], [first, second, next_normal])
        self.assertEqual(engine._action_execution_totals[1], 1)

    def test_if_invokes_unchecked_action_even_if_its_parent_did_not_run(self):
        source = ClickAction(ClickType.IMAGE_RECOGNITION)
        rule = ClickAction(ClickType.IF, __if_source_runtime_index=0, then_action="run_action",
                           __run_action_runtime_index=2, if_cooldown_ms=0)
        target = ClickAction(ClickType.IMAGE_DIRECT, __normal_enabled=False, __parent_runtime_index=3, delay_ms=0)
        engine = self.engine(source, rule, target, ClickAction(ClickType.POSITION, __normal_enabled=False))
        engine._recognition_visibility[source] = True
        with patch.object(engine, "_execute_image_direct_click", return_value=True) as click:
            engine._execute_once()
        click.assert_called_once_with(target)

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
             patch.object(engine, '_match_image_action', side_effect=match) as scan, \
             patch.object(engine, '_execute_image_direct_click') as click, \
             patch.object(engine._priority_stop, 'wait', side_effect=lambda _: engine._priority_stop.set()):
            engine._scan_priority_loop(engine._priority_stop, engine._priority_rows)
            engine._dispatch_priority_match()
        scan.assert_called_once()
        click.assert_not_called()
