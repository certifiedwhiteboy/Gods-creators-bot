import os
import time
import json
import urllib.request

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

COIN = "2dMBnZSMDaKxQPuZGRKCgEzeVZbzbb91GhxqMzMhpump"
LINK = "https://pump.fun/coin/" + COIN

def send_message(message):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    data = json.dumps({
        "chat_id": CHAT_ID,
        "text": message
    }).encode()

    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"}
    )

    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)

messages = [
    "⚡ GODS CREATORS ⚡\n"
    "One community. One vision.\n"
    "Building together, growing together.\n",

    "🔥 GODS CREATORS 🔥\n"
    "Community over hype.\n"
    "Everyone deserves an opportunity.\n",

    "👑 GODS CREATORS 👑\n"
    "Built around community and transparency.\n"
]

print("Gods Creators bot starting", flush=True)

index = 0

while True:
    try:
        send_message(
            messages[index % len(messages)]
            + "\nOfficial coin:\n" + LINK
            + "\nCrypto involves financial risk."
        )
        print("Message sent", flush=True)
        index += 1
        time.sleep(3600)

    except Exception as error:
        print(type(error).__name__, flush=True)
        time.sleep(60)

