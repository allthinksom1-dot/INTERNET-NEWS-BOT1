import datetime as dt
import difflib
import email.utils
import hashlib
import html
from html.parser import HTMLParser
import ipaddress
import json
import logging
import os
import re
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "feeds.json"
STATE_PATH = ROOT / "data" / "seen.json"
USER_AGENT = "INTERNET-NEWS-BOT1/2.0 (+https://github.com/allthinksom1-dot/INTERNET-NEWS-BOT1)"
MAX_SEEN_PER_FEED = 5000
MAX_SEEN_EVENTS = 5000
MAX_MESSAGE_LENGTH = 4000
MAX_FEED_BYTES = 5_000_000
MAX_ARTICLE_BYTES = 2_000_000
MIN_BODY_LETTERS = 120

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_PROMOTIONAL_RE = re.compile(
    r"\b(?:sponsored|advertisement|advertorial|promoted content|subscribe now|"
    r"upgrade to (?:premium|pro)|paid subscription|unlock premium|"
    r"i am an ai language model|as an ai language model)\b|"
    r"(?:تبلیغ(?:اتی)?|محتوای حمایت.?شده|خرید اشتراک|ارتقای مدل|"
    r"نسخه.?ی پیشرفته|به.?عنوان یک مدل هوش مصنوعی)",
    re.IGNORECASE,
)
_IRAN_RE = re.compile(
    r"\biran(?:ian)?\b|ایران|ایرانی|تهران|وزارت ارتباطات|"
    r"سازمان تنظیم مقررات|شرکت ارتباطات زیرساخت|مرکز ماهر",
    re.IGNORECASE,
)
_URGENT_RE = re.compile(
    r"\boutage\b|\bdisruption\b|\bshutdown\b|\bcyberattack\b|"
    r"\bdata breach\b|\bvulnerability\b|\bexploit\b|قطعی|اختلال|"
    r"حمله سایبری|نشت اطلاعات|آسیب.?پذیری|فیلترینگ",
    re.IGNORECASE,
)
_CYBER_RE = re.compile(
    r"\bcyber(?:security)?\b|\bhack(?:ed|ing)?\b|\bmalware\b|"
    r"\bransomware\b|\bdata breach\b|\bvulnerability\b|\bexploit\b|"
    r"امنیت سایبری|هک|بدافزار|باج.?افزار|نشت اطلاعات|آسیب.?پذیری",
    re.IGNORECASE,
)
_SENTENCE_RE = re.compile(r"(?<=[.!?؟])\s+")
_NON_ARTICLE_RE = re.compile(
    r"advert|promo|newsletter|related|recommend|subscription|paywall|"
    r"comments|navigation|menu|social|share",
    re.IGNORECASE,
)


def _local_name(tag):
    return tag.rsplit("}", 1)[-1].lower()


def _child_text(element, names):
    for child in element:
        if _local_name(child.tag) in names:
            return "".join(child.itertext()).strip()
    return ""


def _plain_text(value):
    value = html.unescape(value or "")
    value = re.sub(r"(?i)<br\s*/?>|</(?:p|div|li|h[1-6])\s*>", "\n", value)
    value = re.sub(r"<[^>]*>", " ", value)
    value = _URL_RE.sub("", value)
    lines = [re.sub(r"\s+", " ", line).strip() for line in value.splitlines()]
    return "\n".join(line for line in lines if line)


def _published_at(value):
    if not value:
        return ""
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            return ""
    if parsed.tzinfo is None:
        return ""
    return parsed.astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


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
        description = _child_text(
            element, {"content", "encoded", "description", "summary"}
        )
        identity = _child_text(element, {"guid", "id"}) or link or title
        published = _child_text(
            element, {"pubdate", "published", "updated", "date", "dc:date"}
        )
        categories = [
            _plain_text("".join(child.itertext()))
            for child in element
            if _local_name(child.tag) == "category"
        ]
        if not identity or not title:
            continue
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        entries.append(
            {
                "id": digest,
                "title": title,
                "link": link,
                "description": description,
                "published": published,
                "categories": categories,
                "feed_name": feed_name,
            }
        )
    return entries


