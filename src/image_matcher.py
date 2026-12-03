"""
Image matching and clicking functionality
"""
import cv2
import numpy as np
from PIL import ImageGrab
from typing import Optional, Tuple
import pyautogui
import ctypes
import os
import win32gui
import win32ui
import win32con
import win32api
from functools import lru_cache
from src.logger import AppLogger
from src.constants import UNIFORM_COLOR_THRESHOLD, MIN_REGION_SIZE, IMAGE_CONFIDENCE_MIN, IMAGE_CONFIDENCE_MAX


@lru_cache(maxsize=96)
def _load_template(path, modified_at, size):
    """Reuse decoded images until the underlying file changes."""
    with open(path, 'rb') as source:
        encoded = np.frombuffer(source.read(), dtype=np.uint8)
    return cv2.imdecode(encoded, cv2.IMREAD_COLOR) if encoded.size else None


class ImageMatcher:
    """Handle image template matching and clicking"""
    
    def __init__(self, confidence: float = 0.8) -> None:
        """
        Initialize image matcher
        
        Args:
            confidence: Confidence threshold for template matching (0-1)
        """
        self.confidence = confidence

    def capture_match_frame(self, hwnd=None):
        """Capture once and reuse the frame for multiple templates."""
        if hwnd is not None:
            return self._capture_window_image(hwnd)
        left = win32api.GetSystemMetrics(win32con.SM_XVIRTUALSCREEN)
        top = win32api.GetSystemMetrics(win32con.SM_YVIRTUALSCREEN)
        frame = cv2.cvtColor(np.asarray(ImageGrab.grab(all_screens=True)), cv2.COLOR_RGB2BGR)
        height, width = frame.shape[:2]
        return frame, (left, top, left + width, top + height)

    def match_in_frame(self, template_path, captured, *, search_centers=()):
        rect = self.match_rect_in_frame(template_path, captured, search_centers=search_centers)
        if rect is None:
            return None
        x1, y1, x2, y2 = rect
        return (x1 + x2) // 2, (y1 + y2) // 2

    def match_rect_in_frame(self, template_path, captured, *, search_centers=()):
        """Try neighborhoods in screen coordinates before searching the full frame."""
        if captured is None:
            return None
        try:
            path = os.path.abspath(template_path)
            stat = os.stat(path)
            template = _load_template(path, stat.st_mtime_ns, stat.st_size)
        except (OSError, TypeError, ValueError, cv2.error):
            return None
        if template is None:
            return None
        frame, (left, top, _, _) = captured
        height, width = template.shape[:2]
        frame_height, frame_width = frame.shape[:2]
        if height > frame_height or width > frame_width:
            return None

        def match_region(x1, y1, x2, y2):
            result = cv2.matchTemplate(frame[y1:y2, x1:x2], template, cv2.TM_CCOEFF_NORMED)
            _, score, _, (x, y) = cv2.minMaxLoc(result)
            if score >= self.confidence:
                screen_x, screen_y = left + x1 + x, top + y1 + y
                return screen_x, screen_y, screen_x + width, screen_y + height
            return None

        full = (0, 0, frame_width, frame_height)
        tried = set()
        margin = 64
        for center_x, center_y in search_centers:
            x = center_x - left - width // 2
            y = center_y - top - height // 2
            rect = (max(0, x - margin), max(0, y - margin),
                    min(frame_width, x + width + margin), min(frame_height, y + height + margin))
            x1, y1, x2, y2 = rect
            if rect == full or rect in tried or x2 - x1 < width or y2 - y1 < height:
                continue
            tried.add(rect)
            match = match_region(*rect)
            if match is not None:
                return match
        return match_region(*full)
    
    def find_image(self, template_path: str) -> Optional[Tuple[int, int]]:
        """
        Find image on screen
        
        Args:
            template_path: Path to template image
            
        Returns:
            Tuple of (x, y) if found, None otherwise
            
        Raises:
            ValueError: If template_path is None or empty
            FileNotFoundError: If template file doesn't exist
        """
        if not template_path:
            raise ValueError("template_path cannot be None or empty")
        if not isinstance(template_path, str):
            raise ValueError(f"template_path must be a string, got {type(template_path).__name__}")
        if not os.path.exists(template_path):
            raise FileNotFoundError(f"Template file not found: {template_path}")
        
        try:
            return self.match_in_frame(template_path, self.capture_match_frame())
        except Exception as e:
            AppLogger.error(f"Error finding image: {e}")
            return None
    
    def _capture_window_image(self, hwnd: int) -> Optional[Tuple[np.ndarray, Tuple[int, int, int, int]]]:
        """
        Capture full window image using PrintWindow.
        
        Returns:
            (image_bgr, window_rect) or None
        """
        try:
            if not win32gui.IsWindow(hwnd):
                return None
            
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            width = right - left
            height = bottom - top
            if width <= 0 or height <= 0:
                return None
            
            hwnd_dc = win32gui.GetWindowDC(hwnd)
            mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
            mem_dc = mfc_dc.CreateCompatibleDC()
            bitmap = win32ui.CreateBitmap()
            bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
            mem_dc.SelectObject(bitmap)
            
            # PW_RENDERFULLCONTENT (0x00000002) improves capture for some apps.
            result = ctypes.windll.user32.PrintWindow(hwnd, mem_dc.GetSafeHdc(), 0x00000002)
            
            bmp_info = bitmap.GetInfo()
            bmp_bytes = bitmap.GetBitmapBits(True)
            img = np.frombuffer(bmp_bytes, dtype=np.uint8)
            img = img.reshape((bmp_info["bmHeight"], bmp_info["bmWidth"], 4))
            image_bgr = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
            
            # Cleanup GDI resources.
            win32gui.DeleteObject(bitmap.GetHandle())
            mem_dc.DeleteDC()
            mfc_dc.DeleteDC()
            win32gui.ReleaseDC(hwnd, hwnd_dc)
            
            if result != 1:
                return None
            
            return image_bgr, (left, top, right, bottom)
        except Exception as e:
            AppLogger.error(f"Error capturing window: {e}")
            return None
    
    def find_image_in_window(self, template_path: str, hwnd: int) -> Optional[Tuple[int, int]]:
        """
        Find image inside a specific window.
        
        Args:
            template_path: Path to template image
            hwnd: Window handle
        
        Returns:
            Screen coordinates (x, y) of matched center if found.
            
        Raises:
            ValueError: If template_path is None or hwnd is invalid
            FileNotFoundError: If template file doesn't exist
        """
        if not template_path:
            raise ValueError("template_path cannot be None or empty")
        if not isinstance(template_path, str):
            raise ValueError(f"template_path must be a string, got {type(template_path).__name__}")
        if not os.path.exists(template_path):
            raise FileNotFoundError(f"Template file not found: {template_path}")
        if not isinstance(hwnd, int):
            raise ValueError(f"hwnd must be an integer, got {type(hwnd).__name__}")
        if hwnd <= 0:
            raise ValueError(f"hwnd must be positive, got {hwnd}")
        
        try:
            return self.match_in_frame(template_path, self.capture_match_frame(hwnd))
        except Exception as e:
            AppLogger.error(f"Error finding image in window: {e}")
            return None
    
    def click_on_image(self, template_path: str, click_offset: Tuple[int, int] = (0, 0)) -> bool:
        """
        Find and click on image
        
        Args:
            template_path: Path to template image
            click_offset: Offset from center (dx, dy)
            
        Returns:
            True if clicked successfully, False otherwise
        """
        pos = self.find_image(template_path)
        if pos:
            x, y = pos
            x += click_offset[0]
            y += click_offset[1]
            pyautogui.click(x, y)
            return True
        return False
    
    @staticmethod
    def capture_region(x1: int, y1: int, x2: int, y2: int, save_path: str, hwnd=None) -> bool:
        """
        Save a region from the same capture source used at match time.
        
        Args:
            x1, y1: Top-left coordinates
            x2, y2: Bottom-right coordinates
            save_path: Path to save the captured image
            hwnd: Target window, or None for the full desktop
            
        Returns:
            True if capture successful, False otherwise
        """
        try:
            # Normalize coordinates
            left = min(x1, x2)
            top = min(y1, y2)
            right = max(x1, x2)
            bottom = max(y1, y2)
            
            captured = ImageMatcher().capture_match_frame(hwnd)
            if captured is None:
                AppLogger.error(f"Could not capture image template from target {hwnd}")
                return False
            frame, (origin_x, origin_y, frame_right, frame_bottom) = captured
            left = max(origin_x, left)
            top = max(origin_y, top)
            right = min(frame_right, right)
            bottom = min(frame_bottom, bottom)
            
            width = right - left
            height = bottom - top
            
            # Validate size
            if width <= MIN_REGION_SIZE or height <= MIN_REGION_SIZE:
                AppLogger.error(f"Invalid region size: {width}x{height}")
                return False
            
            arr = frame[top - origin_y:bottom - origin_y, left - origin_x:right - origin_x]
            if np.std(arr) < UNIFORM_COLOR_THRESHOLD:  # Too uniform = likely error
                AppLogger.warning(f"Captured image looks invalid (uniform color)")
            
            # Ensure save directory exists
            os.makedirs(os.path.dirname(os.path.abspath(save_path)), exist_ok=True)
            # Encode first so Unicode paths work on Windows as well.
            ok, encoded = cv2.imencode('.png', arr)
            if not ok:
                return False
            with open(save_path, 'wb') as output:
                output.write(encoded.tobytes())
            AppLogger.info(f"Saved image to: {save_path} (size: {width}x{height})")
            return True
            
        except Exception as e:
            AppLogger.error(f"Capture failed: {e}")
            return False
