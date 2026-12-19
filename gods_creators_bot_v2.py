"""Gods Creators + Mike's Breakout Scanner V3. Read-only / paper trading."""
import datetime as dt
import json
import math
import os
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request

DEX = "https://api.dexscreener.com"
KRAKEN = "https://api.kraken.com/0/public/"
GECKO = "https://api.geckoterminal.com/api/v2"
COIN = "2dMBnZSMDaKxQPuZGRKCgEzeVZbzbb91GhxqMzMhpump"
CHAINS = {
    "solana": "solana", "ethereum": "eth", "bsc": "bsc",
    "base": "base", "arbitrum": "arbitrum", "avalanche": "avax",
    "polygon": "polygon_pos", "optimism": "optimism",
}
START_BALANCE = 10000.0
POSITION_SIZE = 100.0
STOP = 0.10
TARGET = 0.20
MAX_POSITIONS = 10
COOLDOWN = 1800
SCAN_SECONDS = 60
KRAKEN_SIGNAL_SECONDS = 300
MAX_HOLD_SECONDS = 86400
# Estimated combined fee/slippage per side; actual costs can be much higher.
COST = {"CEX": 0.0025, "DEX": 0.01}
STATE_PATH = os.getenv("PAPER_STATE_PATH") or (
    "/data/paper_v3.json" if os.path.isdir("/data") else "paper_v3.json"
)


def log(message):
    print(message, flush=True)


def number(value):
    try:
        x = float(value)
        return x if math.isfinite(x) else 0.0
    except (ValueError, TypeError):
        return 0.0


def get_json(url, data=None):
    headers = {"User-Agent": "ReadOnlyCryptoScanner/3.0",
               "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(data).encode()
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=12) as response:
        return json.load(response)


def report_error(label, error):
    # Do not log URL, request body, tokens, or private group IDs.
    status = getattr(error, "code", None)
    log(f"{label}: {type(error).__name__}" +
        (f" HTTP {status}" if status else ""))


def send(chat, message):
    try:
        result = get_json(
            "https://api.telegram.org/bot" +
            os.environ["TELEGRAM_BOT_TOKEN"] + "/sendMessage",
            {"chat_id": chat, "text": message[:4000],
             "disable_web_page_preview": True},
        )
        if not result.get("ok"):
            raise RuntimeError("Telegram rejected message")
        return True
    except Exception as error:
        report_error("Telegram delivery", error)
        return False


def community(message):
    return send(os.environ["TELEGRAM_CHAT_ID"], message)


def trading(message):
    return send(os.environ["TRADING_CHAT_ID"], message)


def same_address(chain, a, b):
    return a == b if chain == "solana" else a.lower() == b.lower()


def price_text(value):
    return f"${value:.10g}"


def usd(value):
    return f"${value:,.2f}"


def fresh_state():
    return {"version": 3, "cash": START_BALANCE, "positions": {},
            "closed": 0, "wins": 0, "realized": 0.0,
            "alert_times": {}, "closed_times": {}, "whale_seen": {},
            "last_daily": "", "recent_closes": []}


def load_state():
    if not os.path.exists(STATE_PATH):
        return fresh_state()
    with open(STATE_PATH, encoding="utf-8") as f:
        state = json.load(f)
    required = set(fresh_state())
    if state.get("version") != 3 or not required <= set(state):
        raise ValueError("Invalid paper ledger; restore it before restarting")
    return state


def save_state(state):
    directory = os.path.dirname(os.path.abspath(STATE_PATH))
    os.makedirs(directory, exist_ok=True)
    temp = STATE_PATH + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(state, f, allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, STATE_PATH)


def prune_state(state, now):
    for field in ("alert_times", "closed_times", "whale_seen"):
        state[field] = {k: v for k, v in state[field].items()
                        if now - v <= 172800}
    state["recent_closes"] = state["recent_closes"][-50:]


