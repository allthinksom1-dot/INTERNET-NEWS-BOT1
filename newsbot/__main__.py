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
import threading
import time
from collections import Counter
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
MIN_BODY_LETTERS = 60
MAX_REPORT_BODY_CHARS = 700
MAX_NEWS_AGE = dt.timedelta(days=14)
GOOGLE_TRANSLATE_URL = "https://translate.googleapis.com/translate_a/single"
GOOGLE_TRANSLATE_MIN_INTERVAL = 1.0
_google_translate_lock = threading.Lock()
_last_google_translate_request = 0.0
TELEGRAM_MIN_INTERVAL = 3.1
_telegram_send_lock = threading.Lock()
_last_telegram_request = 0.0

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_PROMOTIONAL_RE = re.compile(
    r"\b(?:sponsored|advertisement|advertorial|promoted content|subscribe now|"
    r"upgrade to (?:premium|pro)|paid subscription|unlock premium|buy now|"
    r"shop now|sign up now|start (?:your )?free trial|download our app|"
    r"i am an ai language model|as an ai language model)\b|"
    r"(?:تبلیغ(?:اتی)?|محتوای حمایت.?شده|خرید اشتراک|ارتقای مدل|"
    r"نسخه.?ی پیشرفته|به.?عنوان یک مدل هوش مصنوعی|همین حالا بخرید|"
    r"ثبت.?نام کنید|رایگان امتحان کنید|دانلود اپلیکیشن)",
    re.IGNORECASE,
)
_TOPIC_PATTERNS = {
    "internet": re.compile(
        r"\binternet\b|\bweb\b|\bconnectivity\b|اینترنت|وب|اتصال",
        re.IGNORECASE,
    ),
    "telecom": re.compile(
        r"\btelecom(?:munications)?\b|\bcarrier\b|\boperator\b|\bisp\b|"
        r"\b5g\b|\b4g\b|\bmobile network\b|اپراتور|مخابرات|ارتباطات|"
        r"همراه|اینترنت ثابت|نسل پنجم|نسل چهارم",
        re.IGNORECASE,
    ),
    "cloud": re.compile(
        r"\bcloud\b|\bcloudflare\b|\baws\b|\bamazon web services\b|"
        r"\bgoogle cloud\b|\bazure\b|\bgithub\b|\bmicrosoft\b|"
        r"\bdata ?cent(?:er|re)\b|\bcdn\b|\bdns\b|ابر|دیتاسنتر|مرکز داده|"
        r"کلاد|شبکه توزیع محتوا|زیرساخت ابری",
        re.IGNORECASE,
    ),
    "security": re.compile(
        r"\bcyber(?:security)?\b|\bhack(?:ed|ing)?\b|\bmalware\b|"
        r"\bransomware\b|\bdata breach\b|\bvulnerability\b|\bexploit\b|"
        r"\bsecurity patch\b|امنیت سایبری|هک|بدافزار|باج.?افزار|"
        r"نشت اطلاعات|آسیب.?پذیری|رخنه|وصله امنیتی",
        re.IGNORECASE,
    ),
    "ai": re.compile(
        r"\bartificial intelligence\b|\bmachine learning\b|\bgenerative ai\b|"
        r"\bopenai\b|\banthropic\b|\bdeepmind\b|\bai\b|هوش مصنوعی|"
        r"یادگیری ماشین|مدل زبانی",
        re.IGNORECASE,
    ),
    "technology": re.compile(
        r"\btechnology\b|\btech\b|\bsoftware\b|\bsmartphone\b|\bstartup\b|"
        r"\bsemiconductor\b|\bchipmaker\b|\boperating system\b|فناوری|"
        r"تکنولوژی|نرم.?افزار|گوشی هوشمند|استارتاپ|تراشه|سیستم.?عامل",
        re.IGNORECASE,
    ),
    "vpn": re.compile(
        r"\bvpn\b|\bwireguard\b|\bopenvpn\b|\bquic\b|\bhttp/3\b|"
        r"\bprotocol\b|\bencryption\b|وی.?پی.?ان|پروتکل|رمزنگاری|"
        r"وایرگارد|کوئیک",
        re.IGNORECASE,
    ),
}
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
_SENSITIVE_RE = re.compile(
    r"\bcyberattack\b|\bcyber attack\b|\bhack(?:ed|ing)?\b|\bransomware\b|"
    r"\bdata breach\b|\bdata leak\b|\bstolen data\b|\bfinancial loss(?:es)?\b|"
    r"\blosses of\b|\baccused\b|\ballegation\b|\bblamed\b|\bsabotage\b|"
    r"\bwar\b|\bterror(?:ism|ist)?\b|\bcasualt(?:y|ies)\b|"
    r"\bdamage(?:s)?\b|\bpolitical interference\b|\belection fraud\b|"
    r"\bsanctions\b|\bcensorship\b|\bstate-sponsored\b|"
    r"حمله سایبری|حمله هکری|هک|باج.?افزار|نشت اطلاعات|سرقت داده|"
    r"خسارت|زیان مالی|متهم|اتهام|خرابکاری|جنگ|تروریسم|تلفات|"
    r"مداخله سیاسی|تقلب انتخاباتی|تحریم|سانسور|حمله دولتی",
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


def _parse_timestamp(value):
    if not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(dt.timezone.utc)


def _published_at(value):
    parsed = _parse_timestamp(value)
    return parsed.strftime("%Y-%m-%d %H:%M:%S UTC") if parsed else ""


def _is_stale(entry, article=None):
    published = _parse_timestamp(entry.get("published", "")) or _parse_timestamp(
        (article or {}).get("date", "")
    )
    if not published:
        return False
    now = dt.datetime.now(dt.timezone.utc)
    return published < now - MAX_NEWS_AGE or published > now + dt.timedelta(minutes=15)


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


def _digit_tokens(value):
    normalized = value.translate(
        str.maketrans(
            "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
            "01234567890123456789",
        )
    )
    return Counter(re.findall(r"\d+", normalized))


def _retry_after_seconds(value, attempt):
    delay = None
    if value is not None and value != "":
        try:
            delay = float(value)
        except ValueError:
            try:
                retry_at = email.utils.parsedate_to_datetime(value)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=dt.timezone.utc)
                delay = (
                    retry_at - dt.datetime.now(dt.timezone.utc)
                ).total_seconds()
            except (TypeError, ValueError, OverflowError):
                pass
    if delay is None:
        delay = 2**attempt
    return max(0, delay)


