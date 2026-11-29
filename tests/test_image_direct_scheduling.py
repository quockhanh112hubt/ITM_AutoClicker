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
                self.assertEqual(engine._match_image_direct(action, 123, captured(-800, 40, 100, 100)), (-685, 150))
                self.assertEqual([call.args[0].shape[:2] for call in compare.call_args_list], [(148, 158)])
                compare.reset_mock()

                # A successful full scan updates the hint when the image changes position.
                self.assertEqual(engine._match_image_direct(action, 123, captured(-800, 40, 440, 320)), (-345, 370))
                self.assertEqual([call.args[0].shape[:2] for call in compare.call_args_list], [(148, 158), (420, 600)])
                compare.reset_mock()

                # The hint follows the target when it moves to another screen position.
                self.assertEqual(engine._match_image_direct(action, 123, captured(80, 30, 440, 320)), (535, 360))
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
        engine._direct_rows = {0: action}

        def capture(_):
            time.sleep(0.35)
            return object(), (0, 0, 100, 100)

        scan = threading.Thread(target=engine._scan_direct_loop, args=(engine._direct_stop, engine._direct_rows))
        with patch.object(engine.image_matcher, 'capture_match_frame', side_effect=capture), \
             patch.object(engine.image_matcher, 'match_in_frame', return_value=(10, 20)), \
             patch.object(engine, '_execute_image_direct_click', return_value=True) as click:
            scan.start()
            try:
                self.assertTrue(engine._direct_wake.wait(2))
                engine._dispatch_direct_match()
                click.assert_called_once_with(action, match_pos=(10, 20))
            finally:
                engine._direct_stop.set()
                scan.join(2)

    def test_scan_reuses_capture_and_clicks_during_position_delay(self):
        engine = AutoClicker()
        script = ClickScript()
        for idx in range(12):
            script.add_action(ClickAction(ClickType.IMAGE_DIRECT, image_path=str(idx),
                delay_ms=1000, __max_executions=1))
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
        engine._direct_rows = {0: action}
        engine._direct_ready = (0, action, time.monotonic(), None, (10, 20), None)
        engine._direct_wake.set()
        with patch.object(engine, '_execute_image_direct_click') as click:
            engine._dispatch_direct_match()
        click.assert_not_called()
