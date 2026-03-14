#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import textwrap
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
CONFIG_DIR = BASE_DIR / "config"
STATE_DIR = BASE_DIR / "state"
LOG_DIR = BASE_DIR / "logs"
DEFAULT_SOURCES = CONFIG_DIR / "sources.json"
DEFAULT_RUNTIME = CONFIG_DIR / "runtime.json"
DEFAULT_SEMANTIC_REFS = CONFIG_DIR / "semantic_refs.json"
STATE_FILE = STATE_DIR / "state.json"
QUEUE_FILE = STATE_DIR / "digest_queue.json"
RUN_LOG = LOG_DIR / "briefing.log"
KST = timezone.utc

try:
    from sentence_transformers import SentenceTransformer, util as st_util
    SEMANTIC_AVAILABLE = True
except ImportError:
    SEMANTIC_AVAILABLE = False

_semantic_model: Any = None
_reference_embeddings: Any = None


def get_semantic_model(model_name: str, refs: list[str]) -> tuple[Any, Any]:
    global _semantic_model, _reference_embeddings
    if _semantic_model is None:
        _semantic_model = SentenceTransformer(model_name)
        _reference_embeddings = _semantic_model.encode(refs, convert_to_tensor=True)
    return _semantic_model, _reference_embeddings


def compute_semantic_score(text: str, model_name: str, refs: list[str], weight: int, threshold: float) -> int:
    if not SEMANTIC_AVAILABLE or not refs:
        return 0
    try:
        model, ref_embeddings = get_semantic_model(model_name, refs)
        embedding = model.encode(text, convert_to_tensor=True)
        similarities = st_util.cos_sim(embedding, ref_embeddings)[0]
        max_sim = float(similarities.max())
        if max_sim >= threshold:
            return int((max_sim - threshold) / (1.0 - threshold) * weight)
    except Exception:
        pass
    return 0


@dataclass
class Item:
    item_id: str
    title: str
    link: str
    source: str
    category: str
    published_at: str | None
    summary: str
    score: int
    urgent: bool
    matched_keywords: list[str]
    raw_guid: str | None = None


def ensure_dirs() -> None:
    for path in (CONFIG_DIR, STATE_DIR, LOG_DIR):
        path.mkdir(parents=True, exist_ok=True)


def log(message: str) -> None:
    ensure_dirs()
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with RUN_LOG.open("a", encoding="utf-8") as fh:
        fh.write(f"[{stamp}] {message}\n")


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def strip_html(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).strip()


def first_text(elem: ET.Element | None, names: list[str]) -> str | None:
    if elem is None:
        return None
    for name in names:
        found = elem.find(name)
        if found is not None and found.text:
            return found.text.strip()
    return None


def parse_datetime(text: str | None) -> str | None:
    if not text:
        return None
    text = text.strip()
    for parser in (
        lambda s: parsedate_to_datetime(s),
        lambda s: datetime.fromisoformat(s.replace("Z", "+00:00")),
    ):
        try:
            dt = parser(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).isoformat()
        except Exception:
            continue
    return text


def fetch_url(url: str, timeout: int = 15) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "openclaw-script-briefing/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def parse_feed(xml_bytes: bytes, source_name: str, category: str) -> list[dict[str, Any]]:
    root = ET.fromstring(xml_bytes)
    items: list[dict[str, Any]] = []

    # RSS
    for item in root.findall("./channel/item"):
        title = first_text(item, ["title"]) or "(untitled)"
        link = first_text(item, ["link"]) or ""
        guid = first_text(item, ["guid"])
        summary = first_text(item, ["description"]) or ""
        published = parse_datetime(first_text(item, ["pubDate", "published", "updated"]))
        items.append({
            "title": title,
            "link": link,
            "guid": guid,
            "summary": strip_html(summary),
            "published_at": published,
            "source": source_name,
            "category": category,
        })

    # Atom
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    for entry in root.findall("./atom:entry", ns):
        title = first_text(entry, ["{http://www.w3.org/2005/Atom}title"]) or "(untitled)"
        link_elem = entry.find("{http://www.w3.org/2005/Atom}link")
        link = link_elem.attrib.get("href", "") if link_elem is not None else ""
        guid = first_text(entry, ["{http://www.w3.org/2005/Atom}id"])
        summary = first_text(entry, ["{http://www.w3.org/2005/Atom}summary", "{http://www.w3.org/2005/Atom}content"]) or ""
        published = parse_datetime(first_text(entry, ["{http://www.w3.org/2005/Atom}published", "{http://www.w3.org/2005/Atom}updated"]))
        items.append({
            "title": title,
            "link": link,
            "guid": guid,
            "summary": strip_html(summary),
            "published_at": published,
            "source": source_name,
            "category": category,
        })

    return items