def translate_text(value, target_language):
    global _last_google_translate_request

    if target_language not in {"fa", "en"}:
        raise ValueError("Google Translate target must be 'fa' or 'en'.")
    value = _plain_text(value)
    if not value or len(value) > 2000:
        raise ValueError("Translation input must contain 1-2000 plain-text characters.")

    query = urllib.parse.urlencode(
        {
            "client": "gtx",
            "sl": _language(value) or "auto",
            "tl": target_language,
            "dt": "t",
            "q": value,
        }
    )
    request = urllib.request.Request(
        f"{GOOGLE_TRANSLATE_URL}?{query}",
        headers={"User-Agent": USER_AGENT},
    )
    with _google_translate_lock:
        for attempt in range(3):
            now = time.monotonic()
            delay = GOOGLE_TRANSLATE_MIN_INTERVAL - (
                now - _last_google_translate_request
            )
            if delay > 0:
                time.sleep(delay)
                now = time.monotonic()
            _last_google_translate_request = now
            try:
                with urllib.request.urlopen(request, timeout=15) as response:
                    result = json.loads(response.read())
            except urllib.error.HTTPError as error:
                if error.code == 429 and attempt < 2:
                    retry_after = (
                        error.headers.get("Retry-After") if error.headers else None
                    )
                    time.sleep(_retry_after_seconds(retry_after, attempt))
                    continue
                raise RuntimeError(
                    f"Google Translate returned HTTP {error.code}."
                ) from error
            except (
                urllib.error.URLError,
                TimeoutError,
                json.JSONDecodeError,
            ) as error:
                raise RuntimeError(
                    "Google Translate is unavailable or returned invalid data."
                ) from error
            break

    try:
        translated = "".join(
            segment[0] for segment in result[0] if segment and segment[0]
        ).strip()
    except (IndexError, TypeError) as error:
        raise RuntimeError(
            "Google Translate returned an unsupported response."
        ) from error
    if not translated or _PROMOTIONAL_RE.search(translated):
        raise RuntimeError("Google Translate returned empty or non-news content.")
    if _language(translated) != target_language:
        raise RuntimeError("Google Translate did not return the requested language.")
    if _digit_tokens(value) != _digit_tokens(translated):
        raise RuntimeError("Google Translate changed numeric details; report withheld.")
    return translated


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