def fetch_feed(url, feed_name):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=20) as response:
        data = response.read(MAX_FEED_BYTES + 1)
        if len(data) > MAX_FEED_BYTES:
            raise ValueError("Feed exceeds the 5 MB parsing limit.")
        return parse_feed(data, feed_name)


class _ArticleParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.blocks = []
        self.alternates = {}
        self.dates = []
        self.active = None

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        inherited_language = self.stack[-1][1] if self.stack else ""
        language = attributes.get("lang", inherited_language).lower()
        self.stack.append((tag, language))

        marker = " ".join(
            [attributes.get("class", ""), attributes.get("id", "")]
        )
        if (
            tag in {"script", "style", "nav", "footer", "aside", "figcaption"}
            or _NON_ARTICLE_RE.search(marker)
        ):
            self.stack.append(("__hidden__", language))
        if tag == "link" and "alternate" in attributes.get("rel", "").lower():
            alternate_language = attributes.get("hreflang", "").lower()
            if alternate_language.startswith("fa"):
                self.alternates["fa"] = attributes.get("href", "")
            elif alternate_language.startswith("en"):
                self.alternates["en"] = attributes.get("href", "")
        if tag == "meta":
            name = (
                attributes.get("property", "")
                or attributes.get("name", "")
            ).lower()
            if name in {
                "article:published_time",
                "datepublished",
                "date",
                "pubdate",
            }:
                self.dates.append(attributes.get("content", ""))
        if tag in {"p", "h1"} and not any(item[0] == "__hidden__" for item in self.stack):
            scoped = any(parent in {"article", "main"} for parent, _ in self.stack[:-1])
            self.active = {
                "tag": tag,
                "language": language,
                "scoped": scoped,
                "chunks": [],
            }

    def handle_endtag(self, tag):
        if self.active and self.active["tag"] == tag:
            text = _plain_text("".join(self.active["chunks"]))
            if text:
                self.blocks.append(
                    (self.active["tag"], self.active["language"], self.active["scoped"], text)
                )
            self.active = None
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        if self.active and not any(item[0] == "__hidden__" for item in self.stack):
            self.active["chunks"].append(data)

    def localized(self):
        scoped = [block for block in self.blocks if block[2]]
        blocks = scoped or self.blocks
        result = {"titles": {"fa": "", "en": ""}, "bodies": {"fa": [], "en": []}}
        for tag, language, _scoped, text in blocks:
            language = language.split("-", 1)[0] or _language(text)
            if language not in result["bodies"]:
                continue
            if tag == "h1":
                result["titles"][language] = text
            elif _letters(text) >= 20:
                result["bodies"][language].append(text)
        result["bodies"] = {
            language: "\n".join(parts).strip()
            for language, parts in result["bodies"].items()
        }
        return result


def fetch_article(url):
    parsed_url = urllib.parse.urlparse(url)
    if not _safe_https_url(url):
        return {}

    def read_page(page_url):
        if not _safe_https_url(page_url):
            return _empty_article(), page_url
        request = urllib.request.Request(page_url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=15) as response:
            if (
                not _safe_https_url(response.geturl())
                or urllib.parse.urlparse(response.geturl()).hostname != parsed_url.hostname
            ):
                return _empty_article(), response.geturl()
            data = response.read(MAX_ARTICLE_BYTES + 1)
            if len(data) > MAX_ARTICLE_BYTES:
                raise ValueError("Article page exceeds the 2 MB extraction limit.")
            charset = response.headers.get_content_charset() or "utf-8"
        parser = _ArticleParser()
        parser.feed(data.decode(charset, errors="replace"))
        page = parser.localized()
        page["alternates"] = parser.alternates
        page["date"] = next((date for date in parser.dates if date), "")
        return page, response.geturl()

    page, final_url = read_page(url)
    localized = page
    for language in ("fa", "en"):
        if (
            _letters(localized["bodies"][language]) >= MIN_BODY_LETTERS
            and len(_SENTENCE_RE.split(localized["bodies"][language])) >= 3
        ):
            continue
        alternate_url = localized["alternates"].get(language)
        if not alternate_url:
            continue
        target = urllib.parse.urljoin(final_url, alternate_url)
        target_parts = urllib.parse.urlparse(target)
        if (
            not _safe_https_url(target)
            or target_parts.hostname != parsed_url.hostname
        ):
            continue
        alternate, _ = read_page(target)
        localized["bodies"][language] = alternate["bodies"].get(language, "")
        localized["titles"][language] = alternate["titles"].get(language, "")
        if not localized["date"]:
            localized["date"] = alternate.get("date", "")
    return localized


