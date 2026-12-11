import re
import time
import difflib
import threading

try:
    import speech_recognition as sr
except (ImportError, OSError):
    sr = None
try:
    import pyttsx3
except (ImportError, OSError):
    pyttsx3 = None


WAKE_WORDS = ("jarvis", "jarvi", "jarvish", "charvis", "jarvus", "jervis", "jarvez")
WAKE_WORD_SIMILARITY = 0.72

# idle: short windows so we react fast to the wake word
IDLE_LISTEN_TIMEOUT = 4
# command loop: a bit longer, you're mid-sentence giving orders
CMD_LISTEN_TIMEOUT = 5
PHRASE_TIME_LIMIT = 8
AMBIENT_NOISE_DURATION = 1.0

# how long the command loop waits with no command before dropping back to idle
COMMAND_MODE_TIMEOUT = 25

_state_lock = threading.Lock()
_listening_enabled = True
_speaking_enabled = True

_listen_thread = None
_stop_event = None
_recognizer = sr.Recognizer() if sr else None
if _recognizer is not None:
    _recognizer.operation_timeout = 10
_microphone = None
_noise_adjusted = False
_service_error_reported = False

_tts_lock = threading.Lock()
_tts_active = threading.Event()
_tts_epoch = 0


def is_listening_enabled():
    with _state_lock:
        return _listening_enabled


def is_speaking_enabled():
    with _state_lock:
        return _speaking_enabled


def set_listening(enabled):
    global _listening_enabled
    with _state_lock:
        _listening_enabled = bool(enabled)


def set_speaking(enabled):
    global _speaking_enabled
    with _state_lock:
        _speaking_enabled = bool(enabled)


def set_voice(enabled):
    set_listening(enabled)
    set_speaking(enabled)


def speak(text):
    global _tts_epoch
    if not text or not is_speaking_enabled():
        return
    if pyttsx3 is None:
        return
    with _tts_lock:
        if not is_speaking_enabled():
            return
        engine = None
        _tts_epoch += 1
        _tts_active.set()
        try:
            engine = pyttsx3.init()
            engine.say(text)
            engine.runAndWait()
        except Exception as e:
            print(f"speak() failed: {e}")
        finally:
            if engine is not None:
                try:
                    engine.stop()
                except Exception as e:
                    print(f"speech cleanup failed: {e}")
            _tts_active.clear()


def _greeting():
    h = time.localtime().tm_hour
    if h < 12:
        return "Good morning."
    if h < 18:
        return "Good afternoon."
    return "Good evening."


def _strip_wake_word(text):
    """Return the text AFTER the wake word if one is present, else None.

    '' means the wake word was said alone (bare wake, no inline command).
    A non-empty string means an inline command like 'jarvis open spotify'.
    """
    words = text.split()
    for i, word in enumerate(words):
        cleaned = word.lower().strip(".,!?")
        for alias in WAKE_WORDS:
            if difflib.SequenceMatcher(None, cleaned, alias).ratio() >= WAKE_WORD_SIMILARITY:
                remainder = words[i + 1:]
                return " ".join(remainder).strip()
    return None


def _is_stop(text):
    return re.fullmatch(r'(?:please\s+)?stop(?:\s+now)?[.!?]*', text.strip(), re.I) is not None


def _listen_once(source, timeout):
    """Discard captures overlapping speech, including asynchronous reminders."""
    global _service_error_reported
    if _tts_active.is_set():
        time.sleep(0.05)
        return None
    epoch = _tts_epoch
    try:
        audio = _recognizer.listen(
            source, timeout=timeout, phrase_time_limit=PHRASE_TIME_LIMIT
        )
    except sr.WaitTimeoutError:
        return None
    if _tts_active.is_set() or epoch != _tts_epoch:
        return None
    try:
        text = _recognizer.recognize_google(audio)
        _service_error_reported = False
        return text if not _tts_active.is_set() and epoch == _tts_epoch else None
    except sr.UnknownValueError:
        return None
    except sr.RequestError as e:
        if not _service_error_reported:
            print(f"Speech service unavailable: {e}. Typed commands remain available.")
            _service_error_reported = True
        return None


def _dispatch(on_command, text):
    try:
        on_command(text)
    except Exception as e:
        print(f"voice command handler failed: {e}")