def _topic_categories(value):
    return [name for name, pattern in _TOPIC_PATTERNS.items() if pattern.search(value)]


def _excerpt(value):
    value = _plain_text(value)
    if len(value) <= MAX_REPORT_BODY_CHARS:
        return value
    chunks = []
    for paragraph in value.splitlines():
        sentences = _SENTENCE_RE.split(paragraph)
        for sentence in sentences:
            sentence = sentence.strip()
            if not sentence:
                continue
            candidate = "\n".join(chunks + [sentence])
            if len(candidate) > MAX_REPORT_BODY_CHARS:
                return "\n".join(chunks).strip()
            chunks.append(sentence)
    return "\n".join(chunks).strip()


def _source_content(entry, article):
    article = article or {}
    article_titles = article.get("titles", {})
    article_bodies = article.get("bodies", {})
    title_fa, title_en = _bilingual_title(entry.get("title", ""))
    title_fa = article_titles.get("fa") or title_fa
    title_en = article_titles.get("en") or title_en

    rss_bodies = _bilingual_body(entry.get("description", ""))
    bodies = {
        language: article_bodies.get(language, "")
        for language in ("fa", "en")
    }
    for language in ("fa", "en"):
        if _letters(bodies[language]) < MIN_BODY_LETTERS:
            bodies[language] = rss_bodies[language]

    if (
        _letters(bodies["fa"]) >= MIN_BODY_LETTERS
        and _letters(bodies["en"]) >= MIN_BODY_LETTERS
        and title_fa
        and title_en
    ):
        return {
            "direct_bilingual": True,
            "title_fa": title_fa,
            "title_en": title_en,
            "body_fa": bodies["fa"],
            "body_en": bodies["en"],
        }

    raw_title = _plain_text(entry.get("title", ""))
    available = [
        language
        for language in ("fa", "en")
        if _letters(bodies.get(language, "")) >= MIN_BODY_LETTERS
    ]
    if not available:
        detected_language = _language(raw_title)
        if detected_language and _letters(rss_bodies[detected_language]) >= MIN_BODY_LETTERS:
            bodies[detected_language] = rss_bodies[detected_language]
            available = [detected_language]
    if not available:
        return {}

    title_languages = {
        "fa": title_fa,
        "en": title_en,
    }
    title_language = next(
        (language for language in ("fa", "en") if title_languages[language]),
        "",
    )
    source_language = (
        title_language
        if title_language in available
        else max(available, key=lambda language: _letters(bodies[language]))
    )
    source_title = title_languages[source_language] or raw_title
    if not source_title:
        return {}
    return {
        "direct_bilingual": False,
        "source_language": source_language,
        "source_title": source_title,
        "source_body": bodies[source_language],
    }