def _empty_article():
    return {
        "titles": {"fa": "", "en": ""},
        "bodies": {"fa": "", "en": ""},
        "alternates": {},
        "date": "",
    }


def _safe_https_url(url):
    parsed = urllib.parse.urlparse(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.hostname.lower() in {"localhost", "localhost.localdomain"}
        or parsed.hostname.lower().endswith(".local")
    ):
        return False
    try:
        return ipaddress.ip_address(parsed.hostname).is_global
    except ValueError:
        return True


def _language(value):
    persian = sum("\u0600" <= char <= "\u06ff" for char in value)
    latin = sum(char.isascii() and char.isalpha() for char in value)
    if persian >= 2 and persian > latin:
        return "fa"
    if latin >= 3 and latin > persian:
        return "en"
    return ""


def _letters(value):
    return sum(char.isalpha() for char in value)


def _bilingual_title(title):
    parts = re.split(r"\s+(?:\||—|–|/)\s+", title, maxsplit=1)
    if len(parts) == 2:
        labels = {_language(part): part for part in parts}
        if labels.get("fa") and labels.get("en"):
            return labels["fa"], labels["en"]
    return "", ""


def _bilingual_body(value):
    paragraphs = [_plain_text(line) for line in value.splitlines()]
    if len(paragraphs) <= 1:
        paragraphs = [
            _plain_text(part)
            for part in re.split(r"(?i)(?<=</p>)|(?<=</div>)|(?<=</li>)", value)
        ]
    language_parts = {"fa": [], "en": []}
    for paragraph in paragraphs:
        language = _language(paragraph)
        if language:
            language_parts[language].append(paragraph)
    return {
        language: "\n".join(parts).strip()
        for language, parts in language_parts.items()
    }


def _key(value):
    value = value.casefold()
    value = re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE)
    return re.sub(r"\s+", " ", value).strip()


def _event_fingerprints(entry):
    return {
        language: hashlib.sha256(_key(entry[f"title_{language}"]).encode()).hexdigest()
        for language in ("fa", "en")
    }


def _event_titles(entry):
    return {language: _key(entry[f"title_{language}"]) for language in ("fa", "en")}


def prepare_entry(entry, feed, article=None):
    title_fa, title_en = _bilingual_title(entry.get("title", ""))
    content = _bilingual_body(entry.get("description", ""))
    article = article or {}
    article_titles = article.get("titles", {})
    article_bodies = article.get("bodies", {})
    title_fa = article_titles.get("fa") or title_fa
    title_en = article_titles.get("en") or title_en
    for language in ("fa", "en"):
        if _letters(article_bodies.get(language, "")) >= MIN_BODY_LETTERS:
            content[language] = article_bodies[language]
    if not title_fa or not title_en:
        return None

    bodies = {language: content[language] for language in ("fa", "en")}
    if any(_letters(body) < MIN_BODY_LETTERS for body in bodies.values()):
        return None
    points = {
        language: _SENTENCE_RE.split(body)[:3]
        for language, body in bodies.items()
    }
    if any(len(items) < 3 or any(not item.strip() for item in items) for items in points.values()):
        return None

    source = entry.get("feed_name") or feed["name"]
    searchable = " ".join(
        [entry.get("title", ""), entry.get("description", "")]
        + entry.get("categories", [])
        + [article_bodies.get("fa", ""), article_bodies.get("en", "")]
    )
    if _PROMOTIONAL_RE.search(searchable):
        return None
    if any(_PROMOTIONAL_RE.search(body) for body in bodies.values()):
        return None

    published_at = _published_at(entry.get("published", "")) or _published_at(
        article.get("date", "")
    )
    if not published_at:
        return None

    prepared = {
        **entry,
        "source": source,
        "title_fa": title_fa,
        "title_en": title_en,
        "body_fa": bodies["fa"],
        "body_en": bodies["en"],
        "points_fa": points["fa"],
        "points_en": points["en"],
        "published_at": published_at,
        "status_fa": "تأییدشده" if feed.get("official") else "گزارش‌شده",
        "status_en": "Confirmed" if feed.get("official") else "Reported",
        "warning_fa": (
            "این متن فقط محتوای دوزبانهٔ منبع را بازتاب می‌دهد؛ "
            "تأیید مستقل جزئیات انجام نشده است."
        ),
        "warning_en": (
            "This report reflects only the source's bilingual content; "
            "its details have not been independently verified."
        ),
        "iran_related": bool(_IRAN_RE.search(searchable)),
        "urgent": bool(_URGENT_RE.search(searchable)),
        "cyber": bool(_CYBER_RE.search(searchable)),
    }
    prepared["fingerprints"] = _event_fingerprints(prepared)
    prepared["event_titles"] = _event_titles(prepared)
    return prepared


