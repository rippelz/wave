"""Lightweight Windows desktop shell for wave: Edge WebView2 (via pywebview) + pure Win32 tray."""
import ctypes
from ctypes import wintypes
import os
import sys
import threading
import time

# ---------------------------------------------------------------- Win32 helpers
_u32 = ctypes.WinDLL('user32', use_last_error=True)
_k32 = ctypes.WinDLL('kernel32', use_last_error=True)
_s32 = ctypes.WinDLL('shell32', use_last_error=True)
try:
    _dwm = ctypes.WinDLL('dwmapi', use_last_error=True)
except OSError:
    _dwm = None

WM_DESTROY = 0x0002
WM_SETICON = 0x0080
WM_NCCALCSIZE = 0x0083
WM_NCHITTEST = 0x0084
WM_NCLBUTTONDOWN = 0x00A1
WM_COMMAND = 0x0111
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_USER = 0x0400
WM_TRAY = WM_USER + 20

GWL_STYLE = -16
GWLP_WNDPROC = -4
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
WS_MINIMIZEBOX = 0x00020000
WS_MAXIMIZEBOX = 0x00010000
WS_SYSMENU = 0x00080000
HTCAPTION = 2
HTLEFT, HTRIGHT, HTTOP, HTTOPLEFT, HTTOPRIGHT, HTBOTTOM, HTBOTTOMLEFT, HTBOTTOMRIGHT = 10, 11, 12, 13, 14, 15, 16, 17
SM_SWAPBUTTON = 23
SM_CXSIZEFRAME, SM_CYSIZEFRAME, SM_CXPADDEDBORDER = 32, 33, 92
VK_LBUTTON, VK_RBUTTON = 0x01, 0x02
MONITOR_DEFAULTTONEAREST = 2

SW_RESTORE = 9
SW_MINIMIZE = 6
SW_MAXIMIZE = 3
HWND_TOPMOST = -1
HWND_NOTOPMOST = -2
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_ASYNCWINDOWPOS = 0x4000

ICON_SMALL, ICON_BIG = 0, 1
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 1, 2, 4
MF_STRING, MF_SEPARATOR = 0x0000, 0x0800
TPM_RIGHTBUTTON = 0x0002
TPM_NONOTIFY = 0x0080
TPM_RETURNCMD = 0x0100

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

_u32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_u32.DefWindowProcW.restype = LRESULT
_u32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_u32.CallWindowProcW.restype = LRESULT
_u32.ReleaseCapture.argtypes = []
_u32.ReleaseCapture.restype = wintypes.BOOL
_u32.IsZoomed.argtypes = [wintypes.HWND]
_u32.IsZoomed.restype = wintypes.BOOL
_u32.GetSystemMetrics.argtypes = [ctypes.c_int]
_u32.GetSystemMetrics.restype = ctypes.c_int
_u32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_u32.GetAsyncKeyState.restype = ctypes.c_short
_u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_u32.GetWindowRect.restype = wintypes.BOOL
_u32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
_u32.MonitorFromWindow.restype = wintypes.HMONITOR

if ctypes.sizeof(ctypes.c_void_p) == 8:
    _u32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    _u32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    _u32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    _u32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    _get_wlong = _u32.GetWindowLongPtrW
    _set_wlong = _u32.SetWindowLongPtrW
else:
    _u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    _u32.GetWindowLongW.restype = ctypes.c_long
    _u32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    _u32.SetWindowLongW.restype = ctypes.c_long
    _get_wlong = _u32.GetWindowLongW
    _set_wlong = _u32.SetWindowLongW

class _MARGINS(ctypes.Structure):
    _fields_ = [('cxLeftWidth', ctypes.c_int), ('cxRightWidth', ctypes.c_int), ('cyTopHeight', ctypes.c_int), ('cyBottomHeight', ctypes.c_int)]

class _MONITORINFO(ctypes.Structure):
    _fields_ = [('cbSize', wintypes.DWORD), ('rcMonitor', wintypes.RECT), ('rcWork', wintypes.RECT), ('dwFlags', wintypes.DWORD)]

class _NCCALCSIZE_PARAMS(ctypes.Structure):
    _fields_ = [('rgrc', wintypes.RECT * 3), ('lppos', ctypes.c_void_p)]

_u32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
_u32.GetMonitorInfoW.restype = wintypes.BOOL
_u32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT]
_u32.LoadImageW.restype = wintypes.HANDLE
_u32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_u32.SendMessageW.restype = LRESULT
_u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_u32.PostMessageW.restype = wintypes.BOOL
_u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
_u32.SetWindowPos.restype = wintypes.BOOL
_u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_u32.ShowWindow.restype = wintypes.BOOL
_u32.SetForegroundWindow.argtypes = [wintypes.HWND]
_u32.SetForegroundWindow.restype = wintypes.BOOL
_u32.IsIconic.argtypes = [wintypes.HWND]
_u32.IsIconic.restype = wintypes.BOOL
_u32.IsWindowVisible.argtypes = [wintypes.HWND]
_u32.IsWindowVisible.restype = wintypes.BOOL
try:
    _u32.GetDpiForWindow.argtypes = [wintypes.HWND]
    _u32.GetDpiForWindow.restype = wintypes.UINT