def get_dex_pair(chain, address):
    url = f"{DEX}/token-pairs/v1/{chain}/{urllib.parse.quote(address, safe='')}"
    rows = get_json(url)
    if not isinstance(rows, list):
        raise ValueError("Unexpected DEX pair response")
    return [p for p in rows if p.get("chainId") == chain
            and same_address(chain, str((p.get("baseToken") or {}).get("address", "")), address)]


def liquidity(pair):
    return number((pair.get("liquidity") or {}).get("usd"))


def normalize_dex(p):
    chain = p.get("chainId", "")
    base = p.get("baseToken") or {}
    address = str(base.get("address", ""))
    pair = str(p.get("pairAddress", ""))
    price = number(p.get("priceUsd"))
    if chain not in CHAINS or not address or not pair or price <= 0:
        return None
    vols = p.get("volume") or {}
    trades = (p.get("txns") or {}).get("m5") or {}
    v5, v60 = number(vols.get("m5")), number(vols.get("h1"))
    baseline = (v60 - v5) / 11
    return {
        "id": f"DEX:{chain}:{pair}", "source": "DEX", "chain": chain,
        "address": address, "pair": pair, "name": str(base.get("symbol") or "?"),
        "price": price, "liquidity": liquidity(p), "v5": v5,
        "ratio": v5 / baseline if baseline > 0 else 0,
        "change": number((p.get("priceChange") or {}).get("m5")),
        "buys": int(number(trades.get("buys"))),
        "sells": int(number(trades.get("sells"))),
        "url": f"https://dexscreener.com/{chain}/{pair}",
        "created": number(p.get("pairCreatedAt")) / 1000,
    }


def dex_discovery(state):
    # Discovery is a sample of recent profiles and boosts, not all DEX listings.
    candidates = {chain: [] for chain in CHAINS}
    for endpoint in ("/token-profiles/latest/v1", "/token-boosts/latest/v1"):
        try:
            rows = get_json(DEX + endpoint)
            if not isinstance(rows, list):
                continue
            for row in rows:
                chain, address = row.get("chainId"), row.get("tokenAddress")
                if chain in CHAINS and address and address not in candidates[chain]:
                    candidates[chain].append(address)
        except Exception as error:
            report_error("DEX discovery", error)
    groups = {chain: list(items[:15]) for chain, items in candidates.items()}
    groups["solana"].insert(0, COIN)
    # Continue pricing every open simulated position even if discovery drops it.
    for pos in state["positions"].values():
        if pos["source"] == "DEX":
            group = groups[pos["chain"]]
            if pos["address"] not in group:
                group.append(pos["address"])
    snapshots, best = {}, {}
    for chain, addresses in groups.items():
        if not addresses:
            continue
        addresses = list(dict.fromkeys(addresses))
        for i in range(0, len(addresses), 30):
            query = ",".join(urllib.parse.quote(a, safe="") for a in addresses[i:i+30])
            try:
                rows = get_json(f"{DEX}/tokens/v1/{chain}/{query}")
                if not isinstance(rows, list):
                    raise ValueError("Unexpected token response")
                for pair in rows:
                    m = normalize_dex(pair)
                    if not m or m["chain"] != chain:
                        continue
                    if not any(same_address(chain, m["address"], a)
                               for a in addresses[i:i+30]):
                        continue
                    snapshots[m["id"]] = m
                    token = (chain, m["address"] if chain == "solana"
                             else m["address"].lower())
                    if token not in best or m["liquidity"] > best[token]["liquidity"]:
                        best[token] = m
            except Exception as error:
                report_error(f"DEX {chain}", error)
    return snapshots, list(best.values())


def dex_signal(m):
    if (m["liquidity"] < 25000 or m["v5"] < 5000 or
            m["ratio"] < 2 or m["buys"] < 10 or
            m["buys"] < 1.5 * max(1, m["sells"])):
        return None
    if m["change"] >= 5 and m["buys"] >= 15:
        return "BREAKOUT"
    if m["change"] >= 2:
        return "EARLY MOMENTUM"
    return None


