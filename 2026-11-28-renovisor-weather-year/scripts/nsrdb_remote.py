"""Read one NSRDB Meteosat site's GHI for several years straight from the public S3 HDF5 files (HTTP range reads)."""
import sys, urllib.request, io, time
import h5py, numpy as np

class HttpFile(io.RawIOBase):
    BLOCK = 1 << 20
    def __init__(self, url):
        self.url, self.pos, self.cache = url, 0, {}
        req = urllib.request.Request(url, method="HEAD")
        self.size = int(urllib.request.urlopen(req, timeout=60).headers["Content-Length"])
    def readable(self): return True
    def seekable(self): return True
    def tell(self): return self.pos
    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else self.pos + off if whence == 1 else self.size + off
        return self.pos
    def _block(self, i):
        if i not in self.cache:
            a = i * self.BLOCK; b = min(self.size, a + self.BLOCK) - 1
            req = urllib.request.Request(self.url, headers={"Range": f"bytes={a}-{b}"})
            for k in range(5):
                try:
                    self.cache[i] = urllib.request.urlopen(req, timeout=120).read(); break
                except Exception:
                    time.sleep(2)
        return self.cache[i]
    def readinto(self, buf):
        n = min(len(buf), self.size - self.pos)
        out, p = bytearray(), self.pos
        while len(out) < n:
            i = p // self.BLOCK; blk = self._block(i); o = p - i * self.BLOCK
            take = blk[o:o + n - len(out)]; out += take; p += len(take)
        buf[:n] = out; self.pos += n
        return n

gid = int(sys.argv[1])
for year in sys.argv[2:]:
    url = f"https://nrel-pds-nsrdb.s3.amazonaws.com/meteosat/meteosat_irradiance_{year}.h5"
    t0 = time.time()
    with h5py.File(HttpFile(url), "r") as f:
        if year == sys.argv[2]:
            print("datasets", list(f.keys())[:20])
            print("ghi", f["ghi"].shape, f["ghi"].chunks, dict(f["ghi"].attrs))
            meta = f["meta"][gid]; print("meta of site", meta)
        g = f["ghi"][:, gid].astype(float) / float(f["ghi"].attrs.get("psm_scale_factor", 1))
        ti = f["time_index"][:2]
    dt_h = 8760 / len(g) if len(g) < 40000 else 0.25
    print(year, "rows", len(g), "first times", ti, "GHI kWh/m2a", round(g.sum() * 0.25 / 1000, 1), f"{time.time()-t0:.0f}s", flush=True)