except AttributeError:
    pass
_u32.CreatePopupMenu.restype = wintypes.HMENU
_u32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.UINT, wintypes.LPCWSTR]
_u32.AppendMenuW.restype = wintypes.BOOL
_u32.DestroyMenu.argtypes = [wintypes.HMENU]
_u32.DestroyMenu.restype = wintypes.BOOL
_u32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND, ctypes.c_void_p]
_u32.TrackPopupMenu.restype = wintypes.BOOL
_u32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
_u32.GetCursorPos.restype = wintypes.BOOL
_u32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
_u32.CreateWindowExW.restype = wintypes.HWND
_u32.DestroyWindow.argtypes = [wintypes.HWND]
_u32.DestroyWindow.restype = wintypes.BOOL
_u32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
_u32.GetMessageW.restype = wintypes.BOOL
_u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
_u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
_u32.PostQuitMessage.argtypes = [ctypes.c_int]
_k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
_k32.GetModuleHandleW.restype = wintypes.HMODULE


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ('cbSize', wintypes.UINT), ('style', wintypes.UINT), ('lpfnWndProc', WNDPROC),
        ('cbClsExtra', ctypes.c_int), ('cbWndExtra', ctypes.c_int), ('hInstance', wintypes.HINSTANCE),
        ('hIcon', wintypes.HICON), ('hCursor', wintypes.HICON), ('hbrBackground', wintypes.HBRUSH),
        ('lpszMenuName', wintypes.LPCWSTR), ('lpszClassName', wintypes.LPCWSTR), ('hIconSm', wintypes.HICON),
    ]


class _NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ('cbSize', wintypes.DWORD), ('hWnd', wintypes.HWND), ('uID', wintypes.UINT),
        ('uFlags', wintypes.UINT), ('uCallbackMessage', wintypes.UINT), ('hIcon', wintypes.HICON),
        ('szTip', wintypes.WCHAR * 128),
    ]


_u32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
_u32.RegisterClassExW.restype = wintypes.ATOM
_s32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(_NOTIFYICONDATAW)]
_s32.Shell_NotifyIconW.restype = wintypes.BOOL


def _apply_dark_titlebar(hwnd):
    if not _dwm or not hwnd:
        return
    val = ctypes.c_int(1)
    for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (Win11 / Win10 1903+)
        try:
            if _dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), attr, ctypes.byref(val), ctypes.sizeof(val)) == 0:
                break
        except Exception:
            pass

