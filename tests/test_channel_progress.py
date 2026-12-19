import unittest
from unittest.mock import patch

from helpers.channel_progress import ChannelProgress


class ChannelProgressTests(unittest.IsolatedAsyncioTestCase):
    async def test_transfer_then_mux(self):
        live = ChannelProgress("token")
        update = live.stage("Downloading video")
        await update(50_000_000, 100_000_000)
        with patch("helpers.channel_progress.time.monotonic", return_value=live.started + 10):
            self.assertIn("50%", live.render())
            self.assertIn("5.00 MB/s · ETA 00:00:10", live.render())
        await live.stage("Muxing", video_time=True)(120, 600)
        with patch("helpers.channel_progress.time.monotonic", return_value=live.started + 10):
            self.assertIn("12.00× · ETA 00:00:40", live.render())
        live.stage("Uploading")
        self.assertNotIn("Muxing", live.render())

    async def test_unknown_duration_and_retry(self):
        live = ChannelProgress("t")
        await live.update(100, None)
        self.assertIn("calculating", live.render())
        await live.update(1, 100)
        self.assertIn("1%", live.render())
        await live.update(110, 100)
        self.assertIn("100%", live.render())