def normalize_title(title: str) -> str:
    title = title.strip()
    while True:
        updated = re.sub(r"^\([^)]*\)\s*", "", title).strip()
        updated = re.sub(r"^(\d+(st|nd|rd|th)\s+LD)\s*", "", updated, flags=re.IGNORECASE).strip()
        if updated == title:
            break
        title = updated
    title = re.sub(r"\s+", " ", title)
    return title.lower()


def contains_keyword(haystack: str, keyword: str) -> bool:
    token = keyword.lower().strip()
    if not token:
        return False
    if re.fullmatch(r"[a-z0-9 ._-]+", token):
        pattern = r"(?<![a-z])" + re.escape(token).replace(r"\ ", r"\\s+") + r"(?![a-z])"
        return re.search(pattern, haystack) is not None
    return token in haystack


def score_item(entry: dict[str, Any], runtime: dict[str, Any], source_cfg: dict[str, Any], semantic_refs: list[str] | None = None) -> Item:
    title = entry["title"].strip()
    summary = entry.get("summary", "").strip()
    haystack = f"{title}\n{summary}".lower()
    keywords = runtime.get("urgent_keywords", [])
    source_keywords = source_cfg.get("urgent_keywords", [])
    matched = sorted({kw for kw in keywords + source_keywords if contains_keyword(haystack, kw)})
    score = source_cfg.get("base_score", 0)
    score += len(matched) * int(runtime.get("keyword_score", 35))
    lowered_title = title.lower().strip()
    if lowered_title.startswith("breaking") or lowered_title.startswith("속보"):
        score += 25
    if any(token in haystack for token in ["halt", "suspend", "급락", "폭락", "긴급", "earthquake", "explosion", "전쟁", "martial law", "계엄", "airstrike", "missile"]):
        score += 30
    if runtime.get("semantic_enabled") and SEMANTIC_AVAILABLE and semantic_refs:
        score += compute_semantic_score(
            f"{title}\n{summary}",
            model_name=runtime.get("semantic_model", "paraphrase-multilingual-MiniLM-L12-v2"),
            refs=semantic_refs,
            weight=int(runtime.get("semantic_weight", 40)),
            threshold=float(runtime.get("semantic_threshold", 0.5)),
        )
    threshold = int(runtime.get("urgent_threshold", 70))
    raw_guid = entry.get("guid") or entry.get("link") or title
    item_id = hashlib.sha1(raw_guid.encode("utf-8")).hexdigest()
    return Item(
        item_id=item_id,
        title=title,
        link=entry.get("link", ""),
        source=entry.get("source", "unknown"),
        category=entry.get("category", source_cfg.get("category", "general")),
        published_at=entry.get("published_at"),
        summary=summary,
        score=score,
        urgent=score >= threshold,
        matched_keywords=matched,
        raw_guid=raw_guid,
    )