def _session(on_command, source, stop_event):
    """PHASE 1 idle (wait for wake word) -> PHASE 2 command loop.

    Mirrors the old jarvis.py main_loop: once woken, stay in the command
    loop taking orders WITHOUT the wake word until 'stop' or an idle timeout.
    """
    # ---- PHASE 1: IDLE, wait for wake word ----
    while not stop_event.is_set() and is_listening_enabled():
        text = _listen_once(source, IDLE_LISTEN_TIMEOUT)
        if stop_event.is_set() or not is_listening_enabled():
            return
        if not text:
            continue

        remainder = _strip_wake_word(text)
        if remainder is None:
            continue  # no wake word this utterance — keep idling

        # ---- wake word heard ----
        speak(_greeting())
        if stop_event.is_set() or not is_listening_enabled():
            return

        # inline command, e.g. "jarvis open spotify"
        if remainder:
            _dispatch(on_command, remainder)
            if _is_stop(remainder):
                continue

        # ---- PHASE 2: COMMAND LOOP (no wake word needed) ----
        last_cmd = time.monotonic()
        while not stop_event.is_set() and is_listening_enabled():
            if time.monotonic() - last_cmd > COMMAND_MODE_TIMEOUT:
                break  # went quiet — drop back to idle

            query = _listen_once(source, CMD_LISTEN_TIMEOUT)
            if stop_event.is_set() or not is_listening_enabled():
                return
            if not query or not query.strip():
                continue

            if _strip_wake_word(query.split()[0]) is not None:
                query = _strip_wake_word(query)
                if not query:
                    continue

            print(f"You said: {query}")

            if _is_stop(query):
                _dispatch(on_command, query)
                break  # back to PHASE 1

            last_cmd = time.monotonic()
            _dispatch(on_command, query)
        # loop broke -> fall through to idle again


def _listen_loop(on_command, stop_event):
    global _microphone, _noise_adjusted

    while not stop_event.is_set():
        if not is_listening_enabled():
            stop_event.wait(timeout=0.2)
            continue

        try:
            if _microphone is None:
                _microphone = sr.Microphone()
        except Exception as e:
            print(f"no microphone available: {e}")
            stop_event.wait(timeout=2.0)
            continue

        try:
            with _microphone as source:
                if not _noise_adjusted:
                    _recognizer.adjust_for_ambient_noise(
                        source, duration=AMBIENT_NOISE_DURATION
                    )
                    _noise_adjusted = True
                _session(on_command, source, stop_event)
        except Exception as e:
            print(f"microphone error: {e}")
            _microphone = None
            _noise_adjusted = False
            stop_event.wait(timeout=2.0)


def start_listening(on_command):
    global _listen_thread, _stop_event, _service_error_reported
    if _listen_thread is not None and _listen_thread.is_alive():
        if _stop_event is not None and _stop_event.is_set():
            return False, "Voice input is still stopping; try again shortly."
        return True, "Voice input is already running."
    if sr is None:
        return False, "Voice input unavailable: install SpeechRecognition and PyAudio. Typed commands remain available."
    try:
        sr.Microphone.get_pyaudio()
    except (ImportError, AttributeError, OSError) as e:
        return False, f"Voice input unavailable: {e}. Typed commands remain available."
    _stop_event = threading.Event()
    _service_error_reported = False
    _listen_thread = threading.Thread(
        target=_listen_loop, args=(on_command, _stop_event), daemon=True
    )
    try:
        _listen_thread.start()
    except RuntimeError as e:
        _listen_thread = None
        return False, f"Voice input couldn't start: {e}. Typed commands remain available."
    return True, "Voice input started."


def stop_listening():
    global _listen_thread, _microphone, _noise_adjusted
    if _stop_event is not None:
        _stop_event.set()
    if _listen_thread is not None:
        if _listen_thread.is_alive() and _listen_thread is not threading.current_thread():
            _listen_thread.join(timeout=2)
        if _listen_thread.is_alive():
            return False, "Voice input is still stopping."
    _listen_thread = None
    _microphone = None
    _noise_adjusted = False
    return True, "Voice input stopped."


def shutdown():
    stop_listening()
    set_voice(False)
