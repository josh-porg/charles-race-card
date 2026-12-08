"""Fog at the north end of Lake Sammamish, measured on the Marymoor RC field camera, once a day.

Run by .github/workflows/marymoor-cam.yml (or by hand: python marymoor_cam.py OUTDIR [VIDEO]).
The Marymoor RC Club (mar-c.org, "WebCams and Weather") serves its field camera's time-lapse of the previous day:
one frame every 2 minutes, midnight to midnight, replaced each night about 23:17 Pacific. The camera looks east
across the model airfield in Marymoor Park, about 1 km north of the lake: grass in front, a treeline a few hundred
metres off, hills several kilometres behind. Fog hides the far hills first, then the treeline; the near grass stays
sharp. So for every 10 minutes of the day (03:00 to 11:00 until 3 December 2026) this measures, on the grey image:
* contrast of the treeline against the sky (Koschmieder: apparent contrast falls as exp(-3.9 d / visibility)), and
  since 2026-12-09 of the hills behind it (the edge of the Sammamish Plateau): hills fading first, treeline still sharp,
  is fog or cloud on the high ground before it reaches the field;
* sharpness (variance of the Laplacian) of the horizon band, the far field and the near field, and the ratio
  horizon / near (lens droplets and darkness blur both; fog blurs the far one first);
* brightness and colour saturation (the camera switches to grey infrared at night).
It saves only those numbers, as camera/<date>.csv in OUTDIR (the sammamish folder of the lakes-data branch), plus a
small strip of the horizon band every 10 minutes, the whole day since 2026-12-09 (03:00-11:00 before; no people can be made out at that distance) for checking labels later.
No images of the near field are kept. Standard library plus opencv-python-headless and numpy.

Timing: the video carries no clock but the one burnt into the picture. The last frame is about 4.4 minutes before
the file's Last-Modified time (checked on 2 December 2026: frame 143 shows 04:01:20, the file was written at
23:17:46), and frames are 2 minutes apart.
"""
import csv, email.utils, os, sys, tempfile, urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import cv2
import numpy as np

URL = "https://mar-c.org/clubs/mar-c_org/field-timelapse-webcam1.mp4"
UA = {"User-Agent": "Lake rowing conditions page (github.com/josh-porg/charles-race-card); once a day"}
PT = ZoneInfo("America/Los_Angeles")
STEP_S, LAST_BEFORE_MODIFIED_S = 120, 266
BANDS = dict(sky_l=(90, 140, 0, 200), sky_r=(90, 140, 640, 848), horizon=(150, 185, 0, 848), tree=(178, 200, 0, 848),
             far=(205, 260, 150, 750), near=(300, 400, 100, 500))         # (y0, y1, x0, x1) on the 848x480 frame
FIELDS = ["t_local", "frame", "lum", "sat", "sky", "tree", "c_tree", "hills", "c_hills", "sharp_horizon", "sharp_far", "sharp_near", "ratio_horizon_near", "ratio_far_near"]


def fetch(dest):
    req = urllib.request.Request(URL, headers=UA)
    with urllib.request.urlopen(req, timeout=300) as r, open(dest, "wb") as fh:
        lm = r.headers.get("Last-Modified")
        while True:
            b = r.read(1 << 20)
            if not b:
                break
            fh.write(b)
    return email.utils.parsedate_to_datetime(lm).astimezone(PT) if lm else None


