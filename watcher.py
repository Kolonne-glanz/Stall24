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
            return ""

    return ""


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

    sources
