"""The fog camera network: every 10 minutes, measure ~500 public traffic cameras across greater Seattle; keep the numbers.

Run by .github/workflows/cam-network.yml (or by hand: python cam_network.py OUTDIR [MINUTES] [PUBLISH_CMD]).
Why: to forecast fog at one place from visibility drops at others (a network of cameras from Puget Sound to SR 203,
sea level to 430 m). No agency keeps an archive, so the history is built by recording. The camera list is
relay/cameras.json (research/lakes/camnet/build_catalogue.py in the simulator repository: WSDOT, Seattle, Redmond,
Issaquah, Sammamish; thinned to about one camera per 1.3 km per source).
Each frame is measured as the lake cameras are (wsdot_cam.measure: six horizontal bands from the sky down to the near
road; fog greys and blurs the far bands first) and one line is written to OUTDIR/net/<date>.csv:
  t (local HH:MM), cam, lum, sat, lamps (share of saturated pixels), m0..m5 (band medians), s0..s5 (band sharpness,
  variance of the Laplacian), d0..d5 (band spread), bytes
No image is kept. A camera whose image has not changed since the last pass is skipped (frozen or down), as is a picture
shown by several cameras at once (a 'camera not available' card); one that fails
three times in a row rests for an hour. Requests go one at a time, the sources interleaved, so each server sees at most
about one request every two seconds. Finished days are gzipped by the publish step.
Standard library plus opencv-python-headless and numpy.
"""
import csv, hashlib, json, os, sys, time, urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from wsdot_cam import measure, NB                            # noqa: E402

PT = ZoneInfo("America/Los_Angeles")
UA = {"User-Agent": "Fog camera network, research (github.com/josh-porg/charles-race-card); one image per camera per 10 min"}
EVERY_S = 600
FIELDS = ["t", "cam", "lum", "sat", "lamps"] + ["m%d" % i for i in range(NB)] + ["s%d" % i for i in range(NB)] + ["d%d" % i for i in range(NB)] + ["bytes"]


def interleave(cams):
    by = {}
    for c in cams:
        by.setdefault(c["src"], []).append(c)
    out, k = [], 0
    n = max(len(v) for v in by.values())
    for i in range(n):                                         # spread each source evenly through the pass
        for s, v in by.items():
            j0, j1 = i * len(v) // n, (i + 1) * len(v) // n
            out += v[j0:j1]
    return out


def run(outdir, minutes, on_save=None):
    here = os.path.dirname(os.path.abspath(__file__))
    cams = interleave(json.load(open(os.path.join(here, "cameras.json")))["cameras"])
    os.makedirs(os.path.join(outdir, "net"), exist_ok=True)
    end = time.time() + 60 * minutes; last, fails, rest = {}, {}, {}; saved = time.time(); npass = 0
    while time.time() < end:
        t0 = time.time(); t = datetime.now(PT); rows = []; nfail = 0; seen = {}
        for c in cams:
            cid = c["id"]
            if rest.get(cid, 0) > npass:
                continue
            try:
                with urllib.request.urlopen(urllib.request.Request(c["url"], headers=UA), timeout=20) as r:
                    b = r.read()
                img = cv2.imdecode(np.frombuffer(b, np.uint8), cv2.IMREAD_COLOR) if len(b) > 2000 else None
                if img is None:
                    raise ValueError("no image")
            except Exception:
                nfail += 1; fails[cid] = fails.get(cid, 0) + 1
                if fails[cid] >= 3:
                    rest[cid] = npass + 6; fails[cid] = 0
                continue
            fails[cid] = 0
            h = hashlib.sha1(b).hexdigest()
            if last.get(cid) == h:
                continue
            last[cid] = h; seen.setdefault(h, []).append(cid)
            m = measure(img)
            rows.append([datetime.now(PT).strftime("%H:%M"), cid, round(m["lum"]), round(m["sat"]), round(m["lamps"], 4)]
                        + [round(m["b%d_med" % i]) for i in range(NB)] + [min(round(m["b%d_sharp" % i]), 999999) for i in range(NB)]
                        + [round(m["b%d_sd" % i]) for i in range(NB)] + [len(b)])
            time.sleep(0.15)
        same = {c for v in seen.values() if len(v) > 1 for c in v}       # one picture on several cameras: a 'not available' card
        rows = [r for r in rows if r[1] not in same]
        path = os.path.join(outdir, "net", t.strftime("%Y-%m-%d") + ".csv"); new = not os.path.exists(path)
        with open(path, "a", newline="") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(FIELDS)
            w.writerows(rows)
        npass += 1
        print("%s pass %d: %d frames, %d failed, %.0f s" % (t.strftime("%m-%d %H:%M"), npass, len(rows), nfail, time.time() - t0), flush=True)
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
    if len(sys.argv) > 3:
        cmd = sys.argv[3]; save = lambda: os.system(cmd)        # noqa: E731
    run(out, mins, save)
