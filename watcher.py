import json
import os
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

DEALS_FILE = "deals.json"
RSS_URLS = [
    "https://www.mydealz.de/rss/new",
    "https://www.mydealz.de/rss/hot",
    "https://www.mydealz.de/rss/deals",
]
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "stall24-deals-tonne-987")
MIN_DISCOUNT = int(os.environ.get("MIN_DISCOUNT", "50"))

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
}


def send_push(title: str, message: str, url: str) -> None:
    req = urllib.request.Request(
        f"https://ntfy.sh/{NTFY_TOPIC}",
        data=message.encode("utf-8"),
        headers={
            "Title": title[:100],
            "Click": url,
            "Priority": "high",
            "Tags": "money_with_wings,fire",
        },
        method="POST",
    )
    try:
        urllib.request.urlopen(req, timeout=15)
    except Exception as e:
        print(f"[ntfy] Fehler: {e}")


def fetch_first_working_rss():
    for url in RSS_URLS:
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = resp.read()
            ET.fromstring(data)
            print(f"[RSS] OK: {url}")
            return url, data
        except Exception as e:
            print(f"[RSS] Übersprungen ({url}): {e}")
    return None, None


def parse_price_and_discount(text: str):
    price = None
    discount = 0

    pct_match = re.search(r"-\s*(\d{1,2})\s*%", text)
    if pct_match:
        discount = int(pct_match.group(1))

    price_match = re.search(r"(\d{1,4}(?:[.,]\d{1,2})?)\s*(?:€|EUR)", text)
    if price_match:
        price = float(price_match.group(1).replace(",", "."))

    return price, discount


def main():
    source_url, xml_data = fetch_first_working_rss()
    now = datetime.now(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")

    if not xml_data:
        print("[WARN] Kein RSS-Feed erreichbar – behalte vorhandene deals.json.")
        if not os.path.exists(DEALS_FILE):
            with open(DEALS_FILE, "w", encoding="utf-8") as f:
                json.dump({"updated": now, "deals": []}, f, ensure_ascii=False, indent=2)
        return

    root = ET.fromstring(xml_data)
    items = root.findall(".//item")
    found_deals = []

    for item in items:
        title = (item.findtext("title") or "").strip()
        desc = (item.findtext("description") or "").strip()
        link = (item.findtext("link") or "").strip()
        combined = f"{title} {desc}"

        price, discount = parse_price_and_discount(combined)
        is_amazon = "amazon" in combined.lower() or "amazon" in link.lower()

        if discount < MIN_DISCOUNT:
            continue
        if not is_amazon and discount < 70:
            continue

        found_deals.append({
            "name": title,
            "price": price if price is not None else 0.0,
            "discount": discount,
            "url": link,
            "source": source_url,
            "updated": now,
        })
        print(f"[TREFFER] -{discount}% | {price} EUR | {title}")

    found_deals = found_deals[:15]

    if found_deals:
        top = found_deals[0]
        send_push(
            title=f"STALL24: {len(found_deals)} Deals ab -{MIN_DISCOUNT}%",
            message=f"Top: {top['name']} (-{top['discount']}%)",
            url=top["url"],
        )

    with open(DEALS_FILE, "w", encoding="utf-8") as f:
        json.dump({"updated": now, "deals": found_deals}, f, ensure_ascii=False, indent=2)

    print(f"Fertig: {len(found_deals)} Deals in {DEALS_FILE} gespeichert.")


if __name__ == "__main__":
    main()
