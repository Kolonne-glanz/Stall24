import gzip
import json
import os
import re
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timezone

OUTPUT_FILE = "deals.json"
API_URL = (os.environ.get("API_URL") or "https://piratedeals.de/api.php?all=1&range=1440").strip()
NTFY_BASE_URL = "https://ntfy.sh"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:146.0) "
        "Gecko/20100101 Firefox/146.0"
    ),
    "Accept": "*/*",
    "Accept-Encoding": "gzip, deflate",
    "Accept-Language": "de,en-US;q=0.9,en;q=0.8",
    "Referer": "https://piratedeals.de/",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
}

SHORT_REDIRECT_DOMAINS = (
    "amzn.to",
    "amzn.eu",
    "s.pirat.deals",
    "pirate.deals",
    "piratedeals.de",
)

ALERT_MIN_DISCOUNT = int(os.environ.get("MIN_DISCOUNT", "60"))
MIN_DEAL_DISCOUNT = int(os.environ.get("MIN_DEAL_DISCOUNT", "0"))
MAX_DEALS = int(os.environ.get("MAX_DEALS", "250"))
MAX_AGE_HOURS = int(os.environ.get("MAX_AGE_HOURS", "48"))
RESOLVE_REDIRECTS = os.environ.get("RESOLVE_REDIRECTS", "1") == "1"
KEEP_HISTORY = os.environ.get("KEEP_HISTORY", "0") == "1"
NTFY_TOPIC = (os.environ.get("NTFY_TOPIC") or "").strip()


def decode_body(raw_bytes: bytes, content_encoding: str) -> str:
    enc = (content_encoding or "").lower()
    if "gzip" in enc:
        raw_bytes = gzip.decompress(raw_bytes)
    elif "deflate" in enc:
        try:
            raw_bytes = zlib.decompress(raw_bytes)
        except zlib.error:
            raw_bytes = zlib.decompress(raw_bytes, -zlib.MAX_WBITS)
    return raw_bytes.decode("utf-8", errors="replace")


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
        normalized = ts_str.strip().replace("Z", "+00:00")
        return datetime.fromisoformat(normalized).timestamp()
    except ValueError:
        return 0.0


def is_amazon_url(url: str) -> bool:
    lower = (url or "").lower()
    return "amazon." in lower or "amzn." in lower


def resolve_url(url: str) -> str:
    candidate = (url or "").strip()
    if not candidate:
        return ""

    if is_amazon_url(candidate) or not RESOLVE_REDIRECTS:
        return candidate

    lower = candidate.lower()
    if not any(f"://{d}" in lower or f"://www.{d}" in lower for d in SHORT_REDIRECT_DOMAINS):
        return candidate

    for method in ("HEAD", "GET"):
        try:
            req = urllib.request.Request(candidate, headers=HEADERS, method=method)
            with urllib.request.urlopen(req, timeout=10) as resp:
                final_url = (resp.geturl() or "").strip()
                if final_url:
                    return final_url
        except Exception:
            continue

    return candidate


def deal_keys(deal: dict) -> list:
    keys = []
    deal_id = deal.get("id")
    if deal_id is not None and str(deal_id).strip() != "":
        keys.append(f"id:{deal_id}")
    norm_title = re.sub(r"[^a-z0-9]+", "", (deal.get("name") or "").lower())[:80]
    if norm_title:
        keys.append(f"t:{norm_title}")
    return keys


def load_existing_deals(path: str) -> list:
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        items = data.get("deals") if isinstance(data, dict) else []
        return items if isinstance(items, list) else []
    except Exception as exc:
        print(f"[WARN] Konnte bestehende {path} nicht lesen: {exc}")
        return []


def extract_coupon_and_abo(item: dict) -> tuple[str, bool]:
    offers_raw = item.get("offers")
    offers_list = []

    if isinstance(offers_raw, dict):
        offers_list = [offers_raw]
    elif isinstance(offers_raw, list):
        offers_list = [o for o in offers_raw if isinstance(o, dict)]

    coupon_raw = ""
    for offer in offers_list:
        coupon_raw = (
            offer.get("code")
            or offer.get("coupon")
            or offer.get("promoCode")
            or offer.get("voucher")
            or offer.get("discountCode")
            or ""
        )
        if str(coupon_raw or "").strip():
            break

    if not str(coupon_raw or "").strip():
        coupon_raw = (
            item.get("coupon")
            or item.get("code")
            or item.get("promoCode")
            or item.get("voucher")
            or item.get("discountCode")
            or ""
        )

    coupon = re.sub(r"\s+", " ", str(coupon_raw or "")).strip()

    subscribe_and_save = bool(
        item.get("subscribeAndSave")
        or item.get("sparAbo")
        or item.get("isSubscribeAndSave")
        or any(
            o.get("subscribeAndSave")
            or o.get("sparAbo")
            or o.get("isSubscribeAndSave")
            for o in offers_list
        )
    )

    return coupon, subscribe_and_save


