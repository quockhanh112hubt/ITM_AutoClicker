"""
Auto clicker engine for executing click scripts
"""
import pyautogui
import time
import threading
from typing import Callable, Optional, Dict, Tuple, Any
import shutil
import sys
import cv2
import numpy as np
from PIL import ImageGrab
from src.click_script import ClickScript, ClickAction, ClickType
from src.image_matcher import ImageMatcher
from src.logger import AppLogger
from src.unity_bridge import UnityBridge, UnityBridgeError, UnityBridgeCancelled
from src.constants import (
    DEFAULT_CLICK_DELAY_MS, DEFAULT_PRIORITY_COOLDOWN_MS, DEFAULT_DRAG_MODE,
    DEFAULT_HOLD_MS, DEFAULT_DRAG_MS, UNIFORM_COLOR_THRESHOLD,
    ACTION_EXECUTION_THREAD_TIMEOUT, EXECUTION_THREAD_DAEMON,
    EXECUTION_WAIT_SLEEP_TIME, ACTION_MODE_MOUSE_DRAG, ACTION_MODE_MOUSE_SCROLL,
    ACTION_MODE_MOUSE_HOLD, ACTION_MODE_KEY_PRESS, ACTION_MODE_HOTKEY,
    ACTION_MODE_KEY_HOLD, ACTION_MODE_KEY_HOLD_TRUE, MOUSE_BUTTON_RIGHT,
    MOUSE_BUTTON_MIDDLE, IMAGE_CONFIDENCE_MIN, IMAGE_CONFIDENCE_MAX
)
import os
import win32api
import win32con
import win32gui

try:
    import pytesseract
except Exception:
    pytesseract = None


class _BackgroundInputInterrupted(Exception):
    """Pause/stop interrupted an in-progress background mouse gesture."""


