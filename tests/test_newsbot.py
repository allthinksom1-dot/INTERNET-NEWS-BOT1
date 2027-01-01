import datetime as dt
import io
import json
import os
import tempfile
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest.mock import patch

from newsbot.__main__ import (
    fetch_article,
    format_message,
    main,
    parse_feed,
    prepare_entry,
    process_feeds,
    save_state,
    send_telegram,
    translate_text,
)


PERSIAN_BODY = (
    "وزارت ارتباطات اعلام کرد دسترسی کاربران به اینترنت در چند استان با اختلال "
    "روبه‌رو شده است و بررسی وضعیت شبکه ادامه دارد. "
    "کارشناسان فنی در حال ارزیابی مسیرهای ارتباطی هستند و جزئیات بیشتری منتشر نشده است. "
    "این اطلاعیه علت اختلال یا زمان رفع کامل آن را مشخص نکرده است."
)
ENGLISH_BODY = (
    "The communications ministry said users in several provinces are experiencing "
    "internet connectivity disruptions, and network conditions are being reviewed. "
    "Technical teams are assessing the affected routes, while further details have "
    "not yet been released. The statement did not specify the cause or a full recovery time."
)
RAW_ENTRY = {
    "id": "article-1",
    "title": "اختلال اینترنت در چند استان | Internet disruptions reported in several provinces",
    "link": "https://example.com/story?utm_source=feed",
    "description": (
        f"<p>{PERSIAN_BODY}</p><p>{ENGLISH_BODY}</p>"
    ),
    "published": "Mon, 01 Jan 2027 03:30:00 +0000",
    "categories": [],
    "feed_name": "Example News",
}
FEED = {"name": "Example News", "url": "https://example.com/rss"}
CONFIG = {
    "feeds": [FEED],
    "initial_items_per_feed": 3,
    "max_items_per_cycle": 20,
}


