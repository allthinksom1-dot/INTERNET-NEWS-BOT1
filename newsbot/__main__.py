import hashlib
import html
import json
import logging
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "feeds.json"
STATE_PATH = ROOT / "data" / "seen.json"
USER_AGENT = "INTERNET-NEWS-BOT1/1.0 (+https://github.com/allthinksom1-dot/INTERNET-NEWS-BOT1)"
MAX_SEEN_PER_FEED = 5000
MAX_MESSAGE_LENGTH = 4000

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)


def _local_name(tag):
    return tag.rsplit("}", 1)[-1].lower()


def _child_text(element, names):
    for child in element:
        if _local_name(child.tag) in names:
            return "".join(child.itertext()).strip()
    return ""


def _plain_text(value):
    value = html.unescape(value)
    value = re.sub(r"<[^>]*>", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def parse_feed(xml_data, feed_name):
    root = ET.fromstring(xml_data)
    entries = []
    for element in root.iter():
        if _local_name(element.tag) not in {"item", "entry"}:
            continue

        title = _plain_text(_child_text(element, {"title"}))
        link = _child_text(element, {"link"})
        if not link:
            for child in element:
                if _local_name(child.tag) == "link" and child.attrib.get("href"):
                    if child.attrib.get("rel", "alternate") == "alternate":
                        link = child.attrib["href"]
                        break
        link = html.unescape(link).strip()
        description = _plain_text(
            _child_text(element, {"description", "summary", "encoded", "content"})
        )
        identity = _child_text(element, {"guid", "id"}) or link or title
        if not identity or not title:
            continue
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        entries.append(
            {
                "id": digest,
                "title": title,
                "link": link,
                "description": description,
                "feed_name": feed_name,
            }
        )
    return entries


def fetch_feed(url, feed_name):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=20) as response:
        return parse_feed(response.read(), feed_name)


def format_message(entry):
    title = html.escape(entry["title"], quote=False)
    description = entry["description"]
    link = entry["link"]
    message = f"<b>{title}</b>"
    if description:
        message += f"\n\n{html.escape(description, quote=False)}"
    if link:
        parsed = urllib.parse.urlparse(link)
        if parsed.scheme in {"http", "https"} and parsed.netloc:
            message += f'\n\n<a href="{html.escape(link, quote=True)}">مشاهدهٔ خبر</a>'
    return message[:MAX_MESSAGE_LENGTH]


def send_telegram(token, chat_id, entry):
    endpoint = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps(
        {
            "chat_id": chat_id,
            "text": format_message(entry),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        endpoint,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            result = json.loads(response.read())
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Telegram API returned HTTP {error.code}: {detail}") from error
    if not result.get("ok"):
        raise RuntimeError(f"Telegram API rejected the message: {result}")


def load_json(path, default):
    try:
        with path.open(encoding="utf-8") as file:
            return json.load(file)
    except FileNotFoundError:
        return default


def save_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as file:
        json.dump(state, file, ensure_ascii=False, indent=2)
        file.write("\n")
        temporary_path = Path(file.name)
    temporary_path.replace(path)


def process_feeds(config, state, fetch, publish):
    seen_by_feed = state.setdefault("seen_by_feed", {})
    initialized_feeds = state.setdefault("initialized_feeds", {})
    errors = 0

    for feed in config["feeds"]:
        name, url = feed["name"], feed["url"]
        known_ids = seen_by_feed.setdefault(url, [])
        known = set(known_ids)
        try:
            entries = fetch(url, name)
        except Exception:
            logger.exception("Could not read feed %s (%s)", name, url)
            errors += 1
            continue

        unseen = [entry for entry in entries if entry["id"] not in known]
        chronological = list(reversed(unseen))
        if not initialized_feeds.get(url, bool(known_ids)):
            initial_count = config["initial_items_per_feed"]
            chronological, skipped = (
                chronological[-initial_count:],
                chronological[:-initial_count],
            )
            known_ids.extend(entry["id"] for entry in skipped)
            known.update(entry["id"] for entry in skipped)
            initialized_feeds[url] = True
        else:
            chronological = chronological[: config["max_items_per_cycle"]]

        for entry in chronological:
            try:
                publish(entry)
            except Exception:
                logger.exception("Could not publish an item from %s", name)
                errors += 1
                continue
            known_ids.append(entry["id"])
            known.add(entry["id"])

        seen_by_feed[url] = known_ids[-MAX_SEEN_PER_FEED:]
    state["initialized_feeds"] = initialized_feeds

    return errors


def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        logger.error("Set the TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID secrets.")
        return 2

    config = load_json(CONFIG_PATH, None)
    if not isinstance(config, dict) or not config.get("feeds"):
        logger.error("Add at least one RSS source to %s.", CONFIG_PATH)
        return 2

    for key in ("initial_items_per_feed", "max_items_per_cycle"):
        if not isinstance(config.get(key), int) or config[key] < 1:
            logger.error("Configuration value %s must be a positive integer.", key)
            return 2
    for feed in config["feeds"]:
        if not isinstance(feed, dict) or not feed.get("name") or not feed.get("url"):
            logger.error("Each feed must contain a non-empty name and URL.")
            return 2

    state = load_json(STATE_PATH, {"seen_by_feed": {}, "initialized_feeds": {}})
    errors = process_feeds(
        config,
        state,
        fetch_feed,
        lambda entry: send_telegram(token, chat_id, entry),
    )
    save_state(STATE_PATH, state)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
