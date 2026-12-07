import json
import os
import platform
import string
import subprocess
import time
import webbrowser
from datetime import datetime
from pathlib import Path

from workflows import write_json

try:
    import win32api, win32con, win32gui, win32process
    import win32com.client
    import psutil
    import pyautogui
    import pyperclip
    import pygetwindow as gw
except (ImportError, OSError):
    win32api = win32con = win32gui = win32process = win32com = None
    psutil = pyautogui = pyperclip = gw = None

_HERE = Path(__file__).resolve().parent
SESSION_FILE = _HERE / "session.json"
WORK_PROFILES_FILE = _HERE / "work_profiles.json"
LAYOUT_WORK_FILE = _HERE / "layout_work.json"
BLOCKLIST_FILE = _HERE / "session_blocklist.json"

SYSTEM_SKIP = [
    "jarvis", "idle", "cmd", "powershell", "task manager",
    "settings", "control panel", "overlay", "nvidia", "amd",
    "xbox", "game bar", "start", "action center",
    "volume mixer", "snipping tool", "windows input experience",
    "program manager", "shell_traywnd", "battery", "clock", "lockapp",
    "cortana", "widgets", "microsoft text input", "command palette",
]
SYSTEM_SKIP_EXACT = ["python", "pythonw"]

_pause_time = [None]
_pending_overwrite = {}


def _validate_session(session):
    if not isinstance(session, list):
        raise ValueError("saved items must be a list")
    for item in session:
        if not isinstance(item, dict) or item.get("type") not in {"url", "folder", "notepad", "app"}:
            raise ValueError("invalid saved item type")
        if not isinstance(item.get("value"), str) or not item["value"].strip() or "\0" in item["value"]:
            raise ValueError("invalid saved item value")
        if item.get("exe") is not None and (not isinstance(item["exe"], str) or "\0" in item["exe"]):
            raise ValueError("invalid saved executable")
        rect = item.get("window_rect")
        if rect is not None and (not isinstance(rect, list) or len(rect) != 4 or
                                 any(isinstance(v, bool) or not isinstance(v, int) for v in rect)):
            raise ValueError("invalid window layout")
        if item.get("chrome_profile") is not None and not isinstance(item["chrome_profile"], str):
            raise ValueError("invalid Chrome profile")


def _read_profiles(path):
    try:
        with open(path, encoding="utf-8") as f:
            profiles = json.load(f)
    except FileNotFoundError:
        return {}
    if not isinstance(profiles, dict):
        raise ValueError(f"{path}: profiles must be an object")
    names = set()
    for name, profile in profiles.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(profile, (dict, list)):
            raise ValueError(f"{path}: invalid profile")
        if name.casefold() in names:
            raise ValueError(f"{path}: duplicate profile name")
        names.add(name.casefold())
        _validate_session(profile if isinstance(profile, list) else profile.get("items"))
        if isinstance(profile, dict):
            count = profile.get("open_count", 0)
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise ValueError(f"{path}: invalid open count")
    return profiles


def _is_windows():
    return platform.system() == "Windows"


def _guard():
    if not _is_windows():
        return False, "work_saver only supports Windows"
    if win32gui is None:
        return False, "missing dependency -- pip install pywin32 psutil pyautogui pyperclip pygetwindow"
    return True, ""


def _blocklist():
    try:
        with open(BLOCKLIST_FILE, encoding="utf-8") as f:
            blocklist = json.load(f)
        if not isinstance(blocklist, dict) or any(
                not isinstance(blocklist.get(key, []), list) or
                any(not isinstance(value, str) or not value.strip() for value in blocklist.get(key, []))
                for key in ("urls", "apps")):
            raise ValueError("expected URL/app lists containing nonempty strings")
        return blocklist
    except FileNotFoundError:
        return {"urls": [], "apps": []}
    except (OSError, ValueError) as e:
        raise ValueError(f"Couldn't read the session blocklist: {e}. Capture cancelled.") from e


def _window_layout(hwnd):
    try:
        show_cmd = win32gui.GetWindowPlacement(hwnd)[1]
        if show_cmd == win32con.SW_SHOWMAXIMIZED:
            return "maximized", list(win32gui.GetWindowRect(hwnd))
        if show_cmd == win32con.SW_SHOWMINIMIZED:
            return "maximized", None
        rect = list(win32gui.GetWindowRect(hwnd))
        mon = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
        work = win32api.GetMonitorInfo(mon)["Work"]
        wa_w, wa_h = work[2] - work[0], work[3] - work[1]
        win_w, win_h = rect[2] - rect[0], rect[3] - rect[1]
        if win_w >= wa_w * 0.95 and win_h >= wa_h * 0.95:
            return "maximized", rect
        return "snapped", rect
    except Exception as e:
        print(f"layout detection failed: {e}")
        return "maximized", None


