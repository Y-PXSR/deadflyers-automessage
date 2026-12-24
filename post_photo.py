
import json
import os
import random
import mimetypes
import urllib.request
import uuid

TOKEN = os.environ["BOT_TOKEN"]
CHANNEL = "@deadflyers"

PHOTO_DIR = "photos"
STATE_FILE = "photo_state.json"

EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}

photos = sorted([
    name for name in os.listdir(PHOTO_DIR)
    if os.path.splitext(name)[1].lower() in EXTENSIONS
])

if not photos:
    raise Exception("No photos found in photos folder!")

if os.path.exists(STATE_FILE):
    with open(STATE_FILE, "r", encoding="utf-8") as file:
        used = json.load(file)
else:
    used = []

available = [photo for photo in photos if photo not in used]

if not available:
    used = []
    available = photos[:]

chosen = random.choice(available)
path = os.path.join(PHOTO_DIR, chosen)

boundary = "----TelegramBoundary" + uuid.uuid4().hex
parts = []


def add_field(name, value):
    parts.append(f"--{boundary}\r\n".encode())
    parts.append(
        f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
    )
    parts.append(value.encode("utf-8"))
    parts.append(b"\r\n")


add_field("chat_id", CHANNEL)
add_field(
    "caption",
    '🩶🪽\n<a href="https://t.me/DeadFlyers"><b>Dead</b></a>'
)
add_field("parse_mode", "HTML")

mime = mimetypes.guess_type(path)[0] or "application/octet-stream"

parts.append(f"--{boundary}\r\n".encode())
parts.append(
    f'Content-Disposition: form-data; name="photo"; filename="{chosen}"\r\n'.encode()
)
parts.append(f"Content-Type: {mime}\r\n\r\n".encode())

with open(path, "rb") as file:
    parts.append(file.read())

parts.append(b"\r\n")
parts.append(f"--{boundary}--\r\n".encode())

request = urllib.request.Request(
    f"https://api.telegram.org/bot{TOKEN}/sendPhoto",
    data=b"".join(parts),
    headers={
        "Content-Type": f"multipart/form-data; boundary={boundary}"
    }
)

with urllib.request.urlopen(request, timeout=60) as response:
    result = json.loads(response.read().decode("utf-8"))

if not result.get("ok"):
    raise Exception(f"Telegram error: {result}")

used.append(chosen)

with open(STATE_FILE, "w", encoding="utf-8") as file:
    json.dump(used, file, ensure_ascii=False, indent=2)

print(f"Photo published successfully: {chosen}")
