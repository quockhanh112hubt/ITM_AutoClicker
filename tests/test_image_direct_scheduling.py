import threading
import time
import unittest
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import cv2

from src.auto_clicker import AutoClicker
from src.click_script import ClickAction, ClickScript, ClickType
from src.image_matcher import ImageMatcher


class ImageDirectSchedulingTests(unittest.TestCase):
    def test_image_based_uses_local_search_but_clicks_the_recorded_point(self):
        engine = AutoClicker()
        rng = np.random.default_rng(33)
        frame = rng.integers(0, 256, (420, 600, 3), dtype=np.uint8)
        with TemporaryDirectory() as directory:
            path = str(Path(directory) / 'template.png')
            self.assertTrue(cv2.imwrite(path, frame[100:120, 100:130]))
            action = ClickAction(ClickType.IMAGE, target_hwnd=123, image_path=path,
                                 region_window_center=(115, 110), click_client_x=350, click_client_y=280)
            capture = frame, (-800, 40, -200, 460)
            with patch.object(engine, '_validate_target_window', return_value=(True, '')), \
                 patch.object(engine.image_matcher, 'capture_match_frame', return_value=capture), \
                 patch('src.image_matcher.cv2.matchTemplate', wraps=cv2.matchTemplate) as compare, \
                 patch.object(engine, '_post_click_client') as click:
                self.assertTrue(engine._execute_image_click(action))
            self.assertEqual([call.args[0].shape[:2] for call in compare.call_args_list], [(148, 158)])
            self.assertEqual(click.call_args.args[:3], (123, 350, 280))

    def test_mixed_priority_rows_run_in_rank_order_before_repeating(self):
        engine = AutoClicker(priority_cooldown_ms=0)
        script = ClickScript()
        for label, kind, rank in (
            ("P2 first", ClickType.IMAGE_DIRECT, 2),
            ("P3", ClickType.IMAGE_DIRECT, 3),
            ("P1", ClickType.IMAGE, 1),
            ("P2 second", ClickType.IMAGE, 2),
        ):
            script.add_action(ClickAction(kind, image_path=label, priority_level=rank, delay_ms=0))
        executed = []
        done = threading.Event()

        def dispatch(action, match_pos):
            executed.append(action.data["image_path"])
            if len(executed) == 5:
                done.set()
                engine.is_running = False
            return True

        frame = (None, (0, 0, 200, 100))
        with patch.object(engine.image_matcher, "capture_match_frame", return_value=frame), \
             patch.object(engine.image_matcher, "match_in_frame", return_value=(10, 20)), \
             patch.object(engine, "_execute_image_click", side_effect=dispatch), \
             patch.object(engine, "_execute_image_direct_click", side_effect=dispatch):
            try:
                engine.execute_script(script)
                self.assertTrue(done.wait(2))
            finally:
                engine.stop()
        self.assertEqual(executed, ["P1", "P2 first", "P2 second", "P3", "P1"])

    def test_no_priority_image_direct_stays_in_script_order(self):
        engine = AutoClicker()
        script = ClickScript()
        for name, kind in (("first", ClickType.POSITION), ("image", ClickType.IMAGE_DIRECT),
                           ("last", ClickType.POSITION)):
            script.add_action(ClickAction(kind, name=name, delay_ms=0, __max_executions=1))
        seen = []
        done = threading.Event()

        def execute(action):
            seen.append(action.data["name"])
            if len(seen) == 3:
                done.set()
            return True

        with patch.object(engine, "_execute_position_click", side_effect=execute), \
             patch.object(engine, "_execute_image_direct_click", side_effect=execute), \
             patch.object(engine, "_scan_priority_loop") as scanner:
            try:
                engine.execute_script(script)
                self.assertTrue(done.wait(2))
            finally:
                engine.stop()
        self.assertEqual(seen, ["first", "image", "last"])
        scanner.assert_not_called()

    def test_if_queues_actions_in_priority_order(self):
        engine = AutoClicker()
        engine.is_running = True
        source = ClickAction(ClickType.IMAGE_RECOGNITION)
        actions = [
            ClickAction(ClickType.IF, priority_level=rank, then_action="run_action",
                        __if_source_runtime_index=6, __run_action_runtime_index=idx)
            for rank, idx in ((3, 3), (1, 4), (2, 5))
        ] + [ClickAction(ClickType.POSITION) for _ in range(3)] + [source]
        engine._recognition_visibility[source] = True
        engine._process_if_triggers(actions)
        self.assertEqual(engine._pending_runtime_indices, [4, 5, 3])

    def test_search_uses_small_region_then_recovers_when_image_moves(self):
        engine = AutoClicker()
        rng = np.random.default_rng(12)
        template = rng.integers(0, 256, (20, 30, 3), dtype=np.uint8)

        def captured(left, top, x, y):
            frame = rng.integers(0, 256, (420, 600, 3), dtype=np.uint8)
            frame[y:y + 20, x:x + 30] = template
            return frame, (left, top, left + 600, top + 420)

        with TemporaryDirectory() as directory:
            path = str(Path(directory) / 'template.png')
            self.assertTrue(cv2.imwrite(path, template))
            action = ClickAction(ClickType.IMAGE_DIRECT, image_path=path, region_window_center=(115, 110))
            with patch('src.image_matcher.cv2.matchTemplate', wraps=cv2.matchTemplate) as compare:
                self.assertEqual(engine._match_image_action(action, 123, captured(-800, 40, 100, 100)), (-685, 150))
                self.assertEqual([call.args[0].shape[:2] for call in compare.call_args_list], [(148, 158)])
                compare.reset_mock()

                # A successful full scan updates the hint when the image changes position.
                self.assertEqual(engine._match_image_action(action, 123, captured(-800, 40, 440, 320)), (-345, 370))
                self.assertEqual([call.args[0].shape[:2] for call in compare.call_args_list], [(148, 158), (420, 600)])
                compare.reset_mock()

                # The hint follows the target when it moves to another screen position.
                self.assertEqual(engine._match_image_action(action, 123, captured(80, 30, 440, 320)), (535, 360))
                self.assertEqual([call.args[0].shape[:2] for call in compare.call_args_list], [(148, 158)])

    def test_recorded_template_matches_target_frame_on_negative_monitor(self):
        hwnd = 123
        frame = np.random.default_rng(32).integers(0, 256, (100, 180, 3), dtype=np.uint8)
        captured = frame, (-600, 20, -420, 120)
        with TemporaryDirectory() as directory:
            path = str(Path(directory) / 'ảnh mẫu.png')
            with patch.object(ImageMatcher, '_capture_window_image', return_value=captured) as capture, \
                 patch('src.image_matcher.ImageGrab.grab') as desktop:
                self.assertTrue(ImageMatcher.capture_region(-550, 40, -520, 70, path, hwnd=hwnd))
                self.assertEqual(ImageMatcher().find_image_in_window(path, hwnd), (-535, 55))
            desktop.assert_not_called()
            self.assertEqual(capture.call_count, 2)

    def test_slow_capture_does_not_expire_a_new_match(self):
        engine = AutoClicker()
        engine.is_running = True
        action = ClickAction(ClickType.IMAGE_DIRECT, image_path='test.png')
        engine._priority_rows = {0: action}

        def capture(_):
            time.sleep(0.35)
            return object(), (0, 0, 100, 100)

        scan = threading.Thread(target=engine._scan_priority_loop, args=(engine._priority_stop, engine._priority_rows))
        with patch.object(engine.image_matcher, 'capture_match_frame', side_effect=capture), \
             patch.object(engine.image_matcher, 'match_in_frame', return_value=(10, 20)), \
             patch.object(engine, '_execute_image_direct_click', return_value=True) as click:
            scan.start()
            try:
                self.assertTrue(engine._priority_wake.wait(2))
                engine._dispatch_priority_match()
                click.assert_called_once_with(action, match_pos=(10, 20))
            finally:
                engine._priority_stop.set()
                scan.join(2)

    def test_scan_reuses_capture_and_clicks_during_position_delay(self):
        engine = AutoClicker()
        script = ClickScript()
        for idx in range(12):
            script.add_action(ClickAction(ClickType.IMAGE_DIRECT, image_path=str(idx),
                priority_level=1, delay_ms=1000, __max_executions=1))
        for idx in range(2):
            script.add_action(ClickAction(ClickType.POSITION, x=idx, delay_ms=250, __max_executions=1))

        first_position = threading.Event()
        second_position = threading.Event()
        events = []
        frames_seen = []

        def position(action):
            events.append((action.data['x'], time.monotonic(), threading.get_ident()))
            if action.data['x'] == 0:
                first_position.set()
            else:
                second_position.set()
            return True

        def capture(_):
            first_position.wait(1)
            return object(), (0, 0, 100, 100)

        def match(path, frame):
            frames_seen.append(frame[0])
            time.sleep(0.006)
            return (10, 20) if path == '11' else None

        def image(action, match_pos):
            events.append((match_pos, time.monotonic(), threading.get_ident()))
            return True

        with patch.object(engine.image_matcher, 'capture_match_frame', side_effect=capture), \
             patch.object(engine.image_matcher, 'match_in_frame', side_effect=match), \
             patch.object(engine, '_execute_position_click', side_effect=position), \
             patch.object(engine, '_execute_image_direct_click', side_effect=image):
            try:
                engine.execute_script(script)
                self.assertTrue(second_position.wait(2))
            finally:
                engine.stop()

        self.assertEqual([event[0] for event in events], [0, (10, 20), 1])
        self.assertEqual(len({event[2] for event in events}), 1)
        elapsed = events[2][1] - events[0][1]
        self.assertAlmostEqual(elapsed, 0.25, delta=0.10)
        self.assertEqual(len(set(frames_seen[:12])), 1)

    def test_queued_match_is_discarded_after_disabling_action(self):
        engine = AutoClicker()
        engine.is_running = True
        action = ClickAction(ClickType.IMAGE_DIRECT, __normal_enabled=False)
        engine._priority_rows = {0: action}
        engine._priority_ready = (0, action, time.monotonic(), None, (10, 20), None)
        engine._priority_wake.set()
        with patch.object(engine, '_execute_image_direct_click') as click:
            engine._dispatch_priority_match()
        click.assert_not_called()
