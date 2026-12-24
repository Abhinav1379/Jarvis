import re
import importlib
import math
import os
import sys
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import voice_main as voice
import wireless
from workflows import Reminders, Routines, fail, ok, routine_name

command_rules = []
_dispatch_lock = threading.RLock()
_reminders = None
_routines = None
_on_result = None
_ask_text = None
_closed = False


def _announce(result):
    if result.get("message"):
        print(result["message"])
    if _on_result is not None:
        try:
            _on_result(result)
        except Exception as e:
            print(f"Command display failed: {e}")
    try:
        voice.speak(result.get("speech", result.get("message", "")))
    except Exception as e:
        print(f"Voice output unavailable: {e}")


def _reminder_due(item, missed):
    prefix = "Missed reminder" if missed else "Reminder"
    message = f"{prefix}: {item['text']}"
    try:
        importlib.import_module("notificationss").notify("JARVIS", message)
    except Exception as e:
        print(f"Reminder notification unavailable: {e}")
    _announce(ok(message, rule="reminder_due"))


def initialize(state_dir=None, on_result=None, ask_text=None):
    global _reminders, _routines, _on_result, _ask_text, _closed
    try:
        from dotenv import load_dotenv
        load_dotenv(Path(__file__).resolve().with_name('.env'))
    except ImportError:
        pass
    except (OSError, UnicodeError) as e:
        print(f"Couldn't load .env: {e}. Existing environment variables will be used.")
    with _dispatch_lock:
        if _reminders is not None:
            shutdown()
        _closed = False
        _on_result, _ask_text = on_result, ask_text
        root = Path(state_dir or os.environ.get("JARVIS_STATE_DIR") or
                    Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local") / "Jarvis").expanduser()
        _reminders = Reminders(root / "reminders.json", _reminder_due,
                               lambda message: _announce(fail(message, rule="reminder_error")))
        _routines = Routines(root / "routines.json")
        _reminders.resume()
        if _routines.store.error:
            _announce(fail(_routines.store.error, rule="routine_error"))


def _ensure_workflows():
    if _closed:
        raise RuntimeError("Jarvis is shutting down")
    if _reminders is None:
        initialize(on_result=_on_result, ask_text=_ask_text)


def shutdown():
    global _reminders, _routines, _closed
    _closed = True
    if _reminders is not None:
        _reminders.shutdown()
    if _routines is not None:
        _routines.store.close()
    _reminders = _routines = None
    work = sys.modules.get("work_saver")
    if work is not None:
        work.cancel_overwrite()


def _module_result(value):
    if isinstance(value, tuple):
        success, message, *extra = value
        result = ok(message) if success else fail(message)
        if extra and isinstance(extra[0], dict):
            result.update(extra[0])
        return result
    result = value.as_dict()
    if hasattr(value, "format_for_user"):
        result["speech"] = result["message"]
        result["message"] = value.format_for_user()
    if not result["success"] and result.get("error") and result["error"] not in result["message"]:
        result["message"] += f" {result['error']}"
    return result


def _call(module, function, *args, **kwargs):
    value = getattr(importlib.import_module(module), function)(*args, **kwargs)
    return value if isinstance(value, dict) else _module_result(value)


def _after(command, prefix):
    return re.sub(rf"^(?:{prefix})\s*", "", command, count=1, flags=re.I).strip()

def register(name, match_type, pattern, priority=100):
    """Decorator: @register("status", "exact", ("status", "/status"))"""
    def decorator(handler):
        command_rules.append({
            "name": name,
            "match_type": match_type,
            "pattern": pattern,
            "handler": handler,
            "priority": priority,
        })
        command_rules.sort(key=lambda rule: rule["priority"])
        return handler
    return decorator


def rule_matches(rule, cmd):
    match_type = rule["match_type"]
    pattern = rule["pattern"]

    if match_type == "exact":
        patterns = pattern if isinstance(pattern, tuple) else (pattern,)
        return cmd in patterns

    if match_type == "prefix":
        return cmd.startswith(pattern)  # str.startswith takes tuples natively

    if match_type == "contains":
        patterns = pattern if isinstance(pattern, tuple) else (pattern,)
        return any(p in cmd for p in patterns)

    if match_type == "regex":
        return re.match(pattern, cmd) is not None

    if match_type == "custom":
        return pattern(cmd)  #bool predicate

    raise ValueError(f"Unknown match type: {match_type}")


def dispatch(cmd):
    """Compatibility API: execute a command and return its matched rule name."""
    return dispatch_result(cmd).get("rule")


def dispatch_result(cmd, announce=True):
    """Shared result path for typed commands, voice and supported routine steps."""
    text = (cmd or "").strip()
    normalized = text.lower()
    result = fail("No command provided.", rule=None)
    with _dispatch_lock:
        if _closed:
            result = fail("Jarvis is shutting down.", rule=None)
        elif text:
            for rule in command_rules:
                try:
                    if not rule_matches(rule, normalized):
                        continue
                    value = rule["handler"](text)
                    result = value if isinstance(value, dict) else fail(f"The '{rule['name']}' command is not connected yet.")
                except Exception as e:
                    result = fail(f"Couldn't complete '{rule['name']}': {e}", error=str(e))
                result["rule"] = rule["name"]
                break
    if announce and text:
        _announce(result)
    return result


def which_rule(cmd):
    """Debug helper: which rule would fire, without running it."""
    cmd = (cmd or "").lower().strip()
    for rule in command_rules:
        if rule["name"] != "fallback" and rule_matches(rule, cmd):
            return rule["name"]
    return None


@register("stop", "regex", r'^(?:please\s+)?stop(?:\s+now)?[.!?]*$', priority=0)
def handle_stop(cmd):
    work = sys.modules.get("work_saver")
    cancelled = work is not None and work.cancel_overwrite()[0]
    return ok("Command mode off." + (" Pending profile overwrite cancelled." if cancelled else ""))


@register("status", "exact", ("status", "/status"), priority=10)
def handle_status(cmd):
    return _call("system_monitor", "status")


@register("open", "regex", r'^(open|please open|can you open|could you open)\b', priority=20)
def handle_open(cmd):
    target = _after(cmd, r"(?:open|please open|can you open|could you open)\b")
    return _call("App_launch", "launch_application", target)


@register("scan_for", "regex", r"^(?:(?:please|can you|could you)\s+)?scan for\b", priority=20)
def handle_scan_for(cmd):
    target = re.split("scan for", cmd, maxsplit=1, flags=re.I)[-1].strip()
    return _call("Find_file", "find_files", target)


@register("launch", "regex", r"^launch\b", priority=20)
def handle_launch(cmd):
    return _call("App_launch", "launch_application", _after(cmd, "launch"))


# status / quick info

@register("screenshot", "exact", ("screenshot", "/screenshot"), priority=11)
def handle_screenshot(cmd):
    print("screenshot: taken")


@register("summary", "exact", ("summary", "/summary"), priority=12)
def handle_summary(cmd):
    return _call("system_monitor", "status")


@register("clearreminders", "exact", ("clearreminders", "/clearreminders"), priority=13)
def handle_clearreminders(cmd):
    _ensure_workflows()
    return _reminders.cancel()


#apps control 

@register("addgame", "prefix", ("addgame", "/addgame"), priority=21)
def handle_addgame(cmd):
    g = cmd.replace("addgame", "").replace("/addgame", "").strip()
    if g:
        print(f"addgame: {g}")


@register("cursor", "prefix", ("cursor", "/cursor"), priority=22)
def handle_cursor(cmd):
    sub = cmd.replace("cursor", "").replace("/cursor", "").strip()
    print(f"cursor scheme: {sub}")


# browser / search 

@register("smart_search", "regex", r"^smart search\b", priority=30)
def handle_smart_search(cmd):
    return _call("web_search", "advanced_search", _after(cmd, "smart search"))


@register("go_to", "prefix", "go to ", priority=31)
def handle_go_to(cmd):
    url = _after(cmd, "go to")
    usage = "Provide an HTTP or HTTPS address, for example: go to example.com."
    if "://" not in url:
        if re.match(r"^[a-z][a-z0-9+.-]*:", url, re.I) and not re.match(r"^[^/:\s]+:\d+(?:[/?#]|$)", url):
            return fail(usage)
        url = "https://" + url
    try:
        parsed = urlparse(url)
        if (parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname or
                any(c.isspace() or ord(c) < 32 for c in url) or parsed.port == 0):
            return fail(usage)
    except ValueError:
        return fail(usage)
    return ok(f"Opened {url}.", url=url) if webbrowser.open_new_tab(url) else fail("The browser did not accept that address.")


@register("click", "prefix", "click ", priority=32)
def handle_click(cmd):
    target = cmd.replace("click ", "", 1).strip()
    print(f"click: {target}")


@register("browse", "regex", r"^(?:(?:please|can you|could you)\s+)?browse\b", priority=30)
def handle_browse(cmd):
    q = re.split("browse", cmd, maxsplit=1, flags=re.I)[-1].strip()
    return _call("web_search", "normal_search", q)


@register("web_search", "regex", r"^(?:search(?: for)?|web search)\b", priority=30)
def handle_web_search(cmd):
    return _call("web_search", "normal_search", _after(cmd, r"search(?: for)?|web search"))


# window / system controls 

@register("snap", "contains", "snap", priority=40)
def handle_snap(cmd):
    print("snap: win+shift+s")


@register("close_window", "contains", "close window", priority=41)
def handle_close_window(cmd):
    print("close window: alt+backspace")


@register("change_window", "contains", "change window", priority=42)
def handle_change_window(cmd):
    print("change window: alt+tab")


@register("enter", "contains", "enter", priority=43)
def handle_enter(cmd):
    print("key: enter")


@register("lock", "regex", r'.*\block\b', priority=44)
def handle_lock(cmd):
    print("lock screen")


@register("battery", "contains", ("battery status", "battery"), priority=45)
def handle_battery(cmd):
    return _call("system_monitor", "status", battery_only=True)


@register("mute_volume", "contains", "mute", priority=46)
def handle_mute_volume(cmd):
    print("volume: muted")


@register("media_next", "custom",
          lambda cmd: any(p in cmd for p in ("next track", "skip song", "skip track", "next song")),
          priority=47)
def handle_media_next(cmd):
    return _call("Spotify", "control", "next")


@register("media_prev", "custom",
          lambda cmd: any(p in cmd for p in ("previous track", "last track", "rewind", "go back a track")),
          priority=48)
def handle_media_prev(cmd):
    return _call("Spotify", "control", "previous")


@register("media_play_pause", "custom",
          lambda cmd: any(p in cmd for p in (
              "pause the video", "pause the music", "pause that",
              "resume the video", "resume playback", "play the video",
              "unpause", "pause music", "resume music")),
          priority=49)
def handle_media_play_pause(cmd):
    if "video" in cmd.lower():
        return fail("Video playback control is not connected. Music commands control Spotify.")
    action = "resume" if re.search(r"resume|unpause|play", cmd, re.I) else "pause"
    return _call("Spotify", "control", action)


@register("wifi_off", "contains",
          ("wifi off", "turn off wifi", "turn wifi off"),
          priority=50)
def handle_wifi_off(cmd):
    return _module_result(wireless.wifi_off())


@register("wifi_on", "contains",
          ("wifi on", "turn on wifi", "turn wifi on"),
          priority=51)
def handle_wifi_on(cmd):
    return _module_result(wireless.wifi_on())


@register("wifi_toggle", "contains",
          "toggle wifi",
          priority=52)
def handle_wifi_toggle(cmd):
    return _module_result(wireless.wifi_toggle())


@register("overlay", "exact", ("overlay", "/overlay", "screen overlay"), priority=53)
def handle_overlay(cmd):
    print("opening screen overlay")

@register("bluetooth_off", "contains",
          ("bluetooth off", "turn off bluetooth", "turn bluetooth off"),
          priority=54)
def handle_bluetooth_off(cmd):
    return _module_result(wireless.bluetooth_off())


@register("bluetooth_on", "contains",
          ("bluetooth on", "turn on bluetooth", "turn bluetooth on"),
          priority=55)
def handle_bluetooth_on(cmd):
    return _module_result(wireless.bluetooth_on())

@register("bluetooth_toggle", "contains",
          "toggle bluetooth",
          priority=56)
def handle_bluetooth_toggle(cmd):
    return _module_result(wireless.bluetooth_toggle())


@register("time", "custom",
          lambda cmd: re.search(r'\btime\b', cmd) is not None or "date and time" in cmd,
          priority=57)
def handle_time(cmd):
    return ok(datetime.now().strftime("It is %H:%M on %A, %d %B %Y."))


@register("system_status", "contains", ("system status", "check cpu and ram"), priority=58)
def handle_system_status(cmd):
    return _call("system_monitor", "status")


@register("monitoring_on", "exact", ("monitoring on", "start monitoring"), priority=15)
def handle_monitoring_on(cmd):
    return _call("system_monitor", "start")


@register("monitoring_off", "exact", ("monitoring off", "stop monitoring"), priority=15)
def handle_monitoring_off(cmd):
    return _call("system_monitor", "stop")


@register("wifi_status", "exact", ("wifi status", "wi-fi status"), priority=15)
def handle_wifi_status(cmd):
    return _module_result(wireless.wifi_status())


@register("bluetooth_status", "exact", "bluetooth status", priority=15)
def handle_bluetooth_status(cmd):
    return _module_result(wireless.bluetooth_status())


@register("spam_key", "contains", "spam", priority=59)
def handle_spam_key(cmd):
    print("spam key until esc")


@register("flip_coin", "contains", "flip a coin", priority=60)
def handle_flip_coin(cmd):
    print("coin flip: TODO")


@register("sort_folder", "contains", ("sort folder", "short folder"), priority=61)
def handle_sort_folder(cmd):
    print("sort folder")


@register("eye_track", "contains", ("eye track", "i track", "eye tracking"), priority=62)
def handle_eye_track(cmd):
    print("eye tracking: TODO")


@register("solve", "contains", "solve", priority=63)
def handle_solve(cmd):
    expr = cmd.split("solve")[-1].strip()
    print(f"solve: {expr}")


@register("color_scheme", "contains", ("color", "colour"), priority=64)
def handle_color_scheme(cmd):
    print("key: alt+q")


@register("find", "regex", r'^(?:(?:please|can you|could you)\s+)?find\b', priority=20)
def handle_find(cmd):
    q = re.split(r"\bfind\b", cmd, maxsplit=1, flags=re.I)[-1].strip()
    return _call("Find_file", "find_files", q)


@register("code_window", "regex", r'.*\bcode\b', priority=66)
def handle_code_window(cmd):
    print("open input window")


@register("clean", "regex", r'.*\bclean\b', priority=67)
def handle_clean(cmd):
    print("cleanup: TODO")


@register("writee", "contains", "writee", priority=68)
def handle_writee(cmd):
    print("write: TODO")


# work profiles

@register("pause_work", "regex", r"^(?:please )?(?:pause work\b|pw$)", priority=-5)
def handle_pause_work(cmd):
    return _call("work_saver", "pause_work", ask_text=_ask_text)


@register("continue_work", "regex", r"^(?:please )?(?:(?:continue|resume) work$|cw$)", priority=-5)
def handle_continue_work(cmd):
    return _call("work_saver", "continue_work")


@register("save_work", "regex", r"^(?:please )?(?:save work\b|sw$)", priority=-5)
def handle_save_work(cmd):
    name = _after(cmd, r"(?:please )?(?:save work\b|sw\b)")
    name = re.sub(r"^as\s+", "", name, flags=re.I)
    if not name:
        return fail("Name the profile, for example: save work Project Alpha.")
    return _call("work_saver", "save_work", name=name, ask_text=_ask_text)


@register("resume_profile", "regex",
          r"^resume (?!music\b|spotify\b|playback\b|the (?:music|video)\b)(?:profile )?.+", priority=-5)
def handle_resume_profile(cmd):
    return _call("work_saver", "load_work", _after(cmd, r"resume(?: profile)?"))


@register("overwrite", "exact", "overwrite", priority=-15)
def handle_overwrite(cmd):
    return _call("work_saver", "handle_overwrite_confirm")


@register("cancel", "exact", ("cancel", "no", "never mind", "nevermind"), priority=-15)
def handle_cancel(cmd):
    return _call("work_saver", "cancel_overwrite")


# reminders / checklist 

@register("my_reminders", "exact", ("my reminders", "remind me again", "list reminders", "show reminders"), priority=-30)
def handle_my_reminders(cmd):
    _ensure_workflows()
    if _reminders.store.error:
        return fail(_reminders.store.error)
    items = _reminders.items()
    lines = [f"{i}. {datetime.fromtimestamp(item['due']).strftime('%Y-%m-%d %H:%M')}: {item['text']}"
             for i, item in enumerate(items, 1)]
    return ok("Reminders:\n" + "\n".join(lines) if items else "No reminders saved.", reminders=items)


@register("remind_me", "regex", r"^(?:remind me|set (?:a )?timer|timer|remember (?!that\b))", priority=-30)
def handle_remind_me(cmd):
    _ensure_workflows()
    absolute = re.fullmatch(r"remind me at (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) to (.+)", cmd, re.I)
    relative = re.fullmatch(r"(?:remind me in|set (?:a )?timer for|timer) (a|an|\d+(?:\.\d+)?) "
                            r"(seconds?|minutes?|hours?|days?)(?: to (.+))?", cmd, re.I)
    try:
        if absolute:
            due = datetime.strptime(absolute[1], "%Y-%m-%d %H:%M").timestamp()
            text = absolute[2].strip()
        elif relative:
            amount = 1 if relative[1].lower() in {"a", "an"} else float(relative[1])
            factor = {"second": 1, "minute": 60, "hour": 3600, "day": 86400}[relative[2].lower().rstrip("s")]
            due = time.time() + amount * factor
            text = (relative[3] or "Timer finished").strip()
        else:
            return fail("Use 'remind me in 10 minutes to stretch', 'timer 5 minutes', or 'remind me at YYYY-MM-DD HH:MM to message'.")
        delay = due - time.time()
        if not math.isfinite(due) or not 0 < delay <= 365 * 86400:
            return fail("Reminder time must be in the future and within 365 days.")
        return _reminders.add(text, due)
    except (ValueError, OverflowError, OSError) as e:
        return fail(f"Invalid reminder date or duration: {e}")


@register("cancel_reminder", "regex", r"^(?:cancel|delete|clear)(?: all)? reminders?(?: \d+)?$", priority=-30)
def handle_cancel_reminder(cmd):
    _ensure_workflows()
    match = re.fullmatch(r"(?:cancel|delete|clear) (?:reminders? (\d+)|(?:all )?reminders)", cmd, re.I)
    if match is None:
        return fail("Give a reminder number, for example 'cancel reminder 1', or say 'cancel all reminders'.")
    return _reminders.cancel(int(match[1]) if match[1] else None)


@register("clear_checklist", "contains", "clear checklist", priority=82)
def handle_clear_checklist(cmd):
    print("checklist: confirm to clear")


@register("delete_profile", "contains", "delete profile", priority=83)
def handle_delete_profile(cmd):
    name = cmd.split("delete profile")[-1].strip()
    print(f"delete profile: {name}")


@register("confirm", "exact", ("confirm", "yes"), priority=-15)
def handle_confirm(cmd):
    return _call("work_saver", "handle_overwrite_confirm")


#  game mode

@register("game_mode", "contains", "game mode", priority=90)
def handle_game_mode(cmd):
    print("game mode: on")


@register("game_restore_yes", "custom", lambda cmd: "yes" in cmd, priority=91)
def handle_game_restore_yes(cmd):
    print("game restore: yes (needs pending-restore state)")


@register("game_restore_no", "custom", lambda cmd: "no" in cmd, priority=92)
def handle_game_restore_no(cmd):
    print("game restore: no (needs pending-restore state)")


# screen / image 

@register("lms", "contains", "lms", priority=100)
def handle_lms(cmd):
    print("lms: TODO")


@register("screen_tags", "contains", ("what's on my screen", "whats on my screen"), priority=101)
def handle_screen_tags(cmd):
    print("screen tags: TODO")


@register("screen_text", "contains", ("get text from screen", "read screen"), priority=102)
def handle_screen_text(cmd):
    print("screen text: TODO")


@register("upload_image", "contains", "upload image", priority=103)
def handle_upload_image(cmd):
    print("upload image: TODO")


@register("analyse_image", "contains", ("analyse image", "get text from image"), priority=104)
def handle_analyse_image(cmd):
    mode = "text" if "text" in cmd else "tags"
    print(f"analyse image: {mode}")


# info / small talk 

@register("weather", "contains", "weather", priority=110)
def handle_weather(cmd):
    print("weather: TODO")


@register("news", "contains", "news", priority=111)
def handle_news(cmd):
    print("news: TODO")


@register("convert", "contains", "convert", priority=112)
def handle_convert(cmd):
    q = cmd.split("convert")[-1].strip()
    print(f"convert: {q}")


@register("translate", "contains", "translate", priority=113)
def handle_translate(cmd):
    print("translate: TODO")


@register("brief_me", "contains", "brief me", priority=114)
def handle_brief_me(cmd):
    print("brief me: TODO")


@register("current_state", "contains", ("what am i doing", "current state"), priority=115)
def handle_current_state(cmd):
    print("current state: TODO")


@register("activity_summary", "contains", ("activity summary", "what have i been doing"), priority=116)
def handle_activity_summary(cmd):
    print("activity summary: TODO")


@register("birthday", "contains", ("happy birthday", "birthday jarvis"), priority=117)
def handle_birthday(cmd):
    print("birthday: TODO")


@register("thanks", "contains", "thank", priority=118)
def handle_thanks(cmd):
    print("acknowledged")


@register("how_old", "contains", "how old are you", priority=119)
def handle_how_old(cmd):
    print("age: TODO")


@register("talk_ask_chat", "contains", ("talk", "ask", "chat"), priority=120)
def handle_talk_ask_chat(cmd):
    q = cmd.replace("talk", "").replace("ask", "").replace("chat", "").strip()
    print(f"chat: {q}")


# spotify 

@register("play_usual", "exact", ("play the usual", "usual playlist"), priority=25)
def handle_play_usual(cmd):
    return _call("Spotify", "play_usual")


@register("play_query", "custom",
          lambda cmd: re.match(r"^play\b", cmd) is not None and not cmd.startswith("play the video"),
          priority=25)
def handle_play_query(cmd):
    q = _after(cmd, r"play(?: (?:song|track))?\b")
    return _call("Spotify", "search_and_play", q) if q else _call("Spotify", "control", "resume")


@register("pause_music", "contains", ("pause music", "pause spotify"), priority=89)
def handle_pause_music(cmd):
    return _call("Spotify", "control", "pause")


@register("resume_music", "contains", ("resume music", "resume spotify"), priority=89)
def handle_resume_music(cmd):
    return _call("Spotify", "control", "resume")


@register("next_song", "contains", ("next song", "next track", "skip"), priority=89)
def handle_next_song(cmd):
    return _call("Spotify", "control", "next")


@register("prev_song", "contains", ("previous song", "prev song"), priority=89)
def handle_prev_song(cmd):
    return _call("Spotify", "control", "previous")


@register("shuffle", "contains", "shuffle", priority=89)
def handle_shuffle(cmd):
    return _call("Spotify", "control", "shuffle")


@register("volume_up", "contains", "volume up", priority=89)
def handle_volume_up(cmd):
    return _call("Spotify", "control", "volume up")


@register("volume_down", "contains", "volume down", priority=89)
def handle_volume_down(cmd):
    return _call("Spotify", "control", "volume down")


@register("now_playing", "contains", ("what's playing", "whats playing", "current song", "now playing"), priority=89)
def handle_now_playing(cmd):
    return _call("Spotify", "now_playing")


# clipboard / documents 

@register("clipboard", "contains",
          ("clipboard", "what did i copy", "search clipboard", "summarise clipboard",
           "fix this", "explain clipboard"),
          priority=150)
def handle_clipboard(cmd):
    print("clipboard: TODO")


@register("upload_document", "contains", ("upload document", "upload timetable"), priority=151)
def handle_upload_document(cmd):
    print("upload document: TODO")


#automations 

@register("automations_status", "contains", ("my automations", "automation status"), priority=160)
def handle_automations_status(cmd):
    print("automations: TODO")


@register("forget_automation", "prefix", "forget automation", priority=161)
def handle_forget_automation(cmd):
    keyword = cmd.split("forget automation", 1)[-1].strip()
    print(f"forget automation: {keyword}")


# research / corrector 

@register("deep_research", "regex",
          r"^(?:deep search|deep research|research this|look into this properly|investigate)\b",
          priority=30)
def handle_deep_research(cmd):
    query = _after(cmd, "deep search|deep research|research this|look into this properly|investigate")
    return _call("web_search", "advanced_search", query)


@register("corrector_on", "custom",
          lambda cmd: any(t in cmd for t in
                           ("typing character on", "start corrector", "typing corrector on", "autocorrect on")),
          priority=171)
def handle_corrector_on(cmd):
    print("corrector: on")


@register("corrector_off", "custom",
          lambda cmd: any(t in cmd for t in
                           ("typing character of", "stop corrector", "typing corrector off", "autocorrect off")),
          priority=172)
def handle_corrector_off(cmd):
    print("corrector: off")


# memory 

@register("recall_memory", "regex", r"what do you remember about (.+)", priority=180)
def handle_recall_memory(cmd):
    topic = re.search(r"what do you remember about (.+)", cmd, re.I).group(1).strip()
    print(f"recall: {topic}")


@register("remember_that", "regex", r"remember that (.+)", priority=181)
def handle_remember_that(cmd):
    fact = re.match(r"remember that (.+)", cmd, re.I).group(1).strip()
    print(f"remember: {fact}")


@register("forget_fact", "regex", r"forget (.+)", priority=182)
def handle_forget_fact(cmd):
    q = re.match(r"forget (.+)", cmd, re.I).group(1).strip()
    print(f"forget: {q}")


ROUTINE_RULES = {
    "status", "summary", "system_status", "battery", "time", "open", "launch", "find", "scan_for",
    "web_search", "browse", "go_to", "smart_search", "deep_research", "wifi_status", "bluetooth_status",
    "play_usual", "play_query", "pause_music", "resume_music", "next_song", "prev_song", "shuffle",
    "volume_up", "volume_down", "now_playing", "media_next", "media_prev", "media_play_pause",
}


def _routine_error(commands):
    for command in commands:
        name = which_rule(command)
        if name not in ROUTINE_RULES or (name == "media_play_pause" and "video" in command.lower()):
            return f"Unsupported routine step: '{command}'. Use existing app, file, search, status or Spotify commands."
    return None


@register("routine_save", "regex", r"^save routine\b", priority=-40)
def handle_routine_save(cmd):
    _ensure_workflows()
    match = re.fullmatch(r"save routine\s+(.+?)\s*:\s*(.+)", cmd, re.I)
    if not match:
        return fail("Use 'save routine morning check: system status; open notepad'.")
    commands = [command.strip() for command in match[2].split(";")]
    if any(not command for command in commands):
        return fail("Each routine step needs a command.")
    error = _routine_error(commands)
    return fail(error) if error else _routines.save(match[1], commands)


@register("routine_list", "exact", ("list routines", "my routines", "show routines"), priority=-40)
def handle_routine_list(cmd):
    _ensure_workflows()
    if _routines.store.error:
        return fail(_routines.store.error)
    names = sorted(_routines.store.data)
    return ok("Routines:\n" + "\n".join(names) if names else "No routines saved.")


@register("routine_action", "regex", r"^(?:show|run|delete) routine\b", priority=-40)
def handle_routine_action(cmd):
    _ensure_workflows()
    if _routines.store.error:
        return fail(_routines.store.error)
    match = re.fullmatch(r"(show|run|delete) routine\s+(.+)", cmd, re.I)
    if not match:
        return fail("Give the routine name, for example: run routine morning check.")
    name = routine_name(match[2])
    commands = _routines.store.data.get(name)
    if commands is None:
        return fail(f"No routine called '{name}'.")
    action = match[1].lower()
    if action == "delete":
        return _routines.delete(name)
    if action == "show":
        return ok(f"Routine '{name}':\n" + "\n".join(f"{i}. {command}" for i, command in enumerate(commands, 1)))
    error = _routine_error(commands)
    if error:
        return fail(error)
    steps = []
    for command in commands:
        result = dispatch_result(command, announce=False)
        steps.append(result)
        if not result["success"]:
            return fail(f"Routine '{name}' stopped at step {len(steps)}: {result['message']}", steps=steps)
    return ok(f"Routine '{name}' completed:\n" + "\n".join(f"{i}. {step['message']}" for i, step in enumerate(steps, 1)),
              speech=f"Routine '{name}' completed with {len(steps)} steps.", steps=steps)


#  exams / quiz / todos 

@register("add_exam", "custom",
          lambda cmd: any(t in cmd for t in ("add exam", "add an exam", "new exam")),
          priority=190)
def handle_add_exam(cmd):
    print("add exam: open window")


@register("quiz_me", "regex", r"(quiz me on|test me on|viva prep)\s+(.+)", priority=191)
def handle_quiz_me(cmd):
    topic = re.search(r"(quiz me on|test me on|viva prep)\s+(.+)", cmd, re.I).group(2).strip()
    print(f"quiz me: {topic}")


@register("jarvis_todos", "regex", r"(what are my jarvis todos|jarvis todo list)", priority=192)
def handle_jarvis_todos(cmd):
    print("jarvis todos: TODO")


# fallback: nothing matched, hand off to the LLM/agent path 

@register("fallback", "custom", lambda cmd: True, priority=9999)
def handle_fallback(cmd):
    return fail(f"No connected command matches '{cmd}'. AI conversation is available separately from the Convo menu.")
def handle_voice_command(command):
    print(f"\nYou: {command}")
    return dispatch_result(command)


def main():
    import GUI_Tray     
    GUI_Tray.main()


if __name__ == "__main__":
    main()