_FRAMELESS_HOOK_CS = r"""
using System;
using System.Runtime.InteropServices;
using System.Windows.Forms;

public class WaveFramelessHook : NativeWindow {
    const int WM_NCCALCSIZE = 0x0083;
    const int WM_NCHITTEST = 0x0084;
    const int HTLEFT = 10, HTRIGHT = 11, HTTOP = 12, HTTOPLEFT = 13, HTTOPRIGHT = 14, HTBOTTOM = 15, HTBOTTOMLEFT = 16, HTBOTTOMRIGHT = 17;
    const int SM_CXSIZEFRAME = 32, SM_CYSIZEFRAME = 33, SM_CXPADDEDBORDER = 92;
    const uint MONITOR_DEFAULTTONEAREST = 2;

    [StructLayout(LayoutKind.Sequential)]
    struct RECT { public int left, top, right, bottom; }

    [StructLayout(LayoutKind.Sequential)]
    struct MONITORINFO { public uint cbSize; public RECT rcMonitor; public RECT rcWork; public uint dwFlags; }

    [StructLayout(LayoutKind.Sequential)]
    struct NCCALCSIZE_PARAMS { public RECT rgrc0, rgrc1, rgrc2; public IntPtr lppos; }

    [DllImport("user32.dll")] static extern bool IsZoomed(IntPtr hWnd);
    [DllImport("user32.dll")] static extern int GetSystemMetrics(int nIndex);
    [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
    [DllImport("user32.dll")] static extern IntPtr MonitorFromWindow(IntPtr hWnd, uint dwFlags);
    [DllImport("user32.dll")] static extern bool GetMonitorInfo(IntPtr hMonitor, ref MONITORINFO lpmi);

    public WaveFramelessHook(IntPtr hwnd) { AssignHandle(hwnd); }
    public void Detach() { if (Handle != IntPtr.Zero) ReleaseHandle(); }

    protected override void WndProc(ref Message m) {
        if (m.Msg == WM_NCCALCSIZE && m.WParam != IntPtr.Zero) {
            var p = Marshal.PtrToStructure<NCCALCSIZE_PARAMS>(m.LParam);
            if (IsZoomed(m.HWnd)) {
                IntPtr mon = MonitorFromWindow(m.HWnd, MONITOR_DEFAULTTONEAREST);
                var mi = new MONITORINFO { cbSize = (uint)Marshal.SizeOf<MONITORINFO>() };
                if (mon != IntPtr.Zero && GetMonitorInfo(mon, ref mi)) {
                    p.rgrc0 = mi.rcWork;
                }
            } else {
                int pad = GetSystemMetrics(SM_CXPADDEDBORDER);
                int fx = GetSystemMetrics(SM_CXSIZEFRAME) + pad;
                int fy = GetSystemMetrics(SM_CYSIZEFRAME) + pad;
                p.rgrc0.left += fx;
                p.rgrc0.right -= fx;
                p.rgrc0.bottom -= fy;
            }
            Marshal.StructureToPtr(p, m.LParam, false);
            m.Result = IntPtr.Zero;
            return;
        }
        if (m.Msg == WM_NCHITTEST && !IsZoomed(m.HWnd)) {
            long lp = m.LParam.ToInt64();
            int x = unchecked((short)(lp & 0xFFFF));
            int y = unchecked((short)((lp >> 16) & 0xFFFF));
            RECT r;
            if (GetWindowRect(m.HWnd, out r)) {
                int pad = GetSystemMetrics(SM_CXPADDEDBORDER);
                int fx = Math.Max(6, GetSystemMetrics(SM_CXSIZEFRAME) + pad);
                int fy = Math.Max(6, GetSystemMetrics(SM_CYSIZEFRAME) + pad);
                bool left = x < r.left + fx;
                bool right = x >= r.right - fx;
                bool top = y < r.top + 5;
                bool bottom = y >= r.bottom - fy;
                if (top && left) { m.Result = (IntPtr)HTTOPLEFT; return; }
                if (top && right) { m.Result = (IntPtr)HTTOPRIGHT; return; }
                if (bottom && left) { m.Result = (IntPtr)HTBOTTOMLEFT; return; }
                if (bottom && right) { m.Result = (IntPtr)HTBOTTOMRIGHT; return; }
                if (left) { m.Result = (IntPtr)HTLEFT; return; }
                if (right) { m.Result = (IntPtr)HTRIGHT; return; }
                if (top) { m.Result = (IntPtr)HTTOP; return; }
                if (bottom) { m.Result = (IntPtr)HTBOTTOM; return; }
            }
        }
        base.WndProc(ref m);
    }
}
"""
_FRAMELESS_HOOK_LOCK = threading.Lock()
_FRAMELESS_HOOK_CLS = False  # False = uncompiled, None = unavailable, Type = compiled


def _get_frameless_hook_type():
    """Compile a pure-CLR NativeWindow subclass so WndProc never acquires the Python GIL."""
    global _FRAMELESS_HOOK_CLS
    if _FRAMELESS_HOOK_CLS is not False:
        return _FRAMELESS_HOOK_CLS
    with _FRAMELESS_HOOK_LOCK:
        if _FRAMELESS_HOOK_CLS is not False:
            return _FRAMELESS_HOOK_CLS
        try:
            import clr
            clr.AddReference('System')
            clr.AddReference('System.Windows.Forms')
            import Microsoft.CSharp as CS
            import System.CodeDom.Compiler as CDC
            cp = CS.CSharpCodeProvider()
            params = CDC.CompilerParameters()
            params.GenerateInMemory = True
            params.ReferencedAssemblies.Add('System.dll')
            params.ReferencedAssemblies.Add('System.Windows.Forms.dll')
            res = cp.CompileAssemblyFromSource(params, _FRAMELESS_HOOK_CS)
            if res.Errors.Count == 0:
                _FRAMELESS_HOOK_CLS = res.CompiledAssembly.GetType('WaveFramelessHook')
            else:
                _FRAMELESS_HOOK_CLS = None
        except Exception:
            _FRAMELESS_HOOK_CLS = None
        return _FRAMELESS_HOOK_CLS