def kraken(endpoint, **params):
    payload = get_json(KRAKEN + endpoint + (
        "?" + urllib.parse.urlencode(params) if params else ""))
    if payload.get("error") or not isinstance(payload.get("result"), dict):
        raise ValueError("Kraken returned an API error")
    return payload["result"]


def kraken_pairs():
    return {key: row["wsname"] for key, row in kraken("AssetPairs").items()
            if str(row.get("wsname", "")).endswith("/USD")
            and row.get("status", "online") == "online"
            and not key.endswith(".d")}


def kraken_snapshot(pairs):
    ticker = kraken("Ticker")
    snapshots = {}
    for key, name in pairs.items():
        row = ticker.get(key)
        if not row:
            continue
        try:
            price = number(row["c"][0])
            open_price = number(row["o"])
            volume = number(row["v"][1]) * number(row["p"][1])
            if price <= 0 or open_price <= 0:
                continue
            snapshots[f"CEX:{key}"] = {
                "id": f"CEX:{key}", "source": "CEX", "pair": key,
                "name": name, "price": price, "volume24": volume,
                # Kraken's ticker open is today's UTC open, not rolling 24h.
                "day_change": 100 * (price / open_price - 1),
                "url": "https://pro.kraken.com/",
            }
        except (KeyError, TypeError, IndexError):
            continue
    return snapshots


def kraken_candidates(snapshots):
    liquid = [m for m in snapshots.values() if m["volume24"] >= 250000]
    # Cover major liquid assets and additional movers, within API limits.
    biggest = sorted(liquid, key=lambda m: m["volume24"], reverse=True)[:12]
    movers = sorted(liquid, key=lambda m: m["day_change"], reverse=True)[:12]
    return list({m["id"]: m for m in biggest + movers}.values())


def candle_signal(m, result, now):
    rows = next((v for k, v in result.items() if k != "last"), [])
    # Kraken always includes a still-open final candle; exclude it.
    closed = rows[:-1]
    if len(closed) < 13:
        return None
    last = closed[-1]
    start = number(last[0])
    if not 0 <= now - (start + 300) <= 360:
        return None
    opening, closing = number(last[1]), number(last[4])
    if opening <= 0 or closing <= 0:
        return None
    base = statistics.mean(number(x[6]) * number(x[5]) for x in closed[-13:-1])
    v5 = number(last[6]) * number(last[5])
    if base <= 0 or v5 < 10000 or m["volume24"] < 250000:
        return None
    ratio = v5 / base
    change = 100 * (closing / opening - 1)
    if ratio < 2 or change < 0.5:
        return None
    # Reject signals if current ticker price has moved far from the candle close.
    if abs(m["price"] / closing - 1) > 0.02:
        return None
    updated = dict(m, ratio=ratio, change=change, v5=v5,
                   candle_end=start + 300)
    return ("BREAKOUT" if change >= 1 else "EARLY MOMENTUM", updated)


def cex_signals(snapshots):
    results = []
    for m in kraken_candidates(snapshots):
        try:
            result = kraken("OHLC", pair=m["pair"], interval=5)
            signal = candle_signal(m, result, time.time())
            if signal:
                results.append(signal)
        except Exception as error:
            report_error("Kraken candles", error)
        time.sleep(1.1)
    return results


def paper_open(state, m, now):
    # Never attach an exchange API key or wallet: this only changes a local file.
    key = m["id"]
    if (key in state["positions"] or len(state["positions"]) >= MAX_POSITIONS
            or state["cash"] < POSITION_SIZE
            or now - state["closed_times"].get(key, 0) < COOLDOWN):
        return False
    # One open DEX position per token, even when a token has multiple pools.
    if m["source"] == "DEX":
        for pos in state["positions"].values():
            if (pos["source"] == "DEX" and pos["chain"] == m["chain"]
                    and same_address(m["chain"], pos["address"], m["address"])):
                return False
    fee = COST[m["source"]]
    p = dict(m, entry=m["price"], opened=now, quantity=POSITION_SIZE *
             (1 - fee) / m["price"], cost=POSITION_SIZE, last_price=m["price"],
             last_seen=now)
    state["positions"][key] = p
    state["cash"] -= POSITION_SIZE
    save_state(state)
    trading(
        f"🧪 PAPER BUY — {m['name']}\n"
        f"Virtual cost: {usd(POSITION_SIZE)}\n"
        f"Observed entry: {price_text(p['entry'])}\n"
        f"Stop: {price_text(p['entry'] * (1-STOP))}\n"
        f"Target: {price_text(p['entry'] * (1+TARGET))}\n"
        f"Estimated cost per side: {fee*100:.2f}%\n"
        f"Virtual cash: {usd(state['cash'])}\n"
        "Simulation ONLY — no real order."
    )
    return True