def format_message(entry):
    message = "\n".join(
        [
            f"🚨 {entry['title_fa']}",
            "",
            "🇮🇷 فارسی",
            "",
            entry["body_fa"],
            "",
            *[f"🔹 {point.strip()}" for point in entry["points_fa"]],
            "",
            f"⚠️ {entry['warning_fa']}",
            "",
            f"وضعیت: {entry['status_fa']}",
            f"تاریخ: {entry['published_at']}",
            f"منبع: {entry['source']}",
            "",
            "---",
            "",
            f"🇬🇧 {entry['title_en']}",
            "",
            entry["body_en"],
            "",
            *[f"🔹 {point.strip()}" for point in entry["points_en"]],
            "",
            f"⚠️ {entry['warning_en']}",
            "",
            f"Status: {entry['status_en']}",
            f"Date: {entry['published_at']}",
            f"Source: {entry['source']}",
            "",
            "🌐 INTERNET NEWS | اخبار اینترنت",
            "⚖️ Facts. Neutrality. Trust.",
        ]
    )
    if len(message) > MAX_MESSAGE_LENGTH:
        raise ValueError("Bilingual report exceeds Telegram's message length limit.")
    return message


def send_telegram(token, chat_id, entry):
    endpoint = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps(
        {
            "chat_id": chat_id,
            "text": format_message(entry),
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


def _is_duplicate(entry, records):
    current = entry["fingerprints"]
    current_titles = entry["event_titles"]
    for record in records:
        fingerprints = record.get("fingerprints", record)
        if any(
            current.get(language) == fingerprints.get(language)
            for language in ("fa", "en")
        ):
            return True
        titles = record.get("titles")
        if not titles:
            continue
        try:
            prior_date = dt.datetime.strptime(
                record["published_at"], "%Y-%m-%d %H:%M:%S UTC"
            )
            current_date = dt.datetime.strptime(
                entry["published_at"], "%Y-%m-%d %H:%M:%S UTC"
            )
        except (KeyError, ValueError):
            continue
        if abs((current_date - prior_date).total_seconds()) > 72 * 60 * 60:
            continue
        for language in ("fa", "en"):
            left = set(current_titles[language].split())
            right = set(titles.get(language, "").split())
            if len(left) < 4 or len(right) < 4:
                continue
            overlap = len(left & right) / len(left | right)
            sequence = difflib.SequenceMatcher(
                None, current_titles[language], titles.get(language, "")
            ).ratio()
            if overlap >= 0.62 or sequence >= 0.88:
                return True
    return False


def _importance(entry, feed):
    score = feed.get("priority", 0)
    score += 100 if entry["iran_related"] else 0
    score += 50 if entry["urgent"] else 0
    score += 25 if entry["cyber"] else 0
    return score


def _raw_importance(entry, feed):
    searchable = " ".join(
        [entry.get("title", ""), entry.get("description", "")]
        + entry.get("categories", [])
    )
    return (
        feed.get("priority", 0)
        + (100 if _IRAN_RE.search(searchable) else 0)
        + (50 if _URGENT_RE.search(searchable) else 0)
        + (25 if _CYBER_RE.search(searchable) else 0)
    )


def process_feeds(config, state, fetch, publish, fetch_article_page=None):
    seen_by_feed = state.setdefault("seen_by_feed", {})
    initialized_feeds = state.setdefault("initialized_feeds", {})
    seen_events = state.setdefault("seen_events", [])
    errors = 0
    raw_candidates = []
    invalid_ids = []
    feeds = config["feeds"]
    with ThreadPoolExecutor(max_workers=min(10, max(1, len(feeds)))) as executor:
        pending = [
            (feed, executor.submit(fetch, feed["url"], feed["name"]))
            for feed in feeds
        ]
        fetched = []
        for feed, future in pending:
            try:
                fetched.append((feed, future.result()))
            except Exception:
                logger.exception("Could not read feed %s (%s)", feed["name"], feed["url"])
                errors += 1

    for feed, entries in fetched:
        url = feed["url"]
        known_ids = seen_by_feed.setdefault(url, [])
        known = set(known_ids)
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
            raw_candidates.append((url, entry["id"], entry, feed))

    raw_candidates.sort(
        key=lambda item: (
            -_raw_importance(item[2], item[3]),
            _published_at(item[2].get("published", "")),
        )
    )
    raw_candidates = raw_candidates[: config["max_items_per_cycle"] * 2]
    article_pages = [{} for _ in raw_candidates]
    article_errors = [False for _ in raw_candidates]
    if fetch_article_page:
        with ThreadPoolExecutor(max_workers=10) as executor:
            futures = [
                executor.submit(fetch_article_page, entry["link"])
                if entry.get("link")
                else None
                for _, _, entry, _ in raw_candidates
            ]
            for index, future in enumerate(futures):
                if future is None:
                    continue
                try:
                    article_pages[index] = future.result()
                except Exception:
                    logger.exception(
                        "Could not read article page from %s",
                        raw_candidates[index][3]["name"],
                    )
                    errors += 1
                    article_errors[index] = True

    candidates = []
    for index, (url, identity, entry, feed) in enumerate(raw_candidates):
        prepared = prepare_entry(entry, feed, article_pages[index])
        if prepared is None:
            if not article_errors[index]:
                invalid_ids.append((url, identity))
            continue
        try:
            format_message(prepared)
        except ValueError:
            logger.warning("Skipping an oversized bilingual report from %s", feed["name"])
            invalid_ids.append((url, identity))
            continue
        candidates.append((url, identity, prepared, feed))

    for url, identity in invalid_ids:
        seen_by_feed.setdefault(url, []).append(identity)

    candidates.sort(
        key=lambda item: (
            -_importance(item[2], item[3]),
            item[2]["published_at"],
        )
    )
    published_count = 0
    for url, identity, entry, feed in candidates:
        if _is_duplicate(entry, seen_events):
            seen_by_feed.setdefault(url, []).append(identity)
            continue
        if published_count >= config["max_items_per_cycle"]:
            continue
        try:
            publish(entry)
        except Exception:
            logger.exception("Could not publish an item from %s", feed["name"])
            errors += 1
            continue
        seen_by_feed.setdefault(url, []).append(identity)
        seen_events.append(
            {
                "fingerprints": entry["fingerprints"],
                "titles": entry["event_titles"],
                "published_at": entry["published_at"],
            }
        )
        seen_events = seen_events[-MAX_SEEN_EVENTS:]
        published_count += 1

    state["seen_events"] = seen_events
    for url, identities in seen_by_feed.items():
        seen_by_feed[url] = identities[-MAX_SEEN_PER_FEED:]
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
        if not isinstance(feed, dict) or not isinstance(feed.get("url"), str):
            logger.error("Each feed must contain a name and HTTPS URL.")
            return 2
        parsed_url = urllib.parse.urlparse(feed["url"])
        if (
            not feed.get("name")
            or not parsed_url.hostname
            or not _safe_https_url(feed["url"])
            or not isinstance(feed.get("priority", 0), int)
            or not isinstance(feed.get("official", False), bool)
        ):
            logger.error("Each feed must contain a name, HTTPS URL, and valid metadata.")
            return 2

    state = load_json(
        STATE_PATH,
        {"seen_by_feed": {}, "initialized_feeds": {}, "seen_events": []},
    )
    errors = process_feeds(
        config,
        state,
        fetch_feed,
        lambda entry: send_telegram(token, chat_id, entry),
        fetch_article,
    )
    save_state(STATE_PATH, state)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
