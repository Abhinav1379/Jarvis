import os
import json
import re
import uuid
import threading
import datetime

from workflows import write_json

_HERE = os.path.dirname(os.path.abspath(__file__))
CHATS_DIR = os.path.join(_HERE, "chats")
INDEX_PATH = os.path.join(CHATS_DIR, "index.json")

# One coarse lock guards every read-modify-write. Convo traffic is a
# handful of messages a minute at most (desktop + Telegram, one user) —
# a single lock keeps the file operations simple and safe without
# needing per-conversation locking.
_lock = threading.Lock()

TITLE_PREVIEW_LEN = 40
DEFAULT_TITLE = "New chat"


def _now():
    return datetime.datetime.now().isoformat(timespec="seconds")


def _ensure_dirs():
    os.makedirs(CHATS_DIR, exist_ok=True)


def _conv_path(conv_id):
    if not isinstance(conv_id, str) or not re.fullmatch(r"[a-f0-9]{12}", conv_id):
        raise ValueError("Invalid conversation identifier")
    return os.path.join(CHATS_DIR, f"{conv_id}.json")


def _load_index():
    _ensure_dirs()
    try:
        with open(INDEX_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return []
    if not isinstance(data, list):
        raise ValueError("Chat index must be a list; repair it before changing chats")
    seen = set()
    for entry in data:
        if not isinstance(entry, dict) or any(not isinstance(entry.get(key), str)
                for key in ("id", "title", "created_at", "updated_at")):
            raise ValueError("Invalid chat index entry; repair it before changing chats")
        _conv_path(entry["id"])
        if entry["id"] in seen:
            raise ValueError("Duplicate conversation identifier in chat index")
        seen.add(entry["id"])
    return data


def _save_index(items):
    _ensure_dirs()
    write_json(INDEX_PATH, items)


def _save_conversation(conv):
    # Callers hold the lock through both writes; read invalid state before writing anything.
    items = _load_index()
    for entry in items:
        if entry["id"] == conv["id"]:
            entry["title"] = conv["title"]
            entry["updated_at"] = conv["updated_at"]
            break
    else:
        items.append({key: conv[key] for key in ("id", "title", "created_at", "updated_at")})
    items.sort(key=lambda e: e["updated_at"], reverse=True)
    write_json(_conv_path(conv["id"]), conv)
    _save_index(items)


def create_conversation(title=None):
    """Create a new, empty conversation and return its id."""
    if title is not None and not isinstance(title, str):
        raise ValueError("Conversation title must be text")
    _ensure_dirs()
    conv_id = uuid.uuid4().hex[:12]
    now = _now()
    conv = {
        "id": conv_id,
        "title": title or DEFAULT_TITLE,
        "created_at": now,
        "updated_at": now,
        "provider": None,
        "model": None,
        "messages": [],
    }
    with _lock:
        _save_conversation(conv)
    return conv_id


def get_conversation(conv_id):
    """Full conversation dict (including messages), or None if missing."""
    if not conv_id:
        return None
    try:
        with open(_conv_path(conv_id), "r", encoding="utf-8") as f:
            conv = json.load(f)
        if (not isinstance(conv, dict) or conv.get("id") != conv_id or
                any(not isinstance(conv.get(key), str) for key in ("title", "created_at", "updated_at")) or
                not isinstance(conv.get("messages"), list) or
                any(not isinstance(message, dict) or not isinstance(message.get("role"), str) or
                    not isinstance(message.get("content"), str) for message in conv["messages"])):
            raise ValueError("Invalid conversation data; existing file was preserved")
        return conv
    except FileNotFoundError:
        return None
    except Exception as e:
        print(f"chat_store: could not read {conv_id}: {e}")
        return None


def list_conversations():
    """Lightweight list for sidebars/search: id, title, timestamps —
    newest first. Does not open every conversation file."""
    try:
        return _load_index()
    except (OSError, ValueError, RecursionError) as e:
        print(f"chat_store: could not load index: {e}")
        return []


def append_message(conv_id, role, content, provider=None, model=None):
    """Append one message to a conversation. Returns False if the
    conversation doesn't exist."""
    if not isinstance(role, str) or not isinstance(content, str):
        raise ValueError("Message role and content must be text")
    with _lock:
        conv = get_conversation(conv_id)
        if conv is None:
            return False
        now = _now()
        msg = {"role": role, "content": content, "ts": now}
        if provider:
            msg["provider"] = provider
        if model:
            msg["model"] = model
        conv["messages"].append(msg)
        conv["updated_at"] = now
        if role == "assistant":
            if provider:
                conv["provider"] = provider
            if model:
                conv["model"] = model
        if role == "user" and conv["title"] in (None, "", DEFAULT_TITLE):
            conv["title"] = content.strip()[:TITLE_PREVIEW_LEN] or DEFAULT_TITLE
        _save_conversation(conv)
    return True


def rename_conversation(conv_id, new_title):
    with _lock:
        conv = get_conversation(conv_id)
        if conv is None:
            return False
        new_title = (new_title or "").strip()
        if new_title:
            conv["title"] = new_title
        conv["updated_at"] = _now()
        _save_conversation(conv)
    return True


def delete_conversation(conv_id):
    with _lock:
        try:
            path = _conv_path(conv_id)
            items = _load_index()
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
        except Exception as e:
            print(f"chat_store: could not delete {conv_id}: {e}")
            return False
        items = [e for e in items if e["id"] != conv_id]
        _save_index(items)
    return True