def _key_points(value):
    sentences = [
        sentence.strip()
        for sentence in _SENTENCE_RE.split(value)
        if sentence.strip()
    ]
    if len(sentences) < 2:
        sentences = [part.strip() for part in value.splitlines() if part.strip()]
    return sentences[:3]


def prepare_entry(entry, feed, article=None, translator=translate_text):
    article = article or {}
    source = _source_content(entry, article)
    if not source:
        return None
    if source["direct_bilingual"]:
        title_fa, title_en = source["title_fa"], source["title_en"]
        body_fa, body_en = source["body_fa"], source["body_en"]
        source_language = "fa"
        source_title = title_fa
        source_body = body_fa
    else:
        source_language = source["source_language"]
        source_title = source["source_title"]
        source_body = source["source_body"]
    if not source_language or _letters(source_body) < MIN_BODY_LETTERS:
        return None

    source_body = _excerpt(source_body)
    if _letters(source_body) < MIN_BODY_LETTERS:
        return None
    source_bodies = (
        [source.get("body_fa", ""), source.get("body_en", "")]
        if source["direct_bilingual"]
        else [source_body]
    )
    searchable = " ".join(
        [entry.get("title", ""), source_body]
        + entry.get("categories", [])
        + source_bodies
    )
    categories = _topic_categories(searchable)
    if not categories or _PROMOTIONAL_RE.search(searchable):
        return None
    if not source_title or _PROMOTIONAL_RE.search(source_title):
        return None

    if source["direct_bilingual"]:
        title_fa = _excerpt(title_fa)
        title_en = _excerpt(title_en)
        body_fa = _excerpt(body_fa)
        body_en = _excerpt(body_en)
    else:
        target_language = "en" if source_language == "fa" else "fa"
        translated_report = translator(
            f"{source_title}\n\n{source_body}",
            target_language,
        )
        translated_parts = re.split(r"\n\s*\n", translated_report, maxsplit=1)
        if len(translated_parts) != 2:
            translated_title = translator(source_title, target_language)
            translated_body = translator(source_body, target_language)
        else:
            translated_title, translated_body = translated_parts
        translated_title = translated_title.strip()
        translated_body = translated_body.strip()
        if source_language == "fa":
            title_fa, title_en = source_title, translated_title
            body_fa, body_en = source_body, translated_body
        else:
            title_en, title_fa = source_title, translated_title
            body_en, body_fa = source_body, translated_body

    title_fa = _excerpt(title_fa)
    title_en = _excerpt(title_en)
    body_fa = _excerpt(body_fa)
    body_en = _excerpt(body_en)
    bodies = {"fa": body_fa, "en": body_en}
    if any(_letters(body) < MIN_BODY_LETTERS for body in bodies.values()):
        return None
    points = {language: _key_points(body) for language, body in bodies.items()}
    if any(not language_points for language_points in points.values()):
        return None

    published_at = _published_at(entry.get("published", "")) or _published_at(
        article.get("date", "")
    )
    if not published_at or _is_stale(entry, article):
        return None

    source = feed["name"]
    topic_text = " ".join(
        [entry.get("title", ""), source_body]
        + entry.get("categories", [])
    )
    prepared = {
        **entry,
        "source": source,
        "sources": [source],
        "source_group": feed.get("publisher_group")
        or urllib.parse.urlparse(feed["url"]).hostname,
        "title_fa": title_fa,
        "title_en": title_en,
        "body_fa": body_fa,
        "body_en": body_en,
        "points_fa": points["fa"],
        "points_en": points["en"],
        "published_at": published_at,
        "status_fa": "گزارش‌شده",
        "status_en": "Reported",
        "warning_fa": (
            "این متن گزیده و برگردانِ وفادار به منبع است؛ جزئیات حساس تا تأیید مستقل قطعی نیست."
        ),
        "warning_en": (
            "This is a source-based excerpt and translation; sensitive details remain "
            "unconfirmed until independently verified."
        ),
        "iran_related": bool(_IRAN_RE.search(topic_text)),
        "urgent": bool(_URGENT_RE.search(topic_text)),
        "cyber": bool(_CYBER_RE.search(topic_text)),
        "sensitive": bool(_SENSITIVE_RE.search(topic_text)),
        "official": bool(feed.get("official")),
        "categories": categories,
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


def _telegram_retry_after(result, headers, attempt):
    retry_after = result.get("parameters", {}).get("retry_after")
    if retry_after is None and headers:
        retry_after = headers.get("Retry-After")
    return _retry_after_seconds(retry_after, attempt)


def send_telegram(token, chat_id, entry):
    global _last_telegram_request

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
    with _telegram_send_lock:
        for attempt in range(3):
            now = time.monotonic()
            delay = TELEGRAM_MIN_INTERVAL - (now - _last_telegram_request)
            if delay > 0:
                time.sleep(delay)
                now = time.monotonic()
            _last_telegram_request = now
            try:
                with urllib.request.urlopen(request, timeout=20) as response:
                    result = json.loads(response.read())
            except urllib.error.HTTPError as error:
                detail = error.read().decode("utf-8", errors="replace")
                try:
                    error_result = json.loads(detail)
                except json.JSONDecodeError:
                    error_result = {}
                if error.code == 429 and attempt < 2:
                    retry_after = _telegram_retry_after(
                        error_result, error.headers, attempt
                    )
                    if retry_after > 120:
                        raise RuntimeError(
                            "Telegram rate limit exceeds the retry window."
                        ) from error
                    time.sleep(retry_after)
                    continue
                raise RuntimeError(
                    f"Telegram API returned HTTP {error.code}: {detail}"
                ) from error
            if result.get("ok"):
                return
            if result.get("error_code") == 429 and attempt < 2:
                retry_after = _telegram_retry_after(result, None, attempt)
                if retry_after > 120:
                    raise RuntimeError(
                        "Telegram rate limit exceeds the retry window."
                    )
                time.sleep(retry_after)
                continue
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


_TITLE_STOPWORDS = {
    "a", "an", "and", "at", "by", "for", "from", "in", "into", "is",
    "of", "on", "or", "the", "to", "with", "در", "از", "به", "برای",
    "و", "این", "آن", "یک", "را", "با", "های", "می", "service",
    "services", "system", "systems", "near", "disruption", "outage",
}


def _same_event(left, right):
    left_title = _key(left["title_en"])
    right_title = _key(right["title_en"])
    if left_title == right_title:
        return True
    left_words = _title_tokens(left_title)
    right_words = _title_tokens(right_title)
    common = left_words & right_words
    if len(common) < 3 or len(left_words) < 3 or len(right_words) < 3:
        return False
    overlap = len(common) / len(left_words | right_words)
    return overlap >= 0.40 or difflib.SequenceMatcher(
        None, left_title, right_title
    ).ratio() >= 0.93


def _title_tokens(value):
    tokens = set(value.split()) - _TITLE_STOPWORDS
    normalized = set()
    for token in tokens:
        if len(token) > 6 and token.endswith("ions"):
            token = token[:-3] + "ion"
        elif len(token) > 5 and token.endswith("ies"):
            token = token[:-3] + "y"
        elif len(token) > 5 and token.endswith("es"):
            token = token[:-2]
        elif len(token) > 4 and token.endswith("s"):
            token = token[:-1]
        normalized.add(token)
    return normalized


def _source_group(feed):
    explicit_group = feed.get("publisher_group")
    if explicit_group:
        return explicit_group
    host = (urllib.parse.urlparse(feed["url"]).hostname or "").lower()
    host = host.removeprefix("www.")
    parts = host.split(".")
    if len(parts) > 2 and parts[-1] in {"com", "org", "net", "co", "gov", "ac"}:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) > 1 else host


