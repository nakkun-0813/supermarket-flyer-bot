import os
import unittest
from unittest.mock import MagicMock, patch

import notifier


class TestNotifier(unittest.TestCase):
    def test_split_message_preserves_paragraphs_and_lines(self):
        block1 = "■ 店舗A\n・たまご：198円\n🔗 https://example.com/a"
        block2 = "■ 店舗B\n・牛乳：218円\n🔗 https://example.com/b"
        text = f"{block1}\n\n{block2}"

        chunks = notifier.split_message_by_limit(text, limit=50)
        self.assertEqual(chunks, [block1, block2])
        self.assertTrue(all(len(c) <= 50 for c in chunks))

    def test_split_message_splits_long_block_by_line(self):
        lines = [f"・商品{i}：100円" for i in range(6)]
        text = "\n".join(lines)
        chunks = notifier.split_message_by_limit(text, limit=25)
        self.assertTrue(len(chunks) >= 3)
        self.assertTrue(all(len(c) <= 25 for c in chunks))
        self.assertEqual("\n".join(chunks), text)

    def test_split_message_hard_slices_single_huge_line(self):
        text = "A" * 55
        chunks = notifier.split_message_by_limit(text, limit=20)
        self.assertEqual(chunks, ["A" * 20, "A" * 20, "A" * 15])

    def test_send_notifications_no_channels(self):
        with patch.dict(os.environ, {}, clear=True):
            res = notifier.send_notifications("hello")
        self.assertEqual(res, {"configured": [], "succeeded": [], "failed": []})

    def test_send_notifications_line_batches_and_detects_http_error(self):
        mock_req = MagicMock()
        mock_req.post.side_effect = [
            MagicMock(status_code=200, text="ok"),
            MagicMock(status_code=500, text="server error"),
            MagicMock(status_code=204, text=""),
        ]
        env = {
            "LINE_CHANNEL_ACCESS_TOKEN": "token",
            "DISCORD_WEBHOOK_URL": "https://discord.example/hook",
            "SLACK_WEBHOOK_URL": "https://slack.example/hook",
        }
        with patch.dict(os.environ, env, clear=True), patch.object(notifier, "requests", mock_req):
            res = notifier.send_notifications("テスト通知")

        self.assertEqual(res["configured"], ["line", "discord", "slack"])
        self.assertEqual(res["succeeded"], ["line", "slack"])
        self.assertEqual(res["failed"], ["discord"])

    def test_send_notifications_line_splits_into_multi_message_array(self):
        mock_req = MagicMock()
        mock_req.post.return_value = MagicMock(status_code=200, text="ok")
        long_text = "\n\n".join([f"■ 店舗{i}\n" + ("あ" * 2000) for i in range(3)])

        with patch.dict(os.environ, {"LINE_CHANNEL_ACCESS_TOKEN": "tok"}, clear=True), patch.object(
            notifier, "requests", mock_req
        ):
            res = notifier.send_notifications(long_text)

        self.assertEqual(res["succeeded"], ["line"])
        self.assertEqual(mock_req.post.call_count, 1)
        sent_messages = mock_req.post.call_args.kwargs["json"]["messages"]
        self.assertEqual(len(sent_messages), 2)
        self.assertTrue(all(len(m["text"]) <= 4800 for m in sent_messages))


if __name__ == "__main__":
    unittest.main()