def paper_marks(state, snapshots, now):
    changes = False
    for key, p in list(state["positions"].items()):
        market = snapshots.get(key)
        if not market or market["price"] <= 0:
            continue
        price = market["price"]
        p["last_price"], p["last_seen"] = price, now
        changes = True
        move = price / p["entry"] - 1
        reason = ("STOP" if move <= -STOP + 1e-10 else
                  "TARGET" if move >= TARGET - 1e-10 else
                  "TIME LIMIT" if now - p["opened"] >= MAX_HOLD_SECONDS else None)
        if not reason:
            continue
        proceeds = p["quantity"] * price * (1 - COST[p["source"]])
        pnl = proceeds - p["cost"]
        state["cash"] += proceeds
        state["realized"] += pnl
        state["closed"] += 1
        state["wins"] += int(pnl > 0)
        state["closed_times"][key] = now
        state["recent_closes"].append(
            {"name": p["name"], "pnl": pnl, "reason": reason, "closed_at": now})
        del state["positions"][key]
        save_state(state)
        trading(
            f"🧪 PAPER SELL — {p['name']} ({reason})\n"
            f"Observed exit: {price_text(price)}\n"
            f"Simulated P/L after estimated costs: {pnl:+.2f} USD\n"
            f"Virtual cash: {usd(state['cash'])}\n"
            "Simulation ONLY. A real stop may fill far from its trigger."
        )
    if changes:
        save_state(state)


def portfolio(state, now):
    marked = 0.0
    stale = 0
    for p in state["positions"].values():
        marked += p["quantity"] * p["last_price"] * (1-COST[p["source"]])
        stale += int(now - p["last_seen"] > 180)
    equity = state["cash"] + marked
    return (f"Virtual cash: {usd(state['cash'])}\n"
            f"Estimated equity: {usd(equity)}\n"
            f"Realized P/L: {state['realized']:+.2f} USD\n"
            f"Open: {len(state['positions'])} | Closed: {state['closed']} | "
            f"Wins: {state['wins']}\n"
            f"Stale/unpriced positions using last mark: {stale}\n"
            "Simulated fills and costs; not actual performance.")


def alert_key(m):
    if m["source"] == "CEX":
        return m["id"]
    addr = m["address"] if m["chain"] == "solana" else m["address"].lower()
    return f"DEX:{m['chain']}:{addr}"


def solana_risk(m):
    """Public RPC mint checks; no signatures, keys, or wallet operations."""
    if m["chain"] != "solana":
        return "Token permissions and holder concentration not checked on this chain.", False
    try:
        endpoint = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
        data = get_json(endpoint, {"jsonrpc": "2.0", "id": 1,
                        "method": "getAccountInfo",
                        "params": [m["address"], {"encoding": "jsonParsed"}]})
        info = data["result"]["value"]["data"]["parsed"]["info"]
        if "mintAuthority" not in info or "freezeAuthority" not in info:
            raise ValueError("Unknown mint format")
        mint = bool(info["mintAuthority"])
        freeze = bool(info["freezeAuthority"])
        return (f"Solana authority check: mint={'ACTIVE' if mint else 'none reported'}; "
                f"freeze={'ACTIVE' if freeze else 'none reported'}. "
                "Holder concentration, extensions and sellability NOT verified.",
                mint or freeze)
    except Exception as error:
        report_error("Solana mint screening", error)
        return "Solana permissions unavailable; token risk remains UNVERIFIED.", False


