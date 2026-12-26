"""Publish one text or photo to the Dead Flyers Telegram channel."""
import argparse
import hashlib
import html
import json
import mimetypes
import os
from pathlib import Path
import random
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
CHANNEL = "@deadflyers"
CAPTION = "🪽🩶"
EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


def read_list(path):
    if not path.exists():
        return []
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, list):
        raise ValueError(f"{path.name} must contain a JSON array")
    return value


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    temporary.replace(path)


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def format_text(post):
    """Escape plain text and allow only explicit, balanced bold markup."""
    if isinstance(post, str) and post.strip():
        return html.escape(post.strip(), quote=False)
    if not isinstance(post, dict) or set(post) != {"html"} or not isinstance(post["html"], str):
        raise ValueError("Text posts must be nonempty strings or objects with an html string")
    source = post["html"].strip()
    if not source:
        raise ValueError("Formatted text must not be empty")
    result = []
    bold = False
    for part in re.split(r"(<b>|</b>)", source):
        if part == "<b>":
            if bold:
                raise ValueError("Nested bold tags are not supported")
            bold = True
            result.append(part)
        elif part == "</b>":
            if not bold:
                raise ValueError("Unmatched bold closing tag")
            bold = False
            result.append(part)
        else:
            decoded = re.sub(r"&(?:amp|lt|gt|quot);|&#(?:[0-9]+|x[0-9a-fA-F]+);",
                             lambda match: html.unescape(match.group()), part)
            result.append(html.escape(decoded, quote=False))
    if bold or not re.sub(r"</?b>", "", source).strip():
        raise ValueError("Bold tags must be balanced and contain text")
    return "".join(result)


def post_key(post):
    if isinstance(post, str):
        return digest(post.strip().encode("utf-8"))
    rendered = html.unescape(re.sub(r"</?b>", "", format_text(post)))
    return digest(rendered.strip().encode("utf-8"))


def candidates(root, kind):
    """Return unique (content key, value) pairs in source order."""
    result = {}
    if kind == "text":
        for post in read_list(root / "posts.json"):
            format_text(post)
            post = post.strip() if isinstance(post, str) else post
            result.setdefault(post_key(post), post)
    elif kind == "photo":
        folder = root / "photos"
        for path in sorted(folder.iterdir()):
            if path.is_file() and path.suffix.lower() in EXTENSIONS:
                result.setdefault(digest(path.read_bytes()), path)
    else:
        raise ValueError("Unknown publication kind")
    if not result:
        raise ValueError(f"No {kind} items available")
    return result


def used_keys(root, kind, raw, items):
    """Accept the original index/filename state format on the first run."""
    keys = set()
    posts = read_list(root / "posts.json") if kind == "text" else []
    by_name = {}
    if kind == "photo":
        for path in (root / "photos").iterdir():
            if path.is_file() and path.suffix.lower() in EXTENSIONS:
                by_name[path.name] = digest(path.read_bytes())
    for entry in raw:
        if isinstance(entry, str) and entry.startswith("sha256:"):
            keys.add(entry)
        elif kind == "text" and type(entry) is int and 0 <= entry < len(posts):
            keys.add(post_key(posts[entry]))
        elif kind == "photo" and isinstance(entry, str) and entry in by_name:
            keys.add(by_name[entry])
    return keys & items.keys()


def data_dir(root):
    return root / "deadflyers_v2" / "data"


def select(root, kind, chooser=random.choice, blocked=()):
    items = candidates(root, kind)
    state_name = "state.json" if kind == "text" else "photo_state.json"
    state_path = data_dir(root) / state_name
    source_path = state_path if state_path.exists() else root / state_name
    used = used_keys(root, kind, read_list(source_path), items)
    blocked = set(blocked) & items.keys()
    available = [key for key in items if key not in used and key not in blocked]
    if not available:
        used = set()
        available = [key for key in items if key not in blocked]
    if not available:
        raise ValueError(f"All {kind} items have unresolved reservations")
    key = chooser(available)
    return key, items[key], used, state_path


def telegram_send(kind, value, token):
    if not token:
        raise ValueError("BOT_TOKEN is required")
    endpoint = "sendMessage" if kind == "text" else "sendPhoto"
    url = f"https://api.telegram.org/bot{token}/{endpoint}"
    if kind == "text":
        data = urllib.parse.urlencode({"chat_id": CHANNEL, "text": format_text(value),
                                       "parse_mode": "HTML"}).encode()
        request = urllib.request.Request(url, data=data)
    else:
        boundary = "Telegram" + uuid.uuid4().hex
        chunks = []
        for name, field in (("chat_id", CHANNEL), ("caption", CAPTION),
                            ("show_caption_above_media", "true")):
            chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{field}\r\n'.encode())
        extension = value.suffix.lower()
        mime = mimetypes.guess_type("photo" + extension)[0] or "application/octet-stream"
        chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="photo{extension}"\r\nContent-Type: {mime}\r\n\r\n'.encode())
        chunks.extend([value.read_bytes(), f"\r\n--{boundary}--\r\n".encode()])
        request = urllib.request.Request(url, data=b"".join(chunks),
                    headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"Telegram returned HTTP {error.code}") from None
    except (OSError, ValueError):
        raise RuntimeError("Telegram request failed; check channel before retrying") from None
    if not result.get("ok"):
        raise RuntimeError("Telegram rejected the request")
    return result["result"]["message_id"]


def publish(root, kind, token=None, dry_run=False, sender=telegram_send, chooser=random.choice):
    key, value, used, state_path = select(root, kind, chooser)
    history_path = data_dir(root) / "history.json"
    history_source = history_path if history_path.exists() else root / "history.json"
    history = read_list(history_source)
    if dry_run:
        return {"kind": kind, "key": key, "dry_run": True}
    message_id = sender(kind, value, token)
    record = {"kind": kind, "key": key, "message_id": message_id,
              "published_at": datetime.now(timezone.utc).isoformat(),
              "text" if kind == "text" else "filename": value if kind == "text" else value.name}
    # Persist only after Telegram confirms publication.
    history.append(record)
    write_json(history_path, history)
    write_json(state_path, sorted(used | {key}))
    return record


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--kind", choices=("text", "photo"), default="text")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    result = publish(ROOT, args.kind, os.environ.get("BOT_TOKEN"), args.dry_run)
    print(json.dumps({k: v for k, v in result.items() if k != "text"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