def _apply_evidence(group):
    unique_publishers = {
        candidate["source_group"] for candidate in group if candidate["source_group"]
    }
    is_official = any(candidate["official"] for candidate in group)
    is_sensitive = any(candidate["sensitive"] for candidate in group)
    representative = max(
        group,
        key=lambda candidate: (
            candidate["official"],
            candidate["iran_related"],
            candidate["urgent"],
            candidate.get("priority", 0),
        ),
    )
    if is_sensitive and len(unique_publishers) < 2:
        return None
    if is_official:
        status_fa, status_en = "تأییدشده", "Confirmed"
        warning_fa = "این گزارش بازتاب‌دهندهٔ اطلاعیهٔ مستقیم منبع رسمی است."
        warning_en = "This report reflects a direct notice from the official source."
    elif len(unique_publishers) >= 2:
        status_fa, status_en = "گزارش‌شده", "Reported"
        warning_fa = "این گزارش در دو یا چند منبع مستقل منتشر شده است."
        warning_en = "This report has been carried by two or more independent sources."
    elif (
        any(
            candidate["urgent"]
            and (
                candidate["iran_related"]
                or candidate.get("priority", 0) >= 90
            )
            for candidate in group
        )
        and not is_sensitive
        and _letters(representative["body_fa"]) >= 160
    ):
        status_fa, status_en = "در حال بررسی", "Under investigation"
        warning_fa = (
            "گزارش اولیه از یک منبع است؛ علت و جزئیات رخداد هنوز مستقلاً تأیید نشده‌اند."
        )
        warning_en = (
            "This is an initial single-source report; the cause and details have not "
            "been independently confirmed."
        )
    else:
        status_fa, status_en = "گزارش‌شده", "Reported"
        warning_fa = "جزئیات بر پایهٔ گزارش منبع ذکرشده است و تأیید مستقل نشده است."
        warning_en = "Details are attributed to the named source and are not independently confirmed."

    source_names = list(dict.fromkeys(candidate["source"] for candidate in group))
    representative["sources"] = source_names
    representative["source"] = "، ".join(source_names[:3])
    if len(source_names) > 3:
        representative["source"] += f" و {len(source_names) - 3} منبع دیگر"
    representative["status_fa"] = status_fa
    representative["status_en"] = status_en
    representative["warning_fa"] = warning_fa
    representative["warning_en"] = warning_en
    representative["_group"] = group
    return representative


