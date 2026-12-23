"""Offline guard, planning, reporting and visual workflow regression tests."""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
import broker
import desktop
import inspect_pptx
import visual_steps
import visual_targets
from cu_progress import CUProgress


class WorkflowTests(unittest.TestCase):
    def test_limit_preflight(self):
        steps=[{"action":"wait_ms","ms":0}]*22
        with patch.object(broker,"perform") as perform:
            with self.assertRaises(desktop.DesktopError) as ctx:
                broker.call("batch",{"snapshot":"a"*32,"steps":steps},Path("."))
            self.assertEqual(ctx.exception.evidence,dict(stepsExecuted=0,maxSteps=20,requestedSteps=22))
            perform.assert_not_called()

    def test_explicit_start(self):
        def target(x):
            im=Image.new("RGB",(320,160),"black")
            ImageDraw.Draw(im).ellipse((x-16,64,x+15,95),outline="yellow",width=5)
            return im
        frames=iter([target(x) for x in (80,150,150,240,240)])
        sent=[]
        result=visual_targets.track(visual_targets.detect(target(80)),target(80),2,
                                    frames.__next__,sent.append,Mock(),desktop.DesktopError,start_click=True)
        self.assertEqual(sent,[[80,80],[150,80],[240,80]])
        self.assertEqual((result["targetClicks"],result["clicksSent"]),(2,3))
        for count,start in ((20,True),(2,1),(0,True)):
            with self.assertRaises(desktop.DesktopError):
                broker.validate_steps([dict(action="repeat_targets",count=count,start=start)])

    def test_session_survives_planning_gap(self):
        p=CUProgress()
        with patch("cu_progress.time.monotonic",side_effect=[1,50,172]):
            self.assertEqual([p.start_batch()["sessionBatch"] for _ in range(3)],[1,2,1])

    def test_image_reuse_is_opt_in(self):
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp)
            current=folder/"b.jpg"
            current.write_bytes(b"jpeg")
            old=folder/"a.jpg"
            meta={}
            args=dict(snapshot="a",image_mode="changes")
            self.assertEqual(broker.response_image(meta,args,current),current)
            old.write_bytes(b"jepp")
            self.assertEqual(broker.response_image(meta,args,current),current)
            old.write_bytes(b"jpeg")
            self.assertEqual(broker.response_image(meta,{},current),current)
            self.assertIsNone(broker.response_image(meta,args,current))
            self.assertEqual(meta,{"sameImageAs":"a"})

    def test_change_without_box(self):
        old=Image.new("RGB",(320,160),"black")
        new=old.copy()
        ImageDraw.Draw(new).rectangle((80,50,110,70),fill="white")
        step=dict(action="wait_until",condition="changed",timeout_ms=1500)
        broker.validate_steps([dict(action="click",pixel=[1,1]),step])
        read=Mock(side_effect=[old,new,new])
        result=visual_steps.run(step,old,old,read,Mock(),Mock(),desktop.DesktopError)
        self.assertTrue(result["conditionMet"])
        self.assertEqual(read.call_count,3)

    def test_focus_recovery_is_explicit_and_verified(self):
        snap={"foregroundHwnd":2}
        stop=Mock()
        with patch.object(desktop,"foreground_info",return_value=dict(foregroundHwnd=1,foregroundProcess="Antigravity.exe")), \
             patch.object(desktop,"verify_screen_identity") as verify, \
             patch.object(desktop.win32gui,"GetForegroundWindow",side_effect=[1,2]), \
             patch.object(desktop,"user32") as user:
            self.assertTrue(desktop.restore_visual_focus(snap,2,stop))
            self.assertEqual(verify.call_count,2)
            user.SetForegroundWindow.assert_called_once_with(2)

    def test_never_steal_focus_or_retry_changed_target(self):
        for proc,requested in [("other.exe",2),("Antigravity.exe",None),("Codex.exe",3),("Codex.exe",2)]:
            with patch.object(desktop,"foreground_info",return_value=dict(foregroundHwnd=1,foregroundProcess=proc)), \
                 patch.object(desktop,"verify_screen_identity",side_effect=desktop.DesktopError("changed")), \
                 patch.object(desktop,"user32") as user:
                with self.assertRaises(desktop.DesktopError):
                    desktop.restore_visual_focus({"foregroundHwnd":2},requested,Mock())
                user.SetForegroundWindow.assert_not_called()

    def test_summary_handles_groups(self):
        deck={"slideSize":[80,60],"slides":[{"number":1,"shapes":[
              {"kind":"grpSp","children":[{"kind":"sp","text":"example text"},{"kind":"cxnSp"}]},
              {"kind":"pic","xy":[79,0],"wh":[10,20]}]}]}
        summary=inspect_pptx.summary(deck)
        self.assertNotIn("example",json.dumps(summary))
        row=summary["slides"][0]
        self.assertEqual((row["objects"],row["groups"],row["wordCount"],row["outsideSlide"]),(3,1,2,1))
        self.assertFalse(row["pictureOnly"])

    def test_monitor_fallback(self):
        with patch.object(desktop,"user32") as api,patch.object(desktop.ImageGrab,"grab") as grab:
            api.GetSystemMetrics.side_effect=[1920,1080,2]
            desktop.grab_primary([12,16,100,150])
            grab.assert_called_once_with(bbox=(12,16,100,150))

    def test_final_indicator_can_finish_without_progress_bar(self):
        control=Image.new("RGB",(140,80),"black")
        ImageDraw.Draw(control).rectangle((8,8,24,24),outline="white",width=2)
        final=control.copy()
        ImageDraw.Draw(final).rectangle((45,5,65,25),fill="green")
        step=dict(action="click_until",sample=[8,8,25,25],watch=[45,5,66,26],
                  progress=[76,5,99,25],expect="Next",count=3)
        broker.validate_steps([step])
        sent=[]
        def read():
            return final if sent else control
        result=visual_steps.run(step,control,control,read,sent.append,Mock(),desktop.DesktopError)
        self.assertEqual(result["clicksSent"],1)

    def test_fallback_on_single_monitor_copy_failure(self):
        with patch.object(desktop,"user32") as api,patch.object(desktop.ImageGrab,"grab") as grab, \
             patch.object(desktop.win32gui,"GetDC",side_effect=OSError()):
            api.GetSystemMetrics.side_effect=[1920,1080,1]
            desktop.grab_primary([12,16,100,150])
            grab.assert_called_once_with(bbox=(12,16,100,150))
