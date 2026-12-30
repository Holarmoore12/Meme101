import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

WEBHOOK_URL = os.environ["DISCORD_WEBHOOK_URL"]
STATE_FILE = "state.json"

LIQUIDITY_DROP_THRESHOLD = 0.20
SELL_SPIKE_RATIO = 2.5
MIN_5M_TXNS_FOR_SPIKE = 20

WATCHLIST = {
    "So11111111111111111111111111111111111111112": {
        "label": "WSOL (Example)",
        "target_price": 250.0,
        "target_mcap": 0,
    },
}


def load_state() -> dict:
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"peak_liq": {}, "fired_alerts": []}


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def send_webhook(title: str, description: str, severity: str = "info", fields: list[dict] | None = None) -> None:
    color_map = {"info": 5793266, "success": 5763719, "warning": 16776960, "critical": 15548997}
    embed = {
        "title": title,
        "description": description,
        "color": color_map.get(severity, 5793266),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "footer": {"text": "GitHub Actions Solana Watcher"},
    }
    if fields:
        embed["fields"] = fields

    data = json.dumps({"embeds": [embed]}).encode("utf-8")
    req = urllib.request.Request(
        WEBHOOK_URL,
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": "SolanaAlertBot/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10):
            pass
    except urllib.error.HTTPError as e:
        if e.code == 429:
            retry = json.loads(e.read().decode("utf-8")).get("retry_after", 2)
            time.sleep(retry)
            send_webhook(title, description, severity, fields)
        else:
            print(f"Webhook HTTP {e.code}: {e.reason}")


def fetch_batch_tokens(addresses: list[str]) -> dict[str, dict]:
    joined = ",".join(addresses[:30])
    url = f"https://api.dexscreener.com/tokens/v1/solana/{joined}"
    req = urllib.request.Request(url, headers={"User-Agent": "SolanaAlertBot/1.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        pairs = json.loads(resp.read().decode("utf-8"))
        if not isinstance(pairs, list):
            return {}
        result = {}
        for pair in pairs:
            ca = pair.get("baseToken", {}).get("address")
            if not ca:
                continue
            liq = float(pair.get("liquidity", {}).get("usd", 0) or 0)
            if ca not in result or liq > float(result[ca].get("liquidity", {}).get("usd", 0) or 0):
                result[ca] = pair
        return result


def main():
    state = load_state()
    peak_liq: dict[str, float] = state.get("peak_liq", {})
    fired_alerts: set[str] = set(state.get("fired_alerts", []))

    data = fetch_batch_tokens(list(WATCHLIST.keys()))
    for ca, cfg in WATCHLIST.items():
        pair = data.get(ca)
        if not pair:
            continue

        symbol = pair.get("baseToken", {}).get("symbol", cfg.get("label", "TOKEN"))
        price = float(pair.get("priceUsd", 0) or 0)
        mcap = float(pair.get("marketCap", 0) or 0)
        liq = float(pair.get("liquidity", {}).get("usd", 0) or 0)
        txns_5m = pair.get("txns", {}).get("m5", {})
        buys_5m = int(txns_5m.get("buys", 0) or 0)
        sells_5m = int(txns_5m.get("sells", 0) or 0)
        dex_url = pair.get("url", f"https://dexscreener.com/solana/{ca}")

        fields = [
            {"name": "Price", "value": f"${price:.6f}", "inline": True},
            {"name": "Market Cap", "value": f"${mcap:,.0f}", "inline": True},
            {"name": "Liquidity", "value": f"${liq:,.0f}", "inline": True},
            {"name": "5m Buys / Sells", "value": f"{buys_5m} / {sells_5m}", "inline": True},
        ]

        if cfg.get("target_price", 0) > 0 and price >= cfg["target_price"] and f"{ca}:price" not in fired_alerts:
            send_webhook(f"Price Target Hit: ${symbol}", f"[Open Chart]({dex_url})", "success", fields)
            fired_alerts.add(f"{ca}:price")

        if cfg.get("target_mcap", 0) > 0 and mcap >= cfg["target_mcap"] and f"{ca}:mcap" not in fired_alerts:
            send_webhook(f"Market Cap Target Hit: ${symbol}", f"[Open Chart]({dex_url})", "success", fields)
            fired_alerts.add(f"{ca}:mcap")

        prev_peak = peak_liq.get(ca, liq)
        if liq >= prev_peak:
            peak_liq[ca] = liq
        elif prev_peak > 0 and (prev_peak - liq) / prev_peak >= LIQUIDITY_DROP_THRESHOLD:
            drop_pct = ((prev_peak - liq) / prev_peak) * 100
            key = f"{ca}:liqdrop:{int(liq // 1000)}"
            if key not in fired_alerts:
                send_webhook(
                    f"RUG WARNING: ${symbol} Liquidity -{drop_pct:.1f}%",
                    f"Dropped from **${prev_peak:,.0f}** to **${liq:,.0f}**.\n[Open Chart]({dex_url})",
                    "critical",
                    fields,
                )
                fired_alerts.add(key)

        if buys_5m + sells_5m >= MIN_5M_TXNS_FOR_SPIKE and sells_5m >= max(1, buys_5m) * SELL_SPIKE_RATIO:
            key = f"{ca}:sellspike:{int(time.time() // 300)}"
            if key not in fired_alerts:
                send_webhook(
                    f"Sell Pressure Spike: ${symbol}",
                    f"5m sells (**{sells_5m}**) vs buys (**{buys_5m}**).\n[Open Chart]({dex_url})",
                    "warning",
                    fields,
                )
                fired_alerts.add(key)

    state["peak_liq"] = peak_liq
    state["fired_alerts"] = list(fired_alerts)[-200:]  # Keep state file small
    save_state(state)


if __name__ == "__main__":
    main()