def _apply_frameless_dwm(hwnd):
    """Enable native Windows 11 rounded corners, shadow, and resizable border without an OS titlebar."""
    if not hwnd:
        return None
    try:
        style = _get_wlong(hwnd, GWL_STYLE)
        style |= WS_THICKFRAME | WS_CAPTION | WS_MAXIMIZEBOX | WS_MINIMIZEBOX | WS_SYSMENU
        _set_wlong(hwnd, GWL_STYLE, style)
    except Exception:
        pass
    if _dwm:
        try:
            pref = ctypes.c_int(2)  # DWMWCP_ROUND
            _dwm.DwmSetWindowAttribute(wintypes.HWND(hwnd), 33, ctypes.byref(pref), ctypes.sizeof(pref))
        except Exception:
            pass
        try:
            margins = _MARGINS(0, 0, 0, 1)
            _dwm.DwmExtendFrameIntoClientArea(wintypes.HWND(hwnd), ctypes.byref(margins))
        except Exception:
            pass

    # Prefer pure-CLR NativeWindow hook so Win32 message dispatch never waits on the Python GIL.
    hook_cls = _get_frameless_hook_type()
    if hook_cls is not None:
        try:
            import System
            hook = System.Activator.CreateInstance(hook_cls, System.IntPtr(int(hwnd)))
            _u32.SetWindowPos(hwnd, None, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)
            return ('native', hook)
        except Exception:
            pass

    orig_ptr = _get_wlong(hwnd, GWLP_WNDPROC)
    if not orig_ptr:
        return None

    def _wndproc(h, msg, wparam, lparam):
        if msg == WM_NCCALCSIZE and wparam:
            params = ctypes.cast(lparam, ctypes.POINTER(_NCCALCSIZE_PARAMS)).contents
            if _u32.IsZoomed(h):
                mon = _u32.MonitorFromWindow(h, MONITOR_DEFAULTTONEAREST)
                mi = _MONITORINFO()
                mi.cbSize = ctypes.sizeof(_MONITORINFO)
                if mon and _u32.GetMonitorInfoW(mon, ctypes.byref(mi)):
                    params.rgrc[0] = mi.rcWork
            else:
                # Keep invisible Win11 resize borders on left/right/bottom while removing the top titlebar completely
                pad = _u32.GetSystemMetrics(SM_CXPADDEDBORDER)
                fx = _u32.GetSystemMetrics(SM_CXSIZEFRAME) + pad
                fy = _u32.GetSystemMetrics(SM_CYSIZEFRAME) + pad
                params.rgrc[0].left += fx
                params.rgrc[0].right -= fx
                params.rgrc[0].bottom -= fy
            return 0
        if msg == WM_NCHITTEST and not _u32.IsZoomed(h):
            x = ctypes.c_short(lparam & 0xFFFF).value
            y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            r = wintypes.RECT()
            if _u32.GetWindowRect(h, ctypes.byref(r)):
                pad = _u32.GetSystemMetrics(SM_CXPADDEDBORDER)
                fx = max(6, _u32.GetSystemMetrics(SM_CXSIZEFRAME) + pad)
                fy = max(6, _u32.GetSystemMetrics(SM_CYSIZEFRAME) + pad)
                left = x < r.left + fx
                right = x >= r.right - fx
                top = y < r.top + 5
                bottom = y >= r.bottom - fy
                if top and left: return HTTOPLEFT
                if top and right: return HTTOPRIGHT
                if bottom and left: return HTBOTTOMLEFT
                if bottom and right: return HTBOTTOMRIGHT
                if left: return HTLEFT
                if right: return HTRIGHT
                if top: return HTTOP
                if bottom: return HTBOTTOM
        return _u32.CallWindowProcW(ctypes.c_void_p(orig_ptr), h, msg, wparam, lparam)

    cb = WNDPROC(_wndproc)
    _set_wlong(hwnd, GWLP_WNDPROC, ctypes.cast(cb, ctypes.c_void_p).value)
    _u32.SetWindowPos(hwnd, None, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)
    return ('ctypes', (cb, orig_ptr))


def _remove_frameless_dwm(hwnd, hook_ref, native=None):
    """Restore the native Windows titlebar and frame."""
    if not hwnd:
        return
    if hook_ref:
        kind, val = hook_ref
        if kind == 'native':
            try:
                val.Detach()
            except Exception:
                pass
        elif kind == 'ctypes' and val and val[1]:
            try:
                _set_wlong(hwnd, GWLP_WNDPROC, val[1])
            except Exception:
                pass
    if _dwm:
        try:
            margins = _MARGINS(0, 0, 0, 0)
            _dwm.DwmExtendFrameIntoClientArea(wintypes.HWND(hwnd), ctypes.byref(margins))
        except Exception:
            pass
    if native is not None:
        try:
            from System.Windows.Forms import FormBorderStyle
            native.FormBorderStyle = FormBorderStyle.Sizable
        except Exception:
            pass
    try:
        style = _get_wlong(hwnd, GWL_STYLE)
        style |= WS_THICKFRAME | WS_CAPTION | WS_MAXIMIZEBOX | WS_MINIMIZEBOX | WS_SYSMENU
        _set_wlong(hwnd, GWL_STYLE, style)
    except Exception:
        pass
    _apply_dark_titlebar(hwnd)
    _u32.SetWindowPos(hwnd, None, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)


def _apply_window_icon(hwnd, ico_path):
    if not hwnd or not ico_path or not os.path.isfile(ico_path):
        return
    try:
        big = _u32.LoadImageW(None, ico_path, IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
        small = _u32.LoadImageW(None, ico_path, IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
        if big:
            _u32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, big)
        if small:
            _u32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, small)
    except Exception:
        pass


