import json
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone

OUTPUT_FILE = "deals.json"
API_URL = "https://piratedeals.de/api.php?all=1&range=1440"
NTFY_BASE_URL = "https://ntfy.sh"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/plain,*/*",
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
    "Referer": "https://piratedeals.de/",
}

SHORT_REDIRECT_DOMAINS = (
    "amzn.to",
    "amzn.eu",
    "s.pirat.deals",
    "pirate.deals",
)

MIN_DISCOUNT = int(os.environ.get("MIN_DISCOUNT", "0"))
MAX_DEALS = int(os.environ.get("MAX_DEALS", "120"))
RESOLVE_REDIRECTS = os.environ.get("RESOLVE_REDIRECTS", "1") == "1"
NTFY_TOPIC = (os.environ.get("NTFY_TOPIC") or "").strip()


def parse_price(raw_price) -> float:
    if raw_price is None:
        return 0.0
    text = str(raw_price).replace(",", ".")
    cleaned = re.sub(r"[^0-9.]", "", text)
    if not cleaned:
        return 0.0
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


def parse_timestamp(ts_str: str) -> float:
    if not ts_str:
        return 0.0
    try:
        normalized = ts_str.replace("Z", "+00:00")
        return datetime.fromisoformat(normalized).timestamp()
    except ValueError:
        return 0.0


def resolve_amazon_url(url: str) -> str:
    candidate = (url or "").strip()
    if not candidate:
        return ""

    lower = candidate.lower()
    if "amazon." in lower or "amzn." in lower:
        return candidate

    if any(f"://{d}" in lower or f"://www.{d}" in lower for d in SHORT_REDIRECT_DOMAINS):
        if not RESOLVE_REDIRECTS:
            return candidate
        try:
            req = urllib.request.Request(candidate, headers=HEADERS, method="GET")
            with urllib.request.urlopen(req, timeout=10) as resp:
                final_url = (resp.geturl() or "").strip()
                if "amazon." in final_url.lower():
                    return final_url
        except Exception:
            return ""

    return ""


def load_existing_deal_keys(path: str) -> set:
    if not os.path.exists(path):
        return set()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        items = data.get("deals") if isinstance(data, dict) else []
        keys = set()
        for deal in items or []:
            deal_id = deal.get("id")
            if deal_id is not None:
                keys.add(f"id:{deal_id}")
            norm_title = re.sub(r"[^a-z0-9]+", "", (deal.get("name") or "").lower())[:80]
            if norm_title:
                keys.add(f"t:{norm_title}")
        return keys
    except Exception as exc:
        print(f"[WARN] Konnte bestehende {path} nicht lesen: {exc}")
        return set()


def fetch_piratedeals_api(now: str):
    req = urllib.request.Request(API_URL, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=25) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        payload = json.loads(raw)

    items = payload.get("deals") or []
    print(f"[API] ok={payload.get('ok')} | geliefert={len(items)}")

    deals = []
    for item in items:
        source = (item.get("source") or "").strip().lower()
        if source != "amazon":
            continue

        discount = int(item.get("discount") or 0)
        if discount < MIN_DISCOUNT:
            continue

        raw_link = item.get("link") or item.get("shortLink") or ""
        resolved_url = resolve_amazon_url(raw_link)
        if not resolved_url:
            continue

        title = re.sub(r"\s+", " ", str(item.get("title") or "")).strip()[:160]
        if not title:
            continue

        price = parse_price(item.get("price"))
        price_before = parse_price(item.get("priceBefore"))
        image = str(item.get("image") or "").strip()

        deals.append({
            "id": item.get("id"),
            "name": title,
            "category": str(item.get("category") or "").strip(),
            "price": price,
            "priceBefore": price_before,
            "discount": discount,
            "image": image,
            "url": resolved_url,
            "source": "piratedeals.de",
            "updated": str(item.get("dateTime") or now),
        })

    deals.sort(key=lambda d: (parse_timestamp(d["updated"]), d["discount"]), reverse=True)
    return deals[:MAX_DEALS]


def deal_keys(deal) -> list:
    keys = []
    deal_id = deal.get("id")
    if deal_id is not None:
        keys.append(f"id:{deal_id}")
    norm_title = re.sub(r"[^a-z0-9]+", "", (deal.get("name") or "").lower())[:80]
    if norm_title:
        keys.append(f"t:{norm_title}")
    return keys


def deduplicate_deals(deals):
    seen = set()
    unique = []
    for deal in deals:
        keys = deal_keys(deal)
        if not keys or any(k in seen for k in keys):
            continue
        seen.update(keys)
        unique.append(deal)
    return unique


def send_ntfy_deal(deal: dict) -> bool:
    if not NTFY_TOPIC:
        return False

    topic_encoded = urllib.parse.quote(NTFY_TOPIC, safe="")
    url = f"{NTFY_BASE_URL}/{topic_encoded}"

    price_text = f"{deal['price']:.2f} €" if deal["price"] > 0 else "Preis prüfen"
    before_text = f" (statt {deal['priceBefore']:.2f} €)" if deal["priceBefore"] > 0 else ""
    body = f"{deal['name']}\n{price_text}{before_text}"

    safe_title = re.sub(r"[^\x20-\x7E]", "", f"STALL24: -{deal['discount']}%").strip() or "STALL24 Deal"
    headers = {
        "Title": safe_title,
        "Priority": "high" if deal["discount"] >= 85 else "default",
        "Tags": "rotating_light,shopping_cart",
        "Click": deal["url"],
    }

    req = urllib.request.Request(
        url,
        data=body.encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return 200 <= resp.status < 300
    except Exception as exc:
        print(f"[NTFY] Fehler bei Deal {deal.get('id')}: {exc}")
        return False


def main():
    now = datetime.now(timezone.utc).isoformat()
    previous_keys = load_existing_deal_keys(OUTPUT_FILE)
    raw_deals = fetch_piratedeals_api(now)
    deals = deduplicate_deals(raw_deals)

    new_deals = [
        d for d in deals
        if d["discount"] >= MIN_DISCOUNT and not any(k in previous_keys for k in deal_keys(d))
    ]

    sent = 0
    if not NTFY_TOPIC:
        print("[NTFY] Kein NTFY_TOPIC gesetzt — Versand übersprungen.")
    else:
        for deal in new_deals[:10]:  # Schutz gegen Spam bei Erstlauf
            if send_ntfy_deal(deal):
                sent += 1

    payload = {
        "updated_at": now,
        "source": API_URL,
        "count": len(deals),
        "deals": deals,
    }

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print(f"[DONE] {len(deals)} Deals gespeichert | {len(new_deals)} neu | {sent} ntfy-Pushes gesendet.")


if __name__ == "__main__":
    main()
