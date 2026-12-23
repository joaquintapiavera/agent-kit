"""Offline broker exercises with simulated windows and no native input."""
from contextlib import ExitStack, nullcontext, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import broker
import desktop
import native_input
import ui_tree
import verify_outputs
import visual_steps

CLICK = dict(action="click", pixel=[8, 8])
WAIT = dict(action="wait_until", condition="changed", timeout_ms=150)


class SimulatedScreen(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.path = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.key = "a" * 32
        frame = Image.new("RGB", (64, 48))
        state = dict(hwnd=0, target="screen", region=[0,0,64,48], captureMethod="test",
                     foregroundHwnd=9, foregroundPid=7, foregroundProcess="test",
                     foregroundTitle="test", screenGeometry=[1], screenIdentity=[1,"test"])
        desktop.prepare_image(state, frame)
        desktop.publish_image(state, frame, self.path / (self.key+".json"))
        self.addCleanup(visual_steps.CROPS.clear)

        def mock(obj, name, value=None):
            return stack.enter_context(patch.object(obj, name, return_value=value))

        mock(desktop, "screen_work_bottom", 48)
        mock(desktop, "screen_guard")
        mock(desktop, "screen_geometry", [1])
        mock(desktop, "identity", (9,dict(started=1, **{"class":"test"})))
        mock(desktop, "foreground_info", state)
        mock(desktop.win32gui, "GetForegroundWindow", 0)
        mock(desktop.win32gui, "IsWindowEnabled", True)
        mock(desktop, "capture_frame", (state.copy(),frame))
        mock(desktop, "read_frame").side_effect = lambda *a, **k: (state.copy(),frame)
        mock(broker.VISUAL_SESSION, "action", nullcontext((Mock(),Mock(result={}))))
        stack.enter_context(patch.object(broker, "PROGRESS", broker.CUProgress()))
        self.lookup = mock(ui_tree, "element_from_point", ({"name":"Reset"}, None))
        self.sent = mock(native_input, "send")
        mock(native_input, "mouse")

    def batch(self, *steps, **kwargs):
        return broker.call("batch", dict(snapshot=self.key, steps=list(steps), **kwargs), self.path)

    def test_skip_only_optional_queries(self):
        self.batch(CLICK, CLICK, CLICK | {"expect":"Reset"}, inspect_clicks=False)
        self.assertEqual(self.sent.call_count, 3)
        self.lookup.assert_called_once()

    def test_default_keeps_lookup(self):
        self.batch(CLICK)
        self.lookup.assert_called_once()

    def test_mismatch_then_retry(self):
        with self.assertRaises(desktop.DesktopError) as caught:
            self.batch(CLICK | {"expect":"Reset round"}, WAIT, inspect_clicks=False)
        self.assertTrue(caught.exception.evidence["snapshotReusable"])
        self.sent.assert_not_called()
        self.assertIsNotNone(visual_steps.CROPS.get(self.key))
        self.batch(CLICK | {"expect":"Reset"})
        self.sent.assert_called_once()

    def test_partial_double_click_is_reported(self):
        self.lookup.side_effect = [({"name":"Reset"},None), ({"name":"Other"},None)]
        with self.assertRaises(desktop.DesktopError) as caught:
            self.batch(CLICK | {"expect":"Reset","clicks":2})
        self.assertEqual(caught.exception.evidence["clicksSent"],1)
        self.assertIsNone(visual_steps.CROPS.get(self.key))
        self.sent.assert_called_once()

    def test_timeout_returns_fresh_evidence_without_reclick(self):
        result = self.batch(CLICK, WAIT, compact=True)
        self.assertTrue(result["isError"])
        data = json.loads(result["content"][0]["text"])
        self.assertFalse(data["conditionMet"])
        self.assertEqual(data["clicksSent"],1)
        self.assertEqual(result["content"][1]["type"], "image")
        self.assertIsNotNone(visual_steps.CROPS.get(data["id"]))
        self.sent.assert_called_once()

    def test_invalid_later_step_sends_nothing(self):
        for step in (CLICK | {"pixel":[64,1]}, dict(action="paste",text="bad\x07"),
                     dict(action="invoke", name="Reset")):
            with self.assertRaises(desktop.DesktopError):
                self.batch(CLICK,step)
        with self.assertRaises(desktop.DesktopError):
            self.batch(CLICK,inspect_clicks=0)
        self.sent.assert_not_called()


class Verifier(unittest.TestCase):
    def test_reports_only_counts_and_continues(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            page = base/"demo.html"
            page.write_text('<a href="#private">private</a><a href="#ok" id="ok">x</a>')
            book = base/"test.xlsx"
            with ZipFile(book,"w") as z:
                z.writestr("xl/workbook.xml","<workbook/>")
                z.writestr("xl/worksheets/sheet1.xml",'<worksheet><c t="e"><f>private</f><v>#REF!</v></c><c><f>1</f></c></worksheet>')
            out = StringIO()
            with redirect_stdout(out):
                self.assertEqual(verify_outputs.main([str(page),str(book)]),1)
            html,xlsx = json.loads(out.getvalue())
            self.assertNotIn("private",out.getvalue())
            self.assertEqual(html["missingFragments"],1)
            self.assertEqual(xlsx["cachedErrors"],1)
            self.assertEqual(xlsx["emptyFormulaCaches"],1)