def fetch_fresh_deals(now: str) -> list:
    req = urllib.request.Request(API_URL, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=25) as resp:
        raw_bytes = resp.read()
        encoding = resp.headers.get("Content-Encoding", "")
        raw = decode_body(raw_bytes, encoding)
        payload = json.loads(raw)

    items = payload.get("deals") or []
    print(
        f"[API] ok={payload.get('ok')} | geliefert={len(items)} | "
        f"total={payload.get('total')} | ts={payload.get('ts')}"
    )

    now_ts = datetime.now(timezone.utc).timestamp()
    max_age_seconds = MAX_AGE_HOURS * 3600

    deals = []
    skipped_source = 0
    skipped_age = 0
    skipped_discount = 0

    for item in items:
        source = (item.get("source") or "").strip().lower()
        if source and source not in ("amazon", "piratedeals", "piratedeals.de"):
            skipped_source += 1
            continue

        updated_str = str(item.get("dateTime") or item.get("updatedAt") or now).strip()
        updated_ts = parse_timestamp(updated_str)
        if MAX_AGE_HOURS > 0 and updated_ts and (now_ts - updated_ts) > max_age_seconds:
            skipped_age += 1
            continue

        discount = int(parse_price(item.get("discount")))
        if discount < MIN_DEAL_DISCOUNT:
            skipped_discount += 1
            continue

        raw_link = (item.get("shortLink") or item.get("link") or "").strip()
        resolved_url = resolve_url(raw_link)
        if not resolved_url:
            continue

        title = re.sub(r"\s+", " ", str(item.get("title") or "")).strip()[:160]
        if not title:
            continue

        price = parse_price(item.get("price"))
        price_before = parse_price(item.get("priceBefore"))
        image = str(item.get("image") or "").strip()
        coupon, subscribe_and_save = extract_coupon_and_abo(item)

        deals.append({
            "id": item.get("id"),
            "name": title,
            "category": str(item.get("category") or "").strip(),
            "price": price,
            "priceBefore": price_before,
            "discount": discount,
            "coupon": coupon,
            "subscribeAndSave": subscribe_and_save,
            "image": image,
            "url": resolved_url,
            "source": "piratedeals.de",
            "updated": updated_str,
        })

    print(
        f"[FILTER] behalten={len(deals)} | alt={skipped_age} | "
        f"rabatt={skipped_discount} | quelle={skipped_source}"
    )
    return deals


def deduplicate_deals(deals: list) -> list:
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
    coupon_text = f"\nCode: {deal.get('coupon')}" if deal.get("coupon") else ""
    abo_text = " | Spar-Abo" if deal.get("subscribeAndSave") else ""
    body = f"{deal['name']}\n{price_text}{before_text}{abo_text}{coupon_text}"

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
    previous_deals = load_existing_deals(OUTPUT_FILE) if KEEP_HISTORY else []
    previous_keys = set()
    for d in previous_deals:
        previous_keys.update(deal_keys(d))

    fresh_deals = fetch_fresh_deals(now)
    combined = deduplicate_deals(fresh_deals + previous_deals)
    combined.sort(key=lambda d: (parse_timestamp(d["updated"]), d["discount"]), reverse=True)
    deals = combined[:MAX_DEALS]

    hot_new_deals = [
        d for d in deals
        if d["discount"] >= ALERT_MIN_DISCOUNT and not any(k in previous_keys for k in deal_keys(d))
    ]

    sent = 0
    if not NTFY_TOPIC:
        print("[NTFY] Kein NTFY_TOPIC gesetzt — Versand übersprungen.")
    else:
        for deal in hot_new_deals[:10]:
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

    coupon_count = sum(1 for d in deals if d.get("coupon"))
    amazon_direct_count = sum(1 for d in deals if is_amazon_url(d.get("url", "")))
    print(
        f"[DONE] {len(deals)} Live-Deals gespeichert | "
        f"{amazon_direct_count} direkt Amazon | "
        f"{coupon_count} mit Code | "
        f"{len(hot_new_deals)} neue >= {ALERT_MIN_DISCOUNT}% | "
        f"{sent} ntfy-Pushes gesendet."
    )


if __name__ == "__main__":
    main()
