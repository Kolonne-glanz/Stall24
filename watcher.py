import json
import os
import re
import urllib.request
from datetime import datetime, timezone

WATCHLIST_FILE = "watchlist.json"
DEALS_FILE = "deals.json"
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "stall24-deals-hier-anpassen")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept-Language": "de-DE,de;q=0.9",
}


def send_push(title: str, message: str, url: str) -> None:
    req = urllib.request.Request(
        f"https://ntfy.sh/stall24-deals-tonne-987",
        data=message.encode("utf-8"),
        headers={
            "Title": title,
            "Click": url,
            "Priority": "high",
            "Tags": "money_with_wings,fire",
        },
        method="POST",
    )
    urllib.request.urlopen(req, timeout=15)


def fetch_amazon_price(asin: str):
    url = f"https://www.amazon.de/dp/{asin}"
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=20) as resp:
        html = resp.read().decode("utf-8", errors="ignore")

    # Preis extrahieren (aktueller Verkaufspreis)
    price_match = re.search(r'"priceAmount":\s*([\d.]+)', html)
    if not price_match:
        return None, None, url

    price = float(price_match.group(1))

    # Rabatt in Prozent extrahieren (falls vorhanden)
    pct_match = re.search(r'savingsPercentage[^>]*>-\s*(\d+)\s*%', html)
    discount = int(pct_match.group(1)) if pct_match else 0

    return price, discount, url


def main():
    with open(WATCHLIST_FILE, "r", encoding="utf-8") as f:
        watchlist = json.load(f)

    found_deals = []
    now = datetime.now(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")

    for item in watchlist:
        asin = item["asin"]
        name = item.get("name", asin)
        max_price = item.get("max_price")
        min_discount = item.get("min_discount", 0)

        try:
            price, discount, url = fetch_amazon_price(asin)
            if price is None:
                print(f"[{asin}] Kein Preis gefunden (evtl. Bot-Check/Captcha).")
                continue

            is_hit = (max_price is not None and price <= max_price) or (discount >= min_discount and min_discount > 0)
            if is_hit:
                found_deals.append({
                    "asin": asin,
                    "name": name,
                    "price": price,
                    "discount": discount,
                    "url": url,
                    "updated": now,
                })
                send_push(
                    title=f"STALL24 Deal: {name}",
                    message=f"{price:.2f} EUR (-{discount}%)",
                    url=url,
                )
                print(f"[{asin}] TREFFER: {price:.2f} EUR (-{discount}%)")
            else:
                print(f"[{asin}] Noch zu teuer: {price:.2f} EUR (-{discount}%)")
        except Exception as e:
            print(f"[{asin}] Fehler: {e}")

    with open(DEALS_FILE, "w", encoding="utf-8") as f:
        json.dump({"updated": now, "deals": found_deals}, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
