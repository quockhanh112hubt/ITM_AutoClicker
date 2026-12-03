"""
Keyboard listener for global hotkeys
Monitors Page Up, ESC, and END keys without blocking mouse
"""
from pynput import keyboard
from typing import Callable, Optional
import threading
from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot, Qt


class KeyboardListener(QObject):
    """Global keyboard listener for hotkeys"""
    _hotkey_signal = pyqtSignal(str)

    def __init__(self, extra_bindings=None):
        super().__init__()
        self.listener: Optional[keyboard.Listener] = None
        self.key_bindings = {key: key for key in ('page_up', 'page_down', 'esc', 'home', 'end', 'f10', 'f9')}
        self.key_bindings.update(extra_bindings or {})
        self.callbacks = {key: [] for key in self.key_bindings}
        self._lock = threading.Lock()
        self._pressed_keys = set()
        self._toggle_keys = {'f10', *(extra_bindings or {})}
        self._hotkey_signal.connect(self._run_callbacks, Qt.ConnectionType.QueuedConnection)

    def on_press(self, key):
        """Queue the bound callback on the Qt thread."""
        pressed = self._normalize_pressed_key(key)
        if not pressed:
            return
        with self._lock:
            for logical, physical in self.key_bindings.items():
                if pressed != physical or not self.callbacks[logical]:
                    continue
                if logical in self._toggle_keys:
                    if pressed in self._pressed_keys:
                        return
                    self._pressed_keys.add(pressed)
                self._hotkey_signal.emit(logical)
                return

    def on_release(self, key):
        with self._lock:
            self._pressed_keys.discard(self._normalize_pressed_key(key))

    def _normalize_pressed_key(self, key) -> str:
        """Normalize pressed key from pynput to internal key token."""
        # Special keys
        name = getattr(key, "name", None)
        if isinstance(name, str) and name:
            return name.lower()
        # Character keys
        ch = getattr(key, "char", None)
        if isinstance(ch, str) and ch:
            return ch.lower()
        return ""

    def _normalize_key_name(self, key_name: str) -> str:
        """Normalize user key input to internal token format."""
        value = str(key_name or "").strip().lower()
        value = value.replace(" ", "_").replace("-", "_")
        return value

    def set_binding(self, callback_key: str, key_name: str) -> bool:
        """
        Set a physical key binding for a logical callback key.
        Returns True when applied, False when invalid.
        """
        if callback_key not in self.key_bindings:
            return False
        value = self._normalize_key_name(key_name)
        if not value:
            return False
        if len(value) == 1:
            with self._lock:
                self.key_bindings[callback_key] = value
            return True
        if hasattr(keyboard.Key, value):
            with self._lock:
                self.key_bindings[callback_key] = value
            return True
        return False

    def get_binding(self, callback_key: str) -> str:
        """Get current physical key binding for callback key."""
        return str(self.key_bindings.get(callback_key, ""))
    
    @pyqtSlot(str)
    def _run_callbacks(self, key: str):
        with self._lock:
            callbacks = list(self.callbacks.get(key, []))
        for callback in callbacks:
            callback()
    
    def register_callback(self, key: str, callback: Callable):
        """Register a callback for a specific key"""
        if key in self.callbacks:
            with self._lock:
                if callback not in self.callbacks[key]:
                    self.callbacks[key].append(callback)
    
    def unregister_callback(self, key: str, callback: Callable):
        """Unregister a callback"""
        if key in self.callbacks:
            with self._lock:
                if callback in self.callbacks[key]:
                    self.callbacks[key].remove(callback)
    
    def start(self):
        """Start listening to keyboard events"""
        if self.listener is None:
            self.listener = keyboard.Listener(on_press=self.on_press, on_release=self.on_release)
            self.listener.start()
    
    def stop(self):
        """Stop listening to keyboard events"""
        if self.listener is not None:
            self.listener.stop()
            try:
                self.listener.join(1.0)
            except Exception:
                pass
            self.listener = None
            with self._lock:
                self._pressed_keys.clear()
    
    def is_running(self) -> bool:
        """Check if listener is running"""
        return self.listener is not None and self.listener.is_alive()