class _WinTray:
    """Zero-dependency Windows system tray icon on its own lightweight message loop thread."""
    def __init__(self, ico_path, on_toggle, menu_items, tooltip_fn):
        self.ico_path = ico_path
        self.on_toggle = on_toggle
        self.menu_items = menu_items
        self.tooltip_fn = tooltip_fn
        self.hwnd = None
        self.hicon = None
        self._nid = None
        self._wndproc = WNDPROC(self._proc)
        self._ready = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()
        self._ready.wait(3)

    def _run(self):
        hinst = _k32.GetModuleHandleW(None)
        cls = f'WaveTray_{os.getpid()}'
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = cls
        _u32.RegisterClassExW(ctypes.byref(wc))
        self.hwnd = _u32.CreateWindowExW(0, cls, 'wave', 0, 0, 0, 0, 0, None, None, hinst, None)
        if self.ico_path and os.path.isfile(self.ico_path):
            self.hicon = _u32.LoadImageW(None, self.ico_path, IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
        if not self.hicon:
            self.hicon = _u32.LoadIconW(None, 32512)  # IDI_APPLICATION
        nid = _NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self.hicon
        nid.szTip = (self.tooltip_fn() or 'wave')[:127]
        self._nid = nid
        _s32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
        self._ready.set()
        msg = wintypes.MSG()
        while _u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            _u32.TranslateMessage(ctypes.byref(msg))
            _u32.DispatchMessageW(ctypes.byref(msg))

    def _show_menu(self):
        hmenu = _u32.CreatePopupMenu()
        actions = {}
        cmd_id = 100
        for item in self.menu_items:
            if item is None:
                _u32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
            else:
                lbl, fn = item
                text = lbl() if callable(lbl) else lbl
                cmd_id += 1
                actions[cmd_id] = fn
                _u32.AppendMenuW(hmenu, MF_STRING, cmd_id, str(text))
        pt = wintypes.POINT()
        _u32.GetCursorPos(ctypes.byref(pt))
        _u32.SetForegroundWindow(self.hwnd)
        chosen = _u32.TrackPopupMenu(hmenu, TPM_RIGHTBUTTON | TPM_NONOTIFY | TPM_RETURNCMD,
                                     pt.x, pt.y, 0, self.hwnd, None)
        _u32.DestroyMenu(hmenu)
        if chosen in actions:
            threading.Thread(target=actions[chosen], daemon=True).start()

    def _proc(self, hwnd, msg, wparam, lparam):
        if msg == WM_TRAY:
            ev = lparam & 0xFFFF
            if ev in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                threading.Thread(target=self.on_toggle, daemon=True).start()
                return 0
            if ev == WM_RBUTTONUP:
                self._show_menu()
                return 0
        elif msg == WM_DESTROY:
            if self._nid:
                _s32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
            _u32.PostQuitMessage(0)
            return 0
        return _u32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def update(self):
        if self._nid and self.hwnd:
            try:
                self._nid.szTip = (self.tooltip_fn() or 'wave')[:127]
                _s32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._nid))
            except Exception:
                pass

    def stop(self):
        if self.hwnd:
            try:
                _u32.PostMessageW(self.hwnd, WM_DESTROY, 0, 0)
            except Exception:
                pass
            self.hwnd = None


