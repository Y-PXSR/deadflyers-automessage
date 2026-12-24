

import json
import os
import random
import urllib.parse
import urllib.request

TOKEN = os.environ["BOT_TOKEN"]
CHANNEL = "@deadflyers"

POSTS_FILE = "posts.json"
STATE_FILE = "state.json"


def load_json(path, default):
    if not os.path.exists(path):
        return default

    with open(path, "r", encoding="utf-8") as file:
        return json.load(file)


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)


posts = load_json(POSTS_FILE, [])
used = load_json(STATE_FILE, [])

if not posts:
    raise Exception("posts.json is empty!")

available = [
    index for index in range(len(posts))
    if index not in used
]

if not available:
    used = []
    available = list(range(len(posts)))

chosen_index = random.choice(available)
message = posts[chosen_index]

if not isinstance(message, str) or not message.strip():
    raise Exception("Selected post is empty or invalid!")

data = urllib.parse.urlencode({
    "chat_id": CHANNEL,
    "text": message
}).encode("utf-8")

request = urllib.request.Request(
    f"https://api.telegram.org/bot{TOKEN}/sendMessage",
    data=data
)

with urllib.request.urlopen(request, timeout=30) as response:
    result = json.loads(response.read().decode("utf-8"))

if not result.get("ok"):
    raise Exception(f"Telegram error: {result}")

used.append(chosen_index)
save_json(STATE_FILE, used)

print(f"Post published successfully. Index: {chosen_index}")