def emit_signals(state, signals, now, limit=4):
    sent = 0
    signals = sorted(signals,
                     key=lambda item: (item[0] == "BREAKOUT", item[1]["ratio"]),
                     reverse=True)
    for kind, m in signals:
        if sent >= limit:
            break
        key = f"{kind}:{alert_key(m)}"
        if now - state["alert_times"].get(key, 0) < COOLDOWN:
            continue
        risk_text, flagged = ("", False)
        if m["source"] == "DEX":
            risk_text, flagged = solana_risk(m)
        details = (f"Pool liquidity: {usd(m['liquidity'])}\n"
                   f"Buys: {m['buys']} | Sells: {m['sells']}\n"
                   f"Chain: {m['chain']}\nContract: {m['address']}\n"
                   f"Risk screen: {risk_text}\n"
                   "Discovered through profile/boost listings (may be paid)."
                   if m["source"] == "DEX" else
                   f"Venue: Kraken spot | 24h quote turnover: {usd(m['volume24'])}\n"
                   "Signal uses the last completed 5m candle; not a guarantee.")
        msg = (f"{'🚀' if kind == 'BREAKOUT' else '🔥'} {kind} — {m['name']}\n"
               f"Observed price: {price_text(m['price'])}\n"
               f"5m change: {m['change']:+.2f}%\n"
               f"5m volume: {usd(m['v5'])} | {m['ratio']:.1f}x baseline\n"
               f"{details}\n{m['url']}\n"
               "Watchlist signal, not verified safe or a recommendation.")
        if flagged:
            msg += "\nActive mint/freeze authority: no new paper entry."
        if m["source"] == "DEX" and 0 < now - m.get("created", 0) < 86400:
            msg += "\nPool reported created less than 24h ago."
        if trading(msg):
            state["alert_times"][key] = now
            save_state(state)
            if kind == "BREAKOUT" and not flagged and time.time() - now <= 60:
                paper_open(state, m, time.time())
            sent += 1
    return sent


def gods_update():
    rows = get_dex_pair("solana", COIN)
    link = f"https://pump.fun/coin/{COIN}"
    if not rows:
        return community("⚡ GODS CREATORS ⚡\nOne community. One vision.\n"
                         "No indexed DEX pair currently available.\n" + link)
    p = max(rows, key=liquidity)
    cap = p.get("marketCap")
    vol = number((p.get("volume") or {}).get("h24"))
    cap_text = usd(number(cap)) if cap is not None else "Unavailable"
    return community(
        "⚡ GODS CREATORS ⚡\nOne community. One vision.\n"
        f"Price: ${p.get('priceUsd', 'Unavailable')}\n"
        f"Market cap: {cap_text}\n"
        f"24h volume: {usd(vol)}\n"
        f"Pool liquidity: {usd(liquidity(p))}\n{link}\n"
        "Real market data; crypto involves risk."
    )


def whale_check(state, markets, now):
    # Individual trades, not aggregate volume. Limited selected DEX pools.
    for m in markets[:3]:
        try:
            chain = CHAINS[m["chain"]]
            route = f"{GECKO}/networks/{chain}/pools/{m['pair']}/trades"
            data = get_json(route).get("data", [])
            count = 0
            for item in sorted(data, key=lambda x: x.get("attributes", {}).get("block_timestamp", "")):
                attr = item.get("attributes", {})
                if not isinstance(attr.get("block_timestamp"), str):
                    continue
                stamp = dt.datetime.fromisoformat(
                    attr["block_timestamp"].replace("Z", "+00:00")).timestamp()
                if not 0 <= now - stamp <= 180:
                    continue
                amount = number(attr.get("volume_in_usd"))
                if (amount < 5000 or attr.get("kind") != "buy" or
                    not same_address(m["chain"], str(attr.get("to_token_address", "")),
                                     m["address"])):
                    continue
                tx = str(attr.get("tx_hash") or item.get("id") or "")
                if not tx:
                    continue
                key = f"{m['chain']}:{tx}:{m['pair']}"
                if key in state["whale_seen"]:
                    continue
                if trading(f"🐋 LARGE DEX PURCHASE — {m['name']}\n"
                           f"Reported trade value: {usd(amount)}\n"
                           f"Chain: {m['chain']}\nTransaction: {tx}\n"
                           f"{m['url']}\n"
                           "One reported swap, not proof of a unique whale or future growth."):
                    state["whale_seen"][key] = now
                    save_state(state)
                    count += 1
                if count >= 2:
                    break
        except Exception as error:
            report_error("Selected-pool whale feed", error)