class FeedParsingTests(unittest.TestCase):
    def test_parses_rss_content_and_publication_date(self):
        xml_data = b"""<rss><channel><item>
          <title>News &amp; updates</title><guid>article-1</guid>
          <link>https://example.com/story</link>
          <pubDate>Mon, 01 Jan 2027 03:30:00 +0000</pubDate>
          <description><![CDATA[<p>Some <b>details</b></p>]]></description>
        </item></channel></rss>"""
        [entry] = parse_feed(xml_data, "Example")
        self.assertEqual(entry["title"], "News & updates")
        self.assertIn("Some", entry["description"])
        self.assertEqual(entry["link"], "https://example.com/story")
        self.assertEqual(entry["published"], "Mon, 01 Jan 2027 03:30:00 +0000")

    def test_parses_atom_alternate_link_and_updated_date(self):
        xml_data = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <id>tag:example.com,2027:story</id><title>Atom story</title>
          <updated>2027-01-01T03:30:00Z</updated>
          <link rel="alternate" href="https://example.com/atom"/>
        </entry></feed>"""
        [entry] = parse_feed(xml_data, "Example")
        self.assertEqual(entry["link"], "https://example.com/atom")
        self.assertEqual(entry["published"], "2027-01-01T03:30:00Z")

    def test_translates_single_language_content_and_rejects_promotional_content(self):
        single_language = {**RAW_ENTRY, "description": ENGLISH_BODY}

        def translate(value, language):
            title, body = value.split("\n\n", maxsplit=1)
            return f"ترجمه {language}: {title}\n\nترجمه {language}: {body}"

        translated = prepare_entry(
            single_language,
            FEED,
            translator=translate,
        )
        self.assertEqual(translated["title_en"], "Internet disruptions reported in several provinces")
        self.assertTrue(translated["title_fa"].startswith("ترجمه fa:"))
        self.assertTrue(translated["body_fa"].startswith("ترجمه fa:"))
        promotional = {
            **RAW_ENTRY,
            "description": RAW_ENTRY["description"] + "<p>Subscribe now.</p>",
        }
        self.assertIsNone(prepare_entry(promotional, FEED))

    def test_google_translation_preserves_numeric_facts(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def read(self):
                return '[[["در 2027/01/01، 3 اختلال رخ داد.","source",null,null,10]],null,"en"]'.encode()

        with patch(
            "newsbot.__main__.urllib.request.urlopen",
            return_value=Response(),
        ) as urlopen:
            self.assertEqual(
                translate_text("On 2027-01-01, there were 3 outages.", "fa"),
                "در 2027/01/01، 3 اختلال رخ داد.",
            )
        self.assertIn("translate.googleapis.com", urlopen.call_args.args[0].full_url)
        self.assertIn("sl=en", urlopen.call_args.args[0].full_url)
        self.assertEqual(urlopen.call_count, 1)

    def test_google_translation_rejects_added_numeric_facts(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def read(self):
                return '[[["در 2027، 4 و 3 اختلال رخ داد.","source",null,null,10]],null,"en"]'.encode()

        with patch(
            "newsbot.__main__.urllib.request.urlopen",
            return_value=Response(),
        ):
            with self.assertRaisesRegex(RuntimeError, "changed numeric details"):
                translate_text("In 2027 there were 3 outages.", "fa")

    def test_google_translation_retries_rate_limits(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def read(self):
                return '[[["خدمات ابری","source",null,null,10]],null,"en"]'.encode()

        rate_limited = urllib.error.HTTPError(
            "https://translate.googleapis.com",
            429,
            "Too Many Requests",
            {"Retry-After": "0"},
            None,
        )
        with (
            patch(
                "newsbot.__main__.urllib.request.urlopen",
                side_effect=[rate_limited, Response()],
            ) as urlopen,
            patch("newsbot.__main__.time.sleep") as sleep,
            patch(
                "newsbot.__main__.time.monotonic",
                side_effect=[10.0, 11.0],
            ),
            patch("newsbot.__main__._last_google_translate_request", new=0.0),
        ):
            self.assertEqual(
                translate_text("Cloud services", "fa"),
                "خدمات ابری",
            )
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(0)

    def test_telegram_send_retries_rate_limits(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def read(self):
                return b'{"ok":true,"result":{"message_id":1}}'

        rate_limited = urllib.error.HTTPError(
            "https://api.telegram.org",
            429,
            "Too Many Requests",
            {"Content-Type": "application/json"},
            io.BytesIO(b'{"parameters":{"retry_after":0}}'),
        )
        with (
            patch(
                "newsbot.__main__.urllib.request.urlopen",
                side_effect=[rate_limited, Response()],
            ) as urlopen,
            patch("newsbot.__main__.time.sleep") as sleep,
            patch(
                "newsbot.__main__.time.monotonic",
                side_effect=[10.0, 11.0],
            ),
            patch("newsbot.__main__._last_telegram_request", new=0.0),
            patch("newsbot.__main__.TELEGRAM_MIN_INTERVAL", new=0.0),
        ):
            send_telegram("token", "@news", prepare_entry(RAW_ENTRY, FEED))
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(0)

    def test_telegram_send_spaces_out_messages(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def read(self):
                return b'{"ok":true,"result":{"message_id":1}}'

        with (
            patch(
                "newsbot.__main__.urllib.request.urlopen",
                side_effect=[Response(), Response()],
            ) as urlopen,
            patch("newsbot.__main__.time.sleep") as sleep,
            patch(
                "newsbot.__main__.time.monotonic",
                side_effect=[10.0, 10.5, 13.1],
            ),
            patch("newsbot.__main__._last_telegram_request", new=0.0),
        ):
            entry = prepare_entry(RAW_ENTRY, FEED)
            send_telegram("token", "@news", entry)
            send_telegram("token", "@news", entry)
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(2.6)

    def test_topic_classifier_covers_cloud_ai_and_connectivity(self):
        cloud_story = prepare_entry(
            {
                **RAW_ENTRY,
                "title": "Cloudflare DNS service change | Cloudflare DNS service change",
            },
            FEED,
            translator=lambda value, language: f"{language}: {value}",
        )
        ai_story = prepare_entry(
            {
                **RAW_ENTRY,
                "title": "خبر هوش مصنوعی | Internet AI technology report",
            },
            FEED,
        )
        self.assertIn("cloud", cloud_story["categories"])
        self.assertIn("ai", ai_story["categories"])

    def test_configured_sources_are_unique_https_urls(self):
        path = Path(__file__).resolve().parents[1] / "config" / "feeds.json"
        config = json.loads(path.read_text(encoding="utf-8"))
        urls = [feed["url"] for feed in config["feeds"]]
        self.assertEqual(len(urls), len(set(urls)))
        self.assertGreaterEqual(len(urls), 25)
        self.assertTrue(all(url.startswith("https://") for url in urls))
        self.assertTrue(
            any(feed.get("official") and "Status" in feed["name"] for feed in config["feeds"])
        )

    def test_message_is_bilingual_complete_and_contains_no_urls(self):
        entry = prepare_entry(RAW_ENTRY, FEED)
        message = format_message(entry)
        for expected in (
            "🚨 اختلال اینترنت",
            "🇮🇷 فارسی",
            PERSIAN_BODY,
            "🔹 ",
            "⚠️ ",
            "وضعیت: گزارش‌شده",
            "تاریخ: 2027-01-01 03:30:00 UTC",
            "منبع: Example News",
            "🇬🇧 Internet disruptions",
            ENGLISH_BODY,
            "Status: Reported",
            "🌐 INTERNET NEWS | اخبار اینترنت",
        ):
            self.assertIn(expected, message)
        self.assertNotIn("https://", message)
        self.assertNotIn("utm_source", message)

    def test_oversized_message_is_rejected_instead_of_truncated(self):
        entry = prepare_entry(RAW_ENTRY, FEED)
        entry["body_en"] = "A" * 5000
        with self.assertRaises(ValueError):
            format_message(entry)

    def test_fetches_original_hreflang_article_without_external_translation(self):
        english = (
            b'<html><head><link rel="alternate" hreflang="fa" href="/fa/story">'
            b'<meta property="article:published_time" content="2027-01-01T03:30:00Z">'
            b'</head><body><article><h1 lang="en">English source headline</h1>'
            b'<p lang="en">The English report contains enough sourced text for a complete '
            b'article and states that network teams are assessing the reported issue.</p>'
            b'<p lang="en">A second paragraph explains the official response and the '
            b'available service information in detail.</p>'
            b'<p lang="en">The report says no additional recovery time has been announced.</p>'
            b'</article></body></html>'
        )
        persian = (
            "<html><body><article><h1 lang='fa'>تیتر فارسی منبع</h1>"
            f"<p lang='fa'>{PERSIAN_BODY}</p>"
            "</article></body></html>"
        ).encode()

        class Response:
            def __init__(self, body, url):
                self.body = body
                self.url = url
                self.headers = Message()

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def read(self, _limit):
                return self.body

            def geturl(self):
                return self.url

        with patch(
            "newsbot.__main__.urllib.request.urlopen",
            side_effect=[
                Response(english, "https://example.com/en/story"),
                Response(persian, "https://example.com/fa/story"),
            ],
        ):
            article = fetch_article("https://example.com/en/story")

        prepared = prepare_entry(
            {**RAW_ENTRY, "title": "RSS title only", "published": ""},
            FEED,
            article,
        )
        self.assertEqual(prepared["title_fa"], "تیتر فارسی منبع")
        self.assertEqual(prepared["title_en"], "English source headline")
        self.assertEqual(prepared["published_at"], "2027-01-01 03:30:00 UTC")
        self.assertIn("English report", prepared["body_en"])
        self.assertEqual(prepared["body_fa"], PERSIAN_BODY)


class DeliveryTests(unittest.TestCase):
    def test_official_source_uses_confirmed_status(self):
        official_feed = {**FEED, "official": True}
        state = {
            "seen_by_feed": {},
            "initialized_feeds": {FEED["url"]: True},
        }
        sent = []
        process_feeds(
            {**CONFIG, "feeds": [official_feed]},
            state,
            lambda *_: [RAW_ENTRY],
            sent.append,
        )
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["status_fa"], "تأییدشده")
        self.assertEqual(sent[0]["status_en"], "Confirmed")

    def test_dry_run_requires_no_telegram_secrets_and_does_not_save_state(self):
        with (
            patch.dict(os.environ, {"NEWSBOT_DRY_RUN": "true"}, clear=True),
            patch("newsbot.__main__.load_json", side_effect=[CONFIG, {}]),
            patch("newsbot.__main__.process_feeds", return_value=3),
            patch("newsbot.__main__.save_state") as save_state_mock,
        ):
            self.assertEqual(main(), 0)
        save_state_mock.assert_not_called()

    def test_source_errors_do_not_fail_live_action(self):
        with (
            patch.dict(
                os.environ,
                {
                    "TELEGRAM_BOT_TOKEN": "test-token",
                    "TELEGRAM_CHAT_ID": "@news",
                },
                clear=True,
            ),
            patch("newsbot.__main__.load_json", side_effect=[CONFIG, {}]),
            patch("newsbot.__main__.process_feeds", return_value=3),
            patch("newsbot.__main__.save_state"),
        ):
            self.assertEqual(main(), 0)

    def test_telegram_delivery_error_fails_live_action(self):
        def run_cycle(_config, _state, _fetch_feed, publish, _fetch_article):
            with self.assertRaisesRegex(RuntimeError, "Telegram unavailable"):
                publish(RAW_ENTRY)
            return 1

        with (
            patch.dict(
                os.environ,
                {
                    "TELEGRAM_BOT_TOKEN": "test-token",
                    "TELEGRAM_CHAT_ID": "@news",
                },
                clear=True,
            ),
            patch("newsbot.__main__.load_json", side_effect=[CONFIG, {}]),
            patch("newsbot.__main__.process_feeds", side_effect=run_cycle),
            patch(
                "newsbot.__main__.send_telegram",
                side_effect=RuntimeError("Telegram unavailable"),
            ),
            patch("newsbot.__main__.save_state"),
        ):
            self.assertEqual(main(), 1)

    def test_only_successfully_published_items_are_marked_seen(self):
        entries = [
            {**RAW_ENTRY, "id": "new", "title": "خبر تازه | New internet news"},
            {
                **RAW_ENTRY,
                "id": "old",
                "title": "خبر قبلی | Previous internet router outage",
                "description": (
                    "<p>وزارت ارتباطات وضعیت روترهای یک شبکه را بررسی می‌کند. "
                    "بررسی فنی مسیرهای ارتباطی ادامه دارد. نتیجه بعداً اعلام می‌شود.</p>"
                    "<p>Engineers inspect a separate router issue. "
                    "Network paths are being checked. Further updates will follow.</p>"
                ),
            },
        ]
        published = []
        state = {"seen_by_feed": {}}

        def publish(entry):
            if entry["id"] == "new":
                raise RuntimeError("Telegram unavailable")
            published.append(entry["id"])

        errors = process_feeds(CONFIG, state, lambda *_: entries, publish)
        self.assertEqual(errors, 1)
        self.assertEqual(published, ["old"])
        self.assertEqual(
            state["seen_by_feed"][FEED["url"]],
            ["old"],
        )

    def test_state_is_written_as_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data" / "seen.json"
            save_state(path, {"seen_by_feed": {"feed": ["id"]}})
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                {"seen_by_feed": {"feed": ["id"]}},
            )

    def test_subsequent_runs_skip_seen_items(self):
        state = {
            "seen_by_feed": {FEED["url"]: ["old"]},
            "initialized_feeds": {FEED["url"]: True},
        }
        sent = []
        process_feeds(
            CONFIG,
            state,
            lambda *_: [{**RAW_ENTRY, "id": "old"}, {**RAW_ENTRY, "id": "new"}],
            sent.append,
        )
        self.assertEqual([entry["id"] for entry in sent], ["new"])

    def test_duplicate_across_feeds_is_published_once(self):
        second_feed = {"name": "Second Source", "url": "https://second.example/rss"}
        config = {**CONFIG, "feeds": [FEED, second_feed]}
        first = {**RAW_ENTRY, "id": "first"}
        second = {**RAW_ENTRY, "id": "second", "feed_name": "Second Source"}
        state = {"seen_by_feed": {}, "initialized_feeds": {}}
        sent = []
        process_feeds(
            config,
            state,
            lambda url, _name: [first if url == FEED["url"] else second],
            sent.append,
        )
        self.assertEqual(len(sent), 1)
        self.assertEqual(
            len(state["seen_by_feed"][FEED["url"]])
            + len(state["seen_by_feed"][second_feed["url"]]),
            2,
        )

    def test_near_duplicate_headlines_are_suppressed(self):
        second_feed = {"name": "Second Source", "url": "https://second.example/rss"}
        config = {**CONFIG, "feeds": [FEED, second_feed]}
        first = {**RAW_ENTRY, "id": "first"}
        second = {
            **RAW_ENTRY,
            "id": "second",
            "feed_name": "Second Source",
            "title": (
                "اختلال گسترده اینترنت در چند استان ایران | "
                "Internet disruption across several Iranian provinces"
            ),
        }
        state = {"seen_by_feed": {}, "initialized_feeds": {}}
        sent = []
        process_feeds(
            config,
            state,
            lambda url, _name: [first if url == FEED["url"] else second],
            sent.append,
        )
        self.assertEqual(len(sent), 1)

    def test_urgent_iran_report_is_clearly_marked_under_investigation(self):
        entry = {
            **RAW_ENTRY,
            "id": "iran-outage",
            "title": "اختلال اینترنت ایران | Internet outage reported in Iran",
        }
        state = {"seen_by_feed": {}, "initialized_feeds": {FEED["url"]: True}}
        sent = []
        process_feeds(CONFIG, state, lambda *_: [entry], sent.append)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["status_fa"], "در حال بررسی")
        self.assertEqual(sent[0]["status_en"], "Under investigation")

    def test_sensitive_single_source_report_is_withheld_until_corroborated(self):
        sensitive_entry = {
            **RAW_ENTRY,
            "id": "sensitive",
            "title": "نشت داده و سرقت اطلاعات | Data breach and stolen information",
            "description": (
                "<p>یک گزارش می‌گوید داده‌های کاربران در رخداد امنیتی افشا شده‌اند. "
                "جزئیات فنی رخداد هنوز منتشر نشده است. بررسی مستقل ادامه دارد.</p>"
                "<p>A report says user records were exposed during a security incident. "
                "Technical details have not been released. Independent review is ongoing.</p>"
            ),
        }
        state = {"seen_by_feed": {}, "initialized_feeds": {FEED["url"]: True}}
        sent = []
        process_feeds(CONFIG, state, lambda *_: [sensitive_entry], sent.append)
        self.assertEqual(sent, [])
        self.assertNotIn(sensitive_entry["id"], state["seen_by_feed"][FEED["url"]])

        second_feed = {"name": "Second Source", "url": "https://second.example/rss"}
        config = {**CONFIG, "feeds": [FEED, second_feed]}
        second_item = {
            **sensitive_entry,
            "id": "sensitive-second",
            "feed_name": "Second Source",
        }
        state = {
            "seen_by_feed": {},
            "initialized_feeds": {
                FEED["url"]: True,
                second_feed["url"]: True,
            },
        }
        sent = []
        process_feeds(
            config,
            state,
            lambda url, _name: [
                sensitive_entry if url == FEED["url"] else second_item
            ],
            sent.append,
        )
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["status_en"], "Reported")
        self.assertIn("Second Source", sent[0]["source"])

    def test_translation_failure_does_not_mark_source_seen(self):
        single_language = {**RAW_ENTRY, "description": ENGLISH_BODY}
        state = {"seen_by_feed": {}, "initialized_feeds": {FEED["url"]: True}}
        errors = process_feeds(
            CONFIG,
            state,
            lambda *_: [single_language],
            lambda _entry: self.fail("must not publish"),
            translate=lambda *_: (_ for _ in ()).throw(RuntimeError("rate limited")),
        )
        self.assertEqual(errors, 1)
        self.assertNotIn(single_language["id"], state["seen_by_feed"][FEED["url"]])

    def test_stale_news_is_not_published(self):
        stale = {
            **RAW_ENTRY,
            "published": (
                dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=30)
            ).strftime("%a, %d %b %Y %H:%M:%S +0000"),
        }
        state = {"seen_by_feed": {}, "initialized_feeds": {FEED["url"]: True}}
        sent = []
        process_feeds(CONFIG, state, lambda *_: [stale], sent.append)
        self.assertEqual(sent, [])
        self.assertIn(stale["id"], state["seen_by_feed"][FEED["url"]])

    def test_feed_error_does_not_stop_other_sources(self):
        second_feed = {"name": "Second Source", "url": "https://second.example/rss"}
        config = {**CONFIG, "feeds": [FEED, second_feed]}
        state = {"seen_by_feed": {}, "initialized_feeds": {}}
        sent = []

        def fetch(url, _name):
            if url == FEED["url"]:
                raise OSError("feed unavailable")
            return [RAW_ENTRY]

        errors = process_feeds(config, state, fetch, sent.append)
        self.assertEqual(errors, 1)
        self.assertEqual(len(sent), 1)

    def test_initialization_skips_old_backlog_and_sends_latest(self):
        locations = [
            ("تهران", "Tehran", "مودم", "router"),
            ("اصفهان", "Isfahan", "مرورگر", "browser"),
            ("شیراز", "Shiraz", "مرکز", "datacenter"),
            ("تبریز", "Tabriz", "فیبر", "fiber"),
            ("کرمان", "Kerman", "موبایل", "mobile"),
            ("یزد", "Yazd", "ابر", "cloud"),
            ("قم", "Qom", "درگاه", "gateway"),
            ("رشت", "Rasht", "سرور", "server"),
            ("اهواز", "Ahvaz", "شبکه", "network"),
            ("مشهد", "Mashhad", "داده", "database"),
        ]
        entries = [
            {
                **RAW_ENTRY,
                "id": str(index),
                "title": (
                    f"رویداد {subject} در {location} ایران | "
                    f"Service {english_subject} disruption near {english_location} systems"
                ),
            }
            for index, (location, english_location, subject, english_subject) in reversed(
                list(enumerate(locations))
            )
        ]
        state = {"seen_by_feed": {}, "initialized_feeds": {}}
        sent = []
        config = {**CONFIG, "initial_items_per_feed": 3}
        process_feeds(config, state, lambda *_: entries, sent.append)
        self.assertEqual([entry["id"] for entry in sent], ["7", "8", "9"])
        self.assertEqual(len(state["seen_by_feed"][FEED["url"]]), 10)


if __name__ == "__main__":
    unittest.main()
