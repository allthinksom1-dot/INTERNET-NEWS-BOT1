import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from newsbot.__main__ import format_message, parse_feed, process_feeds, save_state


class FeedParsingTests(unittest.TestCase):
    def test_parses_rss_and_strips_description_html(self):
        xml_data = b"""<rss><channel><item>
          <title>News &amp; updates</title><guid>article-1</guid>
          <link>https://example.com/story</link>
          <description><![CDATA[<p>Some <b>details</b></p>]]></description>
        </item></channel></rss>"""
        [entry] = parse_feed(xml_data, "Example")
        self.assertEqual(entry["title"], "News & updates")
        self.assertEqual(entry["description"], "Some details")
        self.assertEqual(entry["link"], "https://example.com/story")

    def test_parses_atom_alternate_link(self):
        xml_data = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <id>tag:example.com,2027:story</id><title>Atom story</title>
          <link rel="alternate" href="https://example.com/atom"/>
        </entry></feed>"""
        [entry] = parse_feed(xml_data, "Example")
        self.assertEqual(entry["link"], "https://example.com/atom")

    def test_message_escapes_html_and_rejects_unsafe_link(self):
        message = format_message(
            {
                "title": "<breaking>",
                "description": "A & B",
                "link": "javascript:alert(1)",
            }
        )
        self.assertIn("&lt;breaking&gt;", message)
        self.assertIn("A &amp; B", message)
        self.assertNotIn("javascript:", message)


class DeliveryTests(unittest.TestCase):
    def test_only_successfully_published_items_are_marked_seen(self):
        entries = [
            {"id": "old", "title": "Old"},
            {"id": "new", "title": "New"},
        ]
        published = []
        state = {"seen_by_feed": {}}
        config = {
            "feeds": [{"name": "Example", "url": "https://example.com/rss"}],
            "initial_items_per_feed": 2,
            "max_items_per_cycle": 20,
        }

        def publish(entry):
            if entry["id"] == "new":
                raise RuntimeError("Telegram unavailable")
            published.append(entry["id"])

        errors = process_feeds(config, state, lambda *_: entries, publish)
        self.assertEqual(errors, 1)
        self.assertEqual(published, ["old"])
        self.assertEqual(state["seen_by_feed"]["https://example.com/rss"], ["old"])

    def test_state_is_written_as_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data" / "seen.json"
            save_state(path, {"seen_by_feed": {"feed": ["id"]}})
            self.assertEqual(
                json.loads(path.read_text(encoding="utf-8")),
                {"seen_by_feed": {"feed": ["id"]}},
            )

    def test_subsequent_runs_skip_seen_items(self):
        entries = [{"id": "old", "title": "Old"}, {"id": "new", "title": "New"}]
        state = {
            "seen_by_feed": {"https://example.com/rss": ["old"]},
            "initialized_feeds": {"https://example.com/rss": True},
        }
        sent = []
        config = {
            "feeds": [{"name": "Example", "url": "https://example.com/rss"}],
            "initial_items_per_feed": 3,
            "max_items_per_cycle": 20,
        }
        process_feeds(config, state, lambda *_: entries, sent.append)
        self.assertEqual([entry["id"] for entry in sent], ["new"])

    def test_first_run_skips_old_backlog_and_only_sends_latest_items(self):
        entries = [
            {"id": str(index), "title": f"News {index}"}
            for index in reversed(range(10))
        ]
        state = {"seen_by_feed": {}, "initialized_feeds": {}}
        sent = []
        config = {
            "feeds": [{"name": "Example", "url": "https://example.com/rss"}],
            "initial_items_per_feed": 3,
            "max_items_per_cycle": 20,
        }

        process_feeds(config, state, lambda *_: entries, sent.append)
        self.assertEqual([entry["id"] for entry in sent], ["7", "8", "9"])
        self.assertEqual(len(state["seen_by_feed"]["https://example.com/rss"]), 10)
        self.assertTrue(state["initialized_feeds"]["https://example.com/rss"])

        next_sent = []
        process_feeds(config, state, lambda *_: entries, next_sent.append)
        self.assertEqual(next_sent, [])

    def test_backlog_is_published_oldest_first_with_cycle_limit(self):
        url = "https://example.com/rss"
        entries = [
            {"id": str(index), "title": f"News {index}"}
            for index in reversed(range(5))
        ]
        state = {"seen_by_feed": {url: []}, "initialized_feeds": {url: True}}
        sent = []
        config = {
            "feeds": [{"name": "Example", "url": url}],
            "initial_items_per_feed": 3,
            "max_items_per_cycle": 2,
        }

        process_feeds(config, state, lambda *_: entries, sent.append)
        self.assertEqual([entry["id"] for entry in sent], ["0", "1"])


if __name__ == "__main__":
    unittest.main()
