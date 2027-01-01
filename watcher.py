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

ALERT_MIN_DISCOUNT = int(os.environ.get("MIN_DISCOUNT", "60"))
MAX_DEALS = int(os.environ.get("MAX_DEALS", "250"))
RESOLVE_REDIRECTS = os.environ.get("RESOLVE_REDIRECTS", "1") == "1"
NTFY_TOPIC = (os.environ.get("NTFY_TOPIC") or "").strip()


def to_bool(val) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val == 1
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "yes", "ja")
    return False


def clean_code(val) -> str:
    if not isinstance(val, str):
        return ""
    cleaned = re.sub(r"\s+", " ", val).strip()
    if not cleaned:
        return ""
    if cleaned.lower() in ("true", "false", "null", "undefined", "none", "-"):
        return ""
    return cleaned


def parse_price(raw_price) -> float:
    if raw_price is None:
        return 0.0
    if isinstance(raw_price, (int, float)):
        return float(raw_price)
    text = re.sub(r"[^0-9.,]", "", str(raw_price).strip())
    if not text:
        return 0.0
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    try:
        return float(text)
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
            return candidate

    return candidate


def deal_keys(deal) -> list:
    keys = []
    deal_id = deal.get("id")
    if deal_id is not None:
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


def extract_offer_flags(item: dict) -> dict:
    offers_raw = item.get("offers")
    offers_list = []

    if isinstance(offers_raw, dict):
        offers_list = [offers_raw]
    elif isinstance(offers_raw, list):
        offers_list = [o for o in offers_raw if isinstance(o, dict)]

    sources = offers_list + [item]

    coupon = ""
    for src in sources:
        for key in ("code", "promoCode", "voucher", "discountCode", "coupon"):
            candidate = clean_code(src.get(key))
            if candidate:
                coupon = candidate
                break
        if coupon:
            break

    has_coupon = False
    if not coupon:
        has_coupon = any(
            to_bool(src.get(key))
            for src in sources
            for key in ("hasCoupon", "coupon")
        )

    subscribe_and_save = any(
        to_bool(src.get(key))
        for src in sources
        for key in ("subscribeAndSave", "sparAbo", "isSubscribeAndSave", "abo")
    )

    change_seller = any(
        to_bool(src.get(key))
        for src in sources
        for key in ("changeSeller", "sellerChange", "switchSeller")
    )

    lightning_deal = any(
        to_bool(src.get(key))
        for src in sources
        for key in ("lightningDeal", "isLightningDeal", "flashDeal", "blitzangebot", "lightning")
    )

    return {
        "coupon": coupon,
        "hasCoupon": has_coupon,
        "subscribeAndSave": subscribe_and_save,
        "changeSeller": change_seller,
        "lightningDeal": lightning_deal,
    }


def fetch_piratedeals_api(now: str):
    cache_bust = int(datetime.now(timezone.utc).timestamp())
    sep = "&" if "?" in API_URL else "?"
    url = f"{API_URL}{sep}_={cache_bust}"

    req_headers = dict(HEADERS)
    req_headers["Cache-Control"] = "no-cache"
    req_headers["Pragma"] = "no-cache"

    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=25) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        payload = json.loads(raw)

    items = payload.get("deals") or []
    print(
        f"[API] ok={payload.get('ok')} | geliefert={len(items)} "
        f"| total={payload.get('total')} | ts={payload.get('ts')}"
    )
    print("[RAW_TOP]", [(i.get("id"), i.get("dateTime"), i.get("updatedAt")) for i in items[:3]])
    if items:
        print("[SAMPLE_LINK]", items[0].get("link"), "|", items[0].get("shortLink"))

    deals = []
    skipped_source = 0
    skipped_url = 0
    for item in items:
        source = (item.get("source") or "").strip().lower()
        if "amazon" not in source:
            skipped_source += 1
            continue

        raw_link = item.get("link") or item.get("shortLink") or ""
        resolved_url = resolve_amazon_url(raw_link)
        if not resolved_url:
            skipped_url += 1
            continue

        title = re.sub(r"\s+", " ", str(item.get("title") or "")).strip()[:160]
        if not title:
            continue

        discount = int(item.get("discount") or 0)
        price = parse_price(item.get("price"))
        price_before = parse_price(item.get("priceBefore"))
        image = str(item.get("image") or "").strip()
        flags = extract_offer_flags(item)
        updated_ts = str(item.get("updatedAt") or item.get("dateTime") or now)

        deals.append({
            "id": item.get("id"),
            "name": title,
            "category": str(item.get("category") or "").strip(),
            "price": price,
            "priceBefore": price_before,
            "discount": discount,
            "coupon": flags["coupon"],
            "hasCoupon": flags["hasCoupon"],
            "subscribeAndSave": flags["subscribeAndSave"],
            "changeSeller": flags["changeSeller"],
            "lightningDeal": flags["lightningDeal"],
            "image": image,
            "url": resolved_url,
            "source": "piratedeals.de",
            "updated": updated_ts,
        })

    print(
        f"[FILTER] amazon_kept={len(deals)} | skipped_source={skipped_source} "
        f"| skipped_url={skipped_url}"
    )
    deals.sort(key=lambda d: (parse_timestamp(d["updated"]), d["discount"]), reverse=True)
    if deals:
        top = deals[0]
        print(f"[TOP] id={top['id']} | updated={top['updated']} | {top['name'][:60]}")
    return deals[:MAX_DEALS]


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

    hints = []
    if deal.get("subscribeAndSave"):
        hints.append("Spar-Abo")
    if deal.get("lightningDeal"):
        hints.append("Blitzangebot")
    if deal.get("changeSeller"):
        hints.append("Andere Verkäufer wählen.")
    if deal.get("hasCoupon") and not deal.get("coupon"):
        hints.append("Coupon aktivieren")

    hints_text = f" | {' · '.join(hints)}" if hints else ""
    coupon_text = f"\nCode: {deal.get('coupon')}" if deal.get("coupon") else ""
    body = f"{deal['name']}\n{price_text}{before_text}{hints_text}{coupon_text}"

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
    previous_deals = load_existing_deals(OUTPUT_FILE)
    previous_keys = set()
    for d in previous_deals:
        previous_keys.update(deal_keys(d))

    raw_deals = fetch_piratedeals_api(now)
    if not raw_deals and previous_deals:
        print("[WARN] Keine API-Deals erhalten — behalte bestehende deals.json unverändert.")
        return

    combined_deals = raw_deals + previous_deals
    deals = deduplicate_deals(combined_deals)
    deals.sort(key=lambda d: (parse_timestamp(d["updated"]), d["discount"]), reverse=True)
    deals = deals[:MAX_DEALS]

    if not deals and previous_deals:
        print("[WARN] Nach Merge 0 Deals — behalte bestehende deals.json unverändert.")
        return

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

    code_count = sum(1 for d in deals if d.get("coupon"))
    coupon_flag_count = sum(1 for d in deals if d.get("hasCoupon"))
    seller_count = sum(1 for d in deals if d.get("changeSeller"))
    lightning_count = sum(1 for d in deals if d.get("lightningDeal"))
    print(
        f"[DONE] {len(deals)} Live-Deals gespeichert | "
        f"{code_count} mit Code | {coupon_flag_count} mit Coupon | "
        f"{seller_count} Verkäufer ändern | {lightning_count} Blitzangebot | "
        f"{len(hot_new_deals)} neue >= {ALERT_MIN_DISCOUNT}% | "
        f"{sent} ntfy-Pushes gesendet."
    )


if __name__ == "__main__":
    main()