def _chrome_profiles():
    user_data = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "User Data")
    try:
        with open(os.path.join(user_data, "Local State"), encoding="utf-8") as f:
            state = json.load(f)
        cache = state.get("profile", {}).get("info_cache", {})
        return {folder: info.get("name", folder) for folder, info in cache.items()}
    except Exception as e:
        print(f"couldn't read chrome profiles: {e}")
        return {"Default": "Default"}


def _find_chrome_exe():
    for c in (
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
    ):
        if os.path.exists(c):
            return c
    return "chrome"


def _has_layout(session):
    return any(item.get("window_state") == "snapped" for item in session)


def _default_ask_text(prompt):
    import tkinter as tk
    result = [""]
    root = tk.Tk()
    root.withdraw()
    popup = tk.Toplevel(root)
    popup.title("JARVIS")
    popup.grab_set()
    tk.Label(popup, text=prompt, justify="left", wraplength=360).pack(padx=20, pady=(10, 4))
    entry = tk.Entry(popup, width=40)
    entry.pack(padx=20, pady=10)
    entry.focus()

    def submit():
        result[0] = entry.get()
        popup.destroy()

    tk.Button(popup, text="OK", command=submit).pack(pady=(0, 10))
    popup.bind("<Return>", lambda e: submit())
    popup.wait_window()
    root.destroy()
    return (result[0] or "").strip()


def capture_session(ask_text=None):
    good, message = _guard()
    if not good:
        print(message)
        return None
    import pythoncom
    pythoncom.CoInitialize()
    try:
        return _capture_session(ask_text)
    finally:
        pythoncom.CoUninitialize()