def run():
    for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "TRADING_CHAT_ID"):
        if not os.environ.get(name):
            raise RuntimeError("Missing required Railway variable: " + name)
    state = load_state()
    save_state(state)
    log("V3 boot: read-only; virtual ledger loaded")
    trading("🟢 MARKET SCANNER V3 STARTED\n"
            "Balanced sensitivity | Kraken USD + multi-chain DEX discovery\n"
            "Virtual starting balance: $10,000 | $100 per simulated trade\n"
            "Private alerts only. NO wallets, NO real-money trading.\n" +
            portfolio(state, time.time()))
    pairs = {}
    last_pairs = last_cex = last_gods = last_heartbeat = last_whale = 0.0
    while True:
        start = time.time()
        dex = {}
        cex = {}
        dex_best = []
        signals = []
        try:
            if start - last_gods >= 3600:
                last_gods = start
                try:
                    gods_update()
                except Exception as error:
                    report_error("Gods Creators update", error)
            try:
                dex, dex_best = dex_discovery(state)
                signals.extend((kind, m) for m in dex_best
                               if (kind := dex_signal(m)))
            except Exception as error:
                report_error("DEX scan", error)
            try:
                if not pairs or start - last_pairs >= 3600:
                    pairs = kraken_pairs()
                    last_pairs = start
                cex = kraken_snapshot(pairs)
            except Exception as error:
                report_error("Kraken market feed", error)
            paper_marks(state, {**dex, **cex}, time.time())
            if cex and start - last_cex >= KRAKEN_SIGNAL_SECONDS:
                last_cex = start
                signals.extend(cex_signals(cex))
            now = time.time()
            if now - start <= 120:
                emitted = emit_signals(state, signals, now)
            else:
                emitted = 0
                log("Slow scan: skipped new entries/alerts")
            if now - last_whale >= 120 and dex_best:
                last_whale = now
                chosen = [m for m in dex_best if m["address"] == COIN]
                ranked = sorted((m for m in dex_best if m["liquidity"] >= 25000),
                                key=lambda m: m["v5"], reverse=True)
                pool_set = {m["id"]: m for m in chosen + ranked[:3]}
                whale_check(state, list(pool_set.values()), now)
            day = dt.datetime.now(dt.timezone.utc).date().isoformat()
            if state["last_daily"] != day:
                if trading("📊 PAPER PORTFOLIO — " + day + " UTC\n" + portfolio(state, now)):
                    state["last_daily"] = day
            if now - last_heartbeat >= 3600:
                if trading(f"📡 SCANNER STATUS\nKraken USD quotes: {len(cex)}\n"
                           f"DEX candidate tokens: {len(dex_best)}\n"
                           f"Open simulated positions: {len(state['positions'])}\n"
                           "Zero quotes means that feed may be unavailable. "
                           "No matching signal does not mean the market is safe."):
                    last_heartbeat = now
            prune_state(state, now)
            save_state(state)
            log(f"Market scan completed | Kraken quotes={len(cex)} "
                f"DEX candidates={len(dex_best)} alerts={emitted} "
                f"paper_open={len(state['positions'])}")
        except OSError as error:
            report_error("Local state or system error", error)
            raise
        except Exception as error:
            report_error("Scanner cycle", error)
        time.sleep(max(5, SCAN_SECONDS - (time.time() - start)))


if __name__ == "__main__":
    run()
