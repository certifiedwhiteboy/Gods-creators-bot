import os
import time
import json
import urllib.request

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
TRADING_CHAT_ID = os.environ["TRADING_CHAT_ID"]

COIN = "2dMBnZSMDaKxQPuZGRKCgEzeVZbzbb91GhxqMzMhpump"
DEX = "https://api.dexscreener.com"

alerted = {}
last_update = 0

def get_json(url):
    req = urllib.request.Request(
        url, headers={"User-Agent": "MarketMonitor/1.0"}
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)

def send_message(message, chat_id=CHAT_ID):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    data = json.dumps({
       "chat_id": chat_id,
        "text": message,
        "disable_web_page_preview": True
    }).encode()
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)

def pairs(address):
    return get_json(
        f"{DEX}/token-pairs/v1/solana/{address}"
    )

def best_pair(address):
    results = pairs(address)
    if not results:
        return None
    return max(results, key=lambda p:
        (p.get("liquidity") or {}).get("usd") or 0)

def scan():
    tokens = get_json(f"{DEX}/token-boosts/latest/v1")
    addresses = list(dict.fromkeys(
        t["tokenAddress"] for t in tokens
        if t.get("chainId") == "solana"
        and t.get("tokenAddress")
    ))[:20]

    for address in addresses:
        try:
            p = best_pair(address)
            if not p:
                continue

            liquidity = (p.get("liquidity") or {}).get("usd") or 0
            volume = p.get("volume") or {}
            change = p.get("priceChange") or {}
            tx = (p.get("txns") or {}).get("m5") or {}

            v5 = volume.get("m5") or 0
            v1h = volume.get("h1") or 0
            growth = change.get("m5") or 0
            buys = tx.get("buys") or 0
            sells = tx.get("sells") or 0

            if (
                liquidity >= 20000
                and v5 >= 5000
                and growth >= 5
                and buys >= 15
                and buys >= sells * 1.5
                and v5 >= (v1h / 12) * 2
                and time.time() - alerted.get(address, 0) > 1800
            ):
                symbol = p["baseToken"]["symbol"]
                send_message(
                    f"🚀 POTENTIAL BREAKOUT\n\n"
                    f"Token: {symbol}\n"
                    f"Price: ${p.get('priceUsd', 'N/A')}\n"
                    f"5m change: {growth}%\n"
                    f"5m volume: ${v5:,.0f}\n"
                    f"Liquidity: ${liquidity:,.0f}\n"
                    f"Buys: {buys} | Sells: {sells}\n\n"
                    f"Contract: {address}\n"
                    f"{p.get('url', '')}\n\n"
                                        "Watchlist only. High risk. "
                    "Not a confirmed breakout.",
                    chat_id=TRADING_CHAT_ID
                )
                    
                
                alerted[address] = time.time()

        except Exception as error:
            print("Token scan:", type(error).__name__, flush=True)

def coin_update():
    p = best_pair(COIN)
    if not p:
        send_message(
            "⚡ GODS CREATORS ⚡\n"
            "One community. One vision.\n"
            "No indexed market pair available.\n"
            f"https://pump.fun/coin/{COIN}"
        )
        return

    volume = (p.get("volume") or {}).get("h24") or 0
    cap = p.get("marketCap")
    cap_text = f"${cap:,.0f}" if cap is not None else "Unavailable"

    send_message(
        "⚡ GODS CREATORS ⚡\n"
        "One community. One vision.\n\n"
        f"Price: ${p.get('priceUsd', 'N/A')}\n"
        f"Market cap: {cap_text}\n"
        f"24h volume: ${volume:,.0f}\n\n"
        f"https://pump.fun/coin/{COIN}\n"
        "Crypto involves financial risk."
    )
                 
send_message(
    "🟢 MARKET SCANNER STARTED\n"
    "Monitoring Solana tokens.\n"
    "Read-only mode. No automatic trading.",
    chat_id=TRADING_CHAT_ID
)
while True:
    try:
        if time.time() - last_update >= 3600:
            coin_update()
            last_update = time.time()

        scan()
        print("Market scan completed", flush=True)

    except Exception as error:
        print("Scanner:", type(error).__name__, flush=True)

    time.sleep(60)