def _capture_session(ask_text=None):
    ok, msg = _guard()
    if not ok:
        print(msg)
        return None

    ask_text = ask_text or _default_ask_text
    blocklist = _blocklist()
    session = []
    seen = set()
    alphabet = iter(string.ascii_lowercase)

    all_windows = []

    def enum_all(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = win32gui.GetWindowText(hwnd).strip().replace("\u200b", "")
        if not title:
            return
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            exe = psutil.Process(pid).name().lower()
        except Exception:
            exe = ""
        all_windows.append((hwnd, title, exe))

    win32gui.EnumWindows(enum_all, None)
    if not all_windows:
        return None

    chrome_count = sum(1 for _, _, exe in all_windows if "chrome.exe" in exe)
    chrome_profiles = _chrome_profiles() if chrome_count else {}

    for hwnd, title, exe in all_windows:
        if hwnd in seen:
            continue
        seen.add(hwnd)
        w_lower = title.lower()

        if any(x in w_lower for x in SYSTEM_SKIP):
            continue
        if any(x in exe for x in SYSTEM_SKIP_EXACT):
            continue

        is_chrome = "chrome.exe" in exe
        is_edge = "msedge.exe" in exe

        if is_chrome or is_edge:
            try:
                state, rect = _window_layout(hwnd)
                profile = None
                if is_chrome:
                    if chrome_count > 1:
                        win32gui.SetForegroundWindow(hwnd)
                        time.sleep(0.3)
                        options = ", ".join(f"{v} ({k})" for k, v in chrome_profiles.items())
                        typed = ask_text(
                            f"Which Chrome profile is this window?\n({title[:60]})\n\nAvailable: {options}"
                        ).strip()
                        if not typed:
                            raise ValueError("Work capture cancelled at the Chrome profile prompt.")
                        if typed not in chrome_profiles:
                            raise ValueError(f"Capture cancelled: unknown Chrome profile '{typed}'. Enter a folder name from the list.")
                        profile = typed
                    else:
                        profile = "Default"

                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                win32gui.BringWindowToTop(hwnd)
                win32com.client.Dispatch("WScript.Shell").SendKeys('%')
                time.sleep(0.3)
                win32gui.SetForegroundWindow(hwnd)
                time.sleep(1.5)

                r = win32gui.GetWindowRect(hwnd)
                pyautogui.click((r[0] + r[2]) // 2, r[1] + 15)
                time.sleep(0.5)
                pyautogui.hotkey("ctrl", "1")
                time.sleep(0.8)

                urls, first = [], None
                for i in range(50):
                    pyperclip.copy("")
                    time.sleep(0.2)
                    pyautogui.hotkey("ctrl", "l")
                    time.sleep(0.4)
                    pyautogui.hotkey("ctrl", "a")
                    time.sleep(0.2)
                    pyautogui.hotkey("ctrl", "c")
                    time.sleep(0.5)
                    url = pyperclip.paste().strip()
                    pyautogui.press("escape")
                    time.sleep(0.2)

                    if url:
                        if i == 0:
                            first = url
                        elif url == first:
                            break
                        blocked = any(b in url for b in blocklist.get("urls", []))
                        if not blocked and url not in urls:
                            urls.append(url)

                    pyautogui.hotkey("ctrl", "tab")
                    time.sleep(0.6)

                for url in urls:
                    entry = {"type": "url", "value": url, "window_state": state,
                              "window_rect": rect, "chrome_profile": profile}
                    if entry not in session:
                        session.append(entry)
            except ValueError:
                raise
            except Exception as e:
                print(f"browser capture failed ({exe}): {e}")

        elif "file explorer" in w_lower or ("explorer.exe" in exe and "explorer" in w_lower):
            try:
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                win32gui.SetForegroundWindow(hwnd)
                time.sleep(0.5)
                pyautogui.hotkey("alt", "d")
                time.sleep(0.2)
                pyautogui.hotkey("ctrl", "a")
                time.sleep(0.1)
                pyautogui.hotkey("ctrl", "c")
                time.sleep(0.3)
                path = pyperclip.paste().strip()
                pyautogui.press("escape")
                if path and (":\\" in path or path.startswith("\\\\")):
                    entry = {"type": "folder", "value": path}
                    if entry not in session:
                        session.append(entry)
            except Exception as e:
                print(f"explorer capture failed: {e}")

        elif "notepad.exe" in exe or "notepad" in w_lower:
            try:
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                win32gui.SetForegroundWindow(hwnd)
                time.sleep(0.4)
                pyautogui.hotkey("ctrl", "s")
                time.sleep(0.5)
                active = gw.getActiveWindow()
                if active and "save as" in active.title.lower():
                    filename = next(alphabet) + "_jarvis.txt"
                    pyautogui.hotkey("ctrl", "a")
                    pyautogui.write(filename, interval=0.05)
                    pyautogui.press("enter")
                    time.sleep(0.3)
                    session.append({"type": "notepad", "value": filename})
                else:
                    session.append({"type": "notepad", "value": title.replace(" - Notepad", "").strip()})
            except Exception as e:
                print(f"notepad capture failed: {e}")

        else:
            try:
                if any(b in w_lower for b in blocklist.get("apps", [])):
                    continue
                exe_path = None
                try:
                    _, pid = win32process.GetWindowThreadProcessId(hwnd)
                    exe_path = psutil.Process(pid).exe()
                except Exception:
                    pass
                entry = {"type": "app", "value": title, "exe": exe_path}
                if entry not in session:
                    session.append(entry)
            except Exception as e:
                print(f"app capture failed: {e}")

    return session


def pause_work(ask_text=None):
    good, message = _guard()
    if not good:
        return False, message, {}
    try:
        if Path(SESSION_FILE).exists():
            with open(SESSION_FILE, encoding="utf-8") as f:
                _validate_session(json.load(f))
        session = capture_session(ask_text)
        if not session:
            return False, "nothing open to pause", {}
        _validate_session(session)
        write_json(SESSION_FILE, session)
    except (OSError, ValueError, TypeError) as e:
        return False, f"Couldn't save the paused session: {e}. Existing data was preserved.", {}
    _pause_time[0] = datetime.now()
    return True, f"Paused session saved: {len(session)} items. Apps remain open.", {"items": len(session)}


def continue_work():
    good, message = _guard()
    if not good:
        return False, message, {}
    try:
        with open(SESSION_FILE, encoding="utf-8") as f:
            session = json.load(f)
        _validate_session(session)
    except FileNotFoundError:
        return False, "No paused session saved.", {}
    except (OSError, ValueError, TypeError) as e:
        return False, f"Couldn't read the paused session: {e}.", {}
    if not session:
        return False, "No paused session saved.", {}
    info = {"quick_resume": bool(_pause_time[0] and 0 <= (datetime.now() - _pause_time[0]).total_seconds() <= 60)}
    _pause_time[0] = None
    opened = _open_session_items(session)
    info.update(opened=opened, total=len(session))
    return opened == len(session), f"Resumed {opened} of {len(session)} saved items.", info


def cancel_overwrite():
    pending = bool(_pending_overwrite)
    _pending_overwrite.clear()
    return pending, "Profile overwrite cancelled." if pending else "No profile overwrite is awaiting confirmation.", {}


def _find_profile(name):
    found = []
    for filename in (LAYOUT_WORK_FILE, WORK_PROFILES_FILE):
        profiles = _read_profiles(filename)
        key = next((key for key in profiles if key.casefold() == name.casefold()), None)
        if key is not None:
            found.append((profiles, filename, key))
    if len(found) > 1:
        raise ValueError("that profile exists in both profile files; resolve the duplicate before changing it")
    return found[0] if found else (None, None, None)


def save_work(name=None, ask_text=None):
    cancel_overwrite()
    good, message = _guard()
    if not good:
        return False, message, {}
    ask_text = ask_text or _default_ask_text
    name = (name if name is not None else ask_text("Name this profile") or "").strip().casefold()
    if not name:
        return False, "No name given; save cancelled.", {}
    if len(name) > 80 or any(ord(ch) < 32 for ch in name):
        return False, "Profile names need 1-80 characters without control characters.", {}
    try:
        _find_profile(name)
        session = capture_session(ask_text)
        if not session:
            return False, "Nothing open to save.", {}
        _validate_session(session)
        existing, filename, key = _find_profile(name)  # Capture may wait on a desktop/profile prompt.
        if existing is not None:
            _pending_overwrite.update(name=key, data=session, file=filename,
                                      original=existing[key], expires=time.monotonic() + 60)
            return False, f"Profile '{key}' already exists. Say confirm or overwrite within 60 seconds, or cancel.", {"needs_overwrite": True}
        target = LAYOUT_WORK_FILE if _has_layout(session) else WORK_PROFILES_FILE
        profiles = _read_profiles(target)
        today = datetime.now().strftime("%Y-%m-%d")
        profiles[name] = {"items": session, "created_on": today, "last_opened": None, "open_count": 0}
        write_json(target, profiles)
    except (OSError, ValueError, TypeError) as e:
        return False, f"Couldn't save profile: {e}. Existing profiles were preserved.", {}
    return True, f"Saved profile '{name}' with {len(session)} items.", {"items": len(session), "file": str(target)}


def handle_overwrite_confirm():
    if not _pending_overwrite:
        return False, "No profile overwrite is awaiting confirmation.", {}
    if time.monotonic() >= _pending_overwrite["expires"]:
        cancel_overwrite()
        return False, "Profile overwrite expired. Save the profile again to retry.", {}
    name, target = _pending_overwrite["name"], _pending_overwrite["file"]
    try:
        profiles, source, key = _find_profile(name)
        if source != target or key != name or profiles.get(name) != _pending_overwrite["original"]:
            cancel_overwrite()
            return False, "That profile changed while awaiting confirmation. Save it again to retry.", {}
        old = profiles[name]
        today = datetime.now().strftime("%Y-%m-%d")
        profiles[name] = {"items": _pending_overwrite["data"],
                          "created_on": old.get("created_on", today) if isinstance(old, dict) else today,
                          "last_opened": old.get("last_opened") if isinstance(old, dict) else None,
                          "open_count": old.get("open_count", 0) if isinstance(old, dict) else 0}
        write_json(target, profiles)
    except (OSError, ValueError, TypeError) as e:
        return False, f"Couldn't overwrite profile: {e}. The original is preserved; confirm again to retry.", {}
    cancel_overwrite()
    return True, f"Profile '{name}' overwritten.", {}


def _open_layout_window(urls, rect, profile="Default"):
    chrome = _find_chrome_exe()
    existing = set()

    def snap_existing(hwnd, _):
        if win32gui.IsWindowVisible(hwnd):
            try:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                if "chrome.exe" in psutil.Process(pid).name().lower():
                    existing.add(hwnd)
            except Exception:
                pass

    win32gui.EnumWindows(snap_existing, None)

    args = [chrome]
    if profile and profile != "Default":
        args.append(f"--profile-directory={profile}")
    args.append("--new-window")
    subprocess.Popen(args + urls)

    new_hwnd = None
    for _ in range(20):
        time.sleep(0.3)
        found = []

        def find_new(hwnd, _):
            if win32gui.IsWindowVisible(hwnd) and hwnd not in existing:
                try:
                    _, pid = win32process.GetWindowThreadProcessId(hwnd)
                    if "chrome.exe" in psutil.Process(pid).name().lower() and win32gui.GetWindowText(hwnd):
                        found.append(hwnd)
                except Exception:
                    pass

        win32gui.EnumWindows(find_new, None)
        if found:
            new_hwnd = found[0]
            break

    if new_hwnd and rect:
        try:
            win32gui.ShowWindow(new_hwnd, win32con.SW_RESTORE)
            left, top, right, bottom = rect
            win32gui.MoveWindow(new_hwnd, left, top, right - left, bottom - top, True)
        except Exception as e:
            print(f"failed to position layout window: {e}")

    return len(urls)


def _open_session_items(session):
    opened = 0
    layout_groups = {}
    profile_groups = {}
    remaining = []

    for item in session:
        if item.get("type") != "url":
            remaining.append(item)
            continue
        if item.get("window_state") == "snapped" and item.get("window_rect"):
            layout_groups.setdefault((item.get("chrome_profile") or "Default", tuple(item["window_rect"])), []).append(item)
        elif item.get("chrome_profile"):
            profile_groups.setdefault(item["chrome_profile"], []).append(item["value"])
        else:
            remaining.append(item)

    for (profile, rect), items in layout_groups.items():
        try:
            urls = [it["value"] for it in items]
            opened += _open_layout_window(urls, list(rect), profile)
            time.sleep(0.5)
        except Exception as e:
            print(f"failed to open layout window: {e}")

    chrome = _find_chrome_exe()
    for profile, urls in profile_groups.items():
        try:
            args = [chrome]
            if profile != "Default":
                args.append(f"--profile-directory={profile}")
            subprocess.Popen(args + urls)
            time.sleep(0.5)
            opened += len(urls)
        except Exception as e:
            print(f"failed to open profile '{profile}' tabs: {e}")

    for item in remaining:
        try:
            if item["type"] == "url":
                if webbrowser.open(item["value"]):
                    opened += 1
                time.sleep(0.5)
            elif item["type"] == "folder":
                subprocess.Popen(["explorer.exe", item["value"]]); time.sleep(0.3); opened += 1
            elif item["type"] == "notepad":
                subprocess.Popen(["notepad.exe", item["value"]]); time.sleep(0.3); opened += 1
            elif item["type"] == "app":
                exe = item.get("exe")
                if exe:
                    subprocess.Popen([exe]); opened += 1
                else:
                    print(f"no exe for '{item['value']}', skipping")
        except Exception as e:
            print(f"failed to open {item}: {e}")

    return opened


def load_work(name):
    good, message = _guard()
    if not good:
        return False, message, {}
    try:
        profiles, source, key = _find_profile(name)
    except (OSError, ValueError, TypeError) as e:
        return False, f"Couldn't read profiles: {e}.", {}
    if profiles is None:
        return False, f"No profile called '{name}' found.", {}
    profile = profiles[key]
    items = profile if isinstance(profile, list) else profile.get("items", [])
    if not items:
        return False, f"Profile '{name}' has no saved items.", {}
    opened = _open_session_items(items)
    info = {"opened": opened, "total": len(items)}
    last_opened = profile.get("last_opened") if isinstance(profile, dict) else None
    if not last_opened:
        info["first_open"] = True
    else:
        try:
            info["days_since_last_opened"] = (datetime.now() - datetime.strptime(last_opened, "%Y-%m-%d")).days
        except (ValueError, TypeError):
            pass
    if opened:
        updated = dict(profile) if isinstance(profile, dict) else {"items": items}
        updated["open_count"] = updated.get("open_count", 0) + 1
        updated["last_opened"] = datetime.now().strftime("%Y-%m-%d")
        profiles[key] = updated
        info["open_count"] = updated["open_count"]
        try:
            write_json(source, profiles)
        except (OSError, ValueError, TypeError) as e:
            return False, f"Opened {opened} of {len(items)} items, but couldn't update profile history: {e}.", info
    return opened == len(items), f"Loaded '{name}': opened {opened} of {len(items)} items.", info