def process_feeds(
    config,
    state,
    fetch,
    publish,
    fetch_article_page=None,
    translate=translate_text,
):
    seen_by_feed = state.setdefault("seen_by_feed", {})
    initialized_feeds = state.setdefault("initialized_feeds", {})
    seen_events = state.setdefault("seen_events", [])
    errors = 0
    raw_candidates = []
    permanently_skipped = []
    feeds = config["feeds"]
    with ThreadPoolExecutor(max_workers=min(10, max(1, len(feeds)))) as executor:
        pending = [
            (feed, executor.submit(fetch, feed["url"], feed["name"]))
            for feed in feeds
        ]
        fetched = []
        for feed, future in pending:
            try:
                entries = future.result()
                fetched.append((feed, entries))
                logger.info("Fetched %d entries from %s.", len(entries), feed["name"])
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
    logger.info(
        "Fetched %d feed entries from %d/%d sources; evaluating %d recent candidates.",
        sum(len(entries) for _, entries in fetched),
        len(fetched),
        len(feeds),
        len(raw_candidates),
    )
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
    retry_count = 0
    with ThreadPoolExecutor(
        max_workers=min(5, max(1, len(raw_candidates)))
    ) as executor:
        preparation_futures = [
            executor.submit(
                prepare_entry,
                entry,
                feed,
                article_pages[index],
                translate,
            )
            for index, (_, _, entry, feed) in enumerate(raw_candidates)
        ]
        for index, ((url, identity, entry, feed), future) in enumerate(
            zip(raw_candidates, preparation_futures)
        ):
            try:
                prepared = future.result()
            except Exception:
                logger.exception(
                    "Could not translate or prepare an item from %s", feed["name"]
                )
                errors += 1
                retry_count += 1
                continue
            if prepared is None:
                if not article_errors[index]:
                    searchable = " ".join(
                        [entry.get("title", ""), entry.get("description", "")]
                        + entry.get("categories", [])
                    )
                    if (
                        _PROMOTIONAL_RE.search(searchable)
                        or not _topic_categories(searchable)
                        or _is_stale(entry, article_pages[index])
                    ):
                        permanently_skipped.append((url, identity))
                    else:
                        retry_count += 1
                continue
            prepared["priority"] = feed.get("priority", 0)
            try:
                format_message(prepared)
            except ValueError:
                logger.warning(
                    "Skipping an oversized bilingual report from %s", feed["name"]
                )
                retry_count += 1
                continue
            candidates.append((url, identity, prepared, feed))

    for url, identity in permanently_skipped:
        seen_by_feed.setdefault(url, []).append(identity)

    candidates.sort(
        key=lambda item: (
            -_importance(item[2], item[3]),
            item[2]["published_at"],
        )
    )
    event_groups = []
    for candidate in candidates:
        for group in event_groups:
            if _same_event(candidate[2], group[0][2]):
                group.append(candidate)
                break
        else:
            event_groups.append([candidate])

    published_count = 0
    for group in event_groups:
        evidence_group = [
            {
                **candidate[2],
                "source_group": _source_group(candidate[3]),
                "priority": candidate[3].get("priority", 0),
            }
            for candidate in group
        ]
        entry = _apply_evidence(evidence_group)
        if entry is None:
            logger.warning(
                "Withheld a sensitive report lacking independent corroboration: %s",
                group[0][2]["title_en"],
            )
            retry_count += len(group)
            continue
        group_ids = [(candidate[0], candidate[1]) for candidate in group]
        if _is_duplicate(entry, seen_events):
            for url, identity in group_ids:
                seen_by_feed.setdefault(url, []).append(identity)
            continue
        if published_count >= config["max_items_per_cycle"]:
            continue
        try:
            format_message(entry)
        except ValueError:
            logger.warning("Withholding oversized report: %s", entry["title_en"])
            retry_count += len(group)
            continue
        try:
            publish(entry)
        except Exception:
            logger.exception("Could not publish a report from %s", entry["source"])
            errors += 1
            continue
        for url, identity in group_ids:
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
    logger.info(
        "News cycle finished: %d reports published, %d candidates deferred for retry, "
        "%d items permanently skipped, %d errors.",
        published_count,
        retry_count,
        len(permanently_skipped),
        errors,
    )
    return errors


def main():
    dry_run = os.environ.get("NEWSBOT_DRY_RUN", "").lower() == "true"
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not dry_run and (not token or not chat_id):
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
            or isinstance(feed.get("priority", 0), bool)
            or not isinstance(feed.get("official", False), bool)
        ):
            logger.error("Each feed must contain a name, HTTPS URL, and valid metadata.")
            return 2

    state = load_json(
        STATE_PATH,
        {"seen_by_feed": {}, "initialized_feeds": {}, "seen_events": []},
    )
    delivery_errors = []

    def publish(entry):
        if dry_run:
            logger.info(
                "DRY RUN: prepared %s report from %s.",
                entry["status_en"],
                entry["source"],
            )
            return
        try:
            send_telegram(token, chat_id, entry)
        except Exception:
            delivery_errors.append(entry)
            raise

    process_feeds(
        config,
        state,
        fetch_feed,
        publish,
        fetch_article,
    )
    if dry_run:
        logger.info("Dry run complete; delivery state was not changed.")
    else:
        save_state(STATE_PATH, state)
    return 1 if delivery_errors else 0


if __name__ == "__main__":
    sys.exit(main())
