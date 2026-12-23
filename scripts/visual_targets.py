"""Local tracking for a single moving, brightly colored practice target."""
import time

from PIL import ImageChops, ImageStat

BRIGHT = [255 if i >= 165 else 0 for i in range(256)]
COLOR = [255 if i >= 68 else 0 for i in range(256)]


def core_bounds(mask):
    # A 4x4 tile needs at least four bright pixels. Restore native bounds below.
    tiles=mask.reduce(4).point(lambda value:255 if value>=64 else 0)
    box=tiles.getbbox()
    if not box:return None
    x,y,r,b=box
    return max(0,4*x-4),max(0,4*y-4),min(mask.width,4*r+4),min(mask.height,4*b+4)


def detect(image):
    """Reject clutter, multiple blobs, rectangles and targets outside the crop."""
    r, g, b = image.split()
    high = ImageChops.lighter(ImageChops.lighter(r, g), b)
    low = ImageChops.darker(ImageChops.darker(r, g), b)
    mask = ImageChops.multiply(high.point(BRIGHT), ImageChops.subtract(high, low).point(COLOR))
    # Drop isolated noise only. Multiple substantial targets remain ambiguous.
    box = mask.getbbox()
    if box and max(box[2]-box[0], box[3]-box[1]) > 128:
        inner = core_bounds(mask)
        if inner:
            x,y,r,b=inner
            clipped=(max(0,x-3),max(0,y-3),min(image.width,r+3),min(image.height,b+3))
            sub=mask.crop(clipped)
            if mask.histogram()[255]-sub.histogram()[255] <= 8 and sub.getbbox():
                l,t,r,b=sub.getbbox()
                box=(l+clipped[0],t+clipped[1],r+clipped[0],b+clipped[1])
    if not box:
        return None
    l, t, right, bottom = box
    w, h = right-l, bottom-t
    if min(w, h) < 12 or max(w, h) > 128 or abs(w-h) > max(3, .12*max(w, h)):
        return None
    if image.width*image.height < 10*w*h:
        return None
    # Avoid treating colorful controls on a busy surface as a practice field.
    histogram = image.convert("L").histogram()
    mode = histogram.index(max(histogram))
    if sum(histogram[max(0,mode-16):mode+17]) < .88*image.width*image.height:
        return None
    local = mask.crop(box)
    area = local.histogram()[255]
    if not .25*w*h <= area <= .86*w*h:
        return None
    # Require coverage in all directions and no significant corner mass.
    pixels = local.load()
    sectors = [0]*8
    corners = 0
    for y in range(h):
        for x in range(w):
            if not pixels[x, y]:
                continue
            dx, dy = (2*x+1-w)/w, (2*y+1-h)/h
            radius2 = dx*dx + dy*dy
            if radius2 > 1.18:
                corners += 1
            if radius2 >= .25:
                sectors[4*(dx > 0)+2*(dy > 0)+(abs(dx) > abs(dy))] += 1
    if corners > area*.03 or min(sectors) < area*.028:
        return None
    color = ImageStat.Stat(image.crop(box), local)
    if max(color.stddev) > 45:
        return None
    return {"background": mode, "pixel": [(l+right)//2, (t+bottom)//2], "diameter": max(w,h),
            "rgb": [round(v) for v in color.mean], "coverage": round(area/(w*h), 2)}


def matches(a, b):
    return (abs(a["background"]-b["background"]) <= 12
            and abs(a["diameter"]-b["diameter"]) <= max(3, a["diameter"]*.1)
            and abs(a["coverage"]-b["coverage"]) <= .12
            and max(abs(x-y) for x,y in zip(a["rgb"], b["rgb"])) <= 35)


def same_background(base, frame, first, current):
    delta = ImageChops.difference(base, frame)
    for target in (first, current):
        x,y = target["pixel"]
        radius = target["diameter"]//2+4
        delta.paste((0,0,0), (x-radius,y-radius,x+radius+1,y+radius+1))
    return all(high < 48 for _,high in delta.getextrema())


def from_change(base, frame, first):
    """Search the changed area inside the authorized field, excluding the old circle."""
    delta = ImageChops.difference(base,frame).convert("L").point(lambda v:255 if v>32 else 0)
    x,y = first["pixel"]
    radius = first["diameter"]//2+3
    old=frame.crop((x-radius,y-radius,x+radius+1,y+radius+1)).convert("L")
    if sum(old.histogram()[max(0,first["background"]-18):first["background"]+19]) < .95*old.width*old.height:
        return None
    delta.paste(0,(x-radius,y-radius,x+radius+1,y+radius+1))
    box = core_bounds(delta)
    if not box:
        return None
    x,y,r,b=box
    margin=2*first["diameter"]
    if max(r-x,b-y)>margin:
        return None
    l,t=max(0,x-margin),max(0,y-margin)
    target=detect(frame.crop((l,t,min(frame.width,r+margin),min(frame.height,b+margin))))
    if target:
        px,py=target["pixel"]
        target["pixel"]=[l+px,t+py]
    return target


def begin(first, base, read, send, stop, error):
    """Optional unscored activation. Confirm the next field before tracking."""
    for frame in (base,read()):
        stop.check()
        observed=detect(frame)
        if not observed or observed["pixel"]!=first["pixel"] or not matches(first,observed):
            raise error("Start target changed. Inspect the activity.", clicksSent=0)
    stop.check()
    send(first["pixel"])
    deadline=time.monotonic()+1.25
    while time.monotonic()<deadline:
        stop.pause(.02)
        stop.check()
        frame=read()
        target=detect(frame)
        if target and target["pixel"]!=first["pixel"] and matches(first,target):
            return target,frame
    raise error("Start sent, no new target confirmed. Inspect progress.", clicksSent=1)


def track(first, base, count, read, send, stop, error, *, start_click=False):
    """Require two consistent observations per click. Never retry an old position."""
    start = time.monotonic()
    if start_click:
        if count>=20:
            raise error("Start and targets must fit in 20 clicks.", clicksSent=0)
        first,base=begin(first,base,read,send,stop,error)
    previous = candidate = None
    frame = base
    samples = sent = recovered = 0
    detect_time = 0
    deadline = start+1.25
    while sent < count:
        stop.check()
        now = time.monotonic()
        if now > min(deadline, start+12):
            raise error("Target missing, unchanged or unstable. Inspect the full playfield bounds and remaining count.", clicksSent=sent)
        target = detect(frame)
        if target is None and previous:
            target=from_change(base,frame,first)
            recovered+=int(target is not None)
        samples += 1
        detect_time += time.monotonic()-now
        if target is None:
            if not previous:
                raise error("Expected one isolated round target.", clicksSent=sent)
            candidate = None
        else:
            pixel = target["pixel"]
            if not matches(first, target) or (not previous and pixel != first["pixel"]):
                raise error("Target changed unexpectedly.", clicksSent=sent)
            if previous and max(abs(x-y) for x,y in zip(previous,pixel)) < first["diameter"]//2:
                candidate = None
            elif candidate == pixel:
                if not same_background(base, frame, first, target):
                    raise error("Practice area changed. Reobserve.", clicksSent=sent)
                if time.monotonic() > min(deadline, start+12):
                    raise error("Target verification expired.", clicksSent=sent)
                stop.check()
                send(pixel)
                sent += 1
                previous, candidate = pixel, None
                deadline = time.monotonic()+1.25
                if sent == count:
                    break
            else:
                candidate = pixel
        stop.pause(.012)
        frame = read()
    return {"clicksSent": sent+int(start_click), "startSent":start_click, "targetClicks":sent, "frames": samples, "recoveredFrames": recovered, "detectMs": round(1000*detect_time),
            "trackingMs": round(1000*(time.monotonic()-start))}