def collect(runtime: dict[str, Any], sources: list[dict[str, Any]], state: dict[str, Any], semantic_refs: list[str] | None = None) -> tuple[list[Item], list[str]]:
    seen = set(state.get("seen_ids", []))
    seen_titles: set[str] = set()
    items: list[Item] = []
    errors: list[str] = []
    max_items_per_feed = int(runtime.get("max_items_per_feed", 15))

    for source in sources:
        try:
            xml_bytes = fetch_url(source["url"], timeout=int(runtime.get("http_timeout_sec", 15)))
            parsed = parse_feed(xml_bytes, source["name"], source.get("category", "general"))
            for entry in parsed[:max_items_per_feed]:
                scored = score_item(entry, runtime, source, semantic_refs)
                norm_title = normalize_title(scored.title)
                if scored.item_id in seen or norm_title in seen_titles:
                    continue
                seen_titles.add(norm_title)
                items.append(scored)
        except (urllib.error.URLError, ET.ParseError, TimeoutError, ValueError) as exc:
            errors.append(f"{source['name']}: {exc}")
    return items, errors


def trim_seen_ids(state: dict[str, Any], max_seen: int) -> None:
    state["seen_ids"] = state.get("seen_ids", [])[-max_seen:]


def append_queue(items: list[Item]) -> None:
    queue = load_json(QUEUE_FILE, {"items": []})
    queue_items = queue.get("items", [])
    existing = {item["item_id"] for item in queue_items}
    added = 0
    for item in items:
        if item.item_id in existing:
            continue
        queue_items.append(asdict(item))
        added += 1
    queue["items"] = queue_items
    save_json(QUEUE_FILE, queue)
    log(f"queued {added} item(s)")


def send_telegram(text: str, prefix_api: bool = False) -> None:
    bot_token = os.getenv("TG_BOT_TOKEN")
    chat_id = os.getenv("TG_CHAT_ID")
    if not bot_token or not chat_id:
        raise RuntimeError("Missing TG_BOT_TOKEN or TG_CHAT_ID")
    prefixes = ["[clawra]"]
    if prefix_api:
        prefixes.append("[API]")
    text = " ".join(prefixes + [text])
    payload = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode()
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{bot_token}/sendMessage",
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        body = resp.read().decode("utf-8", errors="replace")
        if resp.status != 200:
            raise RuntimeError(f"Telegram send failed: {resp.status} {body}")


def format_urgent(item: Item) -> str:
    bits = [f"[긴급] {item.title}"]
    meta = f"출처 {item.source}"
    if item.published_at:
        meta += f" | {item.published_at}"
    meta += f" | score {item.score}"
    bits.append(meta)
    if item.matched_keywords:
        bits.append(f"키워드: {', '.join(item.matched_keywords)}")
    if item.link:
        bits.append(item.link)
    return "\n".join(bits)


def format_digest(items: list[dict[str, Any]], max_items: int) -> str:
    selected = sorted(items, key=lambda x: (-x.get("score", 0), x.get("published_at") or ""))[:max_items]
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in selected:
        grouped.setdefault(item.get("category", "general"), []).append(item)

    lines = [f"[정기 브리핑] {len(selected)}건"]
    for category, group in grouped.items():
        lines.append(f"- {category}")
        for idx, item in enumerate(group, start=1):
            title = item.get("title", "(untitled)")
            source = item.get("source", "unknown")
            lines.append(f"  {idx}. {title} ({source})")
            if item.get("link"):
                lines.append(f"     {item['link']}")
    return "\n".join(lines)


