"""Bounded local visual actions on the latest clean screen crop."""
import threading
import time

from PIL import ImageChops


class CropCache:
    """Hold one unannotated screen or crop in memory for bounded comparisons."""
    def __init__(self):
        self.lock = threading.Lock()
        self.key = self.frame = self.timer = None

    def clear(self, key=None):
        with self.lock:
            if key is None or self.key == key:
                if self.timer:
                    self.timer.cancel()
                self.key = self.frame = self.timer = None

    def put(self, key, frame):
        self.clear()
        if frame.width * frame.height > 4_194_304:
            return
        with self.lock:
            self.key, self.frame = key, frame
            self.timer = threading.Timer(120, self.clear, args=(key,))
            self.timer.daemon = True
            self.timer.start()

    def get(self, key):
        with self.lock:
            return self.frame if key == self.key else None


CROPS = CropCache()
ACTIONS = {"find_visual", "repeat_visual", "click_until", "wait_until"}


def changed(a, b):
    delta = ImageChops.difference(a, b)
    return any(sum(ch.histogram()[24:]) >= 6 for ch in delta.split())


def locate(frame, sample, error):
    """Find exact RGB copies via a high-contrast scan line and full patch checks."""
    w, h = sample.size
    gray = sample.convert("L")
    rows = [gray.crop((0,y,w,y+1)).getextrema() for y in range(h)]
    row = max(range(h), key=lambda i: rows[i][1]-rows[i][0])
    if rows[row][1]-rows[row][0] < 36:
        raise error("Choose a distinctive visual sample with stronger contrast.")
    needle = sample.crop((0,row,w,row+1)).tobytes()
    data = frame.tobytes()
    start, found = 0, []
    for _ in range(4096):
        pos = data.find(needle, start)
        if pos < 0:
            return found
        start = pos+1
        if pos % 3:
            continue
        y, x = divmod(pos//3, frame.width)
        y -= row
        if y < 0 or y+h > frame.height or x+w > frame.width:
            continue
        if ImageChops.difference(frame.crop((x,y,x+w,y+h)),sample).getbbox():
            continue
        if len(found) >= 20 or any(abs(x-a)<w and abs(y-b)<h for a,b in found):
            raise error("Too many or overlapping matches. Narrow the crop.")
        found.append((x,y))
    raise error("Visual sample is too repetitive.")


def run(step, reference, current, read, send, stop, error):
    action = step["action"]
    started = time.monotonic()
    deadline = started + 12
    sent = 0
    if reference is None or reference.size != current.size:
        raise error("Use the latest screen snapshot, up to four megapixels.")
    for key in ("sample","watch","progress"):
        if key in step:
            l,t,r,b = step[key]
            if not (0 <= l < r <= reference.width and 0 <= t < b <= reference.height):
                raise error("Visual rectangle lies outside the inspected crop.")

    def check():
        stop.check()
        if time.monotonic() >= deadline:
            raise error("Visual action deadline reached.", clicksSent=sent)

    def wait(box, before, timeout, stable_only=False, terminal=None):
        end = min(deadline, time.monotonic()+timeout)
        previous = terminal_previous = None
        while time.monotonic() < end:
            stop.pause(.035)
            check()
            frame = read()
            if terminal is not None:
                watch,original=terminal
                indicator=frame.crop(watch)
                if (terminal_previous is not None and changed(original,indicator)
                        and not changed(terminal_previous,indicator) and time.monotonic()<=end):
                    return frame
                terminal_previous=indicator
            patch = frame.crop(box)
            if (previous is not None and not changed(previous, patch)
                    and (stable_only or changed(before,patch)) and time.monotonic() <= end):
                return frame
            previous = patch
        if action == "wait_until":
            return None
        raise error("Visual condition timed out. Reobserve before continuing.", clicksSent=sent)

    if action == "wait_until":
        box = step.get("watch",(0,0,*reference.size))
        frame = wait(box, reference.crop(box), step["timeout_ms"]/1000, step["condition"]=="stable")
        result = {"conditionMet": frame is not None, "waitMs": round(1000*(time.monotonic()-started))}
        if frame is None:
            result["error"] = "Visual wait timed out. Inspect returned frame before any retry."
        return result

    sample = reference.crop(step["sample"])
    w,h = sample.size
    matches = locate(current,sample,error)
    centers = [[x+w//2,y+h//2] for x,y in matches]
    if action == "find_visual":
        return {"matches": centers}
    if action == "repeat_visual":
        if len(matches) != step["count"] or matches != locate(reference,sample,error):
            raise error("Expected an exact, unchanged match count.", matchCount=len(matches))
        for index, pixel in enumerate(centers):
            check()
            frame = read()
            if locate(frame,sample,error) != matches[index:]:
                raise error("Visual matches shifted or changed. Reobserve.")
            check()
            send(pixel)
            sent += 1
            x,y = matches[index]
            current = wait((x,y,x+w,y+h), sample, 1.5)
            if locate(current,sample,error) != matches[index+1:]:
                raise error("Unexpected visual change after input. Reobserve.")
    else:
        watch, progress = step["watch"], step["progress"]
        original = reference.crop(watch)
        if matches != [tuple(step["sample"][:2])] or locate(reference,sample,error) != matches:
            raise error("Choose a single unchanged control.")
        while sent < step["count"]:
            check()
            frame = read()
            if changed(original,frame.crop(watch)):
                if changed(original,read().crop(watch)):
                    break
                raise error("Unstable stop indicator.")
            if locate(frame,sample,error) != matches:
                raise error("Control moved or changed.")
            check()
            send(centers[0])
            sent += 1
            current = wait(progress,frame.crop(progress),1.5,terminal=(watch,original))
            if changed(original,current.crop(watch)) and changed(original,read().crop(watch)):
                break
        else:
            raise error("Click limit reached before stop indicator changed.", clicksSent=sent)
    return {"clicksSent":sent, "conditionMet":True, "trackingMs":round(1000*(time.monotonic()-started))}
