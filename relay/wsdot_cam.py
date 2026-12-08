"""Fog at the north end of Lake Sammamish on WSDOT's SR 520 cameras: measured every 10 minutes, numbers kept.

Run by .github/workflows/wsdot-cam.yml (or by hand: python wsdot_cam.py OUTDIR [MINUTES]).
WSDOT serves each camera's latest still (refreshed every few minutes) and keeps no archive, so the history has to be
built by recording. The cameras nearest the boathouse look along SR 520, away from the lake:
  520vc01225  SR 520 at MP 12.2, Marymoor Park: west up the highway to buildings and the ridge 1-3 km off (the far view)
  520vc01169  SR 520 at MP 11.6, W Lake Sammamish Pkwy: trees and an overpass a few hundred metres off
  520vc01183  SR 520 at MP 11.8, W Lake Sammamish Pkwy, eastbound ramps
  520vc01184  SR 520 at MP 11.8, W Lake Sammamish Pkwy, westbound ramps (faces west)
Fog greys distant things towards the sky and blurs them first (Koschmieder); the road in front stays sharp. So each
frame gives, on the grey image with WSDOT's caption box and bottom banner masked: brightness and colour, and for six
horizontal bands from the top (sky, far, middle ... near road) the median, the spread (contrast) and the sharpness
(variance of the Laplacian); and the ratio of far to near sharpness. At night: the share of saturated pixels (lamps)
and the top band's glow (fog lit by the road lights). Thresholds are fitted later against the field camera.
Saved per camera and day in OUTDIR/wsdot/<camera>/<date>.csv, plus a small grey strip of the top half (sky and the far
view, no plates or faces at this size) every 10 minutes, 00-12 h, for checking labels by eye. A frame is skipped if
the image has not changed since the last one (camera down or frozen).
Standard library plus opencv-python-headless and numpy.
"""
import csv, hashlib, os, sys, time, urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import cv2
import numpy as np

CAMS = {"520vc01225": "SR 520 MP 12.2 Marymoor Park", "520vc01169": "SR 520 MP 11.6 W Lake Sammamish Pkwy",
        "520vc01183": "SR 520 MP 11.8 W Lake Sammamish Pkwy EB ramps", "520vc01184": "SR 520 MP 11.8 W Lake Sammamish Pkwy WB ramps"}
URL = "https://images.wsdot.wa.gov/nw/%s.jpg"
UA = {"User-Agent": "Lake rowing conditions page (github.com/josh-porg/charles-race-card); one image per camera per 10 min"}
PT = ZoneInfo("America/Los_Angeles")
EVERY_S = 600
NB = 6
FIELDS = ["t_local", "lum", "sat", "lamps", "glow"] + ["b%d_%s" % (i, k) for i in range(NB) for k in ("med", "sd", "sharp")] + ["ratio_far_near", "bytes"]
STRIP_HOURS = (0, 12)


def fetch(cam):
    req = urllib.request.Request(URL % cam, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def measure(img):
    h, w = img.shape[:2]
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    mask = np.ones((h, w), bool)
    mask[: int(0.22 * h), : int(0.56 * w)] = False                 # caption box, top left
    mask[int(0.91 * h):, :] = False                                # banner (copyright, clock)
    sat = float(cv2.cvtColor(img, cv2.COLOR_BGR2HSV)[:, :, 1][mask].mean())
    lap = cv2.Laplacian(g, cv2.CV_32F, ksize=3)
    top, bot = 0, int(0.91 * h); edges = np.linspace(top, bot, NB + 1).astype(int)
    row = dict(lum=round(float(g[mask].mean()), 2), sat=round(sat, 2), lamps=round(float((g[mask] >= 250).mean()), 5))
    sharp = []
    for i in range(NB):
        m = mask[edges[i]:edges[i + 1]]; gi = g[edges[i]:edges[i + 1]][m]; li = lap[edges[i]:edges[i + 1]][m]
        row["b%d_med" % i] = round(float(np.median(gi)), 1); row["b%d_sd" % i] = round(float(gi.std()), 2); row["b%d_sharp" % i] = round(float(li.var()), 2)
        sharp.append(float(li.var()))
    row["glow"] = row["b0_med"]
    row["ratio_far_near"] = round((sharp[1] + 1e-3) / (sharp[NB - 1] + 1e-3), 4)
    return row


def strip_of(img, t):
    h, w = img.shape[:2]
    s = cv2.resize(cv2.cvtColor(img[: int(0.5 * h)], cv2.COLOR_BGR2GRAY), (240, 64), interpolation=cv2.INTER_AREA)
    s = cv2.cvtColor(s, cv2.COLOR_GRAY2BGR)
    cv2.putText(s, t.strftime("%H:%M"), (2, 61), cv2.FONT_HERSHEY_SIMPLEX, 0.35, (0, 255, 255), 1)
    return s


def append(outdir, cam, t, row, img):
    # the strip is re-encoded as it grows: tiles 64 px high (8-pixel JPEG blocks) at the same quality barely change on re-encoding
    d = os.path.join(outdir, "wsdot", cam); os.makedirs(d, exist_ok=True)
    path = os.path.join(d, t.strftime("%Y-%m-%d") + ".csv"); new = not os.path.exists(path)
    with open(path, "a", newline="") as fh:
        if new:
            fh.write("# WSDOT %s (%s), every 10 min, local time of the fetch\n" % (cam, CAMS[cam]))
        wr = csv.DictWriter(fh, fieldnames=FIELDS)
        if new:
            wr.writeheader()
        wr.writerow(dict(t_local=t.strftime("%Y-%m-%d %H:%M"), **row))
    if STRIP_HOURS[0] <= t.hour < STRIP_HOURS[1]:
        sp = os.path.join(d, t.strftime("%Y-%m-%d") + "_strip.jpg"); s = strip_of(img, t)
        if os.path.exists(sp):
            old = cv2.imread(sp)
            if old is not None and old.shape[1] == s.shape[1]:
                s = np.vstack([old, s])
        cv2.imwrite(sp, s, [cv2.IMWRITE_JPEG_QUALITY, 85])


def run(outdir, minutes, on_save=None):
    end = time.time() + 60 * minutes; last = {}; saved = time.time()
    while time.time() < end:
        t = datetime.now(PT).replace(second=0, microsecond=0)
        for cam in CAMS:
            try:
                b = fetch(cam)
            except Exception as e:
                print(t, cam, "fetch failed:", str(e)[:80]); continue
            hsh = hashlib.sha1(b).hexdigest()
            if last.get(cam) == hsh:
                print(t, cam, "unchanged; skipped"); continue
            last[cam] = hsh
            img = cv2.imdecode(np.frombuffer(b, np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                continue
            row = measure(img); row["bytes"] = len(b)
            append(outdir, cam, t, row, img)
            time.sleep(2)
        if on_save and time.time() - saved > 3600:
            on_save(); saved = time.time()
        nxt = (int(time.time()) // EVERY_S + 1) * EVERY_S
        if nxt >= end:
            break
        time.sleep(max(1, nxt - time.time()))


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "."
    mins = float(sys.argv[2]) if len(sys.argv) > 2 else 1
    save = None
    if len(sys.argv) > 3:                                           # a command to run every hour (publish to the branch)
        cmd = sys.argv[3]; save = lambda: os.system(cmd)            # noqa: E731
    run(out, mins, save)
