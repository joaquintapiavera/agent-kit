"""Offline regression tests for cropped visual actions."""
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import broker
import desktop
import visual_steps as vs
import visual_targets as vt
import ui_tree
from native_input import Stopped


def scene(active=0):
    frame=Image.new("RGB",(320,160),"#081221")
    draw=ImageDraw.Draw(frame)
    for i in range(3):
        x=20+60*i
        draw.rectangle((x,20,x+19,39),outline="white",width=2)
        if i<active:
            draw.rectangle((x+4,24,x+15,35),fill="green")
    return frame


class Actions(unittest.TestCase):
    def setUp(self):
        self.sample=[20,20,40,40]
        self.step={"action":"repeat_visual","sample":self.sample,"count":3}

    def test_cache_keys(self):
        c=vs.CropCache()
        c.put("a",scene())
        c.put("b",scene())
        c.clear("a")
        self.assertIsNone(c.get("a"))
        self.assertIsNotNone(c.get("b"))
        c.clear()
        self.assertIsNone(c.get("b"))

    def test_exact_and_repeat(self):
        sent=[]
        def read():
            return scene(len(sent))
        find={"action":"find_visual","sample":self.sample}
        expected=[[30,30],[90,30],[150,30]]
        self.assertEqual(vs.run(find,scene(),scene(),read,sent.append,Mock(),desktop.DesktopError)["matches"],expected)
        res=vs.run(self.step,scene(),scene(),read,sent.append,Mock(),desktop.DesktopError)
        self.assertEqual(sent,expected)
        self.assertTrue(res["conditionMet"])

    def test_count_and_movement(self):
        for step,frame in [(self.step,scene(1)),(self.step|{"count":2},scene())]:
            send=Mock()
            with self.assertRaises(desktop.DesktopError):
                vs.run(step,scene(),scene(),lambda:frame,send,Mock(),desktop.DesktopError)
            send.assert_not_called()

    def test_timeout_no_reclick(self):
        send=Mock()
        with patch.object(vs,"time") as clock:
            clock.monotonic.side_effect=(i*.05 for i in range(200))
            with self.assertRaises(desktop.DesktopError):
                vs.run(self.step,scene(),scene(),scene,send,Mock(),desktop.DesktopError)
        send.assert_called_once()

    def test_stop(self):
        stop,send=Mock(),Mock()
        stop.check.side_effect=Stopped("ESC_STOP")
        with self.assertRaises(Stopped):
            vs.run(self.step,scene(),scene(),scene,send,stop,desktop.DesktopError)
        send.assert_not_called()

    def test_stable_watch(self):
        step={"action":"wait_until","watch":self.sample,"condition":"changed","timeout_ms":500}
        read=Mock(side_effect=[scene(),scene(1),scene(1)])
        self.assertTrue(vs.run(step,scene(),scene(),read,Mock(),Mock(),desktop.DesktopError)["conditionMet"])
        self.assertEqual(read.call_count,3)

    def test_invalid_inputs(self):
        for s in [self.step|{"count":True},self.step|{"sample":[1,0,8,100]},
                  self.step|{"count":0},self.step|{"action":"click_until","expect":"Next",
                  "watch":self.sample,"progress":self.sample}]:
            with self.assertRaises(desktop.DesktopError):
                broker.validate_steps([s])

    def test_chromium_pane(self):
        stop=Mock()
        control=({"name":"Next","controlType":"Button"},None)
        with patch.object(ui_tree.POINT_WORKER,"query",side_effect=[({"controlType":"Pane"},None),control]):
            self.assertEqual(ui_tree.element_from_point([1,2],stop,"Next"),control)
        stop.pause.assert_called_once()
        with patch.object(ui_tree.POINT_WORKER,"query",return_value=control) as q:
            ui_tree.element_from_point([1,2],stop,"Other")
            q.assert_called_once()

    def test_sparse_noise_and_adaptive_search(self):
        def ring(x):
            im=Image.new("RGB",(480,240),"black")
            ImageDraw.Draw(im).ellipse((x-16,84,x+15,115),outline="#b7f06b",width=5)
            return im
        base=ring(90)
        first=vt.detect(base)
        other=ring(340)
        other.putpixel((8,9),(255,0,0))
        self.assertEqual(vt.detect(other)["pixel"],[340,100])
        self.assertEqual(vt.from_change(base,other,first)["pixel"],[340,100])
        other.paste(base.crop((0,0,160,160)),(0,0))
        self.assertIsNone(vt.from_change(base,other,first))
        self.assertIsNone(vt.detect(other))