# ---------------------------------------------------------------- WebView2 desktop runner
def run(url, *, here, conf, settings, player, signin_url, on_login_cookies, set_hooks, open_url, debug=False):
    import webview

    # Ensure crisp DPI scaling on Windows
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

    ico_path = os.path.join(here, 'icon.ico')
    bg_color = '#1d232a' if settings.get('moonglass') else '#000000'
    storage = os.path.join(os.environ.get('LOCALAPPDATA') or conf, 'wave', 'webview2')
    os.makedirs(storage, exist_ok=True)

    use_custom = bool(settings.get('custom_topbar', True))
    state = {
        'quitting': False,
        'hidden': False,
        'mode': 'full',
        'normal': (1280, 800),
        'maximized': False,
        'hwnd': None,
        'frameless_hook': None,
        'new_win_hooked': False,
        'custom_topbar': use_custom,
        'login_win': None,
        'login_done': False,
        'tray': None,
    }

    win = webview.create_window(
        'Wave', url,
        width=1280, height=800,
        min_size=(520, 360),
        frameless=use_custom,
        easy_drag=False,
        background_color=bg_color,
    )

    def _safe_wrap(fn):
        def _wrapped():
            try:
                fn()
            except Exception:
                pass
        return _wrapped

    def _invoke(fn):
        """Run a WinForms UI callback synchronously on the window's STA thread."""
        native = getattr(win, 'native', None)
        if native is not None and not getattr(native, 'IsDisposed', False):
            try:
                from System import Action
                wrapped = _safe_wrap(fn)
                if getattr(native, 'InvokeRequired', False):
                    native.Invoke(Action(wrapped))
                else:
                    wrapped()
                return True
            except Exception:
                pass
        return False

    def _begin_invoke(fn, defer=False):
        """Run a WinForms UI callback asynchronously on the window's STA thread."""
        native = getattr(win, 'native', None)
        if native is not None and not getattr(native, 'IsDisposed', False):
            try:
                from System import Action
                wrapped = _safe_wrap(fn)
                if defer or getattr(native, 'InvokeRequired', False):
                    native.BeginInvoke(Action(wrapped))
                else:
                    wrapped()
                return True
            except Exception:
                pass
        return False

    def _get_hwnd_ui():
        """Read HWND on the UI thread (updating cache)."""
        native = getattr(win, 'native', None)
        if native is not None and not getattr(native, 'IsDisposed', False):
            try:
                h = int(native.Handle.ToInt64())
                if h:
                    state['hwnd'] = h
                    return h
            except Exception:
                pass
        return state['hwnd']

    def _get_hwnd():
        if state['hwnd']:
            return state['hwnd']
        _invoke(_get_hwnd_ui)
        return state['hwnd']

    def _style_window():
        if state['custom_topbar']:
            # Warm the pure-CLR hook compiler off the UI thread before invoking.
            _get_frameless_hook_type()
        def _apply_all():
            hwnd = _get_hwnd_ui()
            if hwnd:
                _apply_dark_titlebar(hwnd)
                _apply_window_icon(hwnd, ico_path)
                if state['custom_topbar'] and state['frameless_hook'] is None:
                    res = _apply_frameless_dwm(hwnd)
                    if res:
                        state['frameless_hook'] = res
            if not state['new_win_hooked']:
                native = getattr(win, 'native', None)
                if native is not None:
                    try:
                        wb = getattr(native, 'browser', None)
                        wv = getattr(wb, 'webview', None)
                        core = getattr(wv, 'CoreWebView2', None)
                        if core is not None:
                            def on_new_win(_sender, args):
                                try:
                                    uri = str(args.Uri or '')
                                    args.Handled = True
                                    if uri.startswith(('http://', 'https://')):
                                        open_url(uri)
                                except Exception:
                                    pass
                            core.NewWindowRequested += on_new_win
                            state['new_win_hooked'] = True
                    except Exception:
                        pass
        _invoke(_apply_all)

    def _dpi_scale():
        hwnd = _get_hwnd()
        if hwnd and hasattr(_u32, 'GetDpiForWindow'):
            try:
                dpi = int(_u32.GetDpiForWindow(hwnd))
                if dpi > 0:
                    return dpi / 96.0
            except Exception:
                pass
        native = getattr(win, 'native', None)
        if native is not None:
            for attr in ('_scale',):
                try:
                    v = float(getattr(native, attr))
                    if v > 0:
                        return v
                except Exception:
                    pass
            try:
                return float(native.DeviceDpi) / 96.0
            except Exception:
                pass
        return 1.0

    def _set_client_bounds_ui(min_w, min_h, target_w, target_h, max_h=None):
        """Must run on the WinForms UI thread."""
        from System.Drawing import Size
        from System.Windows.Forms import FormWindowState
        native = win.native
        scale = _dpi_scale()
        if native.WindowState == FormWindowState.Maximized:
            native.WindowState = FormWindowState.Normal
        # Clear max before growing so WinForms doesn't clamp
        native.MaximumSize = Size(0, 0)
        frame_w = max(0, int(native.Width - native.ClientSize.Width))
        frame_h = max(0, int(native.Height - native.ClientSize.Height))
        smin_w = int(round(min_w * scale)) + frame_w
        smin_h = int(round(min_h * scale)) + frame_h
        native.MinimumSize = Size(smin_w, smin_h)
        if target_w and target_h:
            cw = int(round(target_w * scale))
            ch = int(round(target_h * scale))
            native.ClientSize = Size(cw, ch)
        if max_h is not None:
            native.MaximumSize = Size(int(round(4096 * scale)) + frame_w, int(round(max_h * scale)) + frame_h)

    def _set_on_top(want):
        """Set TopMost on the WinForms UI thread (never via pywebview's off-thread property set)."""
        want = bool(want)
        def _do():
            native = getattr(win, 'native', None)
            if native is not None and not getattr(native, 'IsDisposed', False):
                native.TopMost = want
            else:
                hwnd = _get_hwnd_ui()
                if hwnd:
                    _u32.SetWindowPos(hwnd, HWND_TOPMOST if want else HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS)
        if not _begin_invoke(_do):
            hwnd = state['hwnd']
            if hwnd:
                _u32.SetWindowPos(hwnd, HWND_TOPMOST if want else HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS)

    def handle_window_mode(requested):
        if requested in ('chrome_on', 'chrome_off'):
            want = requested == 'chrome_on'
            state['custom_topbar'] = want
            if want:
                _get_frameless_hook_type()
            def _toggle_chrome():
                hwnd = _get_hwnd_ui()
                if not hwnd:
                    return
                if want and state['frameless_hook'] is None:
                    res = _apply_frameless_dwm(hwnd)
                    if res:
                        state['frameless_hook'] = res
                elif not want and state['frameless_hook'] is not None:
                    _remove_frameless_dwm(hwnd, state['frameless_hook'], getattr(win, 'native', None))
                    state['frameless_hook'] = None
                    _get_hwnd_ui()
            _begin_invoke(_toggle_chrome)
            return
        if requested == 'drag':
            def _drag():
                hwnd = _get_hwnd_ui()
                if not hwnd:
                    return
                # Only enter the modal move loop if the primary mouse button is still held
                primary_vk = VK_RBUTTON if _u32.GetSystemMetrics(SM_SWAPBUTTON) else VK_LBUTTON
                if not (_u32.GetAsyncKeyState(primary_vk) & 0x8000):
                    return
                _u32.ReleaseCapture()
                _u32.SendMessageW(hwnd, WM_NCLBUTTONDOWN, HTCAPTION, 0)
            _begin_invoke(_drag)
            return
        if requested == 'minimize':
            def _min():
                hwnd = _get_hwnd_ui()
                if hwnd:
                    _u32.ShowWindow(hwnd, SW_MINIMIZE)
            _begin_invoke(_min)
            return
        if requested == 'maximize':
            if state['mode'] != 'full':
                return
            def _max_toggle():
                hwnd = _get_hwnd_ui()
                if hwnd:
                    _u32.ShowWindow(hwnd, SW_RESTORE if _u32.IsZoomed(hwnd) else SW_MAXIMIZE)
            _begin_invoke(_max_toggle)
            return
        if requested == 'close':
            state['hidden'] = True
            def _hide():
                native = getattr(win, 'native', None)
                if native is not None and not getattr(native, 'IsDisposed', False):
                    native.Hide()
            if not _begin_invoke(_hide):
                try:
                    win.hide()
                except Exception:
                    pass
            return
        if requested in ('pin', 'unpin'):
            want = requested == 'pin' and state['mode'] != 'full'
            _set_on_top(want)
            return
        if requested not in ('full', 'mini', 'drawer') or requested == state['mode']:
            return

        prev_mode = state['mode']
        state['mode'] = requested
        def _switch_mode():
            from System.Windows.Forms import FormWindowState
            native = getattr(win, 'native', None)
            if native is None or getattr(native, 'IsDisposed', False):
                return
            if prev_mode == 'full':
                scale = _dpi_scale()
                state['maximized'] = (native.WindowState == FormWindowState.Maximized)
                if not state['maximized']:
                    state['normal'] = (
                        max(520, int(round(native.ClientSize.Width / scale))),
                        max(360, int(round(native.ClientSize.Height / scale))),
                    )
            if requested == 'full':
                native.TopMost = False
                nw, nh = state['normal']
                _set_client_bounds_ui(520, 360, None if state['maximized'] else nw, None if state['maximized'] else nh, max_h=None)
                if state['maximized']:
                    native.WindowState = FormWindowState.Maximized
                return
            # Keep user's manual width when switching between mini <-> drawer
            cur_w = 426
            if prev_mode != 'full':
                cur_w = max(392, int(round(native.ClientSize.Width / _dpi_scale())))
            if requested == 'mini':
                _set_client_bounds_ui(392, 164, cur_w, 164, max_h=164)
            else:
                _set_client_bounds_ui(392, 340, cur_w, 506, max_h=None)
        if not _begin_invoke(_switch_mode):
            try:
                if requested == 'full':
                    nw, nh = state['normal']
                    win.resize(int(nw), int(nh))
                elif requested == 'mini':
                    win.resize(426, 164)
                else:
                    win.resize(426, 506)
            except Exception:
                pass

    def raise_win():
        state['hidden'] = False
        def _show():
            native = getattr(win, 'native', None)
            if native is not None and not getattr(native, 'IsDisposed', False):
                native.Show()
            hwnd = _get_hwnd_ui()
            if hwnd:
                if _u32.IsIconic(hwnd):
                    _u32.ShowWindow(hwnd, SW_RESTORE)
                _u32.SetForegroundWindow(hwnd)
            if native is not None and not getattr(native, 'IsDisposed', False):
                native.Activate()
        if not _begin_invoke(_show):
            try:
                win.show()
            except Exception:
                pass

    def toggle_win():
        hwnd = state['hwnd']
        visible = (not state['hidden']) and (bool(_u32.IsWindowVisible(hwnd)) if hwnd else True)
        if visible:
            state['hidden'] = True
            def _hide():
                native = getattr(win, 'native', None)
                if native is not None and not getattr(native, 'IsDisposed', False):
                    native.Hide()
            if not _begin_invoke(_hide):
                try:
                    win.hide()
                except Exception:
                    pass
        else:
            raise_win()

    def really_quit():
        if state['quitting']:
            return
        state['quitting'] = True
        if state['tray']:
            state['tray'].stop()
        if state['login_win']:
            try:
                state['login_win'].destroy()
            except Exception:
                pass
        try:
            player.quit()
        except Exception:
            pass
        try:
            win.destroy()
        except Exception:
            os._exit(0)

    def on_closing():
        if state['quitting']:
            return True
        state['hidden'] = True
        def _hide():
            native = getattr(win, 'native', None)
            if native is not None and not getattr(native, 'IsDisposed', False):
                native.Hide()
        if not _begin_invoke(_hide, defer=True):
            try:
                win.hide()
            except Exception:
                return True
        return False

    win.events.closing += on_closing

    def pick_folder(initial):
        try:
            dlg_type = getattr(getattr(webview, 'FileDialog', None), 'FOLDER', None) or getattr(webview, 'FOLDER_DIALOG', 20)
            res = win.create_file_dialog(dlg_type, directory=initial if (initial and os.path.isdir(initial)) else '')
            if res and len(res):
                return str(res[0])
        except Exception:
            pass
        return None

    def _extract_login_cookies(lw):
        ck = {}
        try:
            for c in (lw.get_cookies() or []):
                for name, morsel in c.items():
                    ck[name] = morsel.value
        except Exception:
            pass
        if ck.get('SAPISID') and ck.get('LOGIN_INFO'):
            return ck
        # Fallback: query WebView2 CookieManager directly for https://www.youtube.com/
        got = {}
        ev = threading.Event()
        def _query():
            try:
                wb = getattr(lw.native, 'browser', None)
                wv = getattr(wb, 'webview', None)
                core = getattr(wv, 'CoreWebView2', None)
                if core is None:
                    ev.set()
                    return
                task = core.CookieManager.GetCookiesAsync('https://www.youtube.com/')
                def _poll_task():
                    for _ in range(40):
                        if task.IsCompleted:
                            try:
                                for item in task.Result:
                                    got[str(item.Name)] = str(item.Value)
                            except Exception:
                                pass
                            ev.set()
                            return
                        time.sleep(0.05)
                    ev.set()
                threading.Thread(target=_poll_task, daemon=True).start()
            except Exception:
                ev.set()
        native = getattr(lw, 'native', None)
        if native is not None:
            try:
                from System import Action
                if getattr(native, 'InvokeRequired', False):
                    native.Invoke(Action(_query))
                else:
                    _query()
                ev.wait(2.5)
                ck.update(got)
            except Exception:
                pass
        return ck

    def open_login():
        if state['login_win']:
            try:
                state['login_win'].show()
            except Exception:
                pass
            return
        state['login_done'] = False
        lw = webview.create_window('Sign in to YouTube Music', signin_url, width=520, height=720)
        state['login_win'] = lw

        def on_login_closed():
            if state['login_win'] is lw:
                state['login_win'] = None

        lw.events.closed += on_login_closed

        def _watch():
            time.sleep(1.5)
            # Apply dark titlebar + icon to login window on its UI thread
            try:
                lnat = getattr(lw, 'native', None)
                if lnat and not getattr(lnat, 'IsDisposed', False):
                    from System import Action
                    def _style_login():
                        try:
                            lh = int(lnat.Handle.ToInt64())
                            _apply_dark_titlebar(lh)
                            _apply_window_icon(lh, ico_path)
                        except Exception:
                            pass
                    if getattr(lnat, 'InvokeRequired', False):
                        lnat.BeginInvoke(Action(_style_login))
                    else:
                        _style_login()
            except Exception:
                pass
            while state['login_win'] is lw and not state['login_done'] and not state['quitting']:
                ck = _extract_login_cookies(lw)
                if ck.get('SAPISID') and ck.get('LOGIN_INFO'):
                    state['login_done'] = True
                    try:
                        on_login_cookies(ck, 'wave sign-in window')
                    except Exception as e:
                        print('sign-in failed:', e, file=sys.stderr)
                        state['login_done'] = False
                        time.sleep(1.5)
                        continue
                    try:
                        lw.destroy()
                    except Exception:
                        pass
                    return
                time.sleep(1.2)

        threading.Thread(target=_watch, daemon=True).start()

    set_hooks(
        quit_app=really_quit,
        pick_folder=pick_folder,
        login_window=open_login,
        raise_window=raise_win,
        window_mode=handle_window_mode,
    )

    def now_title():
        t = player.current()
        return f"{t['title']} — {t['artist']}" if t else 'wave'

    def on_started():
        # Wait briefly for HWND/CoreWebView2 to finish initializing
        for _ in range(40):
            if _get_hwnd():
                break
            time.sleep(0.05)
        _style_window()
        try:
            tray = _WinTray(ico_path, toggle_win, [
                ('Show wave', raise_win), None,
                (lambda: 'Play' if player.paused else 'Pause', player.toggle),
                ('Next', player.next), ('Previous', player.prev), None,
                ('Quit wave', really_quit),
            ], now_title)
            state['tray'] = tray
            tsig = {'v': None}
            def tray_changed(_st, light):
                if light:
                    return
                sig = ((player.current() or {}).get('id'), player.paused)
                if sig != tsig['v']:
                    tsig['v'] = sig
                    tray.update()
            player.listeners.append(tray_changed)
        except Exception as e:
            print('tray off:', e, file=sys.stderr)

    win.events.loaded += lambda: _style_window()

    try:
        webview.start(on_started, gui='edgechromium', private_mode=False, storage_path=storage, debug=debug)
    finally:
        state['quitting'] = True
        if state['tray']:
            state['tray'].stop()
        try:
            player.quit()
        except Exception:
            pass
