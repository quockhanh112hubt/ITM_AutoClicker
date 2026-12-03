"""
Image Recording Manager - Handles the complete flow of image-based click recording
"""
from typing import Callable, List, Tuple, Optional
import os
import time
import re
from PyQt6.QtWidgets import QMessageBox
from src.keyboard_listener import KeyboardListener
from src.image_matcher import ImageMatcher
from src.window_picker import WindowPickerDialog, Window
from src.window_region_selector import WindowRegionSelector
from src.image_dialogs import ImageConfirmationDialog, ClickPositionDialog
from src.action_options import choose_advanced_action
from pynput import mouse
from PIL import Image
import win32gui
from src.logger import AppLogger


class ImageRecordingManager:
    """Manages the complete image recording workflow"""
    
    def __init__(
        self,
        on_complete: Callable = None,
        on_cancel: Callable = None,
        on_image_recorded: Callable = None,
        key_bindings: Optional[dict] = None,
        parent=None
    ):
        """
        Initialize image recording manager
        
        Args:
            on_complete: Callback when recording is complete
            on_cancel: Callback when recording is cancelled
            parent: Parent widget for dialogs
        """
        self.on_complete = on_complete
        self.on_cancel = on_cancel
        self.on_image_recorded = on_image_recorded
        self.parent = parent
        
        self.recorded_images: List[dict] = []
        self.is_recording = False
        self.current_image_num = 0
        
        self.keyboard_listener = KeyboardListener()
        self.region_selector: Optional[WindowRegionSelector] = None
        self.image_dialogs = []
        self.target_window: Optional[Window] = None
        self.require_click_position = True
        self.single_capture = False
        self.key_bindings = key_bindings or {}
        self._waiting_for_click_position = False
        self._waiting_image_path = ""
        self._waiting_region: Optional[tuple[int, int, int, int]] = None
        
    def start(self, target_window: Optional[Window] = None, require_click_position: bool = True, *,
              single_capture: bool = False):
        """Start image recording process"""
        self.is_recording = True
        self.recorded_images.clear()
        self.current_image_num = self._get_last_image_index()
        self.target_window = target_window
        self.require_click_position = require_click_position
        self.single_capture = single_capture
        
        for logical_key, physical_key in self.key_bindings.items():
            self.keyboard_listener.set_binding(logical_key, physical_key)
        
        # Register keyboard callbacks
        self.keyboard_listener.register_callback('esc', self._on_esc)
        self.keyboard_listener.register_callback('page_up', self._on_page_up)
        self.keyboard_listener.register_callback('page_down', self._on_page_down)
        self.keyboard_listener.start()
        
        # Use pre-selected target if provided, otherwise ask user.
        if self.target_window:
            self._start_next_image()
        else:
            self._show_window_picker()
    
    def _get_last_image_index(self) -> int:
        """Get the highest existing image index in scripts/images."""
        images_dir = "scripts/images"
        if not os.path.isdir(images_dir):
            return 0
        
        max_index = 0
        pattern = re.compile(r"^image_(\d+)\.png$", re.IGNORECASE)
        for filename in os.listdir(images_dir):
            match = pattern.match(filename)
            if match:
                idx = int(match.group(1))
                if idx > max_index:
                    max_index = idx
        return max_index
    
    def _show_window_picker(self):
        """Show window picker dialog"""
        dialog = WindowPickerDialog(parent=self.parent)
        
        if dialog.exec():
            self.target_window = dialog.get_selected_window()
            if self.target_window:
                # Start recording in selected window
                self._start_next_image()
            else:
                # User didn't select a window
                self._finish_recording(cancelled=True)
        else:
            # User cancelled the window picker
            self._finish_recording(cancelled=True)
    
    def _start_next_image(self):
        """Start recording next image"""
        if not self.is_recording or not self.target_window:
            return
        
        self.current_image_num += 1
        self._show_region_selector()
    
    def _show_region_selector(self):
        """Show region selector within target window"""
        if not self.target_window:
            return
        
        self._close_region_selector()
        
        # Use Qt signal only to avoid duplicate callbacks.
        self.region_selector = WindowRegionSelector(self.target_window.hwnd)
        
        # Connect signal and show
        self.region_selector.region_selected.connect(self._on_region_selected)
        self.region_selector.show()

    def _close_region_selector(self):
        """Force-close active region overlay if it exists."""
        if self.region_selector is not None:
            try:
                self.region_selector.hide()
            except Exception:
                pass
            try:
                self.region_selector.close()
            except Exception:
                pass
            try:
                self.region_selector.deleteLater()
            except Exception:
                pass
            self.region_selector = None

    def _close_image_dialogs(self):
        """Close all open image-related dialogs."""
        for dialog in self.image_dialogs:
            try:
                dialog.hide()
            except Exception:
                pass
            try:
                dialog.close()
            except Exception:
                pass
            try:
                dialog.deleteLater()  # Schedule garbage collection
            except Exception:
                pass
        self.image_dialogs.clear()
    
    def _on_region_selected(self, x1: int, y1: int, x2: int, y2: int):
        """Handle region selected from overlay"""
        if not self.is_recording:
            return
        
        AppLogger.debug(f"Region selected: ({x1}, {y1}) to ({x2}, {y2})")
        
        # Create images directory
        images_dir = "scripts/images"
        os.makedirs(images_dir, exist_ok=True)
        
        # Save captured image
        image_path = os.path.join(images_dir, f"image_{self.current_image_num}.png")
        AppLogger.debug(f"Capturing region and saving to: {image_path}")
        hwnd = self.target_window.hwnd if self.target_window else None
        if not ImageMatcher.capture_region(x1, y1, x2, y2, image_path, hwnd=hwnd):
            QMessageBox.warning(self.parent, "Image capture failed",
                "Could not save a template from the target. Keep the target visible and select the region again.")
            if self.is_recording:
                self._show_region_selector()
            return
        
        if self.single_capture:
            if self._record_image_only(image_path, x1, y1, x2, y2):
                self.finish()
            else:
                QMessageBox.warning(self.parent, "Image recording failed", "Could not add the captured image to the script.")
                self._start_next_image()
        else:
            self._show_confirmation_dialog(image_path, x1, y1, x2, y2)
    
    def _record_image_only(self, image_path: str, x1: int, y1: int, x2: int, y2: int) -> bool:
        region_window_center = None
        if self.target_window and self.region_selector:
            region_window_center = (
                (x1 + x2) // 2 - self.region_selector.window_x1_orig,
                (y1 + y2) // 2 - self.region_selector.window_y1_orig,
            )
        recorded = {
            "image_path": image_path,
            "click_x": None,
            "click_y": None,
            "click_client_x": None,
            "click_client_y": None,
            "region_x1": x1,
            "region_y1": y1,
            "region_x2": x2,
            "region_y2": y2,
            "region_window_center": region_window_center,
            "action_mode": "mouse_click",
            "mouse_button": "left",
            "target_hwnd": int(self.target_window.hwnd) if self.target_window else None,
            "target_title": self.target_window.title if self.target_window else "",
        }
        if self.on_image_recorded:
            try:
                self.on_image_recorded(recorded, len(self.recorded_images) + 1)
            except Exception as exc:
                AppLogger.warning(f"on_image_recorded callback failed: {exc}")
                return False
        self.recorded_images.append(recorded)
        return True

    def _show_confirmation_dialog(self, image_path: str, x1: int, y1: int, x2: int, y2: int):
        """Show dialog to confirm captured image"""
        # Use non-modal dialog so keyboard listener remains active
        dialog = ImageConfirmationDialog(image_path, parent=self.parent)

        def on_confirmed():
            try:
                dialog.close()
            except:
                pass
            if self.require_click_position:
                # Proceed to ask for click position
                self._show_click_position_dialog(image_path, int(x1), int(y1), int(x2), int(y2))
            else:
                self._record_image_only(image_path, x1, y1, x2, y2)
                self._start_next_image()

        def on_rejected():
            try:
                dialog.close()
            except:
                pass
            # Delete the rejected image and retake
            try:
                os.remove(image_path)
            except:
                pass
            self._start_next_image()

        dialog.image_confirmed.connect(on_confirmed)
        dialog.image_rejected.connect(on_rejected)

        self.image_dialogs.append(dialog)
        dialog.show()
    
    def _show_click_position_dialog(self, image_path: str, x1: int, y1: int, x2: int, y2: int):
        """Show dialog asking user to set click position"""
        if not self.is_recording:
            return
        # Non-modal click-position dialog so global keyboard listener can work
        dialog = ClickPositionDialog(self.current_image_num, parent=self.parent)
        self.image_dialogs.append(dialog)

        # Store current image path and dialog
        self._waiting_for_click_position = True
        self._waiting_image_path = image_path
        self._waiting_region = (int(x1), int(y1), int(x2), int(y2))

        # If the dialog emits that recording was cancelled, handle it
        def on_cancelled():
            try:
                dialog.close()
            except:
                pass
            self._waiting_for_click_position = False
            self._waiting_region = None
            # remove the last image saved (if exists)
            try:
                os.remove(image_path)
            except:
                pass
            # Continue with next image capture
            self._start_next_image()

        dialog.recording_cancelled.connect(on_cancelled)

        dialog.show()
    
    def _on_page_up(self):
        """Handle PAGE UP key press"""
        self._record_waiting_click_position({"action_mode": "mouse_click", "mouse_button": "left"})
    
    def _on_page_down(self):
        """Handle PAGE DOWN key press for custom image-click action"""
        if not self.is_recording:
            return
        
        mouse_controller = mouse.Controller()
        start_x, start_y = mouse_controller.position
        
        action_data = self._choose_click_action(int(start_x), int(start_y))
        if not action_data:
            return
        self._record_waiting_click_position(action_data, start_x=int(start_x), start_y=int(start_y))
    
    def _choose_click_action(self, start_x: int | None = None, start_y: int | None = None):
        """Choose click action for current click-position recording."""
        return choose_advanced_action(self.parent, start_x, start_y)
    
    def _record_waiting_click_position(self, action_data: dict, start_x: int | None = None, start_y: int | None = None):
        """Record click position while waiting for click dialog."""
        if not self.is_recording:
            return
        
        # Get mouse position
        if start_x is None or start_y is None:
            mouse_controller = mouse.Controller()
            x, y = mouse_controller.position
        else:
            x, y = int(start_x), int(start_y)
        
        # If waiting for click position, record it
        if hasattr(self, '_waiting_for_click_position') and self._waiting_for_click_position:
            # Store the image with click position
            click_client_x = None
            click_client_y = None
            target_hwnd = None
            target_title = ""
            if self.target_window:
                target_hwnd = int(self.target_window.hwnd)
                target_title = self.target_window.title
                try:
                    click_client_x, click_client_y = win32gui.ScreenToClient(target_hwnd, (int(x), int(y)))
                except Exception:
                    click_client_x = None
                    click_client_y = None

            recorded = {
                "image_path": self._waiting_image_path,
                "click_x": int(x),
                "click_y": int(y),
                "click_client_x": click_client_x,
                "click_client_y": click_client_y,
                "region_x1": int(self._waiting_region[0]) if self._waiting_region else None,
                "region_y1": int(self._waiting_region[1]) if self._waiting_region else None,
                "region_x2": int(self._waiting_region[2]) if self._waiting_region else None,
                "region_y2": int(self._waiting_region[3]) if self._waiting_region else None,
                "action_mode": str(action_data.get("action_mode", "mouse_click")).lower(),
                "mouse_button": str(action_data.get("mouse_button", "left")).lower(),
                "scroll_clicks": action_data.get("scroll_clicks"),
                "hold_ms": action_data.get("hold_ms"),
                "drag_to_x": action_data.get("drag_to_x"),
                "drag_to_y": action_data.get("drag_to_y"),
                "drag_client_x": None,
                "drag_client_y": None,
                "drag_ms": action_data.get("drag_ms"),
                "key_name": action_data.get("key_name"),
                "hotkey_keys": action_data.get("hotkey_keys"),
                "target_hwnd": target_hwnd,
                "target_title": target_title
            }
            if (
                target_hwnd is not None
                and recorded.get("drag_to_x") is not None
                and recorded.get("drag_to_y") is not None
            ):
                try:
                    dcx, dcy = win32gui.ScreenToClient(
                        int(target_hwnd),
                        (int(recorded.get("drag_to_x")), int(recorded.get("drag_to_y")))
                    )
                    recorded["drag_client_x"] = int(dcx)
                    recorded["drag_client_y"] = int(dcy)
                except Exception:
                    pass
            self.recorded_images.append(recorded)
            
            self._waiting_for_click_position = False
            self._waiting_image_path = ""
            self._waiting_region = None
            current_count = len(self.recorded_images)
            
            # Update dialog if it exists
            if self.image_dialogs:
                last_dialog = self.image_dialogs[-1]
                if isinstance(last_dialog, ClickPositionDialog):
                    last_dialog.update_position(int(x), int(y), mouse_button=recorded.get("mouse_button", "left"))
                    last_dialog.close()
            
            # Immediately persist each captured item through callback.
            if self.on_image_recorded:
                try:
                    self.on_image_recorded(recorded, current_count)
                except Exception as e:
                    AppLogger.warning(f"on_image_recorded callback failed: {e}")
            
            # Continue recording loop until user presses ESC.
            self._start_next_image()

    def record_action_from_toolbar(self, action_data: dict, start_x: int | None = None, start_y: int | None = None):
        """Public helper: apply one advanced action while waiting for click position."""
        self._record_waiting_click_position(action_data, start_x=start_x, start_y=start_y)
    
    def _on_esc(self):
        """Handle ESC key press"""
        if self.is_recording:
            self._finish_recording()
    
    def _finish_recording(self, cancelled: bool = False):
        """Finish recording and clean up"""
        self.is_recording = False
        self._waiting_for_click_position = False
        self._waiting_image_path = ""
        self._waiting_region = None
        
        # Unregister callbacks
        self.keyboard_listener.unregister_callback('esc', self._on_esc)
        self.keyboard_listener.unregister_callback('page_up', self._on_page_up)
        self.keyboard_listener.unregister_callback('page_down', self._on_page_down)
        self.keyboard_listener.stop()
        
        # Close overlay + dialogs immediately
        self._close_region_selector()
        self._close_image_dialogs()
        
        # Call completion callback
        if self.on_complete:
            self.on_complete(self.recorded_images)
    
    def cancel(self):
        """Cancel recording"""
        self.is_recording = False
        self._waiting_for_click_position = False
        self._waiting_image_path = ""
        self._waiting_region = None
        
        # Cleanup
        self.keyboard_listener.unregister_callback('esc', self._on_esc)
        self.keyboard_listener.unregister_callback('page_up', self._on_page_up)
        self.keyboard_listener.unregister_callback('page_down', self._on_page_down)
        self.keyboard_listener.stop()
        
        self._close_region_selector()
        self._close_image_dialogs()
        
        # Call cancel callback
        if self.on_cancel:
            self.on_cancel()
    
    def finish(self):
        """Finish recording gracefully (ESC-like behavior)."""
        if self.is_recording:
            self._finish_recording(cancelled=False)