def measure(frame):
    f = cv2.resize(frame, (848, 480), interpolation=cv2.INTER_AREA) if frame.shape[1] != 848 else frame
    g = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY).astype(np.float32)
    sat = float(cv2.cvtColor(f, cv2.COLOR_BGR2HSV)[:, :, 1].mean())
    lap = cv2.Laplacian(g, cv2.CV_32F, ksize=3)
    band = lambda k, a=g: a[BANDS[k][0]:BANDS[k][1], BANDS[k][2]:BANDS[k][3]]       # noqa: E731
    sky = float(np.median(np.concatenate([band("sky_l").ravel(), band("sky_r").ravel()])))
    tree = float(np.median(band("tree")))
    hills = float(np.median(band("horizon")))          # the hills behind the treeline (the plateau's edge), since 2026-12-09
    sh = {k: float(band(k, lap).var()) for k in ("horizon", "far", "near")}
    return dict(lum=round(float(g.mean()), 2), sat=round(sat, 2), sky=round(sky, 1), tree=round(tree, 1), c_tree=round((sky - tree) / max(sky, 1.0), 4), hills=round(hills, 1), c_hills=round((sky - hills) / max(sky, 1.0), 4),
                sharp_horizon=round(sh["horizon"], 2), sharp_far=round(sh["far"], 2), sharp_near=round(sh["near"], 2),
                ratio_horizon_near=round(sh["horizon"] / max(sh["near"], 1e-3), 4), ratio_far_near=round(sh["far"] / max(sh["near"], 1e-3), 4)), f


def process(video, modified, outdir, every_min=10, hours=(0, 24), strip_hours=(0, 24)):
    v = cv2.VideoCapture(video)
    n = int(v.get(cv2.CAP_PROP_FRAME_COUNT))
    last = modified - timedelta(seconds=LAST_BEFORE_MODIFIED_S)
    t_of = lambda i: last - timedelta(seconds=STEP_S * (n - 1 - i))                # noqa: E731
    day = (last - timedelta(hours=1)).date()                                       # the morning this video holds
    rows, strip = [], []
    day0 = datetime(day.year, day.month, day.day, tzinfo=PT)
    t = day0 + timedelta(hours=hours[0])
    while t < day0 + timedelta(hours=hours[1]):
        i = int(round((n - 1) - (last - t).total_seconds() / STEP_S))
        if 0 <= i < n:
            v.set(cv2.CAP_PROP_POS_FRAMES, i)
            ok, fr = v.read()
            if ok:
                m, f = measure(fr)
                rows.append(dict(t_local=t_of(i).strftime("%Y-%m-%d %H:%M"), frame=i, **m))
                if strip_hours[0] <= t.hour < strip_hours[1] or (t.hour == strip_hours[1] and t.minute == 0):
                    s = cv2.resize(f[140:260, :], (424, 60), interpolation=cv2.INTER_AREA)
                    cv2.putText(s, t_of(i).strftime("%H:%M"), (2, 12), cv2.FONT_HERSHEY_SIMPLEX, 0.35, (0, 255, 255), 1)
                    strip.append(s)
        t += timedelta(minutes=every_min)
    os.makedirs(os.path.join(outdir, "camera"), exist_ok=True)
    path = os.path.join(outdir, "camera", day.isoformat() + ".csv")
    with open(path, "w", newline="") as fh:
        fh.write("# Marymoor RC field camera, %s; video last modified %s; frame times from that (+-1 min)\n" % (day, modified.isoformat()))
        w = csv.DictWriter(fh, fieldnames=FIELDS); w.writeheader(); w.writerows(rows)
    if strip:
        cv2.imwrite(os.path.join(outdir, "camera", day.isoformat() + "_horizon.jpg"), np.vstack(strip), [cv2.IMWRITE_JPEG_QUALITY, 80])
    return day, len(rows), path


def main(outdir, video=None, modified=None):
    if video is None:
        tmp = tempfile.mkdtemp()
        video = os.path.join(tmp, "timelapse.mp4")
        modified = fetch(video)
    day = (modified - timedelta(seconds=LAST_BEFORE_MODIFIED_S + 3600)).date()
    if os.path.exists(os.path.join(outdir, "camera", day.isoformat() + ".csv")):
        print("already have", day); return
    print(process(video, modified, outdir))


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "."
    vid = sys.argv[2] if len(sys.argv) > 2 else None
    mod = datetime.fromisoformat(sys.argv[3]) if len(sys.argv) > 3 else None
    main(out, vid, mod)
