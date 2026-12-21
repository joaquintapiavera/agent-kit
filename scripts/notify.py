import argparse
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import uuid
from xml.sax.saxutils import escape

AUMID = "AgentKit.Antigravity.Notify"
ICON = Path(__file__).resolve().parents[1] / "assets" / "icon-toast.png"
PS = r"""
$ErrorActionPreference = 'Stop'
$key = 'HKCU:\SOFTWARE\Classes\AppUserModelId\AgentKit.Antigravity.Notify'
New-Item -Path $key -Force | Out-Null
New-ItemProperty -Path $key -Name DisplayName -Value 'Agent Kit' -PropertyType String -Force | Out-Null
New-ItemProperty -Path $key -Name IconUri -Value $env:AK_ICON -PropertyType String -Force | Out-Null
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] | Out-Null
[Windows.UI.Notifications.ToastNotification, Windows.UI.Notifications, ContentType=WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime] | Out-Null
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml($env:AK_XML)
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
$toast.Tag = $env:AK_TAG
$toast.Group = $env:AK_GROUP
$toast.ExpirationTime = [DateTimeOffset]::Now.AddHours(2)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('AgentKit.Antigravity.Notify').Show($toast)
"""


def foreground_process():
    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    user.GetForegroundWindow.restype = wintypes.HWND
    user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    pid = wintypes.DWORD()
    user.GetWindowThreadProcessId(user.GetForegroundWindow(), ctypes.byref(pid))
    handle = kernel.OpenProcess(0x1000, False, pid.value)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return Path(buffer.value).name
        return ""
    finally:
        kernel.CloseHandle(handle)


def xml_text(value, limit):
    value = "".join(c for c in str(value) if c in "\t\n\r" or 32 <= ord(c) <= 0xD7FF or 0xE000 <= ord(c) <= 0xFFFD or ord(c) >= 0x10000)
    return escape(value[:limit], {'"': "&quot;", "'": "&apos;"})


def notify(category, title, body, *, always=False, no_sound=False, replace=False):
    try:
        if os.environ.get("AGENT_KIT_NOTIFY") == "0":
            return False
        if not (always or os.environ.get("AGENT_KIT_NOTIFY_ALWAYS") == "1"):
            if foreground_process().casefold() == "antigravity.exe":
                return False
        sound = "Reminder" if category == "alert" else "Default"
        audio = '<audio silent="true" />' if no_sound or os.environ.get("AGENT_KIT_SOUND") == "0" else f'<audio src="ms-winsoundevent:Notification.{sound}" />'
        xml = (f'<toast><visual><binding template="ToastGeneric"><text>{xml_text(title, 80)}</text>'
               f'<text>{xml_text(body, 240)}</text></binding></visual><actions>'
               '<action content="Close" activationType="system" arguments="dismiss" />'
               f'</actions>{audio}</toast>')
        env = dict(os.environ, AK_ICON=str(ICON), AK_XML=xml,
                   AK_TAG="latest" if replace else uuid.uuid4().hex[:16], AK_GROUP=f"ak-{category}")
        powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", PS],
                                env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW, timeout=10)
        return result.returncode == 0
    except Exception:
        return False


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("category", choices=("done", "alert"))
    parser.add_argument("title")
    parser.add_argument("body")
    parser.add_argument("--always", action="store_true")
    parser.add_argument("--no-sound", action="store_true")
    parser.add_argument("--replace", action="store_true")
    args = parser.parse_args()
    notify(**vars(args))


if __name__ == "__main__":
    main()
