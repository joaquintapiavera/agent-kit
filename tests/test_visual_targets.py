"""Run with the Agent Kit runtime: python -B -m unittest discover -s tests."""
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import broker
import desktop
import visual_targets as tracker
from native_input import Stopped


def field(x=50, color=(190, 240, 112)):
    frame = Image.new("RGB", (320, 180), (8, 12, 11))
    ImageDraw.Draw(frame).ellipse((x-16, 54, x+15, 85), outline=color, width=5)
    return frame


class Targets(unittest.TestCase):
    def test_reject_clutter(self):
        two = field()
        two.paste(field(160).crop((120,0,220,180)), (120,0))
        self.assertIsNone(tracker.detect(two))
        square = Image.new("RGB", (320,180))
        ImageDraw.Draw(square).rectangle((40,40,70,70), fill="red")
        self.assertIsNone(tracker.detect(square))
        self.assertIsNone(tracker.detect(field(color="gray")))
        self.assertIsNone(tracker.detect(field(3)))

    def test_count_and_stability(self):
        positions = list(range(30, 300, 27))
        images = [field(x) for x in positions for _ in range(2)]
        sent = []
        result = tracker.track(tracker.detect(images[0]), images[0], 10,
                               iter(images[1:]).__next__, sent.append, Mock(), desktop.DesktopError)
        self.assertEqual(sent, [[x,70] for x in positions])
        self.assertEqual(result["frames"], 20)
        self.assertEqual(result["clicksSent"], 10)

    def test_changed_target_or_background(self):
        base = field()
        obstruction = base.copy()
        ImageDraw.Draw(obstruction).rectangle((100,100,130,130), fill="white")
        for other in [field(200), field(color="red"), obstruction]:
            send = Mock()
            with self.assertRaises(desktop.DesktopError):
                tracker.track(tracker.detect(base), base, 1, lambda:other, send, Mock(), desktop.DesktopError)
            send.assert_not_called()

    def test_escape(self):
        stop, send = Mock(), Mock()
        stop.check.side_effect = Stopped("ESC_STOP")
        with self.assertRaises(Stopped):
            tracker.track(tracker.detect(field()), field(), 1, field, send, stop, desktop.DesktopError)
        send.assert_not_called()

    def test_unchanged_never_reclicked(self):
        sent = []
        with patch.object(tracker, "time") as clock:
            clock.monotonic.side_effect = (i*.025 for i in range(200))
            with self.assertRaises(desktop.DesktopError):
                tracker.track(tracker.detect(field()), field(), 2, field, sent.append, Mock(), desktop.DesktopError)
        self.assertEqual(sent, [[50,70]])

    def test_schema(self):
        def step(n):
            return {"action":"repeat_targets", "count":n}
        broker.validate_steps([step(20)])
        for steps in [[step(n)] for n in (0, 21, True, 3.5)] + [[step(1),step(1)]]:
            with self.assertRaises(desktop.DesktopError):
                broker.validate_steps(steps)
        self.assertEqual(len(broker.describe()), 10)

    def test_region_space(self):
        with patch.object(desktop, "user32") as api:
            api.GetSystemMetrics.side_effect = [1920,1080]*5
            native = [700,290,1760,775]
            self.assertEqual(desktop.screen_crop(native), native)
            with self.assertRaises(desktop.DesktopError):
                desktop.screen_crop(native, "image")
            self.assertEqual(desktop.screen_crop([10,20,100,200]), [15,30,150,300])
            self.assertEqual(desktop.screen_crop([10,20,100,200], "native"), [10,20,100,200])
            with self.assertRaises(desktop.DesktopError):
                desktop.screen_crop([0,0,2000,1200])
