"""Select an Excel worksheet range using two recorded screen points."""
import ctypes

import pythoncom
import win32gui
from win32com.client.dynamic import Dispatch


EXCEL_WINDOW_CLASSES = ("XLMAIN", "EXCEL7")
_OBJID_NATIVEOM = 0xFFFFFFF0
_IDISPATCH = (ctypes.c_ubyte * 16).from_buffer_copy(bytes(pythoncom.IID_IDispatch))


def _excel_window(pane):
    get_object = ctypes.WinDLL("oleacc").AccessibleObjectFromWindow
    get_object.argtypes = (ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                           ctypes.POINTER(ctypes.c_void_p))
    get_object.restype = ctypes.c_long
    pointer = ctypes.c_void_p()
    if get_object(pane, _OBJID_NATIVEOM, _IDISPATCH, ctypes.byref(pointer)) != 0 or not pointer.value:
        raise RuntimeError("Could not access the selected Excel window")

    try:
        return Dispatch(pythoncom.ObjectFromAddress(pointer.value, pythoncom.IID_IDispatch))
    finally:
        # ObjectFromAddress owns its own reference. Release the original IDispatch.
        vtable = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable[2])
        release(pointer)


def _worksheet_pane(hwnd, start, end):
    panes = []

    def collect(child, _):
        if win32gui.GetClassName(child) == "EXCEL7" and win32gui.IsWindowVisible(child):
            panes.append(child)
        return True

    collect(hwnd, None)
    win32gui.EnumChildWindows(hwnd, collect, None)
    for pane in panes:
        left, top, right, bottom = win32gui.GetWindowRect(pane)
        if all(left <= x < right and top <= y < bottom for x, y in (start, end)):
            return pane
    raise ValueError("Both drag points must be inside the same Excel worksheet")


def _select_range(pane, start, end, cancelled):
    window = _excel_window(pane)
    # Excel can have several workbook windows in one process. Range.Select applies
    # in the active workbook window, so require that it is the recorded Target.
    active_window = window.Application.ActiveWindow
    if active_window is None or (active_window.Hwnd, active_window.Index) != (window.Hwnd, window.Index):
        raise ValueError("Make the target workbook the active window within Excel and try again")
    first = window.RangeFromPoint(*start)
    last = window.RangeFromPoint(*end)
    if not all(cell is not None and hasattr(cell, "Row") and hasattr(cell, "Column") for cell in (first, last)):
        raise ValueError("Both drag points must be over worksheet cells")
    selection = window.ActiveSheet.Range(first, last)
    if cancelled():
        return False
    selection.Select()
    return True


def select_excel_range(hwnd, start, end, cancelled):
    """Convert target client points and select the bounding range without mouse input."""
    start_screen = win32gui.ClientToScreen(hwnd, start)
    end_screen = win32gui.ClientToScreen(hwnd, end)
    pane = _worksheet_pane(hwnd, start_screen, end_screen)
    pythoncom.CoInitialize()
    try:
        return _select_range(pane, start_screen, end_screen, cancelled)
    finally:
        pythoncom.CoUninitialize()
