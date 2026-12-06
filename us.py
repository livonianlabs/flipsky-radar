"""
The USA's radar now (NEXRAD base reflectivity composite, NOAA via the Iowa Environmental Mesonet, public domain)
as FlipSky's radar frames, the same as opera.py: a lat/lon grid at 0.025 deg in one 8-bit PNG per 15 minutes,
1 dry, 2-255 rain rate on the log scale (rate = 0.05 * 2 ** ((v - 2) / 25) mm/h, from Z = 200 R^1.6).

  python us.py OUT_DIR [--hours 2]
"""
import gzip, io, json, os, struct, sys, datetime as dt, urllib.error, urllib.request
import numpy as np
from PIL import Image

# IEM's composite: 0.005 deg cells from 126 W, 50 N (n0q: dBZ = v * 0.5 - 32).
SRC = 'https://mesonet.agron.iastate.edu/archive/data/{y:04d}/{m:02d}/{d:02d}/GIS/uscomp/n0q_{y:04d}{m:02d}{d:02d}{H:02d}{M:02d}.png'
LON0, LAT1, CELL, K = -126.0, 50.0, 0.005, 5
UA = {'User-Agent': 'FlipSky radar (livonianlabs.github.io)'}

# The same grid as IEM's composite, in 0.025 deg cells: 126-65 W, 50-23 N.
W, H = 2440, 1080
# Backup when IEM is down: NOAA's MRMS precipitation rate (mm/h, 0.01 deg from 130 W, 55 N, every 2 minutes),
# in the NOAA Open Data bucket on AWS. GRIB2 with PNG packing: value = (R + X * 2^E) / 10^D, below 0 no data.
MRMS = 'https://noaa-mrms-pds.s3.amazonaws.com/CONUS/PrecipRate_00.00/{t:%Y%m%d}/MRMS_PrecipRate_00.00_{t:%Y%m%d-%H%M}00.grib2.gz'
iem_down = False

def encode(rate):
    out = np.ones(rate.shape, np.uint8)
    wet = rate >= 0.05
    out[wet] = np.clip(np.round(2 + 25 * np.log2(rate[wet] / 0.05)), 2, 255).astype(np.uint8)
    return out

def mrms(t):
    for off in (0, -1, 1, -2, 2):
        u = t + dt.timedelta(minutes=off)
        if u.minute % 2: continue
        try:
            b = gzip.decompress(urllib.request.urlopen(urllib.request.Request(MRMS.format(t=u), headers=UA), timeout=60).read())
            break
        except Exception:
            continue
    else:
        return None
    i, R, E, D, X = 16, None, 0, 0, None
    while i < len(b) - 4 and b[i:i + 4] != b'7777':
        n, sec = b[i + 4], b[i:i + struct.unpack('>I', b[i:i + 4])[0]]
        if n == 3 and struct.unpack('>II', sec[30:38]) != (7000, 3500): return None
        if n == 5:
            if struct.unpack('>H', sec[9:11])[0] != 41: return None
            R = struct.unpack('>f', sec[11:15])[0]
            sgn = lambda v: -(v & 0x7fff) if v & 0x8000 else v
            E, D = (sgn(v) for v in struct.unpack('>HH', sec[15:19]))
        if n == 7: X = np.array(Image.open(io.BytesIO(sec[5:])), np.int32)
        i += len(sec)
    if R is None or X is None: return None
    # 0.01 deg cells -> crop to 126 W / 50 N, double to 0.005, take the strongest of each 5 x 5 block (0.025 deg).
    X = X[500:500 + H * K // 2, 400:400 + W * K // 2].repeat(2, 0).repeat(2, 1)
    X = X.reshape(H, K, W, K).max(axis=(1, 3)).astype(np.float32)
    return encode((R + X * 2.0 ** E) / 10.0 ** D)

def frame(t):
    global iem_down
    url = SRC.format(y=t.year, m=t.month, d=t.day, H=t.hour, M=t.minute)
    raw = None
    if not iem_down:
        try:
            raw = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20).read()
        except Exception as e:
            # A missing frame (404) is normal for the newest one; a timeout means IEM is down: skip it for this run.
            if not isinstance(e, urllib.error.HTTPError): iem_down = True
    if raw is None:
        return mrms(t)
    a = np.array(Image.open(io.BytesIO(raw)))
    h, w = a.shape[0] // K * K, a.shape[1] // K * K
    # The strongest echo of each 5 x 5 block (0.025 deg).
    a = a[:h, :w].reshape(h // K, K, w // K, K).max(axis=(1, 3)).astype(np.float32)
    dbz = a * 0.5 - 32
    rate = (10 ** (dbz / 10) / 200) ** (1 / 1.6)
    out = np.ones(a.shape, np.uint8)
    # Under 20 dBZ the raw composite is mostly clutter and clear-air echo, not rain.
    wet = (dbz >= 20) & (rate >= 0.05)
    out[wet] = np.clip(np.round(2 + 25 * np.log2(rate[wet] / 0.05)), 2, 255).astype(np.uint8)
    return out

def main():
    out = sys.argv[1]; hours = float(sys.argv[sys.argv.index('--hours') + 1]) if '--hours' in sys.argv else 2.0
    os.makedirs(out, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)
    start = now - dt.timedelta(hours=hours)
    t = start.replace(minute=start.minute // 15 * 15, second=0, microsecond=0)
    names, shape = {}, None
    import time; t0 = time.time()
    while t <= now:
        name = t.strftime('us_%Y%m%dT%H%MZ.png'); p = os.path.join(out, name)
        # When IEM is slow, stop fetching after 4 minutes so the job doesn't block the next runs.
        if not os.path.exists(p) and time.time() - t0 < 240:
            img = frame(t)
            if img is not None: Image.fromarray(img, 'L').save(p, optimize=True)
        if os.path.exists(p):
            names[name] = int(t.timestamp())
            shape = shape or Image.open(p).size
        t += dt.timedelta(minutes=15)
    for f in os.listdir(out):
        if f.startswith('us_') and f.endswith('.png') and f not in names: os.remove(os.path.join(out, f))
    if shape is None: return
    w, h = shape
    step = CELL * K
    idx = {'region': 'us', 'bbox': [LON0, LAT1 - h * step, LON0 + w * step, LAT1], 'step': step,
           'encoding': 'v: 0 none, 1 dry, 2-255 rate = 0.05*2^((v-2)/25) mm/h',
           'attribution': 'Radar: NOAA NEXRAD via Iowa Environmental Mesonet and NOAA MRMS',
           'frames': [{'t': ts, 'f': n} for n, ts in sorted(names.items(), key=lambda x: x[1])]}
    json.dump(idx, open(os.path.join(out, 'us.json'), 'w'), separators=(',', ':'))
    print(len(idx['frames']), 'frames')

if __name__ == '__main__':
    main()
