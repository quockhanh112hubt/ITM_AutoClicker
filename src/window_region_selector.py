"""
Window-based Region Selector - Select regions within a specific window
"""
import win32gui
import win32con
from typing import Callable, Optional
from PyQt6.QtWidgets import QWidget
from PyQt6.QtCore import Qt, QRect, QPoint, pyqtSignal
from PyQt6.QtGui import QCursor, QGuiApplication, QPainter, QPen, QColor, QBrush, QFont
from src.logger import AppLogger


class WindowRegionSelector(QWidget):
    """Overlay to select regions within a specific window"""
    
    region_selected = pyqtSignal(int, int, int, int)  # x1, y1, x2, y2
    
    def __init__(self, window_hwnd: int | None, on_region_selected: Callable = None):
        super().__init__()
        
        self.window_hwnd = window_hwnd
        self.on_region_selected = on_region_selected
        
        # Get window position and size - use screen coordinates
        if window_hwnd is None:
            import win32api
            window_x1 = int(win32api.GetSystemMetrics(win32con.SM_XVIRTUALSCREEN))
            window_y1 = int(win32api.GetSystemMetrics(win32con.SM_YVIRTUALSCREEN))
            window_x2 = window_x1 + int(win32api.GetSystemMetrics(win32con.SM_CXVIRTUALSCREEN))
            window_y2 = window_y1 + int(win32api.GetSystemMetrics(win32con.SM_CYVIRTUALSCREEN))
        else:
            rect = win32gui.GetWindowRect(window_hwnd)
            window_x1, window_y1, window_x2, window_y2 = rect
        
        AppLogger.debug(f"Window hwnd={window_hwnd}")
        AppLogger.debug(f"Window rect from GetWindowRect: ({window_x1}, {window_y1}, {window_x2}, {window_y2})")
        
        # Store original window rect (with negative coords if any)
        # These will be used for capture coordinates
        self.window_x1_orig = window_x1
        self.window_y1_orig = window_y1
        self.window_x2_orig = window_x2
        self.window_y2_orig = window_y2
        
        # Calculate size (always positive)
        window_width = window_x2 - window_x1
        window_height = window_y2 - window_y1
        
        # Keep true top-left (can be negative on multi-monitor / DPI setups).
        # Clamping here causes coordinate drift between drawn overlay and captured region.
        self.window_x1 = window_x1
        self.window_y1 = window_y1

        # Size stays the same.
        self.window_width = window_width
        self.window_height = window_height
        
        AppLogger.debug(f"Window size: {self.window_width}x{self.window_height}")
        AppLogger.debug(f"Widget position: ({self.window_x1}, {self.window_y1})")
        
        # Selection state
        self.start_pos: Optional[QPoint] = None
        self.end_pos: Optional[QPoint] = None
        self.is_selecting = False
        
        # Setup widget to overlay on window
        self.setGeometry(
            self.window_x1,
            self.window_y1,
            self.window_width,
            self.window_height
        )
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.WindowStaysOnTopHint |
            Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        
        # Styling - completely transparent background
        self.setStyleSheet("background-color: rgba(0, 0, 0, 0);")
        
        # Enable mouse tracking to capture all mouse events
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        
        self.raise_()
        self.activateWindow()
    
    def mousePressEvent(self, event):
        """Handle mouse press"""
        if event.button() == Qt.MouseButton.LeftButton:
            self.is_selecting = True
            self.start_pos = event.pos()
            self.end_pos = event.pos()
            self.update()
    
    def mouseMoveEvent(self, event):
        """Handle mouse move"""
        if self.is_selecting:
            self.end_pos = event.pos()
            self.update()
    
    def mouseReleaseEvent(self, event):
        """Handle mouse release"""
        if event.button() == Qt.MouseButton.LeftButton and self.is_selecting:
            self.is_selecting = False
            self.end_pos = event.pos()
            self.on_selection_complete()
    
    def keyPressEvent(self, event):
        """Handle key press"""
        if event.key() == Qt.Key.Key_Escape:
            self.close()
    
    def paintEvent(self, event):
        """Draw selection rectangle"""
        painter = QPainter(self)
        
        # Enable anti-aliasing for smoother graphics
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        
        # Draw semi-transparent background to indicate selectable area
        # Use very light overlay so we can see the window underneath
        overlay_color = QColor(0, 0, 0, 15)  # Very light, nearly invisible
        painter.fillRect(self.rect(), overlay_color)
        
        if self.start_pos and self.end_pos and self.is_selecting:
            # Draw selection rectangle
            x1 = min(self.start_pos.x(), self.end_pos.x())
            y1 = min(self.start_pos.y(), self.end_pos.y())
            x2 = max(self.start_pos.x(), self.end_pos.x())
            y2 = max(self.start_pos.y(), self.end_pos.y())
            
            width = x2 - x1
            height = y2 - y1
            
            # Draw selection box with bright green outline
            rect = QRect(x1, y1, width, height)
            
            # Draw outer green border
            pen = QPen(QColor(0, 255, 0), 4)
            pen.setCapStyle(Qt.PenCapStyle.SquareCap)
            pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            painter.setPen(pen)
            painter.drawRect(rect)
            
            # Draw inner white border for better visibility
            pen_inner = QPen(QColor(255, 255, 255), 1)
            painter.setPen(pen_inner)
            painter.drawRect(rect.adjusted(2, 2, -2, -2))
            
            # Draw dimensions text with background
            if width > 0 and height > 0:
                text = f"{width} x {height}"
                font = QFont()
                font.setPointSize(14)
                font.setBold(True)
                painter.setFont(font)
                
                # Draw text background
                text_rect = painter.fontMetrics().boundingRect(text)
                text_x = x1 + 8
                text_y = y1 + 30
                text_rect.moveTo(text_x - 4, text_y - 18)
                text_rect.adjust(-4, -2, 4, 2)
                
                # Background for text
                painter.fillRect(text_rect, QColor(0, 255, 0, 200))
                
                # Draw text
                painter.setPen(QPen(QColor(0, 0, 0)))
                painter.drawText(text_x, text_y, text)
    
    def on_selection_complete(self):
        """Handle selection complete"""
        if self.start_pos and self.end_pos:
            x1 = min(self.start_pos.x(), self.end_pos.x())
            y1 = min(self.start_pos.y(), self.end_pos.y())
            x2 = max(self.start_pos.x(), self.end_pos.x())
            y2 = max(self.start_pos.y(), self.end_pos.y())
            
            # Convert to global coordinates using actual overlay origin.
            # This keeps selection and capture aligned even when window has negative coords.
            global_x1 = self.window_x1 + x1
            global_y1 = self.window_y1 + y1
            global_x2 = self.window_x1 + x2
            global_y2 = self.window_y1 + y2
            
            AppLogger.debug(f"Window rect (original): ({self.window_x1_orig}, {self.window_y1_orig}, {self.window_x2_orig}, {self.window_y2_orig})")
            AppLogger.debug(f"Selection local: ({x1}, {y1}, {x2}, {y2})")
            AppLogger.debug(f"Selection global: ({global_x1}, {global_y1}, {global_x2}, {global_y2})")
            
            # Close overlay IMMEDIATELY to allow capture
            self.close()
            
            # Now call the callback AFTER closing the overlay
            self.region_selected.emit(global_x1, global_y1, global_x2, global_y2)
            
            if self.on_region_selected:
                self.on_region_selected(global_x1, global_y1, global_x2, global_y2)


