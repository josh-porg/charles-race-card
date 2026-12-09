"""The fog camera network: every 10 minutes, measure ~530 public traffic cameras across greater Seattle; keep the numbers.

Run by .github/workflows/cam-network.yml (or by hand: python cam_network.py OUTDIR [MINUTES] [PUBLISH_CMD]).
Why: to forecast fog at one place from visibility drops at others (a network of cameras from Puget Sound to SR 203,
sea level to 430 m). No agency keeps an archive, so the history is built by recording. The camera list is
relay/cameras.json (research/lakes/camnet/build_catalogue.py in the simulator repository: WSDOT, Seattle, Redmond,
Issaquah, King County, Sammamish; thinned to about one camera per 1.3 km per source).
Each frame is measured as the lake cameras are (wsdot_cam.measure: six horizontal bands from the sky down to the near
road; fog greys and blurs the far bands first) and one line is written to OUTDIR/net/<date>.csv:
  t (local HH:MM), cam, lum, sat, lamps (share of saturated pixels), m0..m5 (band medians), s0..s5 (band sharpness,
  variance of the Laplacian), d0..d5 (band spread), bytes
No image is kept. A camera whose image has not changed since the last pass is skipped (frozen or down), as is a picture
shown by several cameras at once (a 'camera not available' card); one that fails
three times in a row rests for an hour. Requests go one at a time, the sources interleaved, so each server sees at most
about one request every two seconds. Finished days are gzipped by the publish step.
Once an hour it also saves the region's public surface stations (home weather stations via CWOP/APRS, road stations,
airports, buoys; about 140) from NOAA MADIS's public viewer, one request for the box and the hour that ended an hour
ago (reports reach MADIS late): OUTDIR/stations/<UTC date>.csv with station, time_utc, provider, t_c, td_c, rh,
dd, ff_ms, gust_ms (values MADIS's checks failed are left blank). Station positions are not in that reply; they come
from MADIS's station tables at analysis time.
Standard library plus opencv-python-headless and numpy.
"""
import csv, hashlib, json, os, re, sys, time, urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from wsdot_cam import measure, NB                            # noqa: E402

PT = ZoneInfo("America/Los_Angeles")
UA = {"User-Agent": "Fog camera network, research (github.com/josh-porg/charles-race-card); one image per camera per 10 min"}
EVERY_S = 600
FIELDS = ["t", "cam", "lum", "sat", "lamps"] + ["m%d" % i for i in range(NB)] + ["s%d" % i for i in range(NB)] + ["d%d" % i for i in range(NB)] + ["bytes"]


MADIS = "https://madis-data.ncep.noaa.gov/madisPublic1/cgi-bin/madisXmlPublicDir"
SFIELDS = ["station", "time_utc", "provider", "t_c", "td_c", "rh", "dd", "ff_ms", "gust_ms"]


def stations(outdir, box, t):
    """Surface stations in the box for the hour ending at t (UTC, on the hour): rows appended to stations/<date>.csv."""
    q = ("?rdr=&time=%s&minbck=-59&minfwd=0&recwin=4&timefilter=0&dfltrsel=1&state=WA&latll=%.3f&lonll=%.3f&latur=%.3f&lonur=%.3f"
         "&stanam=&stasel=0&pvdrsel=0&varsel=2&qctype=0&qcsel=0&xml=5&csvmiss=0&nvars=0" % (t.strftime("%Y%m%d_%H%M"), box[0], box[2], box[1], box[3]))
    txt = urllib.request.urlopen(urllib.request.Request(MADIS + q, headers=UA), timeout=120).read().decode("latin-1")
    rows = []

    def val(v, flag, off=0.0, nd=1):                           # blank if missing, or rejected or questioned by MADIS's checks (X, Q, B)
        if v.startswith("-99999") or flag in ("X", "Q", "B"):
            return ""
        return round(float(v) - off, nd)
    for line in re.sub(r"<[^>]+>", chr(10), txt).splitlines():
        f = [x.strip() for x in line.split(",")]               # STAID, date, time, provider, sub-provider, then TD,q RH,q T,q DD,q FF,q FFGUST,q ALTSE,q
        if len(f) >= 18 and re.fullmatch(r"\d\d/\d\d/\d{4}", f[1] or "") and re.fullmatch(r"\d\d:\d\d", f[2] or ""):
            ts = datetime.strptime(f[1] + " " + f[2], "%m/%d/%Y %H:%M").strftime("%Y-%m-%dT%H:%M")
            rows.append([f[0], ts, f[3], val(f[9], f[10], 273.15), val(f[5], f[6], 273.15), val(f[7], f[8], 0, 0), val(f[11], f[12], 0, 0), val(f[13], f[14]), val(f[15], f[16])])
    os.makedirs(os.path.join(outdir, "stations"), exist_ok=True)
    by = {}
    for r in rows:
        by.setdefault(r[1][:10], []).append(r)
    for d, rs in by.items():
        path = os.path.join(outdir, "stations", d + ".csv"); new = not os.path.exists(path)
        with open(path, "a", newline="") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(SFIELDS)
            w.writerows(rs)
    return len(rows)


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
    cat = json.load(open(os.path.join(here, "cameras.json"))); cams = interleave(cat["cameras"]); box = cat["box"]; st_done = None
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
        hr = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0, tzinfo=None) - timedelta(hours=1)
        if hr != st_done and datetime.now(timezone.utc).minute >= 5:                  # the hour that ended an hour ago, once
            try:
                print("  stations for the hour to %s UTC: %d reports" % (hr.strftime("%m-%d %H:%M"), stations(outdir, box, hr)), flush=True)
            except Exception as e:                                                     # noqa: BLE001
                print("  stations failed:", str(e)[:100], flush=True)
            st_done = hr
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
