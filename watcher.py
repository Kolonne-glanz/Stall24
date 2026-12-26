import html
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
ONLY_AMAZON = os.environ.get("ONLY_AMAZON", "0") == "1"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
}

AMAZON_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:amazon\.[a-z.]+|amzn\.to|amzn\.eu)/[^\s\"'<>)]+",
    re.IGNORECASE,
)


def load_previous_deals() -> dict:
    if not os.path.exists(DEALS_FILE):
        return {"updated": None, "deals": []}
    try:
        with open(DEALS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception as e:
        print(f"[WARN] Konnte {DEALS_FILE} nicht lesen: {e}")
    return {"updated": None, "deals": []}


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


def fetch_rss_feeds():
    collected = []
    for url in RSS_URLS:
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = resp.read()
            root = ET.fromstring(data)
            items = root.findall(".//item")
            print(f"[RSS] OK: {url} ({len(items)} Items)")
            for item in items:
                collected.append((url, item))
        except Exception as e:
            print(f"[RSS] Übersprungen ({url}): {e}")
    return collected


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


def clean_text(value: str) -> str:
    no_tags = re.sub(r"<[^>]+>", " ", value or "")
    unescaped = html.unescape(no_tags)
    return re.sub(r"\s+", " ", unescaped).strip()


def extract_direct_url(rss_link: str, raw_description: str) -> str:
    if "amazon." in rss_link.lower() or "amzn." in rss_link.lower():
        candidate = rss_link
    else:
        match = AMAZON_URL_RE.search(html.unescape(raw_description or ""))
        candidate = match.group(0) if match else rss_link

    if "amzn.to/" in candidate.lower() or "amzn.eu/" in candidate.lower():
        try:
            req = urllib.request.Request(candidate, headers=HEADERS, method="GET")
            with urllib.request.urlopen(req, timeout=10) as resp:
                final_url = resp.geturl()
                if "amazon." in final_url.lower():
                    return final_url
        except Exception:
            pass

    return candidate


def main():
    previous = load_previous_deals()
    previous_deals = previous.get("deals") or []
    seen_urls = {d.get("url") for d in previous_deals if d.get("url")}

    feed_items = fetch_rss_feeds()
    now = datetime.now(timezone.utc).strftime("%d.%m.%Y %H:%M UTC")

    if not feed_items:
        print("[WARN] Kein RSS-Feed erreichbar – behalte vorhandene deals.json.")
        if not os.path.exists(DEALS_FILE):
            with open(DEALS_FILE, "w", encoding="utf-8") as f:
                json.dump({"updated": now, "deals": []}, f, ensure_ascii=False, indent=2)
        return

    found_deals = []
    batch_urls = set()

    for source_url, item in feed_items:
        raw_desc = item.findtext("description") or ""
        title = clean_text(item.findtext("title") or "")
        desc = clean_text(raw_desc)
        link = (item.findtext("link") or "").strip()
        if not title or not link or link in batch_urls:
            continue
        batch_urls.add(link)

        combined = f"{title} {desc}"
        price, discount = parse_price_and_discount(combined)
        resolved_url = extract_direct_url(link, raw_desc)
        is_amazon = "amazon" in combined.lower() or "amazon" in resolved_url.lower()

        if ONLY_AMAZON and not is_amazon:
            continue

        if discount > 0 and discount < MIN_DISCOUNT:
            continue
        if discount == 0 and not is_amazon and price is None:
            continue

        found_deals.append({
            "name": title,
            "price": price if price is not None else 0.0,
            "discount": discount,
            "url": resolved_url,
            "source": source_url,
            "updated": now,
        })
        print(f"[TREFFER] -{discount}% | {price} EUR | {title} -> {resolved_url} ({source_url})")

    found_deals.sort(
        key=lambda d: (
            d["discount"],
            1 if "amazon" in (d["url"] or "").lower() else 0,
        ),
        reverse=True,
    )
    found_deals = found_deals[:15]

    new_deals = [d for d in found_deals if d["url"] not in seen_urls]
    if new_deals:
        top = new_deals[0]
        label = f"-{top['discount']}%" if top["discount"] else "Deal"
        send_push(
            title=f"STALL24: {len(new_deals)} neue Deals",
            message=f"Top: {top['name']} ({label})",
            url=top["url"],
        )
    else:
        print("[ntfy] Keine neuen Deals im Vergleich zur vorherigen deals.json.")

    with open(DEALS_FILE, "w", encoding="utf-8") as f:
        json.dump({"updated": now, "deals": found_deals}, f, ensure_ascii=False, indent=2)

    print(f"Fertig: {len(found_deals)} Deals in {DEALS_FILE} gespeichert ({len(new_deals)} neu).")


if __name__ == "__main__":
    main()