def cmd_check(args: argparse.Namespace) -> int:
    ensure_dirs()
    runtime = load_json(Path(args.runtime), {})
    sources = load_json(Path(args.sources), [])
    state = load_json(STATE_FILE, {"seen_ids": [], "last_check_at": None, "last_digest_at": None})
    semantic_refs = load_json(Path(args.semantic_refs), []) if runtime.get("semantic_enabled") else None

    items, errors = collect(runtime, sources, state, semantic_refs)
    urgent = [item for item in items if item.urgent]
    non_urgent = [item for item in items if not item.urgent]

    for item in items:
        state.setdefault("seen_ids", []).append(item.item_id)
    trim_seen_ids(state, int(runtime.get("max_seen_ids", 2000)))
    state["last_check_at"] = datetime.now(timezone.utc).isoformat()
    if errors:
        state["last_errors"] = errors
        log("errors: " + " | ".join(errors))
    save_json(STATE_FILE, state)

    if non_urgent:
        append_queue(non_urgent)

    sent_urgent = 0
    if args.send:
        for item in urgent:
            send_telegram(format_urgent(item), prefix_api=bool(args.api_prefix))
            sent_urgent += 1
    elif urgent:
        print("\n\n".join(format_urgent(item) for item in urgent))

    log(f"check done: total={len(items)} urgent={len(urgent)} queued={len(non_urgent)} sent={sent_urgent}")
    result = {
        "fetched": len(items),
        "urgent": len(urgent),
        "queued": len(non_urgent),
        "sent_urgent": sent_urgent,
        "errors": errors,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_digest(args: argparse.Namespace) -> int:
    ensure_dirs()
    runtime = load_json(Path(args.runtime), {})
    queue = load_json(QUEUE_FILE, {"items": []})
    items = queue.get("items", [])
    if not items:
        log("digest skipped: queue empty")
        print(json.dumps({"sent": 0, "reason": "queue empty"}, ensure_ascii=False, indent=2))
        return 0

    message = format_digest(items, max_items=int(runtime.get("digest_max_items", 12)))
    if args.send:
        send_telegram(message, prefix_api=bool(args.api_prefix))
        queue["items"] = []
        save_json(QUEUE_FILE, queue)
        state = load_json(STATE_FILE, {"seen_ids": []})
        state["last_digest_at"] = datetime.now(timezone.utc).isoformat()
        save_json(STATE_FILE, state)
        log(f"digest sent: {len(items)} item(s)")
        print(json.dumps({"sent": len(items)}, ensure_ascii=False, indent=2))
    else:
        print(message)
        print(json.dumps({"preview_count": len(items), "queue_retained": True}, ensure_ascii=False, indent=2))
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    ensure_dirs()
    queue = load_json(QUEUE_FILE, {"items": []})
    state = load_json(STATE_FILE, {})
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "queue_count": len(queue.get("items", [])),
        "last_check_at": state.get("last_check_at"),
        "last_digest_at": state.get("last_digest_at"),
        "note": "Reserved for future low-frequency AI audit/summarization (e.g. 2x/day). No AI call is made by this script.",
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Script-first periodic briefing collector")
    parser.add_argument("--sources", default=str(DEFAULT_SOURCES))
    parser.add_argument("--runtime", default=str(DEFAULT_RUNTIME))
    parser.add_argument("--semantic-refs", default=str(DEFAULT_SEMANTIC_REFS))
    sub = parser.add_subparsers(dest="cmd", required=True)

    check = sub.add_parser("check", help="fetch feeds, score urgency, send only urgent items")
    check.add_argument("--send", action="store_true", help="send urgent items to Telegram")
    check.add_argument("--api-prefix", action="store_true", help="prefix Telegram messages with [API]")
    check.set_defaults(func=cmd_check)

    digest = sub.add_parser("digest", help="send queued non-urgent items if any")
    digest.add_argument("--send", action="store_true", help="send digest to Telegram")
    digest.add_argument("--api-prefix", action="store_true", help="prefix Telegram messages with [API]")
    digest.set_defaults(func=cmd_digest)

    audit = sub.add_parser("audit", help="emit state for future low-frequency AI audit")
    audit.set_defaults(func=cmd_audit)
    return parser


if __name__ == "__main__":
    parser = build_parser()
    args = parser.parse_args()
    try:
        raise SystemExit(args.func(args))
    except KeyboardInterrupt:
        log("interrupted")
        raise SystemExit(130)
    except Exception as exc:
        log(f"fatal: {exc}")
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