class AutoClicker:
    """Engine for recording and executing click scripts"""
    
    def __init__(
        self,
        delay_ms: int = DEFAULT_CLICK_DELAY_MS,
        priority_cooldown_ms: int = DEFAULT_PRIORITY_COOLDOWN_MS,
        drag_mode: str = DEFAULT_DRAG_MODE,
        use_real_mouse: bool = False,
        image_confidence: float = 0.8,
        ocr_language: str = "eng+vie",
        background_mouse_compatibility: bool = False,
        unity_virtual_mouse: bool = False,
        unity_profile_id: str = "auto",
        allow_experimental_unity_profiles: bool = False,
        unity_profile_store_path: Optional[str] = None,
    ):
        """
        Initialize auto clicker
        
        Args:
            delay_ms: Delay between clicks in milliseconds (must be >= 0)
            priority_cooldown_ms: Cooldown for priority image actions in milliseconds (must be >= 0)
            drag_mode: Drag execution mode (hybrid/background/real)
            use_real_mouse: Whether to use real mouse input
            image_confidence: Confidence threshold for image matching (0-1)
            
        Raises:
            ValueError: If delay_ms or priority_cooldown_ms is negative
            ValueError: If image_confidence is not between 0 and 1
        """
        # Validate delay_ms
        if not isinstance(delay_ms, int):
            raise ValueError(f"delay_ms must be an integer, got {type(delay_ms).__name__}")
        if delay_ms < 0:
            raise ValueError(f"delay_ms must be >= 0, got {delay_ms}")
        
        # Validate priority_cooldown_ms
        if not isinstance(priority_cooldown_ms, int):
            raise ValueError(f"priority_cooldown_ms must be an integer, got {type(priority_cooldown_ms).__name__}")
        if priority_cooldown_ms < 0:
            raise ValueError(f"priority_cooldown_ms must be >= 0, got {priority_cooldown_ms}")
        
        # Validate image_confidence
        if not isinstance(image_confidence, (int, float)):
            raise ValueError(f"image_confidence must be a number, got {type(image_confidence).__name__}")
        if not (IMAGE_CONFIDENCE_MIN <= image_confidence <= IMAGE_CONFIDENCE_MAX):
            raise ValueError(f"image_confidence must be between {IMAGE_CONFIDENCE_MIN} and {IMAGE_CONFIDENCE_MAX}, got {image_confidence}")
        
        self.delay_ms = delay_ms
        self.priority_cooldown_ms = priority_cooldown_ms
        self.drag_mode = str(drag_mode or DEFAULT_DRAG_MODE).lower()
        self.use_real_mouse = bool(use_real_mouse)
        self.background_mouse_compatibility = bool(background_mouse_compatibility)
        self.unity_virtual_mouse = bool(unity_virtual_mouse)
        self._unity_bridge = None
        self.unity_profile_id = unity_profile_id
        self.allow_experimental_unity_profiles = bool(allow_experimental_unity_profiles)
        self.unity_profile_store_path = unity_profile_store_path
        self._terminal_error = ""
        self.ocr_language = str(ocr_language or "eng+vie").strip() or "eng+vie"
        self.is_running = False
        self.is_paused = False
        self.current_script: Optional[ClickScript] = None
        self.image_matcher = ImageMatcher(confidence=image_confidence)
        self._execution_thread: Optional[threading.Thread] = None
        self._recognition_thread: Optional[threading.Thread] = None
        self._direct_rows = {}
        self._direct_ready = None
        self._direct_lock = threading.Lock()
        self._direct_wake = threading.Event()
        self._direct_stop = threading.Event()
        self._direct_epoch = 0
        self._direct_last_click = {}
        self._direct_last_match = {}
        self._direct_thread = None
        self._cycle_had_action = False
        self._on_status_changed: Optional[Callable] = None
        self._on_action_executed: Optional[Callable] = None
        self._on_action_detail_changed: Optional[Callable] = None
        self._priority_last_trigger_at = {}
        self._action_execution_totals = {}
        self._next_action_index = 0
        self._cycle_executed_by_index: Dict[int, bool] = {}
        self._pending_runtime_indices: list[int] = []
        self._pending_runtime_forced_counts: Dict[int, int] = {}
        self._recognition_last_scan_at: Dict[int, float] = {}
        self._if_last_trigger_at: Dict[int, float] = {}
        self._if_trigger_timestamps: list[float] = []
        self._if_trigger_limit = 5
        self._if_trigger_window_sec = 1.0
        self._run_started_at = 0.0
        self._tesseract_cmd = self._resolve_tesseract_cmd()
    
    def set_delay(self, delay_ms: int) -> None:
        """
        Set delay between clicks
        
        Args:
            delay_ms: Delay in milliseconds (must be >= 0)
            
        Raises:
            ValueError: If delay_ms is negative
        """
        if not isinstance(delay_ms, int):
            raise ValueError(f"delay_ms must be an integer, got {type(delay_ms).__name__}")
        if delay_ms < 0:
            raise ValueError(f"delay_ms must be >= 0, got {delay_ms}")
        self.delay_ms = delay_ms
    
    def set_priority_cooldown(self, cooldown_ms: int) -> None:
        """
        Set cooldown for priority actions
        
        Args:
            cooldown_ms: Cooldown in milliseconds (must be >= 0)
            
        Raises:
            ValueError: If cooldown_ms is negative
        """
        if not isinstance(cooldown_ms, int):
            raise ValueError(f"cooldown_ms must be an integer, got {type(cooldown_ms).__name__}")
        if cooldown_ms < 0:
            raise ValueError(f"cooldown_ms must be >= 0, got {cooldown_ms}")
        self.priority_cooldown_ms = cooldown_ms

    def set_drag_mode(self, drag_mode: str) -> None:
        """
        Set drag execution mode
        
        Args:
            drag_mode: Mode string - 'hybrid', 'background', or 'real'
            
        Raises:
            ValueError: If drag_mode is not one of the valid options
        """
        if not isinstance(drag_mode, str):
            raise ValueError(f"drag_mode must be a string, got {type(drag_mode).__name__}")
        mode = str(drag_mode).strip().lower()
        if mode not in ("hybrid", "background", "real"):
            raise ValueError(f"drag_mode must be 'hybrid', 'background', or 'real', got '{drag_mode}'")
        self.drag_mode = mode

    def set_use_real_mouse(self, enabled: bool) -> None:
        """Set whether all mouse actions should use real mouse input."""
        self.use_real_mouse = bool(enabled)

    def set_background_mouse_compatibility(self, enabled: bool) -> None:
        """Enable paced, acknowledged window messages without moving the cursor."""
        self.background_mouse_compatibility = bool(enabled)

    def set_unity_virtual_mouse(self, enabled: bool) -> None:
        if self.is_running:
            raise RuntimeError("Stop the script before changing Unity virtual mouse mode")
        self.unity_virtual_mouse = bool(enabled)
        if not enabled and self._unity_bridge:
            self._unity_bridge.close()
            self._unity_bridge = None

    def _unity_mouse_action(self, hwnd, x, y, button="left", mode="mouse_click", hold_ms=1000,
                            scroll_clicks=0, drag_to=None, drag_ms=500):
        try:
            if self._unity_bridge is None:
                self._notify_status("Detecting Unity client and connecting the selected compatibility profile...")
                self._unity_bridge = UnityBridge(hwnd, cancelled=lambda: not self.is_running or self.is_paused,
                    profile_id=self.unity_profile_id, allow_experimental=self.allow_experimental_unity_profiles,
                    profile_store_path=self.unity_profile_store_path)
            elif self._unity_bridge.hwnd != int(hwnd):
                raise UnityBridgeError("The target changed; stop and start again")
            self._unity_bridge.mouse_action(x, y, button, mode, hold_ms, scroll_clicks, drag_to, drag_ms)
            AppLogger.debug(f"Unity virtual mouse consumed: {self._unity_bridge.diagnostics()}")
        except UnityBridgeCancelled:
            raise _BackgroundInputInterrupted()
        except Exception as exc:
            self._terminal_error = f"Unity virtual mouse error: {exc}"
            AppLogger.error(self._terminal_error)
            self.is_running = False
            raise

    def set_ocr_language(self, language_code: str) -> None:
        """Set OCR language code for Tesseract (example: eng, vie, eng+vie)."""
        value = str(language_code or "").strip()
        if not value:
            value = "eng+vie"
        self.ocr_language = value
    
    def set_on_status_changed(self, callback: Callable) -> None:
        """Set callback for status changes"""
        self._on_status_changed = callback
    
    def set_on_action_executed(self, callback: Callable) -> None:
        """Set callback(action_index) when an action is actually executed."""
        self._on_action_executed = callback

    def set_on_action_detail_changed(self, callback: Callable) -> None:
        """Set callback(action_index, detail_text) for live detail updates."""
        self._on_action_detail_changed = callback
    
    def _notify_status(self, message: str) -> None:
        """Notify status change"""
        if self._on_status_changed:
            self._on_status_changed(message)
    
    def _notify_action_executed(self, action_index: int) -> None:
        """Notify when an action is executed."""
        if self._on_action_executed:
            self._on_action_executed(int(action_index))

    def _notify_action_detail_changed(self, action_index: int, detail_text: str) -> None:
        """Notify when one action detail text should be refreshed."""
        if self._on_action_detail_changed:
            self._on_action_detail_changed(int(action_index), str(detail_text))
    
    def execute_script(self, script: ClickScript) -> None:
        """
        Execute a click script in a separate thread
        
        Args:
            script: ClickScript to execute
            
        Raises:
            ValueError: If script is None
            RuntimeError: If already running a script
        """
        if script is None:
            raise ValueError("script cannot be None")
        if not isinstance(script, ClickScript):
            raise ValueError(f"script must be a ClickScript instance, got {type(script).__name__}")
        
        if self.is_running:
            return

        if self.unity_virtual_mouse:
            if self.use_real_mouse:
                raise ValueError("Turn off Use real mouse before testing Unity virtual mouse")
            for action in script.get_actions():
                if not bool(action.data.get("__normal_enabled", True)):
                    continue
                if action.type in (ClickType.POSITION, ClickType.IMAGE, ClickType.IMAGE_DIRECT):
                    if not action.data.get("target_hwnd"):
                        raise ValueError("Unity virtual mouse requires a supported game window; Full Screen is not supported")
                    if str(action.data.get("action_mode", "mouse_click")).lower() not in (
                        "mouse_click", "mouse_hold", "mouse_scroll", "mouse_drag",
                        "key_press", "key_hold", "key_hold_true", "hotkey"
                    ):
                        raise ValueError("Unsupported Unity action mode")
        
        self.current_script = script
        actions = script.get_actions()
        parents = {action.data.get("__parent_runtime_index") for action in actions}
        # Linked actions stay in the sequence so children still depend on their parent.
        self._direct_rows = {idx: action for idx, action in enumerate(actions)
            if action.type == ClickType.IMAGE_DIRECT and idx not in parents
            and action.data.get("__parent_runtime_index") is None}
        self._direct_rows = dict(sorted(self._direct_rows.items(), key=lambda row: (
            int(row[1].data.get("priority_level", 0) or 0) or float("inf"), row[0])))
        self._direct_stop = threading.Event()
        self._direct_last_click.clear()
        self._direct_last_match.clear()
        self._invalidate_direct_match()
        self._cycle_had_action = False
        self._terminal_error = ""
        self.is_running = True
        self.is_paused = False
        self._priority_last_trigger_at.clear()
        self._action_execution_totals.clear()
        self._next_action_index = 0
        self._cycle_executed_by_index = {}
        self._pending_runtime_indices = []
        self._pending_runtime_forced_counts = {}
        self._recognition_last_scan_at = {}
        self._if_last_trigger_at = {}
        self._if_trigger_timestamps = []
        self._run_started_at = time.time()
        self._notify_status("Starting auto click...")
        
        self._execution_thread = threading.Thread(target=self._execute_loop, daemon=EXECUTION_THREAD_DAEMON)
        self._execution_thread.start()
        self._recognition_thread = threading.Thread(target=self._recognition_loop, daemon=EXECUTION_THREAD_DAEMON)
        self._recognition_thread.start()
        if self._direct_rows:
            self._direct_thread = threading.Thread(target=self._scan_direct_loop,
                args=(self._direct_stop, self._direct_rows), daemon=True)
            self._direct_thread.start()
    
    def _execute_loop(self) -> None:
        """Main execution loop"""
        try:
            while self.is_running:
                if not self.is_paused and self.current_script:
                    self._execute_once()
                else:
                    time.sleep(0.02)
        except Exception as e:
            self._notify_status(f"Error: {e}")
        finally:
            self.is_running = False
            self._direct_stop.set()
            bridge = self._unity_bridge
            if bridge:
                bridge.close()
                self._unity_bridge = None

    def _recognition_loop(self) -> None:
        """Poll IMAGE_RECOGNITION rows on a dedicated worker so OCR latency does not slow action execution."""
        try:
            while self.is_running:
                if not self.is_paused and self.current_script:
                    self._poll_image_recognition_actions()
                    time.sleep(0.01)
                else:
                    time.sleep(0.02)
        except Exception as e:
            self._notify_status(f"Recognition error: {e}")
        finally:
            self.is_running = False
            self._notify_status(self._terminal_error or "Auto click stopped")

    def _sleep_interruptible(self, duration_sec: float) -> bool:
        """
        Sleep in small slices so pause/stop can interrupt quickly.
        Returns False if interrupted by pause/stop.
        """
        end_at = time.time() + max(0.0, float(duration_sec))
        while self.is_running and (not self.is_paused) and time.time() < end_at:
            remaining = end_at - time.time()
            time.sleep(min(0.02, max(0.0, remaining)))
        return self.is_running and (not self.is_paused)

    def _poll_image_recognition_actions(self) -> None:
        """Continuously refresh IMAGE_RECOGNITION actions independent of sequence order."""
        actions = self.current_script.get_actions() if self.current_script else []
        if not actions:
            return
        now = time.time()
        for idx, action in enumerate(actions):
            if action.type != ClickType.IMAGE_RECOGNITION:
                continue
            if not bool(action.data.get("__normal_enabled", True)):
                continue
            interval_ms = max(100, int(action.data.get("delay_ms", self.delay_ms) or self.delay_ms or 0))
            last_at = float(self._recognition_last_scan_at.get(int(idx), 0.0))
            if interval_ms > 0 and (now - last_at) * 1000.0 < interval_ms:
                continue
            self._recognition_last_scan_at[int(idx)] = now
            try:
                changed, recognized = self._execute_image_recognition(action, idx, from_polling=True)
                if changed:
                    self._action_execution_totals[idx] = int(self._action_execution_totals.get(idx, 0)) + 1
                    self._notify_action_executed(idx)
            except Exception:
                continue
    
    def _invalidate_direct_match(self):
        with self._direct_lock:
            self._direct_epoch += 1
            self._direct_ready = None
            self._direct_wake.clear()

    def _direct_can_fire(self, idx, action):
        cooldown = self._get_action_delay_ms(action)
        if int(action.data.get("priority_level", 0) or 0) > 0:
            cooldown = max(cooldown, self.priority_cooldown_ms)
        return (self.is_running and not self.is_paused
                and action.data.get("__normal_enabled", True)
                and self._can_execute_by_limit(idx, action)
                and time.monotonic() - self._direct_last_click.get(idx, -float("inf")) >= cooldown / 1000)

    def _scan_direct_loop(self, stop, rows):
        """Only capture and match here. The execution worker owns all input."""
        ordered_rows = list(rows.items())
        next_row = 0
        while not stop.is_set():
            with self._direct_lock:
                epoch = self._direct_epoch
                occupied = self._direct_ready is not None
            if not occupied and self.is_running and not self.is_paused:
                frames = {}
                for offset in range(len(ordered_rows)):
                    row = (next_row + offset) % len(ordered_rows)
                    idx, action = ordered_rows[row]
                    if stop.is_set() or epoch != self._direct_epoch:
                        break
                    if not self._direct_can_fire(idx, action):
                        continue
                    hwnd = action.data.get("target_hwnd")
                    try:
                        hwnd = int(hwnd) if hwnd is not None else None
                        if hwnd is not None:
                            ok, error = self._validate_target_window(hwnd)
                            if not ok:
                                # Deliver target errors on the execution worker too.
                                with self._direct_lock:
                                    if not stop.is_set() and epoch == self._direct_epoch:
                                        self._direct_ready = (idx, action, time.monotonic(), None, None, error)
                                        self._direct_wake.set()
                                break
                        if hwnd not in frames or time.monotonic() - frames[hwnd][0] > 0.15:
                            frame = self.image_matcher.capture_match_frame(hwnd)
                            frames[hwnd] = (time.monotonic(), frame)
                        _, frame = frames[hwnd]
                        match = self._match_image_direct(action, hwnd, frame)
                    except (ValueError, OSError, cv2.error, win32gui.error) as exc:
                        AppLogger.debug(f"Image Direct scan failed: {exc}")
                        continue
                    if match is not None:
                        with self._direct_lock:
                            if not stop.is_set() and epoch == self._direct_epoch and self._direct_can_fire(idx, action):
                                self._direct_ready = (idx, action, time.monotonic(), frame[1], match, None)
                                self._direct_wake.set()
                                # Continue the sweep so a persistent match cannot starve other rows.
                                next_row = (row + 1) % len(ordered_rows)
                                break
                else:
                    next_row = 0
            stop.wait(0.01)

    def _match_image_direct(self, action, hwnd, frame):
        if frame is None:
            return None
        left, top, _, _ = frame[1]
        path = action.data.get("image_path", "")
        key = (action, hwnd, path)
        centers = []
        last = self._direct_last_match.get(key)
        if last is not None:
            centers.append((left + last[0], top + last[1]))
        try:
            relative = action.data.get("region_window_center") if hwnd is not None else None
            if relative is not None:
                x, y = relative
                centers.append((left + int(x), top + int(y)))
            else:
                x1, y1, x2, y2 = (int(action.data[f"region_{edge}"]) for edge in ("x1", "y1", "x2", "y2"))
                if x2 > x1 and y2 > y1:
                    centers.append(((x1 + x2) // 2, (y1 + y2) // 2))
        except (KeyError, TypeError, ValueError, OverflowError):
            pass  # Older or incomplete rows can still use the full frame.
        if centers:
            match = self.image_matcher.match_in_frame(path, frame, search_centers=centers)
        else:
            match = self.image_matcher.match_in_frame(path, frame)
        if match is not None:
            self._direct_last_match[key] = (match[0] - left, match[1] - top)
        return match

    def _dispatch_direct_match(self):
        if not self._direct_rows or not self._direct_wake.is_set():
            return
        with self._direct_lock:
            ready = self._direct_ready
            self._direct_ready = None
            self._direct_wake.clear()
        if ready is None:
            return
        idx, action, ready_at, rect, match, error = ready
        if time.monotonic() - ready_at > 0.3 or not self._direct_can_fire(idx, action):
            return
        hwnd = action.data.get("target_hwnd")
        if error:
            ok, current_error = self._validate_target_window(int(hwnd))
            if not ok:
                self._stop_due_to_target_error(current_error, action.data.get("target_title", ""))
            return
        try:
            if hwnd is not None and win32gui.IsWindow(int(hwnd)) and win32gui.GetWindowRect(int(hwnd)) != rect:
                return  # The matched screen coordinates belong to the previous window geometry.
            if self._direct_can_fire(idx, action) and self._execute_image_direct_click(action, match_pos=match):
                self._direct_last_click[idx] = time.monotonic()
                self._action_execution_totals[idx] = self._action_execution_totals.get(idx, 0) + 1
                self._notify_action_executed(idx)
        except _BackgroundInputInterrupted:
            pass
        except Exception as exc:
            self._notify_status(self._terminal_error or f"Error executing Image Direct: {exc}")
        finally:
            self._invalidate_direct_match()

    def _wait_action_delay(self, deadline, allow_direct):
        if not allow_direct or not self._direct_rows:
            return self._sleep_interruptible(deadline - time.monotonic())
        while self.is_running and not self.is_paused:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            if self._direct_wake.wait(min(0.02, remaining)) and time.monotonic() < deadline:
                self._dispatch_direct_match()
        return False

    def _execute_once(self) -> None:
        """Execute one action step and keep current index for pause/resume."""
        actions = self.current_script.get_actions() if self.current_script else []
        if not actions:
            time.sleep(0.02)
            return
        if (not self.is_paused) and self.is_running and (not self._pending_runtime_indices):
            self._dispatch_direct_match()
            if (not self.is_running) or self.is_paused:
                return
            self._process_if_triggers(actions)
            if (not self.is_running) or self.is_paused:
                return
        if self._next_action_index < 0 or self._next_action_index >= len(actions):
            self._next_action_index = 0
            self._cycle_executed_by_index.clear()

        from_pending = False
        force_pending = False
        will_wrap_cycle = False
        if self._pending_runtime_indices:
            action_index = int(self._pending_runtime_indices.pop(0))
            from_pending = True
            force_count = int(self._pending_runtime_forced_counts.get(int(action_index), 0))
            if force_count > 0:
                force_pending = True
                if force_count <= 1:
                    self._pending_runtime_forced_counts.pop(int(action_index), None)
                else:
                    self._pending_runtime_forced_counts[int(action_index)] = force_count - 1
            if action_index < 0 or action_index >= len(actions):
                return
        else:
            action_index = int(self._next_action_index)
            if action_index < 0 or action_index >= len(actions):
                self._next_action_index = 0
                action_index = 0
            # Prepare next index now, so resume continues from next action.
            next_index = action_index + 1
            if next_index >= len(actions):
                next_index = 0
                will_wrap_cycle = True
            self._next_action_index = next_index
        action = actions[action_index]

        if (not self.is_running) or self.is_paused:
            return

        try:
            if not from_pending and action_index in self._direct_rows:
                return
            if not bool(action.data.get("__normal_enabled", True)):
                self._cycle_executed_by_index[action_index] = False
                return
            if from_pending:
                if (not force_pending) and (not bool(action.data.get("__invokable_enabled", True))):
                    self._cycle_executed_by_index[action_index] = False
                    return
            else:
                if not bool(action.data.get("__normal_enabled", True)):
                    self._cycle_executed_by_index[action_index] = False
                    return

            if not self._can_execute_by_limit(action_index, action):
                self._cycle_executed_by_index[action_index] = False
                return

            parent_runtime_index = action.data.get("__parent_runtime_index")
            if parent_runtime_index is not None:
                try:
                    pidx = int(parent_runtime_index)
                except Exception:
                    pidx = None
                if pidx is not None and not self._cycle_executed_by_index.get(pidx, False):
                    self._cycle_executed_by_index[action_index] = False
                    return

            executed = False
            started = time.monotonic()
            if action.type == ClickType.POSITION:
                executed = self._execute_position_click(action)
            elif action.type == ClickType.IMAGE:
                executed = self._execute_image_click(action)
            elif action.type == ClickType.IMAGE_DIRECT:
                executed = self._execute_image_direct_click(action)
            elif action.type == ClickType.IMAGE_RECOGNITION:
                changed, recognized = self._execute_image_recognition(action, action_index, from_polling=False)
                executed = bool(recognized)
            elif action.type == ClickType.IF:
                # IF rows are processed by _process_if_triggers with priority/cooldown.
                executed = False
            self._cycle_executed_by_index[action_index] = bool(executed)

            if executed:
                self._cycle_had_action = True
                if action_index in self._direct_rows:
                    self._direct_last_click[action_index] = time.monotonic()
                    self._invalidate_direct_match()
                self._action_execution_totals[action_index] = int(self._action_execution_totals.get(action_index, 0)) + 1
                self._notify_action_executed(action_index)

            if (not self.is_running) or self.is_paused:
                return

            # For a plain position click the delay is measured between starts.
            # A hold/drag/key action keeps its full duration plus its delay.
            base = started if action.type == ClickType.POSITION and str(
                action.data.get("action_mode", "mouse_click")).lower() == "mouse_click" else time.monotonic()
            if not self._wait_action_delay(base + self._get_action_delay_ms(action) / 1000.0, not from_pending):
                return
            if self.is_paused or (not self.is_running):
                return
            if not from_pending:
                self._execute_priority_actions()
        except _BackgroundInputInterrupted:
            self._cycle_executed_by_index[action_index] = False
        except Exception as e:
            self._cycle_executed_by_index[action_index] = False
            self._notify_status(f"Error executing action: {e}")
        finally:
            if will_wrap_cycle and not from_pending:
                self._cycle_executed_by_index.clear()
                if not self._cycle_had_action and not self._direct_wake.is_set():
                    self._sleep_interruptible(0.01)
                self._cycle_had_action = False

    def _process_if_triggers(self, actions: list[ClickAction]) -> None:
        """Evaluate IF/IF NOT rows by priority and trigger immediate actions."""
        if not actions or not self.is_running or self.is_paused:
            return
        candidates = []
        for idx, action in enumerate(actions):
            if action.type != ClickType.IF:
                continue
            if not bool(action.data.get("__normal_enabled", True)):
                continue
            if not self._can_execute_by_limit(idx, action):
                continue
            prio = int(action.data.get("priority_level", 0) or 0)
            candidates.append((prio, idx, action))
        if not candidates:
            return
        # Higher priority first; equal priority keeps normal order.
        candidates.sort(key=lambda x: (-int(x[0]), int(x[1])))
        now = time.time()
        for _prio, idx, action in candidates:
            if not self.is_running or self.is_paused:
                break
            cooldown_ms = int(action.data.get("if_cooldown_ms", 500) or 0)
            last = float(self._if_last_trigger_at.get(int(idx), 0.0))
            if cooldown_ms > 0 and (now - last) * 1000.0 < cooldown_ms:
                continue

            condition_type = str(action.data.get("if_condition_type", "image_visible")).strip().lower()
            cond_raw = False
            if condition_type == "ocr_compare":
                cond_raw = self._evaluate_if_ocr_condition(action, actions)
            else:
                cond_raw = self._evaluate_if_image_visible_condition(action)

            mode = str(action.data.get("if_mode", "if")).strip().lower()
            cond_ok = bool(cond_raw) if mode != "if_not" else (not bool(cond_raw))
            if not cond_ok:
                continue

            # Anti-loop guard: too many IF triggers in short window => stop.
            ts_now = time.time()
            self._if_trigger_timestamps = [t for t in self._if_trigger_timestamps if (ts_now - t) <= self._if_trigger_window_sec]
            self._if_trigger_timestamps.append(ts_now)
            if len(self._if_trigger_timestamps) > int(self._if_trigger_limit):
                self.is_running = False
                self._notify_status("Stopped: IF anti-loop guard triggered (>5 triggers/sec)")
                return

            self._if_last_trigger_at[int(idx)] = ts_now
            self._action_execution_totals[idx] = int(self._action_execution_totals.get(idx, 0)) + 1
            self._notify_action_executed(idx)

            then_action = str(action.data.get("then_action", "run_branch")).strip().lower()
            source_name = str(action.data.get("source_action_name", "source"))
            if then_action == "stop":
                self.is_running = False
                self._notify_status(f"Stopped by IF rule: {source_name}")
                return

            if then_action == "run_action":
                ra_idx = action.data.get("__run_action_runtime_index")
                try:
                    ra = int(ra_idx)
                except Exception:
                    ra = None
                if ra is not None and 0 <= ra < len(actions):
                    self._pending_runtime_indices = [int(ra)] + list(self._pending_runtime_indices)
                    self._notify_status("IF triggered: run action now (1 step)")
                continue

            run_indices = action.data.get("__run_branch_runtime_indices") or []
            queue = []
            for ridx in run_indices:
                try:
                    ri = int(ridx)
                except Exception:
                    continue
                if 0 <= ri < len(actions):
                    queue.append(ri)
            if queue:
                if not bool(action.data.get("__run_branch_group_enabled", True)):
                    for ri in queue:
                        self._pending_runtime_forced_counts[int(ri)] = int(self._pending_runtime_forced_counts.get(int(ri), 0)) + 1
                # Run target branch immediately, then continue previous flow.
                self._pending_runtime_indices = queue + list(self._pending_runtime_indices)
                self._notify_status(f"IF triggered: run branch now ({len(queue)} step(s))")

    def _evaluate_if_image_visible_condition(self, action: ClickAction) -> bool:
        """Evaluate IF condition based on image visibility."""
        image_path = str(action.data.get("__if_image_path", "") or "")
        if not image_path or (not os.path.exists(image_path)):
            return False
        target_hwnd = action.data.get("target_hwnd")
        target_title = action.data.get("target_title", "")
        is_found = False
        if target_hwnd is not None:
            try:
                th = int(target_hwnd)
                ok, error = self._validate_target_window(th)
                if not ok:
                    self._stop_due_to_target_error(error, target_title)
                    return False
                is_found = self.image_matcher.find_image_in_window(image_path, th) is not None
            except Exception:
                is_found = False
        else:
            try:
                is_found = self.image_matcher.find_image(image_path) is not None
            except Exception:
                is_found = False
        return bool(is_found)

    def _parse_numeric_value(self, text: str) -> Optional[float]:
        """Parse a numeric value from OCR text."""
        raw = str(text or "").strip()
        if not raw:
            return None
        # Keep first numeric token-like string.
        import re
        m = re.search(r"[-+]?\d[\d.,]*", raw)
        if not m:
            return None
        token = m.group(0).replace(" ", "")
        # Normalize separators.
        if "," in token and "." in token:
            # Assume comma thousands separator.
            token = token.replace(",", "")
        elif "," in token:
            token = token.replace(",", ".")
        try:
            return float(token)
        except Exception:
            return None

    def _evaluate_if_ocr_condition(self, action: ClickAction, actions: list[ClickAction]) -> bool:
        """Evaluate IF condition from IMAGE_RECOGNITION value."""
        src_idx = action.data.get("__if_source_runtime_index")
        try:
            si = int(src_idx)
        except Exception:
            return False
        if si < 0 or si >= len(actions):
            return False
        src_action = actions[si]
        if src_action.type != ClickType.IMAGE_RECOGNITION:
            return False
        last_at = float(src_action.data.get("last_recognized_at", 0.0) or 0.0)
        if last_at <= float(self._run_started_at):
            # Source OCR has not produced a fresh value in this Start run yet.
            return False

        actual = str(src_action.data.get("last_recognized_value", "") or "")
        cmp_val = str(action.data.get("if_ocr_compare_value", "") or "")
        val_type = str(action.data.get("if_ocr_value_type", "number")).strip().lower()
        op = str(action.data.get("if_ocr_operator", "eq")).strip().lower()

        if val_type == "number":
            a = self._parse_numeric_value(actual)
            b = self._parse_numeric_value(cmp_val)
            if a is None or b is None:
                return False
            if op == "gt":
                return a > b
            if op == "gte":
                return a >= b
            if op == "lt":
                return a < b
            if op == "lte":
                return a <= b
            if op == "neq":
                return a != b
            return a == b

        # text mode
        actual_low = actual.lower()
        cmp_low = cmp_val.lower()
        if op == "contains":
            return cmp_low in actual_low
        if op == "not_contains":
            return cmp_low not in actual_low
        if op == "not_equals":
            return actual_low != cmp_low
        return actual_low == cmp_low
    
    def _execute_priority_actions(self) -> None:
        """Execute currently-triggered priority image actions in ascending priority order."""
        if not self.current_script or (not self.is_running) or self.is_paused:
            return
        
        candidates = []
        for idx, action in enumerate(self.current_script.get_actions()):
            if action.type not in (ClickType.IMAGE, ClickType.IMAGE_DIRECT):
                continue
            if idx in self._direct_rows:
                continue
            if not bool(action.data.get("__normal_enabled", True)):
                continue
            level = int(action.data.get('priority_level', 0) or 0)
            if level > 0:
                candidates.append((level, idx, action))
        
        if not candidates:
            return
        
        candidates.sort(key=lambda item: (item[0], item[1]))
        cooldown_sec = self.priority_cooldown_ms / 1000.0
        clicked_count = 0
        
        for level, idx, action in candidates:
            if (not self.is_running) or self.is_paused:
                break
            if not bool(action.data.get("__normal_enabled", True)):
                continue
            if not self._can_execute_by_limit(idx, action):
                continue
            
            now = time.time()
            last = self._priority_last_trigger_at.get(idx, 0.0)
            if cooldown_sec > 0 and (now - last) < cooldown_sec:
                continue
            
            if self._is_image_action_triggered(action):
                if not bool(action.data.get("__normal_enabled", True)):
                    continue
                if action.type == ClickType.IMAGE_DIRECT:
                    executed = self._execute_image_direct_click(action)
                else:
                    executed = self._execute_image_click(action)
                if executed:
                    self._action_execution_totals[idx] = int(self._action_execution_totals.get(idx, 0)) + 1
                    self._notify_action_executed(idx)
                    self._priority_last_trigger_at[idx] = time.time()
                    clicked_count += 1
                    if not self._sleep_interruptible(self._get_action_delay_ms(action) / 1000.0):
                        break
        
        if clicked_count > 0:
            self._notify_status(f"Priority handled: {clicked_count} action(s). Resume normal sequence.")

    def _can_execute_by_limit(self, action_index: int, action: ClickAction) -> bool:
        """Check execution-limit metadata for one runtime action."""
        max_exec = action.data.get("__max_executions")
        if max_exec is None:
            return True
        try:
            max_exec_int = max(1, int(max_exec))
        except Exception:
            return True
        done = int(self._action_execution_totals.get(int(action_index), 0))
        return done < max_exec_int
    
    def _get_action_delay_ms(self, action: ClickAction) -> int:
        """Return per-action delay in ms, fallback to global delay."""
        try:
            value = int(action.data.get('delay_ms', self.delay_ms))
        except Exception:
            value = int(self.delay_ms)
        return max(0, value)
    
    def _is_image_action_triggered(self, action: ClickAction) -> bool:
        """Check whether image condition for an image action is currently met."""
        image_path = action.data.get('image_path', '')
        target_hwnd = action.data.get('target_hwnd')
        target_title = action.data.get('target_title', '')
        
        if not os.path.exists(image_path):
            return False
        
        if target_hwnd is not None:
            target_hwnd = int(target_hwnd)
            ok, error = self._validate_target_window(target_hwnd)
            if not ok:
                self._stop_due_to_target_error(error, target_title)
                return False
        if action.type == ClickType.IMAGE_DIRECT:
            return self._match_image_direct(
                action, target_hwnd, self.image_matcher.capture_match_frame(target_hwnd)) is not None
        if target_hwnd is not None:
            return self.image_matcher.find_image_in_window(image_path, target_hwnd) is not None
        
        return self.image_matcher.find_image(image_path) is not None
    
    def _execute_position_click(self, action: ClickAction) -> bool:
        """Execute position-based click"""
        x = action.data.get('x', 0)
        y = action.data.get('y', 0)
        action_mode = str(action.data.get('action_mode', 'mouse_click')).lower()
        mouse_button = str(action.data.get('mouse_button', 'left')).lower()
        scroll_clicks = int(action.data.get('scroll_clicks', 0) or 0)
        hold_ms = int(action.data.get('hold_ms', 1000) or 1000)
        drag_to_x = action.data.get('drag_to_x')
        drag_to_y = action.data.get('drag_to_y')
        drag_client_x = action.data.get('drag_client_x')
        drag_client_y = action.data.get('drag_client_y')
        drag_ms = int(action.data.get('drag_ms', 500) or 500)
        client_x = action.data.get('client_x')
        client_y = action.data.get('client_y')
        target_hwnd = action.data.get('target_hwnd')

        if action_mode in ("key_press", "hotkey", "key_hold", "key_hold_true"):
            return self._execute_key_action(action, int(target_hwnd) if target_hwnd else None)

        if target_hwnd:
            ok, error = self._validate_target_window(int(target_hwnd))
            if not ok:
                self._stop_due_to_target_error(error)
                return False
            if client_x is None or client_y is None:
                client_x, client_y = win32gui.ScreenToClient(int(target_hwnd), (int(x), int(y)))
            if self.use_real_mouse:
                sx, sy = self._client_to_screen_safe(int(target_hwnd), int(client_x), int(client_y), int(x), int(y))
                if action_mode == "mouse_drag":
                    if not self._execute_real_drag_for_target(
                        action,
                        int(target_hwnd),
                        int(client_x),
                        int(client_y),
                        fallback_start_screen=(int(sx), int(sy))
                    ):
                        return False
                else:
                    self._perform_foreground_mouse_action(
                        int(sx), int(sy), mouse_button, action_mode, hold_ms,
                        scroll_clicks=scroll_clicks,
                        drag_to_x=action.data.get("drag_to_x"),
                        drag_to_y=action.data.get("drag_to_y"),
                        drag_ms=drag_ms
                    )
                self._notify_status(
                    f"Executed real-mouse {action_mode} on target hwnd={target_hwnd} at screen ({int(sx)}, {int(sy)})"
                )
                return True
            if action_mode == "mouse_drag":
                if not self._execute_drag_for_target(
                    action,
                    int(target_hwnd),
                    int(client_x),
                    int(client_y),
                    fallback_start_screen=(int(x), int(y))
                ):
                    return False
            else:
                self._post_click_client(
                    int(target_hwnd), int(client_x), int(client_y),
                    mouse_button, action_mode, hold_ms, scroll_clicks=scroll_clicks
                )
            self._notify_status(
                f"Sent background {action_mode} to hwnd={target_hwnd} at client ({int(client_x)}, {int(client_y)})"
            )
            return True
        
        self._perform_foreground_mouse_action(
            int(x), int(y), mouse_button, action_mode, hold_ms,
            scroll_clicks=scroll_clicks,
            drag_to_x=drag_to_x, drag_to_y=drag_to_y, drag_ms=drag_ms
        )
        self._notify_status(f"Executed {action_mode} at ({int(x)}, {int(y)})")
        return True
    
    def _execute_image_click(self, action: ClickAction) -> bool:
        """Execute image-based click"""
        image_path = action.data.get('image_path', '')
        offset_x = action.data.get('offset_x', 0)
        offset_y = action.data.get('offset_y', 0)
        action_mode = str(action.data.get('action_mode', 'mouse_click')).lower()
        scroll_clicks = int(action.data.get('scroll_clicks', 0) or 0)
        click_x = action.data.get('click_x')
        click_y = action.data.get('click_y')
        mouse_button = str(action.data.get('mouse_button', 'left')).lower()
        hold_ms = int(action.data.get('hold_ms', 1000) or 1000)
        drag_to_x = action.data.get('drag_to_x')
        drag_to_y = action.data.get('drag_to_y')
        drag_client_x = action.data.get('drag_client_x')
        drag_client_y = action.data.get('drag_client_y')
        drag_ms = int(action.data.get('drag_ms', 500) or 500)
        click_client_x = action.data.get('click_client_x')
        click_client_y = action.data.get('click_client_y')
        target_hwnd = action.data.get('target_hwnd')
        target_title = action.data.get('target_title', '')
        
        if target_hwnd is not None:
            target_hwnd = int(target_hwnd)
            ok, error = self._validate_target_window(target_hwnd)
            if not ok:
                self._stop_due_to_target_error(error, target_title)
                return False
        
        if os.path.exists(image_path):
            if target_hwnd is not None:
                # Keep image as condition, but detect within target window capture.
                match_pos = self.image_matcher.find_image_in_window(image_path, target_hwnd)
            else:
                match_pos = self.image_matcher.find_image(image_path)
            
            if match_pos:
                # Preferred behavior: image is a trigger condition,
                # click at recorded absolute position from PAGE UP.
                if action_mode in ("key_press", "hotkey", "key_hold", "key_hold_true"):
                    return self._execute_key_action(action, target_hwnd)

                if target_hwnd is not None:
                    if click_client_x is not None and click_client_y is not None:
                        cx = int(click_client_x)
                        cy = int(click_client_y)
                        if self.use_real_mouse:
                            sx, sy = self._client_to_screen_safe(target_hwnd, int(cx), int(cy))
                            if action_mode == "mouse_drag":
                                if not self._execute_real_drag_for_target(
                                    action, target_hwnd, int(cx), int(cy), fallback_start_screen=(int(sx), int(sy))
                                ):
                                    return False
                            else:
                                self._perform_foreground_mouse_action(
                                    int(sx), int(sy), mouse_button, action_mode, hold_ms,
                                    scroll_clicks=scroll_clicks,
                                    drag_to_x=drag_to_x, drag_to_y=drag_to_y, drag_ms=drag_ms
                                )
                            self._notify_status(
                                f"Image found in target: {os.path.basename(image_path)} -> real-mouse {action_mode} at ({int(sx)}, {int(sy)})"
                            )
                            return True
                        if action_mode == "mouse_drag":
                            if not self._execute_drag_for_target(
                                action, target_hwnd, cx, cy,
                                fallback_start_screen=(int(click_x), int(click_y)) if click_x is not None and click_y is not None else None
                            ):
                                return False
                            self._notify_status(
                                f"Image found in target: {os.path.basename(image_path)} -> real drag at ({cx}, {cy})"
                            )
                            return True
                        self._post_click_client(
                            target_hwnd, cx, cy, mouse_button, action_mode, hold_ms,
                            scroll_clicks=scroll_clicks,
                            drag_client_x=int(drag_client_x) if drag_client_x is not None else None,
                            drag_client_y=int(drag_client_y) if drag_client_y is not None else None,
                            drag_ms=int(drag_ms)
                        )
                        self._notify_status(
                            f"Image found in target: {os.path.basename(image_path)} -> sent background {action_mode} at ({cx}, {cy})"
                        )
                        return True
                    elif click_x is not None and click_y is not None:
                        cx, cy = win32gui.ScreenToClient(target_hwnd, (int(click_x), int(click_y)))
                        if self.use_real_mouse:
                            sx, sy = int(click_x), int(click_y)
                            if action_mode == "mouse_drag":
                                if not self._execute_real_drag_for_target(
                                    action, target_hwnd, int(cx), int(cy), fallback_start_screen=(int(sx), int(sy))
                                ):
                                    return False
                            else:
                                self._perform_foreground_mouse_action(
                                    int(sx), int(sy), mouse_button, action_mode, hold_ms,
                                    scroll_clicks=scroll_clicks,
                                    drag_to_x=drag_to_x, drag_to_y=drag_to_y, drag_ms=drag_ms
                                )
                            self._notify_status(
                                f"Image found in target: {os.path.basename(image_path)} -> real-mouse {action_mode} at ({int(sx)}, {int(sy)})"
                            )
                            return True
                        if action_mode == "mouse_drag":
                            if not self._execute_drag_for_target(
                                action, target_hwnd, int(cx), int(cy),
                                fallback_start_screen=(int(click_x), int(click_y))
                            ):
                                return False
                            self._notify_status(
                                f"Image found in target: {os.path.basename(image_path)} -> real drag at ({int(cx)}, {int(cy)})"
                            )
                            return True
                        self._post_click_client(
                            target_hwnd, int(cx), int(cy), mouse_button, action_mode, hold_ms,
                            scroll_clicks=scroll_clicks,
                            drag_client_x=int(drag_client_x) if drag_client_x is not None else None,
                            drag_client_y=int(drag_client_y) if drag_client_y is not None else None,
                            drag_ms=int(drag_ms)
                        )
                        self._notify_status(
                            f"Image found in target: {os.path.basename(image_path)} -> sent background {action_mode} at ({int(cx)}, {int(cy)})"
                        )
                        return True
                    else:
                        mx, my = match_pos
                        cx, cy = win32gui.ScreenToClient(target_hwnd, (int(mx), int(my)))
                        if self.use_real_mouse:
                            sx, sy = int(mx), int(my)
                            if action_mode == "mouse_drag":
                                if not self._execute_real_drag_for_target(
                                    action, target_hwnd, int(cx), int(cy), fallback_start_screen=(int(sx), int(sy))
                                ):
                                    return False
                            else:
                                self._perform_foreground_mouse_action(
                                    int(sx), int(sy), mouse_button, action_mode, hold_ms,
                                    scroll_clicks=scroll_clicks,
                                    drag_to_x=drag_to_x, drag_to_y=drag_to_y, drag_ms=drag_ms
                                )
                            self._notify_status(
                                f"Image found in target: {os.path.basename(image_path)} -> real-mouse {action_mode} at matched position"
                            )
                            return True
                        if action_mode == "mouse_drag":
                            if not self._execute_drag_for_target(
                                action, target_hwnd, int(cx), int(cy),
                                fallback_start_screen=(int(mx), int(my))
                            ):
                                return False
                            self._notify_status(
                                f"Image found in target: {os.path.basename(image_path)} -> real drag at matched position"
                            )
                            return True
                        self._post_click_client(
                            target_hwnd, int(cx), int(cy), mouse_button, action_mode, hold_ms,
                            scroll_clicks=scroll_clicks,
                            drag_client_x=int(drag_client_x) if drag_client_x is not None else None,
                            drag_client_y=int(drag_client_y) if drag_client_y is not None else None,
                            drag_ms=int(drag_ms)
                        )
                        self._notify_status(
                            f"Image found in target: {os.path.basename(image_path)} -> sent background {action_mode} at matched position"
                        )
                        return True
                elif click_x is not None and click_y is not None:
                    self._perform_foreground_mouse_action(
                        int(click_x), int(click_y), mouse_button, action_mode, hold_ms,
                        scroll_clicks=scroll_clicks,
                        drag_to_x=drag_to_x, drag_to_y=drag_to_y, drag_ms=drag_ms
                    )
                    self._notify_status(
                        f"Image found: {os.path.basename(image_path)} -> {action_mode} at ({int(click_x)}, {int(click_y)})"
                    )
                    return True
                else:
                    # Backward compatibility for old scripts without click_x/click_y.
                    x, y = match_pos
                    x += offset_x
                    y += offset_y
                    self._perform_foreground_mouse_action(
                        x, y, mouse_button, action_mode, hold_ms,
                        scroll_clicks=scroll_clicks,
                        drag_to_x=drag_to_x, drag_to_y=drag_to_y, drag_ms=drag_ms
                    )
                    self._notify_status(
                        f"Image found: {os.path.basename(image_path)} -> {action_mode} at image position ({x}, {y})"
                    )
                    return True
            else:
                self._notify_status(f"Image not found: {os.path.basename(image_path)}")
                return False
        else:
            self._notify_status(f"Image file not found: {image_path}")
            return False
    
    def _execute_image_direct_click(self, action: ClickAction, match_pos=None) -> bool:
        """Execute direct-image click: click matched image center when detected."""
        image_path = action.data.get('image_path', '')
        action_mode = str(action.data.get('action_mode', 'mouse_click')).lower()
        scroll_clicks = int(action.data.get('scroll_clicks', 0) or 0)
        mouse_button = str(action.data.get('mouse_button', 'left')).lower()
        hold_ms = int(action.data.get('hold_ms', 1000) or 1000)
        drag_to_x = action.data.get('drag_to_x')
        drag_to_y = action.data.get('drag_to_y')
        drag_client_x = action.data.get('drag_client_x')
        drag_client_y = action.data.get('drag_client_y')
        drag_ms = int(action.data.get('drag_ms', 500) or 500)
        target_hwnd = action.data.get('target_hwnd')
        target_title = action.data.get('target_title', '')
        
        if target_hwnd is not None:
            target_hwnd = int(target_hwnd)
            ok, error = self._validate_target_window(target_hwnd)
            if not ok:
                self._stop_due_to_target_error(error, target_title)
                return False
        
        if not os.path.exists(image_path):
            self._notify_status(f"Image file not found: {image_path}")
            return False
        
        if match_pos is None:
            frame = self.image_matcher.capture_match_frame(target_hwnd)
            match_pos = self._match_image_direct(action, target_hwnd, frame)
        
        if not match_pos:
            self._notify_status(f"Image not found: {os.path.basename(image_path)}")
            return False
        
        if action_mode in ("key_press", "hotkey", "key_hold", "key_hold_true"):
            return self._execute_key_action(action, target_hwnd)
        
        mx, my = int(match_pos[0]), int(match_pos[1])
        if target_hwnd is not None:
            cx, cy = win32gui.ScreenToClient(target_hwnd, (mx, my))
            if self.use_real_mouse:
                if action_mode == "mouse_drag":
                    if not self._execute_real_drag_for_target(
                        action, target_hwnd, int(cx), int(cy), fallback_start_screen=(mx, my)
                    ):
                        return False
                else:
                    self._perform_foreground_mouse_action(
                        int(mx), int(my), mouse_button, action_mode, hold_ms,
                        scroll_clicks=scroll_clicks,
                        drag_to_x=drag_to_x, drag_to_y=drag_to_y, drag_ms=drag_ms
                    )
                self._notify_status(
                    f"Image direct real-mouse {action_mode}: {os.path.basename(image_path)} -> screen ({mx}, {my})"
                )
                return True
            if action_mode == "mouse_drag":
                if not self._execute_drag_for_target(
                    action, target_hwnd, int(cx), int(cy), fallback_start_screen=(mx, my)
                ):
                    return False
                self._notify_status(
                    f"Image direct real drag: {os.path.basename(image_path)} -> target client ({int(cx)}, {int(cy)})"
                )
                return True
            self._post_click_client(
                target_hwnd, int(cx), int(cy), mouse_button, action_mode, hold_ms,
                scroll_clicks=scroll_clicks,
                drag_client_x=int(drag_client_x) if drag_client_x is not None else None,
                drag_client_y=int(drag_client_y) if drag_client_y is not None else None,
                drag_ms=int(drag_ms)
            )
            self._notify_status(
                f"Image direct: sent background {action_mode}: {os.path.basename(image_path)} -> target client ({int(cx)}, {int(cy)})"
            )
            return True
        else:
            self._perform_foreground_mouse_action(
                mx, my, mouse_button, action_mode, hold_ms,
                scroll_clicks=scroll_clicks,
                drag_to_x=drag_to_x, drag_to_y=drag_to_y, drag_ms=drag_ms
            )
            self._notify_status(
                f"Image direct {action_mode}: {os.path.basename(image_path)} -> screen ({mx}, {my})"
            )
            return True

    def _match_template_region(self, template_path: str, target_hwnd: Optional[int] = None) -> Optional[Tuple[int, int, int, int]]:
        """Find matched template region as screen rect (x1, y1, x2, y2)."""
        if not os.path.exists(template_path):
            return None
        template = cv2.imread(template_path)
        if template is None:
            return None
        th, tw = template.shape[:2]

        if target_hwnd is not None:
            captured = self.image_matcher._capture_window_image(int(target_hwnd))
            if captured is None:
                return None
            window_image, (left, top, _, _) = captured
            result = cv2.matchTemplate(window_image, template, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(result)
            if max_val < float(self.image_matcher.confidence):
                return None
            x1 = int(left + max_loc[0])
            y1 = int(top + max_loc[1])
            return x1, y1, int(x1 + tw), int(y1 + th)

        screenshot = ImageGrab.grab()
        screenshot_cv = cv2.cvtColor(np.array(screenshot), cv2.COLOR_RGB2BGR)
        result = cv2.matchTemplate(screenshot_cv, template, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(result)
        if max_val < float(self.image_matcher.confidence):
            return None
        x1 = int(max_loc[0])
        y1 = int(max_loc[1])
        return x1, y1, int(x1 + tw), int(y1 + th)

    def _resolve_tesseract_cmd(self) -> Optional[str]:
        """Resolve tesseract executable path with bundled-first strategy."""
        if pytesseract is None:
            return None

        candidates = []

        # 1) Explicit environment override (power users / CI).
        env_cmd = os.environ.get("TESSERACT_CMD", "").strip()
        if env_cmd:
            candidates.append(env_cmd)

        # 2) Bundled path in PyInstaller temp folder.
        base_meipass = getattr(sys, "_MEIPASS", "")
        if base_meipass:
            candidates.append(os.path.join(base_meipass, "resource", "tesseract", "tesseract.exe"))

        # 3) Dev/runtime relative path in repository.
        app_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        candidates.append(os.path.join(app_root, "resource", "tesseract", "tesseract.exe"))

        # 4) Common Windows install locations.
        candidates.append(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
        candidates.append(r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe")

        # 5) PATH lookup as final fallback.
        which_cmd = shutil.which("tesseract")
        if which_cmd:
            candidates.append(which_cmd)

        for cmd in candidates:
            if not cmd:
                continue
            try:
                if os.path.isfile(cmd):
                    pytesseract.pytesseract.tesseract_cmd = cmd
                    return cmd
            except Exception:
                continue
        return None

    def _ocr_region_text(self, x1: int, y1: int, x2: int, y2: int) -> Tuple[bool, str]:
        """Run OCR on screen region; returns (ok, text_or_reason)."""
        if pytesseract is None:
            return False, "OCR unavailable: install `pytesseract` and Tesseract OCR"
        if not self._tesseract_cmd:
            # Re-check in case user copied bundled OCR after app started.
            self._tesseract_cmd = self._resolve_tesseract_cmd()
        if not self._tesseract_cmd:
            return False, "OCR engine not found. Put Tesseract in resource/tesseract or install system Tesseract."
        try:
            if x2 <= x1 or y2 <= y1:
                return False, "OCR failed: invalid region"
            img = ImageGrab.grab(bbox=(int(x1), int(y1), int(x2), int(y2))).convert("RGB")
            lang = str(self.ocr_language or "eng+vie").strip() or "eng+vie"
            raw_text = pytesseract.image_to_string(img, lang=lang, config="--psm 6")
            text = " ".join(str(raw_text or "").split())
            return True, text
        except Exception as e:
            return False, f"OCR failed: {e}"

    def _execute_image_recognition(self, action: ClickAction, action_index: int, from_polling: bool = False) -> Tuple[bool, bool]:
        """Recognize text from matched image region and push value to row detail.

        Returns (changed, recognized_ok).
        """
        image_path = action.data.get("image_path", "")
        target_hwnd = action.data.get("target_hwnd")
        target_title = action.data.get("target_title", "")
        prev_value = str(action.data.get("last_recognized_value", "") or "")
        prev_status = str(action.data.get("last_recognition_status", "") or "")

        if not image_path or not os.path.exists(image_path):
            msg = f"Image file not found: {image_path}"
            action.data["last_recognized_value"] = ""
            action.data["last_recognition_status"] = msg
            changed = (prev_value != "") or (prev_status != msg)
            if changed:
                self._notify_action_detail_changed(action_index, f"ERROR::{msg}")
                self._notify_status(msg)
            return changed, False

        if target_hwnd is not None:
            try:
                target_hwnd = int(target_hwnd)
            except Exception:
                target_hwnd = None
        if target_hwnd is not None:
            ok, error = self._validate_target_window(target_hwnd)
            if not ok:
                self._stop_due_to_target_error(error, target_title)
                return False, False

        region = self._match_template_region(str(image_path), target_hwnd)
        if region is None:
            rx1 = action.data.get("region_x1")
            ry1 = action.data.get("region_y1")
            rx2 = action.data.get("region_x2")
            ry2 = action.data.get("region_y2")
            if None not in (rx1, ry1, rx2, ry2):
                try:
                    region = (int(rx1), int(ry1), int(rx2), int(ry2))
                except Exception:
                    region = None
            if region is None:
                msg = f"Image not found: {os.path.basename(image_path)}"
                action.data["last_recognized_value"] = ""
                action.data["last_recognition_status"] = msg
                changed = (prev_value != "") or (prev_status != msg)
                if changed:
                    self._notify_action_detail_changed(action_index, f"ERROR::{msg}")
                    self._notify_status(msg)
                return changed, False

        ok, text_or_reason = self._ocr_region_text(*region)
        if not ok:
            action.data["last_recognized_value"] = ""
            action.data["last_recognition_status"] = text_or_reason
            changed = (prev_value != "") or (prev_status != str(text_or_reason))
            if changed:
                self._notify_action_detail_changed(action_index, f"ERROR::{text_or_reason}")
                self._notify_status(text_or_reason)
            return changed, False

        recognized = str(text_or_reason or "")
        action.data["last_recognized_value"] = recognized
        action.data["last_recognition_status"] = "ok"
        action.data["last_recognized_at"] = time.time()
        x1, y1, x2, y2 = region
        msg = (
            f"OCR: '{recognized}'" if recognized else "OCR: (empty)"
        )
        msg = f"{msg} @ ({x1}, {y1}, {max(0, x2 - x1)}x{max(0, y2 - y1)})"
        changed = (prev_value != recognized) or (prev_status != "ok")
        if changed:
            self._notify_action_detail_changed(action_index, f"VALUE::{recognized}")
            self._notify_status(msg)
        return changed, True
    
    def _validate_target_window(self, hwnd: int) -> Tuple[bool, str]:
        """Validate target window state before background click."""
        if not win32gui.IsWindow(hwnd):
            return False, "Target window was closed."
        if win32gui.IsIconic(hwnd):
            return False, "Target window is minimized."
        if not win32gui.IsWindowVisible(hwnd):
            return False, "Target window is hidden."
        return True, ""
    
    def _post_click_client(
        self,
        hwnd: int,
        client_x: int,
        client_y: int,
        mouse_button: str = "left",
        action_mode: str = "mouse_click",
        hold_ms: int = 1000,
        scroll_clicks: int = 0,
        drag_client_x: Optional[int] = None,
        drag_client_y: Optional[int] = None,
        drag_ms: int = 500,
    ) -> None:
        """Post mouse action messages to the most relevant child window at point."""
        if self.unity_virtual_mouse:
            self._unity_mouse_action(
                hwnd, client_x, client_y, mouse_button, action_mode, hold_ms,
                scroll_clicks, (drag_client_x, drag_client_y)
                if drag_client_x is not None and drag_client_y is not None else None, drag_ms,
            )
            return
        # Drag is much more reliable when delivered as an ordered stream
        # on the target window client coordinates.
        if str(action_mode).lower() == "mouse_drag":
            if drag_client_x is None or drag_client_y is None:
                drag_client_x, drag_client_y = int(client_x), int(client_y)
            self._post_drag_on_target_client(
                int(hwnd),
                int(client_x),
                int(client_y),
                int(drag_client_x),
                int(drag_client_y),
                mouse_button=str(mouse_button).lower(),
                drag_ms=int(drag_ms),
            )
            return

        click_hwnd, lx, ly = self._resolve_click_target(hwnd, int(client_x), int(client_y))
        if self.background_mouse_compatibility:
            self._send_compatible_background_mouse(
                int(hwnd), click_hwnd, int(lx), int(ly), mouse_button,
                action_mode, hold_ms, scroll_clicks,
            )
            return
        lparam = win32api.MAKELONG(int(lx), int(ly))
        drop_lx, drop_ly = int(lx), int(ly)
        if drag_client_x is not None and drag_client_y is not None:
            try:
                drop_sx, drop_sy = win32gui.ClientToScreen(hwnd, (int(drag_client_x), int(drag_client_y)))
                drop_lx, drop_ly = win32gui.ScreenToClient(click_hwnd, (int(drop_sx), int(drop_sy)))
                drop_lx, drop_ly = int(drop_lx), int(drop_ly)
            except Exception:
                drop_lx, drop_ly = int(lx), int(ly)
        lparam_drop = win32api.MAKELONG(int(drop_lx), int(drop_ly))
        win32gui.PostMessage(click_hwnd, win32con.WM_MOUSEMOVE, 0, lparam)
        button = str(mouse_button).lower()
        mode = str(action_mode).lower()
        if mode == "mouse_scroll":
            self._post_mouse_wheel(click_hwnd, hwnd, int(lx), int(ly), int(scroll_clicks))
            return

        if button == "right":
            win32gui.PostMessage(click_hwnd, win32con.WM_RBUTTONDOWN, win32con.MK_RBUTTON, lparam)
            if mode == "mouse_hold":
                time.sleep(max(0, int(hold_ms)) / 1000.0)
            win32gui.PostMessage(click_hwnd, win32con.WM_RBUTTONUP, 0, lparam_drop)
            # Some apps only react to right-click when WM_CONTEXTMENU is posted.
            drop_screen_x, drop_screen_y = win32gui.ClientToScreen(click_hwnd, (int(drop_lx), int(drop_ly)))
            context_lparam = win32api.MAKELONG(int(drop_screen_x), int(drop_screen_y))
            win32gui.PostMessage(click_hwnd, win32con.WM_CONTEXTMENU, click_hwnd, context_lparam)
            if click_hwnd != hwnd:
                win32gui.PostMessage(hwnd, win32con.WM_CONTEXTMENU, click_hwnd, context_lparam)
        elif button == "middle":
            win32gui.PostMessage(click_hwnd, win32con.WM_MBUTTONDOWN, win32con.MK_MBUTTON, lparam)
            if mode == "mouse_hold":
                time.sleep(max(0, int(hold_ms)) / 1000.0)
            win32gui.PostMessage(click_hwnd, win32con.WM_MBUTTONUP, 0, lparam_drop)
        else:
            win32gui.PostMessage(click_hwnd, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, lparam)
            if mode == "mouse_hold":
                time.sleep(max(0, int(hold_ms)) / 1000.0)
            win32gui.PostMessage(click_hwnd, win32con.WM_LBUTTONUP, 0, lparam_drop)

    def _send_background_mouse_message(self, hwnd: int, message: int, wparam: int, lparam: int) -> None:
        """Wait for delivery, with a bound when the target stops responding.

        A successful return only confirms message dispatch, not a game action.
        Never synthesize foreground input or activate the target as a fallback.
        """
        try:
            sent, _ = win32gui.SendMessageTimeout(
                int(hwnd), int(message), int(wparam), int(lparam),
                win32con.SMTO_ABORTIFHUNG | win32con.SMTO_BLOCK, 250,
            )
            if not sent:
                raise RuntimeError("Window did not acknowledge the message")
        except Exception as exc:
            error = f"Background mouse delivery failed: hwnd={hwnd}, message=0x{message:04X}: {exc}"
            AppLogger.warning(error)
            raise RuntimeError(error) from exc

    def _wait_background_mouse(self, seconds: float) -> None:
        if not self._sleep_interruptible(seconds):
            raise _BackgroundInputInterrupted()

    def _send_compatible_background_mouse(
        self, root_hwnd: int, click_hwnd: int, x: int, y: int,
        mouse_button: str, action_mode: str, hold_ms: int, scroll_clicks: int,
    ) -> None:
        """Separate move/down/up across frames for clients that poll each frame."""
        lparam = win32api.MAKELONG(x, y)
        sx, sy = win32gui.ClientToScreen(click_hwnd, (x, y))
        AppLogger.debug(
            f"Background compatibility send: root={root_hwnd}, receiver={click_hwnd}, "
            f"client=({x}, {y}), screen=({sx}, {sy}), mode={action_mode}"
        )
        self._send_background_mouse_message(click_hwnd, win32con.WM_MOUSEMOVE, 0, lparam)
        self._wait_background_mouse(0.03)
        if str(action_mode).lower() == "mouse_scroll":
            self._post_mouse_wheel(click_hwnd, root_hwnd, x, y, scroll_clicks)
            return

        down, up, pressed = {
            "right": (win32con.WM_RBUTTONDOWN, win32con.WM_RBUTTONUP, win32con.MK_RBUTTON),
            "middle": (win32con.WM_MBUTTONDOWN, win32con.WM_MBUTTONUP, win32con.MK_MBUTTON),
        }.get(str(mouse_button).lower(), (win32con.WM_LBUTTONDOWN, win32con.WM_LBUTTONUP, win32con.MK_LBUTTON))
        # Even if DOWN times out, it may already have reached the target.
        # Always attempt UP, including when pause/stop interrupts the hold.
        try:
            self._send_background_mouse_message(click_hwnd, down, pressed, lparam)
            duration = max(0.0, int(hold_ms) / 1000.0) if str(action_mode).lower() == "mouse_hold" else 0.05
            self._wait_background_mouse(duration)
        finally:
            self._send_background_mouse_message(click_hwnd, up, 0, lparam)
    
    def _perform_foreground_mouse_action(
        self,
        x: int,
        y: int,
        mouse_button: str,
        action_mode: str,
        hold_ms: int,
        scroll_clicks: int = 0,
        drag_to_x: Optional[int] = None,
        drag_to_y: Optional[int] = None,
        drag_ms: int = 500
    ) -> None:
        """Perform mouse action using pyautogui on foreground window."""
        button = 'left'
        if str(mouse_button).lower() == 'right':
            button = 'right'
        elif str(mouse_button).lower() == 'middle':
            button = 'middle'

        if str(action_mode).lower() == "mouse_hold":
            pyautogui.mouseDown(int(x), int(y), button=button)
            time.sleep(max(0, int(hold_ms)) / 1000.0)
            pyautogui.mouseUp(int(x), int(y), button=button)
        elif str(action_mode).lower() == "mouse_scroll":
            pyautogui.moveTo(int(x), int(y))
            clicks = int(scroll_clicks)
            if clicks != 0:
                pyautogui.scroll(clicks)
        elif str(action_mode).lower() == "mouse_drag":
            if drag_to_x is None or drag_to_y is None:
                pyautogui.click(int(x), int(y), button=button)
                return
            pyautogui.moveTo(int(x), int(y))
            pyautogui.dragTo(
                int(drag_to_x),
                int(drag_to_y),
                duration=max(0, int(drag_ms)) / 1000.0,
                button=button
            )
        else:
            pyautogui.click(int(x), int(y), button=button)

    def _post_mouse_wheel(self, click_hwnd: int, root_hwnd: int, lx: int, ly: int, scroll_clicks: int) -> None:
        """Wheel messages require screen coordinates, unlike button messages."""
        clicks = int(scroll_clicks)
        if clicks == 0:
            return
        step = 1 if clicks > 0 else -1
        sx, sy = win32gui.ClientToScreen(click_hwnd, (int(lx), int(ly)))
        lparam = win32api.MAKELONG(int(sx), int(sy))
        for _ in range(abs(clicks)):
            delta = win32con.WHEEL_DELTA * step
            wparam = (delta << 16) & 0xFFFFFFFF
            if self.background_mouse_compatibility:
                self._send_background_mouse_message(click_hwnd, win32con.WM_MOUSEWHEEL, wparam, lparam)
                self._wait_background_mouse(0.03)
            else:
                # DefWindowProc propagates wheel input to the parent if needed.
                win32gui.PostMessage(click_hwnd, win32con.WM_MOUSEWHEEL, wparam, lparam)

    def _client_to_screen_safe(self, hwnd: int, client_x: int, client_y: int, fallback_x: Optional[int] = None, fallback_y: Optional[int] = None) -> Tuple[int, int]:
        """Convert client coordinates to screen safely."""
        try:
            sx, sy = win32gui.ClientToScreen(int(hwnd), (int(client_x), int(client_y)))
            return int(sx), int(sy)
        except Exception:
            if fallback_x is not None and fallback_y is not None:
                return int(fallback_x), int(fallback_y)
            return int(client_x), int(client_y)

    def _execute_real_drag_for_target(
        self,
        action: ClickAction,
        target_hwnd: int,
        start_client_x: int,
        start_client_y: int,
        fallback_start_screen=None
    ) -> bool:
        """
        Execute drag as real cursor movement (mouseDown->move->mouseUp).
        This is more reliable for apps like Excel, but it occupies the user's mouse.
        """
        drag_client_x = action.data.get("drag_client_x")
        drag_client_y = action.data.get("drag_client_y")
        drag_to_x = action.data.get("drag_to_x")
        drag_to_y = action.data.get("drag_to_y")
        drag_ms = int(action.data.get("drag_ms", 500) or 500)
        mouse_button = str(action.data.get("mouse_button", "left")).lower()

        # Start point in screen coords
        try:
            sx, sy = win32gui.ClientToScreen(int(target_hwnd), (int(start_client_x), int(start_client_y)))
            sx, sy = int(sx), int(sy)
        except Exception:
            if fallback_start_screen is None:
                return False
            sx, sy = int(fallback_start_screen[0]), int(fallback_start_screen[1])

        # End point in screen coords
        if drag_client_x is not None and drag_client_y is not None:
            try:
                ex, ey = win32gui.ClientToScreen(int(target_hwnd), (int(drag_client_x), int(drag_client_y)))
                ex, ey = int(ex), int(ey)
            except Exception:
                ex, ey = sx, sy
        elif drag_to_x is not None and drag_to_y is not None:
            ex, ey = int(drag_to_x), int(drag_to_y)
        else:
            self._notify_status("Drag action missing destination")
            return False

        try:
            win32gui.SetForegroundWindow(int(target_hwnd))
            time.sleep(0.03)
        except Exception:
            pass

        # Preserve user cursor and restore after real drag.
        try:
            old_x, old_y = pyautogui.position()
            old_x, old_y = int(old_x), int(old_y)
        except Exception:
            old_x, old_y = None, None

        try:
            self._perform_foreground_mouse_action(
                int(sx),
                int(sy),
                mouse_button,
                "mouse_drag",
                0,
                drag_to_x=int(ex),
                drag_to_y=int(ey),
                drag_ms=int(drag_ms),
            )
        finally:
            if old_x is not None and old_y is not None:
                try:
                    pyautogui.moveTo(int(old_x), int(old_y))
                except Exception:
                    pass
        return True

    def _execute_drag_for_target(
        self,
        action: ClickAction,
        target_hwnd: int,
        start_client_x: int,
        start_client_y: int,
        fallback_start_screen=None
    ) -> bool:
        """
        Hybrid drag strategy:
        - background: try non-mouse drag only
        - real: always real drag (occupies mouse)
        - hybrid: try background first, fallback to real if background path errors
        """
        if self.unity_virtual_mouse:
            ex, ey = action.data.get("drag_client_x"), action.data.get("drag_client_y")
            if ex is None or ey is None:
                if action.data.get("drag_to_x") is None or action.data.get("drag_to_y") is None:
                    raise UnityBridgeError("Unity drag destination is missing")
                ex, ey = win32gui.ScreenToClient(int(target_hwnd),
                    (int(action.data["drag_to_x"]), int(action.data["drag_to_y"])))
            self._unity_mouse_action(target_hwnd, start_client_x, start_client_y,
                str(action.data.get("mouse_button", "left")).lower(), "mouse_drag",
                drag_to=(int(ex), int(ey)), drag_ms=int(action.data.get("drag_ms", 500) or 500))
            return True
        mode = str(action.data.get("drag_mode", self.drag_mode or "hybrid")).lower()
        if mode not in ("hybrid", "background", "real"):
            mode = "hybrid"
        if self.use_real_mouse:
            mode = "real"

        if mode in ("background", "hybrid"):
            try:
                drag_client_x = action.data.get("drag_client_x")
                drag_client_y = action.data.get("drag_client_y")
                drag_to_x = action.data.get("drag_to_x")
                drag_to_y = action.data.get("drag_to_y")
                drag_ms = int(action.data.get("drag_ms", 500) or 500)
                mouse_button = str(action.data.get("mouse_button", "left")).lower()

                if drag_client_x is None or drag_client_y is None:
                    if drag_to_x is None or drag_to_y is None:
                        raise ValueError("drag destination is missing")
                    drag_client_x, drag_client_y = win32gui.ScreenToClient(
                        int(target_hwnd), (int(drag_to_x), int(drag_to_y))
                    )
                self._post_drag_on_target_client(
                    int(target_hwnd),
                    int(start_client_x),
                    int(start_client_y),
                    int(drag_client_x),
                    int(drag_client_y),
                    mouse_button=mouse_button,
                    drag_ms=int(drag_ms),
                )
                self._notify_status("Background drag messages sent")
                return True
            except _BackgroundInputInterrupted:
                return False
            except Exception as e:
                if mode == "background" or self.background_mouse_compatibility:
                    self._notify_status(f"Background drag failed: {e}")
                    return False
                self._notify_status(f"Background drag failed, fallback real drag: {e}")

        return self._execute_real_drag_for_target(
            action,
            int(target_hwnd),
            int(start_client_x),
            int(start_client_y),
            fallback_start_screen=fallback_start_screen
        )

    def _post_drag_move_messages(
        self,
        hwnd: int,
        from_x: int,
        from_y: int,
        target_x: int,
        target_y: int,
        right_button=False,
        middle_button=False,
        drag_ms: int = 500
    ):
        """Post a short sequence of move messages with button pressed for drag behavior."""
        steps = max(2, min(12, int(max(0, drag_ms) / 80) + 2))
        for i in range(1, steps + 1):
            ratio = i / float(steps)
            mx = int(from_x + (target_x - from_x) * ratio)
            my = int(from_y + (target_y - from_y) * ratio)
            lparam_move = win32api.MAKELONG(mx, my)
            mk = win32con.MK_LBUTTON
            if right_button:
                mk = win32con.MK_RBUTTON
            elif middle_button:
                mk = win32con.MK_MBUTTON
            win32gui.PostMessage(hwnd, win32con.WM_MOUSEMOVE, mk, lparam_move)
            time.sleep(max(0, int(drag_ms)) / 1000.0 / steps)

    def _post_drag_on_target_client(
        self,
        hwnd: int,
        from_x: int,
        from_y: int,
        to_x: int,
        to_y: int,
        mouse_button: str = "left",
        drag_ms: int = 500
    ) -> None:
        """Send ordered drag messages directly to target window client area."""
        # Resolve deepest child/control at drag start point (same strategy as click).
        click_hwnd, start_lx, start_ly = self._resolve_click_target(int(hwnd), int(from_x), int(from_y))
        try:
            end_sx, end_sy = win32gui.ClientToScreen(int(hwnd), (int(to_x), int(to_y)))
            end_lx, end_ly = win32gui.ScreenToClient(int(click_hwnd), (int(end_sx), int(end_sy)))
        except Exception:
            end_lx, end_ly = int(start_lx), int(start_ly)

        button = str(mouse_button).lower()
        if button == "right":
            down_msg = win32con.WM_RBUTTONDOWN
            up_msg = win32con.WM_RBUTTONUP
            mk = win32con.MK_RBUTTON
        elif button == "middle":
            down_msg = win32con.WM_MBUTTONDOWN
            up_msg = win32con.WM_MBUTTONUP
            mk = win32con.MK_MBUTTON
        else:
            down_msg = win32con.WM_LBUTTONDOWN
            up_msg = win32con.WM_LBUTTONUP
            mk = win32con.MK_LBUTTON

        start_lp = win32api.MAKELONG(int(start_lx), int(start_ly))
        steps = max(3, min(20, int(max(0, int(drag_ms)) / 60) + 3))
        delay = max(0.0, max(0, int(drag_ms)) / 1000.0 / steps)

        compatible = self.background_mouse_compatibility
        send = self._send_background_mouse_message if compatible else win32gui.SendMessage
        send(click_hwnd, win32con.WM_MOUSEMOVE, 0, start_lp)
        if compatible:
            self._wait_background_mouse(0.03)
        release_lp = start_lp
        try:
            send(click_hwnd, down_msg, mk, start_lp)
            if compatible:
                self._wait_background_mouse(0.05)
            for i in range(1, steps + 1):
                ratio = i / float(steps)
                mx = int(start_lx + (end_lx - start_lx) * ratio)
                my = int(start_ly + (end_ly - start_ly) * ratio)
                release_lp = win32api.MAKELONG(mx, my)
                send(click_hwnd, win32con.WM_MOUSEMOVE, mk, release_lp)
                if compatible:
                    self._wait_background_mouse(max(0.016, delay))
                elif delay > 0:
                    time.sleep(delay)
        finally:
            send(click_hwnd, up_msg, 0, release_lp)

    def _execute_key_action(self, action: ClickAction, target_hwnd: Optional[int] = None) -> bool:
        """Execute keyboard action types: key_press, hotkey, key_hold."""
        if self.unity_virtual_mouse:
            try:
                if not target_hwnd:
                    raise UnityBridgeError("Unity virtual keyboard requires a game window")
                if self._unity_bridge is None:
                    self._unity_bridge = UnityBridge(target_hwnd, cancelled=lambda: not self.is_running or self.is_paused,
                        profile_id=self.unity_profile_id, allow_experimental=self.allow_experimental_unity_profiles,
                        profile_store_path=self.unity_profile_store_path)
                elif self._unity_bridge.hwnd != int(target_hwnd):
                    raise UnityBridgeError("The target changed; stop and start again")
                self._unity_bridge.key_action(str(action.data.get('action_mode', '')).lower(),
                    str(action.data.get('key_name', '')).lower(), action.data.get('hotkey_keys') or [],
                    int(action.data.get('hold_ms', 1000) or 1000))
                AppLogger.debug(f"Unity virtual keyboard consumed: {self._unity_bridge.diagnostics()}")
                return True
            except UnityBridgeCancelled:
                raise _BackgroundInputInterrupted()
            except Exception as exc:
                self._terminal_error = f"Unity virtual keyboard error: {exc}"
                AppLogger.error(self._terminal_error)
                self.is_running = False
                raise
        mode = str(action.data.get('action_mode', '')).lower()
        key_name = str(action.data.get('key_name', '')).lower()
        hotkey_keys = action.data.get('hotkey_keys') or []
        hold_ms = int(action.data.get('hold_ms', 1000) or 1000)
        
        # Keyboard actions are generally focus-based. Bring target to foreground first.
        if target_hwnd:
            try:
                win32gui.SetForegroundWindow(int(target_hwnd))
                time.sleep(EXECUTION_WAIT_SLEEP_TIME)
            except Exception:
                pass
        
        if mode == "key_press" and key_name:
            pyautogui.press(key_name)
            self._notify_status(f"Key press: {key_name}")
            return True
        elif mode == "key_hold" and key_name:
            # Many applications (e.g. Excel) do not auto-repeat reliably with synthetic keyDown.
            # Emulate hold by repeatedly pressing key during hold duration.
            duration = max(0, hold_ms) / 1000.0
            if duration <= 0:
                pyautogui.press(key_name)
            else:
                repeat_interval = 0.06  # ~16 presses/sec feels like normal key repeat
                end_at = time.time() + duration
                while time.time() < end_at and self.is_running:
                    pyautogui.press(key_name)
                    time.sleep(repeat_interval)
            self._notify_status(f"Key hold (repeat): {key_name} ({hold_ms}ms)")
            return True
        elif mode == "key_hold_true" and key_name:
            pyautogui.keyDown(key_name)
            time.sleep(max(0, hold_ms) / 1000.0)
            pyautogui.keyUp(key_name)
            self._notify_status(f"Key hold (true): {key_name} ({hold_ms}ms)")
            return True
        elif mode == "hotkey" and hotkey_keys:
            pyautogui.hotkey(*[str(k).lower() for k in hotkey_keys])
            self._notify_status(f"Hotkey: {'+'.join(str(k) for k in hotkey_keys)}")
            return True
        return False

    def _vk_from_key(self, key_name: str) -> Optional[int]:
        """Convert key name to virtual key code."""
        key = str(key_name).lower()
        vk_map = {
            "ctrl": win32con.VK_CONTROL,
            "shift": win32con.VK_SHIFT,
            "alt": win32con.VK_MENU,
            "win": win32con.VK_LWIN,
            "enter": win32con.VK_RETURN,
            "tab": win32con.VK_TAB,
            "esc": win32con.VK_ESCAPE,
            "space": win32con.VK_SPACE,
            "up": win32con.VK_UP,
            "down": win32con.VK_DOWN,
            "left": win32con.VK_LEFT,
            "right": win32con.VK_RIGHT,
            "home": win32con.VK_HOME,
            "end": win32con.VK_END,
            "pageup": win32con.VK_PRIOR,
            "pagedown": win32con.VK_NEXT,
            "delete": win32con.VK_DELETE,
            "backspace": win32con.VK_BACK,
            "insert": win32con.VK_INSERT,
        }
        if key in vk_map:
            return vk_map[key]
        if key.startswith("f") and key[1:].isdigit():
            n = int(key[1:])
            if 1 <= n <= 24:
                return win32con.VK_F1 + (n - 1)
        if len(key) == 1:
            ch = key.upper()
            if "A" <= ch <= "Z" or "0" <= ch <= "9":
                return ord(ch)
        return None

    def _target_key_down(self, hwnd: int, key_name: str) -> None:
        vk = self._vk_from_key(key_name)
        if vk is None:
            return
        win32gui.PostMessage(hwnd, win32con.WM_KEYDOWN, vk, 0)

    def _target_key_up(self, hwnd: int, key_name: str) -> None:
        vk = self._vk_from_key(key_name)
        if vk is None:
            return
        win32gui.PostMessage(hwnd, win32con.WM_KEYUP, vk, 0)

    def _target_key_tap(self, hwnd: int, key_name: str) -> None:
        self._target_key_down(hwnd, key_name)
        self._target_key_up(hwnd, key_name)

    def _target_hotkey(self, hwnd: int, keys: list) -> None:
        """Execute hotkey combination on target window."""
        if not keys:
            return
        if len(keys) == 1:
            self._target_key_tap(hwnd, keys[0])
            return
        modifiers = keys[:-1]
        main_key = keys[-1]
        for k in modifiers:
            self._target_key_down(hwnd, k)
        self._target_key_tap(hwnd, main_key)
        for k in reversed(modifiers):
            self._target_key_up(hwnd, k)
    
    def _resolve_click_target(self, hwnd: int, client_x: int, client_y: int) -> Tuple[int, int, int]:
        """
        Resolve deepest child window at a client point.
        Returns (target_hwnd, local_x, local_y) where local coords are for target_hwnd.
        """
        try:
            screen_x, screen_y = win32gui.ClientToScreen(hwnd, (client_x, client_y))
            current = hwnd
            local_x, local_y = client_x, client_y
            
            # Walk down child hierarchy at click point.
            for _ in range(10):
                child = win32gui.ChildWindowFromPointEx(
                    current,
                    (int(local_x), int(local_y)),
                    win32con.CWP_SKIPDISABLED | win32con.CWP_SKIPINVISIBLE
                )
                if not child or child == current:
                    break
                current = child
                local_x, local_y = win32gui.ScreenToClient(current, (int(screen_x), int(screen_y)))
            
            return current, int(local_x), int(local_y)
        except Exception:
            return hwnd, int(client_x), int(client_y)
    
    def _stop_due_to_target_error(self, error: str, target_title: str = "") -> None:
        """Stop execution when target window is not usable."""
        label = f" [{target_title}]" if target_title else ""
        self.is_running = False
        self._notify_status(f"Stopped: {error}{label}")
    
    def pause(self) -> None:
        """Pause execution"""
        self.is_paused = True
        self._invalidate_direct_match()
        if self._unity_bridge:
            self._unity_bridge.release()
        self._notify_status("Paused")
    
    def resume(self) -> None:
        """Resume execution"""
        self.is_paused = False
        self._notify_status("Resumed")
    
    def stop(self) -> None:
        """Stop execution"""
        self.is_running = False
        self._direct_stop.set()
        self._invalidate_direct_match()
        self.is_paused = False
        if self._unity_bridge:
            self._unity_bridge.release()
        self._next_action_index = 0
        self._cycle_executed_by_index.clear()
        if self._execution_thread:
            self._execution_thread.join(timeout=ACTION_EXECUTION_THREAD_TIMEOUT)
        if self._recognition_thread:
            self._recognition_thread.join(timeout=ACTION_EXECUTION_THREAD_TIMEOUT)
        if self._direct_thread:
            self._direct_thread.join(timeout=ACTION_EXECUTION_THREAD_TIMEOUT)
        if self._unity_bridge and not (self._execution_thread and self._execution_thread.is_alive()):
            self._unity_bridge.close()
            self._unity_bridge = None
        self._notify_status("Stopped")
