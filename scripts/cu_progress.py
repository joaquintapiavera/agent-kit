"""Bounded progress accounting for a visual Computer Use session."""
import hashlib
import os
import time
from PIL import Image

LOOP_STOP="LOOP_STOP: repeated actions produced no meaningful UI progress. Stop and report current state to the user."
LOOP_WARNING="LOOP_WARNING: change strategy: use the click marker, capture a region, or cancel the tool with Escape."


class ProgressStop(RuntimeError):
    def __init__(self,message,evidence=None):
        super().__init__(message)
        self.evidence=evidence or {}


class CUProgress:
    def __init__(self,seconds=35):
        self.seconds=seconds
        try:self.limit=max(1,int(os.environ.get("AGENT_KIT_CU_MAX_BATCHES","25")))
        except ValueError:self.limit=25
        self.reset()

    def reset(self):
        self.active_at=0
        self.count=0
        self.last_foreground=None
        self.signature=None
        self.stagnant=0
        self.repeated=0
        self.last_click=None
        self.states=[]
        self.oscillating=0
        self.halted=None

    def touch(self):
        now=time.monotonic()
        if self.active_at and now-self.active_at>self.seconds:self.reset()
        self.active_at=now

    def finish(self):
        self.active_at=time.monotonic()

    def fields(self):
        return {"sessionBatch":self.count,"sessionLimit":self.limit}

    def start_batch(self):
        self.touch()
        if self.halted:raise ProgressStop(self.halted)
        self.count+=1
        if self.count>self.limit:
            self.halted=f"SESSION_LIMIT_REACHED: reached {self.limit} desktop batches in one session. Stop, summarize progress, and ask the user whether to continue."
            raise ProgressStop(self.halted)
        return self.fields()

    def foreground(self,evidence):
        process=(evidence.get("foregroundProcess"),evidence.get("foregroundPid"))
        previous=self.last_foreground
        evidence["foregroundChanged"]=previous is not None and process!=previous
        self.last_foreground=process

    def fingerprint(self,path,evidence):
        with Image.open(path) as image:
            if evidence.get("hwnd")==0:
                # The bottom chrome/taskbar is irrelevant to progress.
                region=evidence["region"]
                from desktop import screen_work_bottom
                bottom=screen_work_bottom()
                cut=max(1,min(image.height,round((bottom-region[1])/evidence["pixelScale"][1])))
                image=image.crop((0,0,image.width,cut))
            gray=image.convert("L").resize((32,18),Image.Resampling.BOX)
            return hashlib.sha256(bytes(value//16 for value in gray.getdata())).digest()

    def observe(self,evidence,path):
        signature=(evidence.get("foregroundPid",evidence.get("hwnd")),tuple(evidence.get("region",())))
        if signature!=self.signature:
            self.signature=signature
            self.stagnant=self.repeated=self.oscillating=0
            self.last_click=None;self.states=[]
        changed=evidence.get("screenChanged",True)
        click=evidence.get("lastClick")
        if not changed:
            self.stagnant+=1
            if click:
                same=self.last_click and max(abs(a-b) for a,b in zip(click,self.last_click))<=24
                self.repeated=self.repeated+1 if same else 1
                self.last_click=click
        else:
            self.stagnant=self.repeated=0;self.last_click=None
        state=self.fingerprint(path,evidence)
        self.states=(self.states+[state])[-6:]
        alternating=len(self.states)>=3 and self.states[-1]==self.states[-3] and self.states[-1]!=self.states[-2]
        self.oscillating=self.oscillating+1 if alternating else 0
        if self.repeated>=3 or self.stagnant>=4 or self.oscillating>=2:
            self.halted=LOOP_STOP
            raise ProgressStop(self.halted,{key:evidence[key] for key in
                                            ("screenChanged","changePercent","diffBox","lastClick","lastClickScreen")
                                            if key in evidence})
        if self.repeated>=2 or self.stagnant>=2 or alternating:
            evidence["loopWarning"]=LOOP_WARNING