class ClickPositionOverlay(WindowRegionSelector):
    """Intercept a fresh left or right click before it reaches the target."""
    position_selected = pyqtSignal(int, int, bool)
    drop_selected = pyqtSignal(int, int)
    selection_cancelled = pyqtSignal()

    def __init__(self, window_hwnd):
        super().__init__(window_hwnd)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._pressed_button = Qt.MouseButton.NoButton
        self._last_click_point = None
        self._drag_anchor = None
        self._drop_pointer = None

    def begin_drag(self, screen_start=None):
        if screen_start is None:
            self._drag_anchor = self._last_click_point
        elif QGuiApplication.platformName() == "windows":
            x, y = win32gui.ScreenToClient(int(self.winId()), screen_start)
            scale = self.devicePixelRatioF()
            self._drag_anchor = QPoint(round(x / scale), round(y / scale))
        else:
            self._drag_anchor = self.mapFromGlobal(QPoint(*screen_start))
        self._drop_pointer = self.mapFromGlobal(QCursor.pos())
        self.update()

    def mouseMoveEvent(self, event):
        if self._drag_anchor is not None:
            self._drop_pointer = self.mapFromGlobal(event.globalPosition().toPoint())
            self.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.selection_cancelled.emit()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._drag_anchor is None or self._drop_pointer is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#08263c"), 5))
        painter.drawLine(self._drag_anchor, self._drop_pointer)
        painter.setPen(QPen(QColor("#71dcff"), 2))
        painter.drawLine(self._drag_anchor, self._drop_pointer)
        for point, label, dx in ((self._drag_anchor, "Drag", -58), (self._drop_pointer, "Drop", 10)):
            painter.setPen(QPen(QColor("#08263c"), 2))
            painter.setBrush(QColor("#71dcff"))
            painter.drawEllipse(point, 5, 5)
            x = max(0, min(self.width() - 48, point.x() + dx))
            y = max(0, min(self.height() - 22, point.y() - 26))
            tag = QRect(x, y, 48, 22)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#08263c"))
            painter.drawRoundedRect(tag, 4, 4)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(tag, Qt.AlignmentFlag.AlignCenter, label)
        painter.end()

    def showEvent(self, event):
        super().showEvent(event)
        self._pressed_button = Qt.MouseButton.NoButton
        if QGuiApplication.platformName() == "windows":
            # The Win32 client coordinates used to record actions are physical pixels.
            win32gui.SetWindowPos(
                int(self.winId()), win32con.HWND_TOPMOST,
                self.window_x1, self.window_y1, self.window_width, self.window_height,
                win32con.SWP_NOACTIVATE,
            )

    def mousePressEvent(self, event):
        self._pressed_button = event.button()
        event.accept()

    def mouseReleaseEvent(self, event):
        button = event.button()
        pressed = self._pressed_button
        self._pressed_button = Qt.MouseButton.NoButton
        event.accept()
        if button != pressed or button not in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            return
        global_point = event.globalPosition().toPoint()
        point = self.mapFromGlobal(global_point)
        if not self.rect().contains(point):
            return
        if QGuiApplication.platformName() == "windows":
            x, y = win32gui.GetCursorPos()
        else:
            x, y = global_point.x(), global_point.y()
        if self._drag_anchor is not None:
            if button == Qt.MouseButton.LeftButton:
                self.drop_selected.emit(x, y)
        else:
            self._last_click_point = point
            self.position_selected.emit(x, y, button == Qt.MouseButton.RightButton)
