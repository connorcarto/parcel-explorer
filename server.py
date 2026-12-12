#!/usr/bin/env python3
"""Parcel Explorer — local server.

Serves the web app from ./web and exposes a small JSON API that looks up the
parcel under a point, normalizes the county/state assessor record, and proxies
photo providers. Standard library only; no installs needed.

    python3 server.py            # http://localhost:8000
"""
import base64
import hashlib
import hmac
import json
import math
import mimetypes
import os
import re
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from html.parser import HTMLParser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from scoring import score_parcel

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
SOURCES_FILE = ROOT / "sources.json"
UA = "parcel-explorer/0.1 (local development)"


def load_env():
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env()
GOOGLE_KEY = os.environ.get("GOOGLE_MAPS_API_KEY", "")
REGRID_KEY = os.environ.get("REGRID_API_KEY", "")
ANTHROPIC_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
VISION_MODEL = os.environ.get("VISION_MODEL", "claude-opus-5-5")
PORT = int(os.environ.get("PORT", "8000"))
HOST = os.environ.get("HOST", "127.0.0.1")                       # 0.0.0.0 inside a container or on a server
BASE_PATH = "/" + os.environ.get("BASE_PATH", "").strip("/")      # "/parcels" when hosted under a path; "/" otherwise
if BASE_PATH == "/":
    BASE_PATH = ""
SITE_PASSWORD = os.environ.get("SITE_PASSWORD", "")               # optional HTTP basic auth for a public deployment
SITE_USER = os.environ.get("SITE_USER", "parcels")
RATE_LIMIT = int(os.environ.get("RATE_LIMIT", "30"))              # expensive calls per IP per 10 minutes (0 = off)
BYPASS_PASSWORD = os.environ.get("BYPASS_PASSWORD", "")           # optional: lifts the rate limit for a browser that enters it
KEEP_WARM_URL = os.environ.get("KEEP_WARM_URL", "")               # optional: a public URL of this server to request every 10 min
                                                                  # (keeps a free Render instance from idling out)


# ----------------------------------------------------------------------------
# TLS setup. python.org builds of Python ship without root certificates, so we
# look for certifi, then fall back to exporting the macOS system roots.
# ----------------------------------------------------------------------------
def make_ssl_context():
    ctx = ssl.create_default_context()
    if ctx.cert_store_stats().get("x509_ca", 0) > 0:
        return ctx
    try:
        import certifi  # type: ignore
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        pass
    if sys.platform == "darwin":
        pem = Path(tempfile.gettempdir()) / "parcel-explorer-roots.pem"
        if not pem.exists() or pem.stat().st_size == 0:
            subprocess.run(["security", "export", "-t", "certs", "-f", "pemseq",
                            "-k", "/System/Library/Keychains/SystemRootCertificates.keychain",
                            "-o", str(pem)], check=False, capture_output=True)
        if pem.exists() and pem.stat().st_size > 0:
            return ssl.create_default_context(cafile=str(pem))
    print("WARNING: no trusted root certificates found; HTTPS requests will fail. "
          "Run `pip3 install certifi` or Python's 'Install Certificates.command'.", file=sys.stderr)
    return ctx


SSL_CONTEXT = make_ssl_context()
urllib.request.install_opener(urllib.request.build_opener(urllib.request.HTTPSHandler(context=SSL_CONTEXT)))


# ----------------------------------------------------------------------------
# HTTP helpers
# ----------------------------------------------------------------------------
def http_get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(), r.headers.get("Content-Type", "application/octet-stream")


def get_json(url, timeout=25):
    body, _ = http_get(url, timeout)
    return json.loads(body.decode("utf-8", "replace"))


# ----------------------------------------------------------------------------
# Source registry (sources.json)
# ----------------------------------------------------------------------------
_sources_cache = {"mtime": None, "data": []}


def sources():
    try:
        mtime = SOURCES_FILE.stat().st_mtime
    except FileNotFoundError:
        return []
    if _sources_cache["mtime"] != mtime:
        _sources_cache["data"] = json.loads(SOURCES_FILE.read_text())
        _sources_cache["mtime"] = mtime
    return [s for s in _sources_cache["data"] if s.get("enabled", True)]


def covers(src, lat, lng):
    w, s, e, n = src["bbox"]
    return w <= lng <= e and s <= lat <= n


def public_source(src):
    return {
        "id": src["id"],
        "name": src["name"],
        "type": src.get("type", "arcgis"),
        "bbox": src["bbox"],
        "attribution": src.get("attribution", ""),
        "homepage": src.get("homepage"),
        "apnField": apn_field(src),
        "detailsIdField": (src.get("details") or {}).get("idField"),
    }


# ----------------------------------------------------------------------------
# Record normalization
# ----------------------------------------------------------------------------
def empty(v):
    return v is None or (isinstance(v, str) and v.strip() == "")


def pick(attrs, spec):
    """spec: field name, list of fallbacks, or {"join": [fields], "sep": " "}."""
    if spec is None:
        return None
    if isinstance(spec, str):
        v = attrs.get(spec)
        return None if empty(v) else v
    if isinstance(spec, list):
        for f in spec:
            v = pick(attrs, f)
            if not empty(v):
                return v
        return None
    if isinstance(spec, dict) and "sum" in spec:
        total, any_ = 0.0, False
        for f in spec["sum"]:
            v = pick(attrs, f)
            try:
                total += float(str(v).replace(",", "").replace("$", ""))
                any_ = True
            except (TypeError, ValueError):
                pass
        return total if any_ else None
    if isinstance(spec, dict) and "join" in spec:
        parts = []
        for f in spec["join"]:
            v = pick(attrs, f)
            if not empty(v):
                parts.append(str(v).strip())
        return spec.get("sep", " ").join(parts) or None
    return None


def fill_template(tpl, attrs):
    """Replace {FIELD} with the URL-encoded attribute; None if any field is empty."""
    keys = re.findall(r"\{(\w+)\}", tpl)
    if any(empty(attrs.get(k)) for k in keys):
        return None
    return re.sub(r"\{(\w+)\}", lambda m: urllib.parse.quote(str(attrs[m.group(1)]), safe=""), tpl)


def ring_is_clockwise(ring):
    area = 0.0
    for i in range(len(ring) - 1):
        x1, y1 = ring[i][0], ring[i][1]
        x2, y2 = ring[i + 1][0], ring[i + 1][1]
        area += (x2 - x1) * (y2 + y1)
    return area > 0


def esri_to_geojson(geom):
    """Esri JSON geometry -> GeoJSON. Clockwise rings are exteriors, others holes."""
    if not geom:
        return None
    if "rings" in geom:
        polygons = []
        for ring in geom["rings"]:
            if len(ring) < 4:
                continue
            if ring_is_clockwise(ring) or not polygons:
                polygons.append([ring])
            else:
                polygons[-1].append(ring)
        if not polygons:
            return None
        if len(polygons) == 1:
            return {"type": "Polygon", "coordinates": polygons[0]}
        return {"type": "MultiPolygon", "coordinates": polygons}
    if "x" in geom and "y" in geom:
        return {"type": "Point", "coordinates": [geom["x"], geom["y"]]}
    return None


def build_record(src, attrs, geometry, aliases=None):
    if src.get("supplement"):
        attrs = apply_supplement(src, dict(attrs))
    fields = src.get("fields") or {}
    summary = {k: pick(attrs, spec) for k, spec in fields.items()}
    summary = {k: v for k, v in summary.items() if not empty(v)}

    links = []
    if src.get("recordUrl"):
        u = fill_template(src["recordUrl"], attrs)
        if u:
            links.append({"label": src.get("recordLabel", "Official property record"), "url": u})
    for link in src.get("links", []):
        u = fill_template(link["url"], attrs)
        if u:
            links.append({"label": link["label"], "url": u})
    for f in src.get("linkFields", []):  # sources that ship a ready-made link attribute
        v = attrs.get(f)
        if isinstance(v, str) and v.startswith("http"):
            links.append({"label": "Official property record", "url": v})

    photos = []
    for p in src.get("photos", []):
        u = fill_template(p["url"], attrs)
        if u:
            photos.append({"label": p.get("label", "County photo"), "url": u})

    return {
        "source": {
            "id": src["id"],
            "name": src["name"],
            "attribution": src.get("attribution", ""),
            "homepage": src.get("homepage"),
            "detailsIdField": (src.get("details") or {}).get("idField"),
        },
        "summary": summary,
        "attributes": attrs,
        "aliases": aliases or {},
        "geometry": geometry,
        "links": links,
        "photos": photos,
    }


# ----------------------------------------------------------------------------
# Local supplements: a county's bulk export (CSVs, usually inside a ZIP) joined
# onto the GIS record. Configured per source under "supplement":
#   {"file": "data/warren/DownloadData.zip", "key": "MACCT", "tables": [ ... ]}
# Each table: name (CSV inside the zip), fileKey (its join column), recordKey
# (the attribute to match; defaults to the supplement key, and may be a column
# an earlier table merged in), prefix for the merged columns, columns to keep,
# latestBy (one-to-many: keep the newest row), or all (keep every row, plus an
# optional "join" to a second table and a "table" spec that turns the rows
# into a titled table for the panel and the scorer). The parsed indexes are
# pickled next to the zip so later starts are fast.
# ----------------------------------------------------------------------------
import csv
import io
import sqlite3
import zipfile
import zlib

_SUPPLEMENTS = {}
_SUPPLEMENT_LOCK = threading.Lock()
_NUMERIC_COL = re.compile(r"(value|charge|paid|balance|consideration|acreage|bedrooms|baths\w*|area|floors|units\w*|percent\w*)$", re.I)
_NUMERIC_VAL = re.compile(r"^-?(\d{1,3}(,\d{3})*|\d*)(\.\d+)?$")


def _coerce(col, v):
    """'1178710' -> 1178710, '.00' -> 0.0 for value-like columns; ids, codes and dates stay text."""
    if isinstance(v, str) and v and _NUMERIC_COL.search(col) and _NUMERIC_VAL.match(v) and v not in ("-", "."):
        n = float(v.replace(",", ""))
        return int(n) if n.is_integer() and "." not in v else n
    return v


def _norm_key(v, mode="digits"):
    s = "" if v is None else str(v).strip()
    if mode == "digits":
        return re.sub(r"\D", "", s)
    return s.upper()


def _csv_rows(zf, name):
    member = next((m for m in zf.namelist() if m.lower().endswith(name.lower())), None)
    if not member:
        raise FileNotFoundError(f"{name} not in archive: {zf.namelist()[:20]}")
    with zf.open(member) as f:
        text = io.TextIOWrapper(f, encoding="utf-8-sig", errors="replace", newline="")
        reader = csv.reader(text)
        headers = [h.strip() for h in next(reader)]
        for row in reader:
            yield headers, row


def _sort_key(v):
    """Dates in the common formats sort chronologically; everything else as text."""
    v = str(v or "")
    m = re.match(r"\s*(\d{1,2})/(\d{1,2})/(\d{4})", v)
    if m:
        return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    return v


def _build_supplement(path, cfg):
    zf = zipfile.ZipFile(path)
    tables = []
    for t in cfg.get("tables", []):
        keep = t.get("columns")
        mode = t.get("normalize", "digits")
        joined = None
        if t.get("join"):
            j = t["join"]
            jkeep = j.get("columns")
            joined = {}
            for headers, row in _csv_rows(zf, j["name"]):
                if len(row) < len(headers):
                    continue
                rec = dict(zip(headers, row))
                joined[rec[j["on"]]] = {k: _coerce(k, rec[k].strip()) for k in (jkeep or headers) if k in rec}
        index, out_headers = {}, None
        latest = t.get("latestBy")
        for headers, row in _csv_rows(zf, t["name"]):
            if len(row) < len(headers):
                continue
            rec = dict(zip(headers, row))
            k = _norm_key(rec.get(t["fileKey"]), mode)
            if not k:
                continue
            slim = {c: _coerce(c, rec[c].strip()) for c in (keep or headers) if c in rec and c != t["fileKey"]}
            if joined is not None:
                slim.update(joined.get(rec.get(t["join"]["on"]), {}))
            if t.get("all"):
                index.setdefault(k, []).append(slim)
            elif latest:
                cur = index.get(k)
                if cur is None or _sort_key(slim.get(latest)) > _sort_key(cur.get(latest)):
                    index[k] = slim
            else:
                index.setdefault(k, slim)
        if t.get("all") and t.get("dedupeBy"):
            dkeys = t["dedupeBy"] if isinstance(t["dedupeBy"], list) else [t["dedupeBy"]]
            for k, rows in index.items():
                seen, uniq = set(), []
                for r in rows:
                    d = tuple(r.get(x) for x in dkeys)
                    if d in seen:
                        continue
                    seen.add(d)
                    uniq.append(r)
                index[k] = uniq
        tables.append({"cfg": t, "index": index, "mode": mode})
        sys.stderr.write(f"  supplement table {t['name']}: {len(index)} keys\n")
    return tables


def _supplement_db_path(cfg):
    return (ROOT / cfg["file"]).with_suffix(".sqlite")


def _build_supplement_db(path, cfg, db_path):
    """Parse the archive once into a SQLite file: one table per configured
    table, rows stored as zlib-compressed JSON keyed by the join column. Lookups
    then cost a few microseconds and almost no memory, which is what lets the
    Warren export run on a 512 MB host."""
    t0 = time.time()
    sys.stderr.write(f"building {db_path.name} from {path.name} (first use; a minute or so)\n")
    tmp = db_path.with_suffix(".sqlite.tmp")
    if tmp.exists():
        tmp.unlink()
    con = sqlite3.connect(tmp)
    con.execute("PRAGMA journal_mode=OFF")
    con.execute("PRAGMA synchronous=OFF")
    tables = _build_supplement(path, cfg)
    columns = []
    for i, t in enumerate(tables):
        name = f"t{i}"
        con.execute(f"CREATE TABLE {name} (k TEXT NOT NULL, v BLOB NOT NULL)")
        # Rows are stored as arrays under one column list per table (keys are not repeated
        # per row), and the join id is dropped now that the join has happened.
        join_on = (t["cfg"].get("join") or {}).get("on")
        cols, seen = [], set()
        for hit in t["index"].values():
            for r in (hit if isinstance(hit, list) else [hit]):
                for c in r:
                    if c not in seen and c != join_on:
                        seen.add(c)
                        cols.append(c)
        columns.append(cols)
        pack = lambda r: [r.get(c) for c in cols]
        rows = []
        for k, hit in t["index"].items():
            packed = [pack(r) for r in hit] if isinstance(hit, list) else pack(hit)
            rows.append((k, zlib.compress(json.dumps(packed, separators=(",", ":")).encode(), 9)))
            if len(rows) >= 5000:
                con.executemany(f"INSERT INTO {name} VALUES (?, ?)", rows)
                rows = []
        if rows:
            con.executemany(f"INSERT INTO {name} VALUES (?, ?)", rows)
        con.execute(f"CREATE INDEX {name}_k ON {name}(k)")
        t["index"] = None  # free the memory as we go
    con.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
    con.executemany("INSERT INTO meta VALUES (?, ?)", [
        ("stamp", "v2:" + json.dumps(cfg["tables"], sort_keys=True)), ("built", time.strftime("%Y-%m-%d")),
        ("source_mtime", str(path.stat().st_mtime)), ("tables", json.dumps([t["cfg"] for t in tables])),
        ("modes", json.dumps([t["mode"] for t in tables])), ("columns", json.dumps(columns))])
    con.commit()
    con.execute("VACUUM")
    con.close()
    tmp.replace(db_path)
    sys.stderr.write(f"{db_path.name} ready in {time.time() - t0:.0f}s ({db_path.stat().st_size / 1e6:.0f} MB)\n")


class _SupplementDB:
    """Read side: a connection per thread, rows decoded on demand."""

    def __init__(self, db_path):
        self.path = str(db_path)
        self.local = threading.local()
        con = self._con()
        meta = dict(con.execute("SELECT k, v FROM meta"))
        self.stamp = meta.get("stamp")
        self.loaded = meta.get("built", "")
        self.source_mtime = meta.get("source_mtime")
        cfgs, modes = json.loads(meta.get("tables", "[]")), json.loads(meta.get("modes", "[]"))
        columns = json.loads(meta.get("columns", "[]"))
        self.tables = [{"cfg": c, "mode": m, "name": f"t{i}", "cols": columns[i] if i < len(columns) else None, "db": self}
                       for i, (c, m) in enumerate(zip(cfgs, modes))]

    def _con(self):
        con = getattr(self.local, "con", None)
        if con is None:
            con = sqlite3.connect(self.path, check_same_thread=False)
            con.execute("PRAGMA query_only=1")
            self.local.con = con
        return con

    def get(self, table, key):
        row = self._con().execute(f"SELECT v FROM {table['name']} WHERE k = ? LIMIT 1", (key,)).fetchone()
        if not row:
            return None
        data = json.loads(zlib.decompress(row[0]))
        cols = table.get("cols")
        if cols is None:          # a database built before rows were packed
            return data
        unpack = lambda vals: {c: v for c, v in zip(cols, vals) if v is not None}
        return [unpack(v) for v in data] if table["cfg"].get("all") else unpack(data)

    def count(self, table):
        return self._con().execute(f"SELECT COUNT(*) FROM {table['name']}").fetchone()[0]


def load_supplement(src):
    cfg = src.get("supplement")
    if not cfg:
        return None
    path = ROOT / cfg["file"]
    db_path = _supplement_db_path(cfg)
    have_zip, have_db = path.exists(), db_path.exists()
    if not have_zip and not have_db:
        return None
    stamp = "v2:" + json.dumps(cfg["tables"], sort_keys=True)
    with _SUPPLEMENT_LOCK:
        hit = _SUPPLEMENTS.get(src["id"])
        if hit and hit.path == str(db_path) and hit.stamp == stamp and (not have_zip or hit.source_mtime == str(path.stat().st_mtime)):
            return hit
        if have_db:
            try:
                db = _SupplementDB(db_path)
                stale = db.stamp != stamp or (have_zip and db.source_mtime != str(path.stat().st_mtime))
            except Exception:
                db, stale = None, True
            if db and not stale:
                _SUPPLEMENTS[src["id"]] = db
                return db
            if not have_zip:          # a prebuilt database shipped without its archive: use it as is
                if db:
                    _SUPPLEMENTS[src["id"]] = db
                return db
        _build_supplement_db(path, cfg, db_path)
        db = _SupplementDB(db_path)
        _SUPPLEMENTS[src["id"]] = db
        return db


def _format_cell(v, kind):
    if kind == "money":
        try:
            return "${:,.0f}".format(float(v))
        except (TypeError, ValueError):
            return v
    if kind == "date":
        m = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(v))
        return f"{int(m.group(2))}/{int(m.group(3))}/{m.group(1)}" if m else v
    if kind == "flag":
        return None  # handled by caller (label when true)
    if kind == "year":
        return "" if str(v) in ("0", "") else v
    return v


def _rows_to_table(rows, spec):
    cols = spec["columns"]  # [[column, label, kind?], ...]
    if spec.get("sortBy"):
        rows = sorted(rows, key=lambda r: _sort_key(r.get(spec["sortBy"])), reverse=spec.get("desc", True))
    headers = [c[1] for c in cols]
    out = []
    for r in rows:
        line = []
        for c in cols:
            col, label, kind = c[0], c[1], (c[2] if len(c) > 2 else None)
            v = r.get(col, "")
            if kind == "flag":
                line.append(label.lower() if str(v).lower() in ("true", "1", "y", "yes") else "")
            else:
                line.append(str(_format_cell(v, kind)))
        out.append(line)
    return {"title": spec.get("title", ""), "headers": headers, "rows": out}


def apply_supplement(src, attrs):
    """Merge the supplement's columns for this parcel into attrs (in place)."""
    sup = load_supplement(src)
    if not sup:
        return attrs
    cfg = src["supplement"]
    for t in sup.tables:
        tc = t["cfg"]
        k = _norm_key(attrs.get(tc.get("recordKey", cfg["key"])), t["mode"])
        hit = sup.get(t, k) if k else None
        if hit is None:
            continue
        prefix = tc.get("prefix", "")
        if tc.get("all"):
            rows = hit
            if tc.get("table"):
                attrs[prefix + "table"] = _rows_to_table(rows, tc["table"])
            newest = tc.get("table", {}).get("sortBy")
            if newest and rows:
                top = max(rows, key=lambda r: _sort_key(r.get(newest)))
                for h, v in top.items():
                    attrs[prefix + h] = v
            attrs[prefix + "count"] = len(rows)
            continue
        for h, v in hit.items():
            attrs[prefix + h] = v
    attrs["_supplement"] = cfg.get("label", f"{cfg['file']} (built {sup.loaded})")
    return attrs


def supplement_sections(attrs):
    """Titled tables the supplement produced, in the shape fetch_details uses."""
    out = []
    for k, v in (attrs or {}).items():
        if isinstance(v, dict) and "rows" in v and "headers" in v:
            out.append({"title": v.get("title") or k, "url": None,
                        "tables": [{"title": "", "rows": [v["headers"]] + v["rows"], "header": True}]})
    return out


# ----------------------------------------------------------------------------
# Adapters
# ----------------------------------------------------------------------------
def arcgis_query(src, params):
    base = src["url"].rstrip("/")
    params = dict(params, outFields="*", returnGeometry="true", outSR="4326", f="json")
    url = base + "/query?" + urllib.parse.urlencode(params)
    data = get_json(url, timeout=src.get("timeout", 30))
    if "error" in data:
        err = data["error"]
        raise RuntimeError(f"{err.get('message', 'ArcGIS error')} ({err.get('code')})")
    date_fields = {f["name"] for f in data.get("fields", []) if f.get("type") == "esriFieldTypeDate"}
    aliases = data.get("fieldAliases") or {f["name"]: f.get("alias", f["name"]) for f in data.get("fields", [])}
    records = []
    for feat in data.get("features") or []:
        attrs = dict(feat.get("attributes") or {})
        for k in date_fields:
            v = attrs.get(k)
            if isinstance(v, (int, float)):
                attrs[k] = time.strftime("%Y-%m-%d", time.gmtime(v / 1000))
        records.append(build_record(src, attrs, esri_to_geojson(feat.get("geometry")), aliases))
    return records


def arcgis_at_point(src, lat, lng):
    recs = arcgis_query(src, {
        "geometry": f"{lng},{lat}",
        "geometryType": "esriGeometryPoint",
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
    })
    return recs[0] if recs else None


def apn_field(src):
    """The attribute holding the parcel number: a string, or the first string in a fallback list."""
    spec = (src.get("fields") or {}).get("apn")
    if isinstance(spec, list):
        spec = next((f for f in spec if isinstance(f, str)), None)
    return spec if isinstance(spec, str) else None


def arcgis_by_apn(src, apn, limit=10):
    field = apn_field(src)
    if not field:
        raise RuntimeError("This source has no parcel-number field configured")
    safe = apn.replace("'", "''")
    return arcgis_query(src, {"where": f"{field} = '{safe}'", "resultRecordCount": str(limit)})


REGRID_SOURCE = {
    "id": "regrid",
    "name": "Regrid (nationwide)",
    "attribution": "Regrid parcel data; underlying records from each county assessor",
    "homepage": "https://regrid.com",
    "fields": {
        "apn": "parcelnumb",
        "address": {"join": ["address", "scity", "state2", "szip"], "sep": ", "},
        "owner": "owner",
        "mailing": {"join": ["mailadd", "mail_city", "mail_state2", "mail_zip"], "sep": ", "},
        "landUse": ["usedesc", "zoning_description", "usecode"],
        "acres": ["gisacre", "ll_gisacre", "deeded_acres"],
        "yearBuilt": "yearbuilt",
        "sqft": ["ll_bldg_footprint_sqft", "sqft"],
        "landValue": "landval",
        "improvementValue": "improvval",
        "totalValue": "parval",
        "saleDate": "saledate",
        "salePrice": "saleprice",
        "legal": "legaldesc",
        "county": "county",
    },
}


def regrid_at_point(lat, lng):
    url = "https://app.regrid.com/api/v2/parcels/point?" + urllib.parse.urlencode({
        "lat": lat, "lon": lng, "token": REGRID_KEY, "return_geometry": "true",
    })
    data = get_json(url)
    coll = data.get("parcels") if isinstance(data.get("parcels"), dict) else data
    feats = (coll or {}).get("features") or []
    if not feats:
        return None
    feat = feats[0]
    props = feat.get("properties") or {}
    attrs = dict(props.get("fields") or props)
    rec = build_record(REGRID_SOURCE, attrs, feat.get("geometry"))
    if props.get("path"):
        rec["links"].append({"label": "View on Regrid", "url": "https://app.regrid.com" + props["path"]})
    return rec


def find_parcel(lat, lng):
    tried = []
    candidates = sorted((s for s in sources() if covers(s, lat, lng)), key=lambda s: s.get("priority", 50))
    for src in candidates:
        try:
            rec = arcgis_at_point(src, lat, lng)
        except Exception as exc:  # upstream problems are per-source; keep trying the others
            tried.append({"source": src["id"], "result": f"error: {exc}"})
            continue
        tried.append({"source": src["id"], "result": "hit" if rec else "no parcel at point"})
        if rec:
            return rec, tried
    if REGRID_KEY:
        try:
            rec = regrid_at_point(lat, lng)
            tried.append({"source": "regrid", "result": "hit" if rec else "no parcel at point"})
            if rec:
                return rec, tried
        except Exception as exc:
            tried.append({"source": "regrid", "result": f"error: {exc}"})
    return None, tried


# ----------------------------------------------------------------------------
# Auditor-site details: photos, sale/owner history, tax tables and anything
# else the county publishes only on its own property pages. Configured per
# source under "details": a URL template with {id} and {tab}, a list of tabs,
# and a regex for photo URLs. Pages are parsed generically into tables.
# ----------------------------------------------------------------------------
class _TableParser(HTMLParser):
    """Pulls every <table> out of a page as rows of cell text, with the nearest
    preceding heading/caption as its title, plus every <img src>."""

    def __init__(self):
        super().__init__()
        self.tables, self.images = [], []
        self._table = self._row = self._cell = None
        self._heading_tag = None
        self._heading_text = ""
        self._last_heading = ""
        self._in_caption = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "img":
            self.images.append(a.get("src", ""))
        elif tag == "table":
            self._table = {"title": self._last_heading, "caption": "", "rows": [], "header": False}
            self._last_heading = ""
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = {"tag": tag, "text": ""}
        elif tag == "caption" and self._table is not None:
            self._in_caption = True
        elif tag == "br" and self._cell is not None:
            self._cell["text"] += " "
        elif tag in ("h1", "h2", "h3", "h4", "h5", "legend", "strong", "b") and self._cell is None:
            self._heading_tag, self._heading_text = tag, ""

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(self._cell)
            self._cell = None
        elif tag == "tr" and self._row is not None and self._table is not None:
            if self._row:
                self._table["rows"].append(self._row)
            self._row = None
        elif tag == "table" and self._table is not None:
            self.tables.append(self._table)
            self._table = None
        elif tag == "caption":
            self._in_caption = False
        if tag == self._heading_tag and self._cell is None:
            text = re.sub(r"\s+", " ", self._heading_text).strip()
            if text and len(text) < 90:
                self._last_heading = text
            self._heading_tag = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell["text"] += data
        if self._in_caption and self._table is not None:
            self._table["caption"] += data
        if self._heading_tag is not None and self._cell is None:
            self._heading_text += data


def extract_tables(html):
    p = _TableParser()
    p.feed(html)
    out, pending_title = [], ""
    for t in p.tables:
        rows = [[re.sub(r"\s+", " ", c["text"]).strip() for c in r] for r in t["rows"]]
        rows = [r for r in rows if any(r)]
        if not rows:
            continue
        cells = [c for r in rows for c in r]
        # iasWorld-style pages: a one-cell table is the title of the table that follows.
        if len(rows) == 1 and len(rows[0]) == 1:
            pending_title = rows[0][0]
            continue
        if any("Powered by iasWorld" in c or c == "[X]" or "currently unavailable due to maintenance" in c for c in cells):
            continue
        if rows[0][:1] == ["Reports"] or rows[0][0].startswith("PARID:") or max(len(r) for r in rows) < 2:
            continue
        title = re.sub(r"\s+", " ", t["caption"]).strip() or pending_title or t["title"]
        pending_title = ""
        header = all(c["tag"] == "th" for c in t["rows"][0]) and len(rows) > 1
        out.append({"title": title, "rows": rows, "header": header})
    return out, p.images


_DETAILS_CACHE = {}
_DETAILS_TTL = 600
_RATE_HITS = {}
_RATE_LOCK = threading.Lock()
_UNLOCK_TRIES = {}                 # per-IP wrong-password attempts, so the unlock route can't be brute-forced
UNLOCK_COOKIE = "pe_unlock"


def unlock_token():
    """The cookie value that marks a browser as exempt from the rate limit: an HMAC
    keyed on the password, so changing the password signs every browser out."""
    return hmac.new(BYPASS_PASSWORD.encode("utf-8"), b"parcel-explorer unlock", hashlib.sha256).hexdigest()


def iasworld_photos(opener, api, ident, timeout):
    """iasWorld Public Access photo viewer: the viewer page embeds a token, a
    documents API lists the parcel's photos, and each photo is served by id."""
    headers = {"User-Agent": "Mozilla/5.0 " + UA}
    viewer = api["viewer"].replace("{id}", urllib.parse.quote(str(ident), safe=""))
    with opener.open(urllib.request.Request(viewer, headers=headers), timeout=timeout) as r:
        html = r.read().decode("utf-8", "replace")
    m = re.search(r"var token = '([^']+)'", html)
    if not m:
        raise RuntimeError("no photo token on the viewer page")
    token = urllib.parse.quote(m.group(1), safe="")
    jur = api.get("jur")
    if jur is None:
        jm = re.search(r"id=['\"]hdXJur['\"][^>]*value=['\"]([^'\"]*)", html)
        jur = jm.group(1) if jm else "000"
    b64 = urllib.parse.quote(base64.b64encode(str(ident).encode()).decode(), safe="")
    listing = urllib.parse.urljoin(viewer, f"../api/documents/{api.get('docType', 'iasParcelPhotos')}/{jur}/{b64}?token={token}")
    with opener.open(urllib.request.Request(listing, headers=dict(headers, Accept="application/json")), timeout=timeout) as r:
        docs = json.loads(r.read().decode("utf-8", "replace"))
    photos = []
    for d in docs if isinstance(docs, list) else []:
        if d.get("Id"):
            photos.append({"label": api.get("label", "Auditor photo"),
                           "url": urllib.parse.urljoin(viewer, f"../api/document/{d['Id']}/standard?token={token}")})
    return photos


class Progress:
    """Step counter that reports to a stream (or to nobody). Thread-safe, since
    the parallel fetches report from worker threads."""

    def __init__(self, emit=None, total=0):
        self.emit, self.total, self.done = emit, total, 0
        self.lock = threading.Lock()

    def _send(self, label):
        if self.emit:
            self.emit({"progress": {"step": label, "done": min(self.done, self.total), "total": self.total}})

    def start(self, label, total=None):
        with self.lock:
            if total is not None:
                self.total = total
            self._send(label)

    def step(self, label, advance=1):
        with self.lock:
            self.done += advance
            self._send(label)


def fetch_details(src, ident, progress=None):
    cfg = src.get("details")
    if not cfg:
        raise ValueError("This source has no auditor-site details configured")
    progress = progress or Progress()
    key = (src["id"], ident)
    hit = _DETAILS_CACHE.get(key)
    if hit and time.time() - hit[0] < _DETAILS_TTL:
        progress.start("Using the auditor pages fetched a moment ago", total=1)
        progress.step("Ready")
        return hit[1]
    # iasWorld sites hand out a session cookie on the first page; keep it for the rest.
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(),
                                         urllib.request.HTTPSHandler(context=SSL_CONTEXT))
    photo_rules = [(re.compile(r["pattern"], re.I), r.get("label", "Auditor photo")) for r in cfg.get("photos", [])]
    timeout = cfg.get("timeout", 30)

    def fetch(tab):
        url = cfg["url"].replace("{id}", urllib.parse.quote(str(ident), safe="")).replace("{tab}", tab["path"])
        try:
            with opener.open(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 " + UA}), timeout=timeout) as r:
                out = tab, url, r.read().decode("utf-8", "replace"), None
        except Exception as exc:
            out = tab, url, "", str(exc)
        progress.step(f"Fetched {tab['label']}" if not out[3] else f"{tab['label']}: {out[3][:60]}")
        return out

    tabs = cfg.get("tabs", [])
    progress.start(f"Opening {tabs[0]['label']} on the auditor's site" if tabs else "Contacting the auditor's site",
                   total=len(tabs) + (1 if cfg.get("photoApi") else 0) + 1)
    results = [fetch(tabs[0])] if tabs else []          # first one alone, to establish any session
    with ThreadPoolExecutor(max_workers=4) as pool:
        results += list(pool.map(fetch, tabs[1:]))
    progress.start("Reading the tables")

    sections, photos, seen = [], [], set()
    for tab, url, html, err in results:
        if err:
            sections.append({"title": tab["label"], "url": url, "tables": [], "error": err})
            continue
        tables, _images = extract_tables(html)
        if not tables and "currently unavailable due to maintenance" in html:
            sections.append({"title": tab["label"], "url": url, "tables": [],
                             "error": "the auditor's site says it is unavailable for maintenance"})
            continue
        for rx, label in photo_rules:
            for m in rx.findall(html):
                absolute = urllib.parse.urljoin(url, m.replace("&amp;", "&"))
                if absolute not in seen:
                    seen.add(absolute)
                    photos.append({"label": label, "url": absolute})
        if not tab.get("photosOnly"):
            sections.append({"title": tab["label"], "url": url, "tables": tables})
    if cfg.get("photoApi"):
        progress.start("Looking up the photo gallery")
        try:
            photos += iasworld_photos(opener, cfg["photoApi"], ident, timeout)
            progress.step(f"Found {len(photos)} photo{'s' if len(photos) != 1 else ''}")
        except Exception as exc:
            sections.append({"title": "Photos", "url": cfg["photoApi"]["viewer"].replace("{id}", str(ident)),
                             "tables": [], "error": f"photo lookup failed: {exc}"})
            progress.step("Photo gallery unavailable")
    data = {"sections": sections, "photos": photos, "fetched": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    _DETAILS_CACHE[key] = (time.time(), data)
    progress.step(f"Done: {len(sections)} section{'s' if len(sections) != 1 else ''}, {len(photos)} photo{'s' if len(photos) != 1 else ''}")
    return data


def details_photo_allowed(src, url):
    cfg = src.get("details") or {}
    allowed = {urllib.parse.urlsplit(cfg.get("url", "")).netloc, *cfg.get("photoHosts", [])}
    return urllib.parse.urlsplit(url).netloc in allowed - {""}


# ----------------------------------------------------------------------------
# Owner logos. For owner names that look like organizations (companies,
# governments, schools, churches...) look the name up on Wikidata, which needs
# no key, and use its logo, seal or flag; fall back to the favicon of the
# organization's official website. Names that look like people are never
# looked up. Results, including misses, are cached on disk.
# ----------------------------------------------------------------------------
ORG_WORDS = {
    "llc", "inc", "corp", "corporation", "co", "company", "ltd", "lp", "llp", "pllc", "plc", "partners",
    "partnership", "properties", "property", "holdings", "group", "enterprises", "investments", "capital",
    "realty", "development", "developers", "homes", "management", "associates", "association", "assn",
    "bank", "bancorp", "credit", "union", "church", "ministries", "diocese", "parish", "temple", "synagogue",
    "mosque", "university", "college", "school", "schools", "academy", "hospital", "health", "healthcare",
    "medical", "clinic", "foundation", "institute", "society", "club", "cemetery", "authority", "district",
    "board", "commission", "commissioners", "county", "city", "village", "township", "state", "commonwealth",
    "department", "dept", "agency", "bureau", "usa", "railroad", "railway", "transportation", "energy",
    "electric", "power", "gas", "telephone", "communications", "utilities", "water", "sewer", "library",
    "museum", "park", "parks", "metro", "transit", "housing", "apartments", "rentals", "storage", "center",
    "centre", "plaza", "mall", "stores", "market", "restaurant", "hotel", "motel", "inn", "trust",
    "archbishop", "archdiocese", "bishop", "cathedral", "chapel", "congregation", "lodge", "fraternity", "sorority",
    "airport", "port", "railroad", "amtrak", "postal", "service", "federal", "national", "america", "american",
}
PERSONAL_TRUST = re.compile(r"\b(living|family|revocable|irrevocable|inter vivos|marital|survivor'?s?|testamentary)\b|\btr(ustee)?s?\b", re.I)
ORG_PHRASES = ("city of", "state of", "county of", "board of", "united states", "commonwealth of", "village of", "township of")
NAME_STOP = {"of", "the", "and", "&", "for", "a", "an", "de", "in", "at"}
NAME_SUFFIXES = {"llc", "l.l.c", "inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited", "lp",
                 "l.p", "llp", "pllc", "plc", "trustee", "trustees", "ttee", "tr", "trs", "etal", "et", "al", "the"}
ABBREV = {"univ": "university", "assn": "association", "dept": "department", "natl": "national", "intl": "international",
          "mfg": "manufacturing", "dev": "development", "bd": "board", "twp": "township", "dist": "district",
          "hosp": "hospital", "comm": "commissioners", "cnty": "county", "sch": "school", "ctr": "center", "svc": "service",
          "auth": "authority", "hsg": "housing", "metro": "metropolitan", "cmty": "community", "mgmt": "management",
          "ed": "education", "educ": "education", "bldg": "building", "amer": "american", "assoc": "association"}
INVERTED_GOV = ("city of", "state of", "county of", "village of", "township of", "commonwealth of", "board of", "bd of")
CACHE_VERSION = "v2"
LOGO_CACHE_FILE = ROOT / "cache" / "owner-logos.json"
_LOGO_CACHE = None
_LOGO_TTL = 7 * 24 * 3600
WIKIDATA_API = "https://www.wikidata.org/w/api.php"
LOGO_IMAGE_HOSTS = {"commons.wikimedia.org", "upload.wikimedia.org", "www.google.com"}
GOV_WORDS = {"county", "city", "village", "township", "commissioners", "commission", "board", "district", "authority",
             "state", "commonwealth", "department", "schools", "school", "library", "parks", "metro", "transit", "housing"}
_WD_LOCK = threading.Lock()
_WD_LAST = [0.0]


def wikidata_get(params):
    """One Wikidata API call at a time, spaced out, with a retry on 429."""
    url = WIKIDATA_API + "?" + urllib.parse.urlencode(dict(params, format="json"))
    with _WD_LOCK:
        for attempt in range(4):
            wait = 1.0 - (time.time() - _WD_LAST[0])
            if wait > 0:
                time.sleep(wait)
            _WD_LAST[0] = time.time()
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "ParcelExplorer/0.1 (local development tool)", "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=20) as r:
                    return json.loads(r.read().decode("utf-8", "replace"))
            except urllib.error.HTTPError as exc:
                if exc.code == 429 and attempt < 3:
                    time.sleep(4.0 * (attempt + 1))   # 4, 8, 12 s
                    continue
                raise


def _logo_cache():
    global _LOGO_CACHE
    if _LOGO_CACHE is None:
        try:
            _LOGO_CACHE = json.loads(LOGO_CACHE_FILE.read_text())
        except (OSError, ValueError):
            _LOGO_CACHE = {}
    return _LOGO_CACHE


def _logo_cache_put(key, value):
    cache = _logo_cache()
    cache[key] = {"ts": time.time(), "data": value}
    try:
        LOGO_CACHE_FILE.parent.mkdir(exist_ok=True)
        LOGO_CACHE_FILE.write_text(json.dumps(cache, indent=0))
    except OSError:
        pass


def name_tokens(name):
    return [t for t in re.findall(r"[a-z0-9&']+", name.lower()) if t]


def looks_like_org(name):
    low = " " + name.lower() + " "
    if any(" " + ph + " " in low for ph in ORG_PHRASES):
        return True
    toks = {ABBREV.get(t, t) for t in name_tokens(name)}
    if "trust" in toks and PERSONAL_TRUST.search(name):
        return False  # a person's living/family trust
    return bool(toks & ORG_WORDS)


def org_query_variants(name, state=None):
    """Cleaned search strings for Wikidata, best first. `state` (e.g. "Ohio")
    qualifies government-style names so "Warren County" finds the right one."""
    first = re.split(r"\s*[;/]\s*", name.strip())[0]
    low = re.sub(r"\s+", " ", first.lower().strip())
    # Auditor records often invert government names: "CINCINNATI CITY OF" -> "City of Cincinnati".
    for phrase in INVERTED_GOV:
        if low.endswith(" " + phrase):
            low = phrase + " " + low[: -len(phrase) - 1]
            break
    toks = [ABBREV.get(t, t) for t in name_tokens(low)]
    core = [t for t in toks if t not in NAME_SUFFIXES]
    while core and core[-1] in NAME_STOP:   # trailing "of", "the"...
        core.pop()
    variants = []
    if core:
        variants.append(" ".join(core))
    # "Warren County Commissioners" -> also try "Warren County"
    cuts = [core.index(w) for w in ("commissioners", "commission", "auditor", "treasurer") if w in core and core.index(w) > 0]
    if cuts:
        head = [t for t in core[:min(cuts)] if t not in NAME_STOP]
        while head and head[-1] in ("board", "office", "department"):
            head.pop()
        if head:
            variants.append(" ".join(head if head[-1] == "county" else head + ["county"]))
    # "Board of Trustees of the Ohio State University" -> "Ohio State University"
    if "board" in core and "university" in core:
        tail = [t for t in core[core.index("board") + 1:] if t not in NAME_STOP and t != "trustees"]
        if tail:
            variants.insert(0, " ".join(tail))
    if state and any(t in GOV_WORDS for t in core):
        variants = [v + ", " + state for v in variants] + variants
    # "Duke Energy Ohio" -> also try "Duke Energy" (regional subsidiaries are often not on Wikidata)
    if state and core[-len(state.split()):] == state.lower().split() and len(core) > len(state.split()):
        variants.append(" ".join(core[:-len(state.split())]))
    out = []
    for v in variants:
        words = v.split(",")[0].split()
        while words and words[-1] in NAME_STOP:
            words.pop()
        if not words or all(w in GOV_WORDS | NAME_STOP for w in words):
            continue  # nothing but "state of" or "board" left: not a usable query
        v = " ".join(words) + (("," + v.split(",", 1)[1]) if "," in v else "")
        if v not in out:
            out.append(v)
    return out[:4]


def _similarity(a, b):
    ta = set(name_tokens(a)) - NAME_STOP - NAME_SUFFIXES
    tb = set(name_tokens(b)) - NAME_STOP - NAME_SUFFIXES
    if not ta or not tb:
        return 0.0
    if ta <= tb or tb <= ta:
        return max(len(ta & tb) / max(len(ta), len(tb)), 0.6)
    return len(ta & tb) / len(ta | tb)


def _claim_values(entity, prop):
    out = []
    for c in (entity.get("claims") or {}).get(prop, []):
        dv = (c.get("mainsnak") or {}).get("datavalue") or {}
        v = dv.get("value")
        if isinstance(v, dict) and "id" in v:
            out.append(v["id"])
        elif isinstance(v, str):
            out.append(v)
    return out


def _commons_url(filename):
    return "https://commons.wikimedia.org/wiki/Special:FilePath/" + urllib.parse.quote(filename.replace(" ", "_")) + "?width=256"


def lookup_owner_logo(name, state=None):
    """Returns a dict describing the match (logo may be None)."""
    key = CACHE_VERSION + "|" + re.sub(r"\s+", " ", name.strip().upper()) + ("|" + state if state else "")
    cached = _logo_cache().get(key)
    if cached and time.time() - cached["ts"] < _LOGO_TTL:
        return cached["data"]
    result = {"name": name, "org": looks_like_org(name), "logo": None}
    if not result["org"]:
        _logo_cache_put(key, result)
        return result
    headers = {"User-Agent": UA, "Accept": "application/json"}
    try:
        for query in org_query_variants(name, state):
            search = wikidata_get({"action": "wbsearchentities", "search": query, "language": "en", "type": "item", "limit": 6})
            ids = [r["id"] for r in search.get("search", [])]
            if not ids:
                continue
            ents = wikidata_get({"action": "wbgetentities", "ids": "|".join(ids),
                                 "props": "labels|aliases|descriptions|claims", "languages": "en"}).get("entities", {})
            bare_query = query.split(",")[0]
            best = None
            for qid in ids:
                e = ents.get(qid) or {}
                if "Q5" in _claim_values(e, "P31"):
                    continue  # a human being: never match people
                country = _claim_values(e, "P17")
                if country and "Q30" not in country:
                    continue  # organizations outside the US are unlikely owners
                label = ((e.get("labels") or {}).get("en") or {}).get("value", "")
                desc = ((e.get("descriptions") or {}).get("en") or {}).get("value", "")
                names = [label] + [a.get("value", "") for a in ((e.get("aliases") or {}).get("en") or [])]
                score = max((_similarity(bare_query, n) for n in names if n), default=0.0)
                if state:
                    mentions = state.lower() in (label + " " + desc).lower()
                    if any(t in GOV_WORDS for t in name_tokens(bare_query)) and not mentions:
                        continue  # a government body in some other state
                    if mentions:
                        score += 0.1
                if score >= 0.5 and (best is None or score > best[0]):
                    best = (score, qid, e, label)
            if not best:
                continue
            score, qid, e, label = best
            desc = ((e.get("descriptions") or {}).get("en") or {}).get("value", "")
            for prop, kind in (("P154", "logo"), ("P158", "seal"), ("P94", "coat of arms"), ("P41", "flag")):
                files = _claim_values(e, prop)
                if files:
                    result.update(logo=_commons_url(files[0]), kind=kind)
                    break
            site = _claim_values(e, "P856")
            if not result["logo"] and site:
                host = urllib.parse.urlsplit(site[0]).netloc
                if host:
                    result.update(logo="https://www.google.com/s2/favicons?" + urllib.parse.urlencode({"domain": host, "sz": 128}), kind="favicon")
            result.update(label=label, description=desc, wikidata=qid, website=site[0] if site else None,
                          confidence=round(min(score, 1.0), 2))
            break
    except Exception as exc:  # lookups are best-effort; never break the record for a logo
        result["error"] = str(exc)
        return result
    _logo_cache_put(key, result)
    return result


# ----------------------------------------------------------------------------
# Historic aerial imagery. imagery.json lists county/state ArcGIS map and image
# services by year with a bounding box; Esri's World Imagery Wayback archive
# adds nationwide snapshots from 2014 on. Service metadata is fetched once to
# decide whether a layer can be used as Web Mercator tiles or needs export.
# ----------------------------------------------------------------------------
IMAGERY_FILE = ROOT / "imagery.json"
WAYBACK_CONFIG = "https://s3-us-west-2.amazonaws.com/config.maptiles.arcgis.com/waybackconfig.json"
_imagery_meta = {}
_wayback = {"ts": 0, "data": []}


def imagery_entries():
    try:
        return json.loads(IMAGERY_FILE.read_text())
    except (OSError, ValueError):
        return []


def imagery_metadata(entry):
    """How to draw an ArcGIS service: tiles if it is cached in Web Mercator, else export."""
    url = entry["url"]
    if url in _imagery_meta:
        return _imagery_meta[url]
    meta = {"mode": "export", "kind": "imageserver" if url.rstrip("/").endswith("ImageServer") else "mapserver"}
    try:
        j = get_json(url + "?f=json", timeout=20)
        if "error" in j:
            meta = {"mode": "error", "error": j["error"].get("message", "service error")}
        else:
            ti = j.get("tileInfo") or {}
            wkid = (ti.get("spatialReference") or {}).get("latestWkid") or (ti.get("spatialReference") or {}).get("wkid")
            if j.get("singleFusedMapCache") and wkid in (3857, 102100) and ti.get("lods"):
                lods = [l["level"] for l in ti["lods"]]
                meta.update(mode="tile", minZoom=min(lods), maxZoom=max(lods))
            elif j.get("singleFusedMapCache") and ti.get("lods"):
                # Cached in some other projection (State Plane, usually). The browser
                # fetches these tiles and reprojects them if it knows the projection.
                meta.update(mode="tile-reproject", wkid=wkid, origin=ti.get("origin"), tileSize=ti.get("rows", 256),
                            lods=[{"level": l["level"], "resolution": l["resolution"]} for l in ti["lods"]],
                            maxLOD=j.get("maxLOD"))
            meta["copyright"] = j.get("copyrightText") or ""
    except Exception as exc:
        meta = {"mode": "error", "error": str(exc)}
    _imagery_meta[url] = meta
    return meta


def wayback_releases():
    """Latest Wayback release per year, newest first."""
    if time.time() - _wayback["ts"] < 86400 and _wayback["data"]:
        return _wayback["data"]
    try:
        cfg = get_json(WAYBACK_CONFIG, timeout=20)
    except Exception:
        return _wayback["data"]
    by_year = {}
    for rid, item in cfg.items():
        m = re.search(r"(\d{4})-(\d{2})-(\d{2})", item.get("itemTitle", ""))
        if not m:
            continue
        date = m.group(0)
        year = int(m.group(1))
        if year not in by_year or date > by_year[year]["date"]:
            by_year[year] = {"id": f"wayback-{year}", "label": f"{date} (Esri Wayback)", "year": year, "date": date,
                             "mode": "tile", "minZoom": 0, "maxZoom": 19,
                             "tileUrl": item["itemURL"].replace("{level}", "{z}").replace("{row}", "{y}").replace("{col}", "{x}"),
                             "attribution": "Esri World Imagery Wayback", "group": "Esri World Imagery archive (nationwide)"}
    data = sorted(by_year.values(), key=lambda e: -e["year"])
    _wayback.update(ts=time.time(), data=data)
    return data


def imagery_at(lat, lng):
    entries = [e for e in imagery_entries() if covers(e, lat, lng)]
    with ThreadPoolExecutor(max_workers=6) as pool:
        metas = list(pool.map(imagery_metadata, entries))
    out = []
    for e, m in zip(entries, metas):
        if m.get("mode") == "error":
            continue
        item = {"id": e["id"], "label": e["label"], "year": e["year"], "group": e["group"],
                "attribution": e.get("attribution", "") or m.get("copyright", ""), "mode": m["mode"], "kind": m.get("kind")}
        item["exportUrl"] = e["url"].rstrip("/") + ("/exportImage" if m.get("kind") == "imageserver" else "/export")
        if m["mode"] == "tile":
            item.update(tileUrl=e["url"].rstrip("/") + "/tile/{z}/{y}/{x}", minZoom=m["minZoom"], maxZoom=m["maxZoom"])
        elif m["mode"] == "tile-reproject":
            item.update(tileUrl=e["url"].rstrip("/") + "/tile/{z}/{y}/{x}", wkid=m["wkid"], origin=m["origin"],
                        tileSize=m["tileSize"], lods=m["lods"], maxLOD=m.get("maxLOD"))
        out.append(item)
    out.sort(key=lambda i: (i["group"], -i["year"]))
    return out + wayback_releases()


# ----------------------------------------------------------------------------
# Geocoding (OpenStreetMap Nominatim) and Street View
# ----------------------------------------------------------------------------
def geocode_nominatim(q):
    url = "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode({
        "q": q, "format": "jsonv2", "countrycodes": "us", "limit": 6,
    })
    results = get_json(url, timeout=15)
    return [{"label": r.get("display_name"), "lat": float(r["lat"]), "lng": float(r["lon"]),
             "type": r.get("type")} for r in results]


def geocode_census(q):
    """US Census Bureau geocoder: street addresses only, no key, generous limits."""
    url = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress?" + urllib.parse.urlencode({
        "address": q, "benchmark": "Public_AR_Current", "format": "json",
    })
    j = get_json(url, timeout=15)
    out = []
    for m in (j.get("result") or {}).get("addressMatches") or []:
        c = m.get("coordinates") or {}
        if "x" in c and "y" in c:
            out.append({"label": m.get("matchedAddress"), "lat": float(c["y"]), "lng": float(c["x"]), "type": "address"})
    return out[:6]


def geocode_photon(q):
    """Photon (komoot), an OpenStreetMap geocoder without Nominatim's per-IP policy: places and addresses."""
    url = "https://photon.komoot.io/api/?" + urllib.parse.urlencode({"q": q, "limit": 6, "lang": "en"})
    j = get_json(url, timeout=15)
    out = []
    for f in j.get("features") or []:
        pr = f.get("properties") or {}
        if (pr.get("countrycode") or "").upper() not in ("US", ""):
            continue
        coords = (f.get("geometry") or {}).get("coordinates") or []
        if len(coords) < 2:
            continue
        parts = [pr.get("name"), " ".join(x for x in (pr.get("housenumber"), pr.get("street")) if x) or None,
                 pr.get("city") or pr.get("town") or pr.get("village"), pr.get("county"), pr.get("state"), pr.get("postcode")]
        label = ", ".join(dict.fromkeys(p for p in parts if p))
        out.append({"label": label, "lat": float(coords[1]), "lng": float(coords[0]), "type": pr.get("osm_value") or pr.get("type")})
    return out


def geocode(q):
    """Nominatim first; when it refuses this host (it blocks some cloud ranges) or
    finds nothing, the Census Bureau's address geocoder, then Photon."""
    errors = []
    for fn in (geocode_nominatim, geocode_census, geocode_photon):
        try:
            res = fn(q)
            if res:
                return res
        except Exception as exc:
            errors.append(f"{fn.__name__[8:]}: {exc}")
    if errors and len(errors) == 3:
        raise urllib.error.URLError("; ".join(errors)[:200])
    return []


def bearing(lat1, lng1, lat2, lng2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lng2 - lng1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def streetview_image(lat, lng):
    """Returns (bytes, content_type), or None when Google has no imagery nearby."""
    if not GOOGLE_KEY:
        return None
    common = {"location": f"{lat},{lng}", "key": GOOGLE_KEY, "source": "outdoor", "radius": 80}
    meta = get_json("https://maps.googleapis.com/maps/api/streetview/metadata?" + urllib.parse.urlencode(common))
    if meta.get("status") != "OK":
        return None
    params = dict(common, size="640x400", fov=80)
    loc = meta.get("location") or {}
    if "lat" in loc and "lng" in loc:  # aim the camera from the road at the parcel
        params["heading"] = round(bearing(loc["lat"], loc["lng"], lat, lng))
    return http_get("https://maps.googleapis.com/maps/api/streetview?" + urllib.parse.urlencode(params))


# ----------------------------------------------------------------------------
# HTTP server
# ----------------------------------------------------------------------------
# ----------------------------------------------------------------------------
# Neglect score: record + auditor-site tables + nearby parcels -> scoring.py
# ----------------------------------------------------------------------------
def geometry_center(geom):
    """Center of a GeoJSON geometry's bounding box as (lat, lng)."""
    pts = []

    def walk(c):
        if isinstance(c, (list, tuple)) and c and isinstance(c[0], (int, float)):
            pts.append(c)
        elif isinstance(c, (list, tuple)):
            for x in c:
                walk(x)
    walk((geom or {}).get("coordinates"))
    if not pts:
        return None
    xs, ys = [c[0] for c in pts], [c[1] for c in pts]
    return (min(ys) + max(ys)) / 2, (min(xs) + max(xs)) / 2


def _field_name(spec):
    if isinstance(spec, list):
        spec = next((f for f in spec if isinstance(f, str)), None)
    return spec if isinstance(spec, str) else None


def arcgis_neighbors(src, lat, lng, meters=150, limit=300):
    """Assessor values for the parcels within `meters` of a point, normalized
    through the source's field specs (and its local supplement, if any)."""
    fields = src.get("fields") or {}
    want = {k: fields.get(k) for k in ("propertyClass", "landUse", "improvementValue", "landValue", "totalValue") if fields.get(k)}
    if "improvementValue" not in want:
        return []
    names = set()

    def collect(spec):
        if isinstance(spec, str):
            names.add(spec)
        elif isinstance(spec, list):
            for f in spec:
                collect(f)
        elif isinstance(spec, dict):
            for f in spec.get("join", []) + spec.get("sum", []):
                collect(f)
    for spec in want.values():
        collect(spec)
    sup = src.get("supplement")
    if sup:
        names.add(sup["key"])
    # Only ask the layer for columns it actually has; the rest come from the supplement.
    layer_fields = _layer_field_names(src)
    out_fields = [n for n in names if not layer_fields or n in layer_fields]
    dlat = meters / 111320.0
    dlng = dlat / max(math.cos(math.radians(lat)), 0.2)
    params = {
        "geometry": f"{lng - dlng},{lat - dlat},{lng + dlng},{lat + dlat}",
        "geometryType": "esriGeometryEnvelope", "inSR": "4326", "spatialRel": "esriSpatialRelIntersects",
        "outFields": ",".join(sorted(out_fields)) or "*", "returnGeometry": "false", "f": "json",
        "resultRecordCount": str(limit),
    }
    data = get_json(src["url"].rstrip("/") + "/query?" + urllib.parse.urlencode(params), timeout=20)
    if "error" in data:
        raise RuntimeError(data["error"].get("message", "ArcGIS error"))
    rows = []
    for f in data.get("features", []):
        attrs = f.get("attributes", {})
        if sup:
            attrs = apply_supplement(src, dict(attrs))
        rows.append({k: pick(attrs, spec) for k, spec in want.items()})
    return rows


_LAYER_FIELDS = {}


def _layer_field_names(src):
    url = src.get("url")
    if not url:
        return set()
    if url not in _LAYER_FIELDS:
        try:
            meta = get_json(url.rstrip("/") + "?f=json", timeout=15)
            _LAYER_FIELDS[url] = {f["name"] for f in meta.get("fields", [])}
        except Exception:
            _LAYER_FIELDS[url] = set()
    return _LAYER_FIELDS[url]


OVERPASS_ENDPOINTS = [  # public mirrors; the main one is often at capacity, so each is tried in turn
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
]
_OSM_CACHE = {}


def geometry_bounds(geom):
    pts = []

    def walk(c):
        if isinstance(c, (list, tuple)) and c and isinstance(c[0], (int, float)):
            pts.append(c)
        elif isinstance(c, (list, tuple)):
            for x in c:
                walk(x)
    walk((geom or {}).get("coordinates"))
    if not pts:
        return None
    xs, ys = [c[0] for c in pts], [c[1] for c in pts]
    return min(ys), min(xs), max(ys), max(xs)


def osm_distress_features(geom):
    """OpenStreetMap features inside the parcel's bounding box that mappers have
    tagged as abandoned, disused, vacant, demolished or under construction.
    Returns a list (possibly empty), or None when every Overpass mirror failed."""
    b = geometry_bounds(geom)
    if not b:
        return None
    key = tuple(round(v, 5) for v in b)
    hit = _OSM_CACHE.get(key)
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    # Shrink a hair so a neighbour's building touching the line doesn't count.
    s_, w, n, e = b
    pad_lat, pad_lng = (n - s_) * 0.03, (e - w) * 0.03
    bb = f"{s_ + pad_lat},{w + pad_lng},{n - pad_lat},{e - pad_lng}"
    q = f"""[out:json][timeout:20];
(
  nwr["abandoned"]({bb}); nwr["disused"]({bb}); nwr["ruins"]({bb}); nwr["vacant"]({bb}); nwr["shop"="vacant"]({bb});
  nwr["building"~"ruins|collapsed|abandoned|disused"]({bb});
  nwr["landuse"~"construction|brownfield|greenfield"]({bb});
  nwr[~"^(abandoned|disused|demolished|was|razed|ruins|removed|destroyed|construction):"~"."]({bb});
  nwr["wikipedia"]({bb}); nwr["wikidata"]({bb});
);
out tags center 60;"""
    data = urllib.parse.urlencode({"data": q}).encode()
    attempts = OVERPASS_ENDPOINTS + OVERPASS_ENDPOINTS[:1]   # one retry on the main server after the mirrors
    for i, ep in enumerate(attempts):
        try:
            req = urllib.request.Request(ep, data=data, headers={"User-Agent": UA, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=15, context=SSL_CONTEXT) as r:
                body = r.read()
            j = json.loads(body)   # mirrors answer errors with HTML; that fails here and we move on
            out = [{"type": el.get("type"), "id": el.get("id"), "tags": el.get("tags") or {}} for el in j.get("elements", [])]
            for el in out[:40]:
                wp = el["tags"].get("wikipedia")
                if not wp and el["tags"].get("wikidata"):
                    wp = wikidata_enwiki_title(el["tags"]["wikidata"])
                if wp:
                    el["wiki"] = wikipedia_summary(wp)
            _OSM_CACHE[key] = (time.time(), out)
            return out
        except Exception:
            if i == len(attempts) - 2:
                time.sleep(2)
            continue
    return None


_WIKI_CACHE = {}


def wikidata_enwiki_title(qid):
    """Q7715969 -> 'en:The Beach at Adventure Landing' via the item's sitelinks."""
    if not re.fullmatch(r"Q\d+", qid or ""):
        return None
    try:
        j = get_json(f"https://www.wikidata.org/w/api.php?action=wbgetentities&ids={qid}&props=sitelinks&sitefilter=enwiki&format=json", timeout=10)
        title = j["entities"][qid]["sitelinks"]["enwiki"]["title"]
        return "en:" + title
    except Exception:
        return None


def wikipedia_summary(tag):
    """'en:The Beach Waterpark' -> {"title", "extract"} from the REST summary endpoint."""
    if tag in _WIKI_CACHE:
        return _WIKI_CACHE[tag]
    lang, _, title = tag.partition(":") if ":" in tag[:4] else ("en", ":", tag)
    out = None
    try:
        j = get_json(f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{urllib.parse.quote(title.replace(' ', '_'))}", timeout=10)
        out = {"title": j.get("title"), "extract": j.get("extract") or "", "url": (j.get("content_urls") or {}).get("desktop", {}).get("page")}
    except Exception:
        out = None
    _WIKI_CACHE[tag] = out
    return out


# ----------------------------------------------------------------------------
# Photo assessment: Claude looks at the parcel from above now and a few years
# ago (Esri World Imagery + Wayback, both keyless), plus the auditor's photos
# and Street View when available, and returns a structured condition read.
# Needs ANTHROPIC_API_KEY. Results are cached on disk for 30 days per parcel
# because each call costs a few cents.
# ----------------------------------------------------------------------------
_VISION_CACHE_FILE = ROOT / "cache" / "vision.json"
_VISION_LOCK = threading.Lock()


def _vision_cache():
    try:
        return json.loads(_VISION_CACHE_FILE.read_text())
    except Exception:
        return {}


def _tile_xy(lat, lng, z):
    n = 2 ** z
    x = int((lng + 180.0) / 360.0 * n)
    y = int((1 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi) / 2 * n)
    return x, y


def _fetch_image(url, headers=None, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 " + UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CONTEXT) as r:
        ctype = r.headers.get("Content-Type", "image/jpeg").split(";")[0].strip()
        data = r.read()
    if not ctype.startswith("image/") or len(data) < 2000:
        raise ValueError(f"not an image ({ctype}, {len(data)} bytes)")
    return ctype, data


def parcel_images(rec, src, details):
    """Up to eight labelled images for the model: current aerial, aerial from
    ~5 years back (Wayback tiles), auditor photos, Street View."""
    b = geometry_bounds(rec.get("geometry"))
    if not b:
        return []
    s_, w, n, e = b
    clat, clng = (s_ + n) / 2, (w + e) / 2
    cos = max(math.cos(math.radians(clat)), 0.2)
    width_m = max((e - w) * 111320 * cos, 60)
    height_m = max((n - s_) * 111320, 60)
    images = []

    # 1. current aerial (Esri export, at least ~230 m wide or it comes back blank)
    h = max(height_m * 1.4, 150) / 111320
    wd = max(width_m * 1.4, 240) / 111320 / cos
    if wd / h < 1.6:
        wd = h * 1.6
    else:
        h = wd / 1.6
    bbox = f"{clng - wd / 2},{clat - h / 2},{clng + wd / 2},{clat + h / 2}"
    try:
        ctype, data = _fetch_image("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/export?"
                                   + urllib.parse.urlencode({"bbox": bbox, "bboxSR": "4326", "imageSR": "3857", "size": "1024,640", "format": "jpg", "f": "image"}))
        images.append(("Current aerial imagery (Esri World Imagery), parcel roughly centered", ctype, data))
    except Exception:
        pass

    # 2. older aerial: Wayback tiles from ~5 years ago, the smallest block (up to 2x2) that covers the parcel
    releases = wayback_releases()
    target = THIS_YEAR_OF() - 5
    older = next((r for r in sorted(releases, key=lambda r: r["year"]) if r["year"] >= target), None) or (releases[-1] if releases else None)
    if older:
        for z in range(18, 11, -1):
            x0, y1 = _tile_xy(s_, w, z)   # south-west corner -> larger y
            x1, y0 = _tile_xy(n, e, z)    # north-east corner -> smaller y
            if (x1 - x0 + 1) * (y1 - y0 + 1) <= 6:   # up to a 3x2 block, so the parcel keeps some detail
                break
        cols, rows = x1 - x0 + 1, y1 - y0 + 1
        for ty in range(y0, y1 + 1):
            for tx in range(x0, x1 + 1):
                url = older["tileUrl"].replace("{z}", str(z)).replace("{y}", str(ty)).replace("{x}", str(tx))
                try:
                    ctype, data = _fetch_image(url)
                    where = f"tile row {ty - y0 + 1} of {rows}, column {tx - x0 + 1} of {cols}" if cols * rows > 1 else "single tile containing the parcel"
                    images.append((f"Aerial imagery from {older['date']} (Esri Wayback), {where}; the parcel spans this block", ctype, data))
                except Exception:
                    continue

    # 3. auditor photos (first three) via the same opener the details fetch uses
    for p in (details or {}).get("photos", [])[:3]:
        try:
            ctype, data = _fetch_image(p["url"])
            images.append((f"County auditor photo: {p.get('label', 'photo')}", ctype, data))
        except Exception:
            continue

    # 4. Street View when a Google key is set
    if GOOGLE_KEY:
        try:
            q = urllib.parse.urlencode({"size": "640x400", "location": f"{clat},{clng}", "radius": 80, "source": "outdoor", "key": GOOGLE_KEY})
            ctype, data = _fetch_image("https://maps.googleapis.com/maps/api/streetview?" + q)
            images.append(("Google Street View from the nearest road", ctype, data))
        except Exception:
            pass
    return images[:12]


def THIS_YEAR_OF():
    return time.gmtime().tm_year


VISION_SYSTEM = """You assess the physical condition of a single land parcel from imagery for a public-records
property explorer. You will get a current aerial image with the parcel near its center, older aerial tiles of
the same area from a few years earlier, and sometimes ground-level photos. Judge only what is visible: roof
and structure integrity, collapsed or missing buildings, overgrowth on paved areas, empty or drained pools,
rusting rides or equipment, boarded windows, debris, unmaintained grounds, construction or demolition
activity, and changes between the older and current imagery. Weigh the current imagery most; use the older
imagery to see what has changed. Do not guess from the kind of property alone.

Reply with JSON only, no prose, in this shape:
{"condition": "maintained" | "declining" | "derelict" | "unclear",
 "confidence": 0.0-1.0,
 "observations": ["short concrete observation", ...],   // at most 5
 "changes": "one sentence on what differs between the older and current imagery, or null"}"""


def vision_assess(rec, src, details, force=False):
    """Structured condition read from Claude. Returns a dict with status ok/skipped/error."""
    if not ANTHROPIC_KEY:
        return None
    sid = (rec.get("source") or {}).get("id", "")
    apn = str((rec.get("summary") or {}).get("apn") or "")
    key = f"{sid}:{apn}" if apn else None
    cache = _vision_cache()
    if key and not force:
        hit = cache.get(key)
        if hit and time.time() - hit.get("ts", 0) < 30 * 86400:
            return hit["result"]
    try:
        images = parcel_images(rec, src, details)
    except Exception as exc:
        return {"status": "error", "error": f"could not fetch imagery: {exc}"}
    if not images:
        return {"status": "error", "error": "no imagery could be fetched for this parcel"}
    summ = rec.get("summary") or {}
    context = ", ".join(f"{k}: {summ[k]}" for k in ("landUse", "propertyClass", "yearBuilt", "acres") if summ.get(k))
    content = []
    for label, ctype, data in images:
        content.append({"type": "text", "text": label + ":"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": ctype, "data": base64.b64encode(data).decode()}})
    content.append({"type": "text", "text": f"Parcel record says: {context or 'no class information'}. Assess the parcel's condition as instructed."})
    body = {
        "model": VISION_MODEL,
        "max_tokens": 1024,
        "system": VISION_SYSTEM,
        "output_config": {"effort": "medium"},
        "fallbacks": "default",
        "messages": [{"role": "user", "content": content}],
    }
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "x-api-key": ANTHROPIC_KEY, "anthropic-version": "2023-06-01",
                 "anthropic-beta": "server-side-fallback-2026-07-01", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=120, context=SSL_CONTEXT) as r:
            resp = json.load(r)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        return {"status": "error", "error": f"Claude API returned {exc.code}: {detail}"}
    except Exception as exc:
        return {"status": "error", "error": f"Claude API call failed: {exc}"}
    if resp.get("stop_reason") == "refusal":
        return {"status": "error", "error": "the model declined to assess these images"}
    text = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")
    m = re.search(r"\{.*\}", text, re.S)
    try:
        parsed = json.loads(m.group(0)) if m else {}
    except ValueError:
        parsed = {}
    result = {
        "status": "ok" if parsed.get("condition") else "error",
        "condition": parsed.get("condition"),
        "confidence": parsed.get("confidence"),
        "observations": parsed.get("observations") or [],
        "changes": parsed.get("changes"),
        "summary": text[:500] if not parsed else None,
        "images": len(images),
        "model": resp.get("model") or VISION_MODEL,
        "usage": resp.get("usage"),
        "assessed": time.strftime("%Y-%m-%d"),
    }
    if result["status"] != "ok":
        result["error"] = "the model did not return a usable condition"
    if key and result["status"] == "ok":
        with _VISION_LOCK:
            cache = _vision_cache()
            cache[key] = {"ts": time.time(), "result": result}
            _VISION_CACHE_FILE.parent.mkdir(exist_ok=True)
            _VISION_CACHE_FILE.write_text(json.dumps(cache))
    return result


# ----------------------------------------------------------------------------
# News: what has been written about this property. Keyless feeds (Google News
# RSS, Bing News RSS), queried by the landmark's name when OpenStreetMap or
# Wikipedia knows one, else by the street address plus town. Each article is
# tagged distress / revival / neutral from its headline so the score can use it.
# ----------------------------------------------------------------------------
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

_NEWS_CACHE = {}
_NEWS_TTL = 6 * 3600
_REVERSE_CACHE = {}

NEWS_DISTRESS_RX = re.compile(
    r"abandon|vacant|derelict|blight|eyesore|demoli|razed|raze\b|teardown|torn down|tear down|condemn|shutter|"
    r"\bclos(?:ed|es|ing|ure)\b|foreclos|auction|sheriff|bankrupt|receivership|lawsuit|\bsues?\b|squatter|\bfire\b|arson|"
    r"collapse|violation|nuisance|tax lien|delinquen|unpaid|trespass|vandal|decay|crumbl|rotting|neglect|"
    r"\bempty\b|\bdead mall\b|\bghost\b|unsafe|dilapidat|overgrown|ruins?\b|\bleft to\b|\bformer\b|\bold site\b|"
    r"\bwhat's left\b|\bremains of\b|\bsince 20\d\d\b", re.I)
NEWS_REVIVAL_RX = re.compile(
    r"reopen|renovat|redevelop|groundbreaking|breaks? ground|\bopens\b|\bopening\b|grand opening|revitaliz|restor|"
    r"new life|transform|rebuilt|rebuild|revamp|makeover|expansion|expands|investment|\binvests?\b|brings? back|"
    r"comeback|\bsaved\b|rehab|renewal|under construction|construction begins|new owner|plans? (?:call for|to build)", re.I)


def reverse_locality(lat, lng):
    """Town/city and state for a point, from Nominatim (cached, 1 call per parcel)."""
    key = (round(lat, 4), round(lng, 4))
    if key in _REVERSE_CACHE:
        return _REVERSE_CACHE[key]
    out = {}
    try:
        j = get_json("https://nominatim.openstreetmap.org/reverse?" + urllib.parse.urlencode(
            {"lat": lat, "lon": lng, "format": "jsonv2", "zoom": 14, "addressdetails": 1}), timeout=10)
        a = j.get("address") or {}
        out = {"city": a.get("city") or a.get("town") or a.get("village") or a.get("municipality") or a.get("township") or a.get("county", ""),
               "state": a.get("state", ""), "county": a.get("county", "")}
    except Exception:
        out = {}
    _REVERSE_CACHE[key] = out
    return out


_LANDMARK_CACHE = {}
_LANDMARK_WIKI = {}


def landmarks_near(rec):
    """Named places on the parcel that don't depend on Overpass: the Wikipedia
    article(s) geotagged inside it, and Nominatim's named feature at its center."""
    b = geometry_bounds(rec.get("geometry"))
    if not b:
        return []
    key = tuple(round(v, 5) for v in b)
    if key in _LANDMARK_CACHE:
        return _LANDMARK_CACHE[key]
    s_, w, n, e = b
    clat, clng = (s_ + n) / 2, (w + e) / 2
    size_m = max((n - s_) * 111320, (e - w) * 111320 * math.cos(math.radians(clat)))
    pad_lat = max(8, min(60, 0.2 * size_m)) / 111320.0      # a house gets ~10 m of slack, a mall 60 m
    pad_lng = pad_lat / max(math.cos(math.radians(clat)), 0.2)
    inside = lambda la, ln: (s_ - pad_lat) <= la <= (n + pad_lat) and (w - pad_lng) <= ln <= (e + pad_lng)
    names = []
    try:
        half_diag = 0.5 * math.hypot((n - s_) * 111320, (e - w) * 111320 * math.cos(math.radians(clat)))
        radius = int(max(150, min(2000, half_diag + 100)))
        j = get_json("https://en.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
            {"action": "query", "list": "geosearch", "gscoord": f"{clat}|{clng}", "gsradius": radius, "gslimit": 10, "format": "json"}), timeout=10)
        for g in j.get("query", {}).get("geosearch", []):
            if inside(float(g["lat"]), float(g["lon"])):
                names.append(g["title"])
        _LANDMARK_WIKI[key] = list(names)
    except Exception:
        pass
    try:
        j = get_json("https://nominatim.openstreetmap.org/reverse?" + urllib.parse.urlencode(
            {"lat": clat, "lon": clng, "format": "jsonv2", "zoom": 18, "addressdetails": 1, "namedetails": 1}), timeout=10)
        nm = (j.get("namedetails") or {}).get("name") or j.get("name")
        cat = j.get("category") or j.get("class")
        if nm and cat not in ("highway", "place", "boundary", "railway", "waterway") and inside(float(j.get("lat", clat)), float(j.get("lon", clng))):
            names.append(nm)
    except Exception:
        pass
    aliases = []
    for title in names[:3]:
        w = wikipedia_summary("en:" + title) or {}
        for m in re.finditer(r"(?:formerly|previously|originally|also|once)\s+(?:known\s+as|called|named)\s+(?:the\s+)?([A-Z][\w'&.-]*(?:\s+[A-Z][\w'&.-]*){0,5})", w.get("extract") or "", re.I):
            alias = re.sub(r"\s+(?:and|or|it|which|that|in|at|on|by|is|was)\b.*$", "", m.group(1), flags=re.I).strip(" .,")
            if len(alias.split()) >= 2 or len(alias) > 6:
                aliases.append(alias)
    out = list(dict.fromkeys(x for x in names + aliases if x and len(x) > 3))
    _LANDMARK_CACHE[key] = out
    return out


def wikipedia_elements(rec):
    """Pseudo-features for the Wikipedia articles geotagged inside the parcel, in
    the shape the scorer reads OSM features, so the past-tense check works even
    when Overpass is down."""
    landmarks_near(rec)
    b = geometry_bounds(rec.get("geometry"))
    key = tuple(round(v, 5) for v in b) if b else None
    out = []
    for title in _LANDMARK_WIKI.get(key, [])[:3]:
        w = wikipedia_summary("en:" + title)
        if w:
            out.append({"type": "wikipedia", "id": title, "tags": {"name": title, "wikipedia": "en:" + title}, "wiki": w})
    return out


def _street_phrase(address):
    """'3504 WASHINGTON AVE' -> ('3504', 'Washington Ave')."""
    m = re.match(r"\s*(\d+[A-Za-z]?)\s+(.+?)(?:,|$)", str(address or ""))
    if not m:
        return None, None
    street = re.sub(r"\s+", " ", m.group(2)).strip().title()
    return m.group(1), street


def news_candidates(rec, osm=None):
    """Possible queries, best first: landmark name(s), then the street address."""
    summ = rec.get("summary") or {}
    center = geometry_center(rec.get("geometry"))
    loc = reverse_locality(*center) if center else {}
    city, state = loc.get("city", ""), loc.get("state", "")
    place = " ".join(x for x in (city, state) if x)
    cands = []
    seen = set()

    def add(label, phrase, kind):
        q = f'"{phrase}" {city}'.strip() if city else f'"{phrase}"'
        if phrase and q.lower() not in seen:
            seen.add(q.lower())
            cands.append({"label": label, "phrase": phrase, "query": q, "kind": kind})

    if osm is None:
        b = geometry_bounds(rec.get("geometry"))
        hit = _OSM_CACHE.get(tuple(round(v, 5) for v in b)) if b else None
        osm = hit[1] if hit else None
    for el in osm or []:
        t = el.get("tags") or {}
        w = el.get("wiki") or {}
        for name in (w.get("title"), t.get("name"), t.get("old_name"), t.get("disused:name"), t.get("loc_name")):
            if name and len(name) > 3 and (w or any(k in t for k in ("leisure", "tourism", "shop", "amenity", "building", "landuse", "man_made", "historic"))):
                add("Landmark", name, "landmark")
    for name in landmarks_near(rec):
        add("Landmark", name, "landmark")
    owner = str(summ.get("owner") or "")
    if owner and not re.search(r"\b(llc|l\.l\.c|inc|corp|ltd|lp|llp|trust|trustee|county|city of|state of|board|authority|reutilization|land bank)\b", owner, re.I) \
            and re.search(r"\b(mall|plaza|center|centre|church|school|hospital|hotel|motel|theat|park|club|arena|stadium|cinema|market|mill|plant|works|factory)\b", owner, re.I):
        add("Owner", owner.title(), "owner")
    num, street = _street_phrase(summ.get("address"))
    if num and street:
        add("Address", f"{num} {street}", "address")
    return cands, place


def _clean_title(t):
    return re.sub(r"\s+[-|–]\s+[^-|–]{2,40}$", "", t or "").strip()


def _parse_rss(xml_bytes, source_hint):
    items = []
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return items
    for it in root.findall(".//item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        desc = re.sub(r"<[^>]+>", " ", it.findtext("description") or "")
        desc = re.sub(r"\s+", " ", desc).strip()
        src = (it.findtext("source") or "").strip()
        if not src and " - " in title:
            src = title.rsplit(" - ", 1)[-1].strip()
        if not src:
            src = source_hint
        date = None
        try:
            date = parsedate_to_datetime(it.findtext("pubDate") or "").date().isoformat()
        except Exception:
            pass
        if title and link:
            items.append({"title": _clean_title(title), "url": link, "source": src, "date": date, "snippet": desc[:240]})
    return items


def _fetch_feed(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 " + UA})
    with urllib.request.urlopen(req, timeout=15, context=SSL_CONTEXT) as r:
        return r.read()


def _relevant(article, phrase, kind):
    text = f"{article['title']} {article.get('snippet', '')}".lower()
    if kind == "address":
        num, street = _street_phrase(phrase)
        first = (street or "").split()[0].lower() if street else ""
        return bool(num and num.lower() in text and first and first in text)
    words = [w for w in re.findall(r"[a-z0-9']+", phrase.lower()) if w not in ("the", "of", "at", "and", "a", "an")]
    if not words:
        return False
    hits = sum(1 for w in words if w in text)
    return hits >= max(1, len(words) - 1)


def tone_of(article):
    text = f"{article['title']} {article.get('snippet', '')}"
    d, r = NEWS_DISTRESS_RX.search(text), NEWS_REVIVAL_RX.search(text)
    if d and not r:
        return "distress", d.group(0)
    if r and not d:
        return "revival", r.group(0)
    if d and r:
        return "mixed", f"{d.group(0)} / {r.group(0)}"
    return "neutral", None


def search_news(query, phrase=None, kind="landmark", limit=25):
    key = query.lower().strip()
    hit = _NEWS_CACHE.get(key)
    if hit and time.time() - hit[0] < _NEWS_TTL:
        return hit[1]
    feeds = [
        ("Google News", "https://news.google.com/rss/search?" + urllib.parse.urlencode({"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"})),
        ("Bing News", "https://www.bing.com/news/search?" + urllib.parse.urlencode({"q": query, "format": "rss"})),
    ]
    items, errors = [], []
    with ThreadPoolExecutor(max_workers=2) as pool:
        for (name, url), result in zip(feeds, pool.map(lambda f: _safe_feed(f[1]), feeds)):
            if isinstance(result, Exception):
                errors.append(f"{name}: {result}")
            else:
                items += _parse_rss(result, name)
    seen, out = set(), []
    for a in sorted(items, key=lambda a: a.get("date") or "", reverse=True):
        norm = re.sub(r"[^a-z0-9]+", " ", a["title"].lower()).strip()[:80]
        if not norm or norm in seen:
            continue
        if phrase and not _relevant(a, phrase, kind):
            continue
        seen.add(norm)
        a["tone"], a["cue"] = tone_of(a)
        out.append(a)
    data = {"query": query, "articles": out[:limit], "total": len(out), "errors": errors,
            "fetched": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    _NEWS_CACHE[key] = (time.time(), data)
    return data


def _safe_feed(url):
    try:
        return _fetch_feed(url)
    except Exception as exc:
        return exc


def news_signal(articles):
    """Weighted tally of distress vs. revival coverage, recent articles counting more."""
    year = time.gmtime().tm_year
    distress = revival = 0.0
    for a in articles:
        y = int(a["date"][:4]) if a.get("date") else year - 3
        w = 1.0 if y >= year - 2 else 0.5 if y >= year - 6 else 0.25
        if a["tone"] == "distress":
            distress += w
        elif a["tone"] == "revival":
            revival += w
        elif a["tone"] == "mixed":
            distress += w * 0.5
            revival += w * 0.5
    return {"distress": round(distress, 2), "revival": round(revival, 2), "count": len(articles)}


def news_for(rec, query=None, osm=None):
    cands, place = news_candidates(rec, osm)
    empty = {"candidates": cands, "place": place, "articles": [], "total": 0, "errors": [], "signal": news_signal([])}
    if query:
        known = next((c for c in cands if c["query"].lower() == query.lower()), None)
        phrase = known["phrase"] if known else (re.search(r'"([^"]+)"', query).group(1) if '"' in query else None)
        kind = known["kind"] if known else ("custom" if not phrase else "landmark")
        res = search_news(query, phrase, kind)
        return {**empty, "query": query, "chosen": [known or {"label": "Custom", "phrase": phrase, "query": query, "kind": kind}],
                "articles": res["articles"], "total": res["total"], "errors": res["errors"], "signal": news_signal(res["articles"])}
    if not cands:
        return {**empty, "query": None, "note": "No name or address to search the news for"}
    landmarks = [c for c in cands if c["kind"] in ("landmark", "owner")][:3]
    groups = [landmarks] if landmarks else []
    groups.append([c for c in cands if c["kind"] == "address"])
    for group in groups:
        if not group:
            continue
        merged, seen, errors, total = [], set(), [], 0
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(lambda c: search_news(c["query"], c["phrase"], c["kind"]), group))
        for res in results:
            errors += res["errors"]
            total += res["total"]
            for a in res["articles"]:
                norm = re.sub(r"[^a-z0-9]+", " ", a["title"].lower()).strip()[:80]
                if norm not in seen:
                    seen.add(norm)
                    merged.append(a)
        merged.sort(key=lambda a: a.get("date") or "", reverse=True)
        if merged or group is groups[-1]:
            return {**empty, "query": " / ".join(c["query"] for c in group), "chosen": group,
                    "articles": merged[:30], "total": len(merged), "errors": errors, "signal": news_signal(merged)}
    return {**empty, "query": None, "note": "No name or address to search the news for"}


# ----------------------------------------------------------------------------
# Police and fire calls for service (public CAD feeds listed in incidents.json)
# ----------------------------------------------------------------------------
_INCIDENT_SOURCES = None
_INCIDENT_CACHE = {}
_INCIDENT_LOCK = threading.Lock()
CALL_WINDOWS = (("day", 1), ("week", 7), ("month", 30), ("year", 365))
BLOCK_RADIUS_M = 45.0          # calls are reported to the hundred block; this is "on this block"

CALL_CATEGORY_RX = [
    ("fire", re.compile(r"\b(fire|smoke|still|struct|explos|arson|burn|gas leak|odor|odour|hazmat|electrical|wires? down)\b|^=?(still|fire|smoke|invest)\b", re.I)),
    ("alarm", re.compile(r"alarm|falarm", re.I)),
    ("medical", re.compile(r"\b(ems|sick|fall|lift|breath|chest|overdose|od\b|unconscious|person ?down|perdwn|seiz|stroke|cardiac|heart|diabet|allerg|preg|bleed|hemorr|psych|faint|abdom|back pain|injur|assault ?inj|assltinj|headache|choking|traumatic|medical)\b|^=?ems", re.I)),
    ("property", re.compile(r"trespass|vandal|burglar|breaking|b ?& ?e|squat|vacant|theft|larceny|stolen|robbery|arson|graffiti|damage to property|criminal damag|loot", re.I)),
    ("disorder", re.compile(r"disorder|noise|suspicious|loiter|drug|narcotic|weapon|shots|shooting|gun|assault|fight|domestic|menacing|threat|prostitut|intoxicat|drunk|disturb|riot|harass", re.I)),
    ("traffic", re.compile(r"traffic|accident|crash|vehicle|parking|dui|ovi|hit ?& ?run|tow|pursuit|road", re.I)),
    ("admin", re.compile(r"information|admin|status check|bolo|public works|detail|citizen assist|open line|wellbeing|well-?being|welfare|warrant|person wanted|backup|mutual aid|property found|civil|animal|runaway|missing|subject stop|directed patrol|special event|test|cancel", re.I)),
]


def incident_sources():
    global _INCIDENT_SOURCES
    if _INCIDENT_SOURCES is None:
        try:
            _INCIDENT_SOURCES = json.loads((ROOT / "incidents.json").read_text()).get("sources", [])
        except Exception:
            _INCIDENT_SOURCES = []
    return _INCIDENT_SOURCES


def call_category(text):
    t = text or ""
    for name, rx in CALL_CATEGORY_RX:
        if rx.search(t):
            return name
    return "other"


def _point_in_ring(lat, lng, ring):
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if (yi > lat) != (yj > lat) and lng < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi:
            inside = not inside
        j = i
    return inside


def _geom_rings(geom):
    if not geom:
        return []
    t, c = geom.get("type"), geom.get("coordinates") or []
    if t == "Polygon":
        return [c[0]] if c else []
    if t == "MultiPolygon":
        return [p[0] for p in c if p]
    return []


def _seg_distance_m(lat, lng, a, b):
    """Distance in metres from a point to the segment a-b (both [lng, lat]), flat-earth."""
    kx = 111_320.0 * math.cos(math.radians(lat))
    ky = 110_540.0
    px, py = lng * kx, lat * ky
    ax, ay = a[0] * kx, a[1] * ky
    bx, by = b[0] * kx, b[1] * ky
    dx, dy = bx - ax, by - ay
    if dx == dy == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def parcel_distance_m(lat, lng, geom):
    """0 when inside the parcel, else metres to its nearest edge."""
    rings = _geom_rings(geom)
    if not rings:
        c = geometry_center(geom)
        return haversine_m(lat, lng, *c) if c else None
    for ring in rings:
        if _point_in_ring(lat, lng, ring):
            return 0.0
    best = None
    for ring in rings:
        for i in range(len(ring) - 1):
            d = _seg_distance_m(lat, lng, ring[i], ring[i + 1])
            best = d if best is None else min(best, d)
    return best


def haversine_m(lat1, lng1, lat2, lng2):
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _socrata_rows(src, bbox, since_iso):
    f = src["fields"]
    key = (src["id"], tuple(round(v, 4) for v in bbox), since_iso[:10])
    with _INCIDENT_LOCK:
        hit = _INCIDENT_CACHE.get(key)
        if hit and time.time() - hit[0] < 1200:
            return hit[1]
    w, s_, e, n = bbox
    where = (f"{f['lat']} between {s_:.6f} and {n:.6f} and {f['lon']} between {w:.6f} and {e:.6f} "
             f"and {f['time']} > '{since_iso}'")
    select = ",".join(v for k, v in f.items())
    params = {"$select": select, "$where": where, "$order": f"{f['time']} DESC", "$limit": "1500"}
    url = f"https://{src['domain']}/resource/{src['dataset']}.json?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20, context=SSL_CONTEXT) as r:
        rows = json.loads(r.read().decode("utf-8"))
    if not isinstance(rows, list):
        raise RuntimeError(str(rows)[:120])
    with _INCIDENT_LOCK:
        _INCIDENT_CACHE[key] = (time.time(), rows)
    return rows


def incidents_for(rec, days=365):
    """Police and fire calls near a parcel over the past `days`, with counts per window."""
    geom = rec.get("geometry")
    center = geometry_center(geom)
    if not center:
        return {"coverage": False, "sources": [], "calls": [], "windows": {}, "note": "The parcel has no location."}
    lat, lng = center
    covering = [s for s in incident_sources() if s.get("bbox") and s["bbox"][0] <= lng <= s["bbox"][2] and s["bbox"][1] <= lat <= s["bbox"][3]]
    out = {"coverage": bool(covering), "sources": [], "calls": [], "windows": {}, "radius": BLOCK_RADIUS_M,
           "fetched": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "errors": []}
    if not covering:
        out["note"] = "No public police or fire call feed covers this address yet."
        return out
    days = max(1, min(int(days or 365), 365))
    since = time.strftime("%Y-%m-%dT00:00:00", time.gmtime(time.time() - days * 86400))
    # Search box: the parcel's bounds padded by the block radius plus a little slack.
    pts = [p for ring in _geom_rings(geom) for p in ring] or [[lng, lat]]
    pad_lat = (BLOCK_RADIUS_M + 15) / 110_540.0
    pad_lng = (BLOCK_RADIUS_M + 15) / (111_320.0 * math.cos(math.radians(lat)) or 1)
    bbox = (min(p[0] for p in pts) - pad_lng, min(p[1] for p in pts) - pad_lat, max(p[0] for p in pts) + pad_lng, max(p[1] for p in pts) + pad_lat)
    calls = []
    for src in covering:
        f = src["fields"]
        entry = {"id": src["id"], "name": src["name"], "agency": src["agency"], "attribution": src.get("attribution"),
                 "homepage": src.get("homepage"), "area": src.get("area")}
        try:
            rows = _socrata_rows(src, bbox, since)
        except Exception as exc:
            entry["error"] = str(exc)[:120]
            out["errors"].append(f"{src['name']}: {str(exc)[:80]}")
            out["sources"].append(entry)
            continue
        latest = None
        for row in rows:
            try:
                plat, plng = float(row.get(f["lat"])), float(row.get(f["lon"]))
            except (TypeError, ValueError):
                continue
            dist = parcel_distance_m(plat, plng, geom)
            if dist is None or dist > BLOCK_RADIUS_M:
                continue
            t = str(row.get(f["time"]) or "")
            latest = max(latest or "", t)
            typ = str(row.get(f["type"]) or "").strip()
            calls.append({
                "time": t[:19], "agency": src["agency"], "source": src["id"],
                "type": typ.lstrip("=").strip(), "category": call_category(typ + " " + str(row.get(f.get("group"), "") or "")),
                "address": str(row.get(f["address"]) or "").strip() or None,
                "disposition": (str(row.get(f["disposition"]) or "").strip() or None) if f.get("disposition") else None,
                "extra": (str(row.get(f["extra"]) or "").strip() or None) if f.get("extra") else None,
                "onParcel": dist == 0.0, "distance": round(dist),
            })
        entry["latest"] = latest
        entry["rows"] = len(rows)
        out["sources"].append(entry)
    calls.sort(key=lambda c: c["time"], reverse=True)
    now = time.time()
    for name, n in CALL_WINDOWS:
        if n > days:
            continue
        cutoff = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now - n * 86400))
        sel = [c for c in calls if c["time"] >= cutoff]
        out["windows"][name] = {
            "total": len(sel),
            "police": sum(1 for c in sel if c["agency"] == "police"),
            "fire": sum(1 for c in sel if c["agency"] == "fire"),
            "onParcel": sum(1 for c in sel if c["onParcel"]),
        }
    out["calls"] = calls[:400]
    out["days"] = days
    areas = sorted({s.get("area") for s in covering if s.get("area")})
    out["note"] = ("Calls are published to the hundred block, so a call is matched to this parcel by its coordinates: "
                   "“on this parcel” when the point falls inside the boundary, otherwise within %d m (“on this block”). "
                   "Feeds cover %s." % (int(BLOCK_RADIUS_M), ", ".join(areas) or "the listed agencies"))
    return out


def score_for(rec, progress=None, news_query=None):
    sid = (rec.get("source") or {}).get("id")
    if not sid:
        raise ValueError("parcel.source.id is required")
    src = REGRID_SOURCE if sid == "regrid" else next((s for s in sources() if s["id"] == sid), None)
    if not src:
        raise ValueError("Unknown source")
    progress = progress or Progress()
    cfg = src.get("details") or {}
    ident = (rec.get("attributes") or {}).get(cfg.get("idField")) if cfg else None
    center = geometry_center(rec.get("geometry"))
    want_details = ident not in (None, "")
    want_neighbors = bool(center and src.get("type", "arcgis") == "arcgis" and src.get("url"))
    progress.start("Gathering evidence", total=1 + want_details + want_neighbors + 1 + 1 + 1 + (1 if ANTHROPIC_KEY else 0) + 1)
    progress.step("Read the parcel record")

    def details():
        if not want_details:
            return None
        try:
            d = fetch_details(src, str(ident))
            progress.step("Read the auditor's tables")
            return d
        except Exception:
            progress.step("Auditor's site unavailable")
            return None

    def neighbors():
        if not want_neighbors:
            return []
        try:
            n = arcgis_neighbors(src, *center)
            progress.step(f"Compared with {len(n)} nearby parcels")
            return n
        except Exception:
            progress.step("Neighbor comparison unavailable")
            return []

    def osm():
        out = osm_distress_features(rec.get("geometry"))
        return out

    def calls():
        try:
            return incidents_for(rec, 365)
        except Exception as exc:
            return {"coverage": False, "error": str(exc)[:120], "calls": [], "windows": {}, "sources": []}

    pool = ThreadPoolExecutor(max_workers=5)
    d, n, o, k = pool.submit(details), pool.submit(neighbors), pool.submit(osm), pool.submit(calls)
    details_data, neighbor_data = d.result(), n.result()
    extra = supplement_sections(rec.get("attributes"))
    if extra:
        details_data = dict(details_data or {"sections": [], "photos": []})
        details_data["sections"] = list(details_data.get("sections", [])) + extra
    vision = None
    if ANTHROPIC_KEY:
        progress.start("Looking at current and older aerial imagery with Claude")
        try:
            vision = vision_assess(rec, src, details_data)
            progress.step("Photo assessment done" if (vision or {}).get("status") == "ok" else "Photo assessment unavailable")
        except Exception as exc:
            vision = {"status": "error", "error": str(exc)}
            progress.step("Photo assessment failed")
    try:
        osm_data = o.result(timeout=8)       # public Overpass mirrors are slow or down at times: don't hold the score for them
        progress.step("Checked OpenStreetMap" if osm_data is not None else "OpenStreetMap unavailable")
    except FuturesTimeout:
        osm_data = None                      # the lookup keeps running and lands in _OSM_CACHE for the next request
        progress.step("OpenStreetMap is slow; skipped it")
    try:
        wiki_els = wikipedia_elements(rec)   # independent of Overpass
    except Exception:
        wiki_els = []
    if osm_data is None:
        osm_data = wiki_els + [{"type": "_osm_unavailable"}] if wiki_els else None
    else:
        seen_titles = {(el.get("wiki") or {}).get("title") for el in osm_data}
        osm_data = osm_data + [w for w in wiki_els if w["wiki"].get("title") not in seen_titles]
    pool.shutdown(wait=False)
    progress.start("Searching the news")
    try:
        news = news_for(rec, news_query, osm_data)
        progress.step(f"Found {news['signal']['count']} news article{'s' if news['signal']['count'] != 1 else ''}" if news.get("query") else "Nothing to search the news for")
    except Exception as exc:
        news = {"error": str(exc), "articles": [], "signal": news_signal([])}
        progress.step("News search failed")
    try:
        calls_data = k.result(timeout=12)
        if calls_data.get("coverage"):
            y = (calls_data.get("windows") or {}).get("year") or {}
            progress.step(f"Read {y.get('total', 0)} police and fire calls from the past year")
        else:
            progress.step("No police or fire call feed here")
    except FuturesTimeout:
        calls_data = None
        progress.step("Call feeds are slow; skipped them")
    progress.start("Weighing the factors")
    result = score_parcel(src, rec, details_data, neighbor_data, osm_data, vision, news, calls_data)
    result["news"] = {k: news.get(k) for k in ("query", "chosen", "candidates", "place", "articles", "total", "signal", "errors", "note", "error")}
    if calls_data is not None:
        result["calls"] = {k: calls_data.get(k) for k in ("coverage", "windows", "sources", "note", "error")}
    progress.step("Scored")
    return result


class Handler(BaseHTTPRequestHandler):
    server_version = "ParcelExplorer/0.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s  %s\n" % (time.strftime("%H:%M:%S"), fmt % args))

    def send_json(self, obj, status=200, headers=()):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def send_bytes(self, body, ctype, status=200, cache="public, max-age=3600"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(body)

    # -- hosting helpers ---------------------------------------------------------
    def strip_base(self, path):
        """Map the request path to the app's own path space, honouring BASE_PATH.
        Returns None (after responding) when the request is outside the app."""
        if not BASE_PATH:
            # Served at the root (parcels.connorcarto.com) but reached through a
            # forwarder that keeps the /parcels path: fold it back to the root.
            if path == "/parcels" or path.startswith("/parcels/"):
                self.send_response(302)
                self.send_header("Location", "/" + path[len("/parcels/"):] if path.startswith("/parcels/") else "/")
                self.end_headers()
                return None
            return path
        if path == BASE_PATH:
            self.send_response(302)
            self.send_header("Location", BASE_PATH + "/")
            self.end_headers()
            return None
        if path.startswith(BASE_PATH + "/"):
            return path[len(BASE_PATH):]
        if path in ("/", "/index.html"):
            # The bare domain: a small landing page that links to the app.
            landing = WEB / "landing.html"
            if landing.is_file():
                self.send_bytes(landing.read_bytes(), "text/html; charset=utf-8", cache="no-cache")
                return None
            self.send_response(302)
            self.send_header("Location", BASE_PATH + "/")
            self.end_headers()
            return None
        self.send_json({"error": f"This server serves Parcel Explorer under {BASE_PATH}/"}, 404)
        return None

    def authorized(self):
        if not SITE_PASSWORD:
            return True
        header = self.headers.get("Authorization", "")
        try:
            kind, _, token = header.partition(" ")
            user, _, pw = base64.b64decode(token).decode("utf-8").partition(":")
            if kind.lower() == "basic" and user == SITE_USER and pw == SITE_PASSWORD:
                return True
        except Exception:
            pass
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Parcel Explorer"')
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"Parcel Explorer: sign in required")
        return False

    def client_ip(self):
        fwd = self.headers.get("X-Forwarded-For", "")
        return (fwd.split(",")[0].strip() if fwd else "") or self.client_address[0]

    def unlocked(self):
        """True when the browser carries the unlock cookie for the current password."""
        if not BYPASS_PASSWORD:
            return False
        jar = SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
        except Exception:
            return False
        morsel = jar.get(UNLOCK_COOKIE)
        return bool(morsel) and hmac.compare_digest(morsel.value, unlock_token())

    def handle_unlock(self, body):
        """POST /api/unlock {password}: set the exemption cookie when the password matches.
        Ten wrong tries per address per 10 minutes, then a cool-down."""
        if not BYPASS_PASSWORD:
            return self.send_json({"error": "This server has no unlock password."}, 404)
        now, ip = time.time(), self.client_ip()
        with _RATE_LOCK:
            tries = [t for t in _UNLOCK_TRIES.get(ip, []) if now - t < 600]
            _UNLOCK_TRIES[ip] = tries
            if len(tries) >= 10:
                return self.send_json({"error": "Too many wrong passwords; try again in a few minutes."}, 429)
        pw = str((body or {}).get("password") or "")
        if not hmac.compare_digest(pw.encode("utf-8"), BYPASS_PASSWORD.encode("utf-8")):
            time.sleep(0.5)
            with _RATE_LOCK:
                _UNLOCK_TRIES.setdefault(ip, []).append(now)
            return self.send_json({"error": "Wrong password."}, 401)
        secure = self.headers.get("X-Forwarded-Proto", "").lower() == "https"
        cookie = f"{UNLOCK_COOKIE}={unlock_token()}; Path={BASE_PATH or '/'}; Max-Age={365 * 86400}; HttpOnly; SameSite=Lax" + ("; Secure" if secure else "")
        return self.send_json({"ok": True, "unlocked": True}, headers=[("Set-Cookie", cookie)])

    def within_rate_limit(self):
        """A small per-IP budget for the calls that hit outside services or cost money.
        A browser that has entered the unlock password is exempt."""
        if not RATE_LIMIT or self.unlocked():
            return True
        now, ip = time.time(), self.client_ip()
        with _RATE_LOCK:
            hits = [t for t in _RATE_HITS.get(ip, []) if now - t < 600]
            if len(hits) >= RATE_LIMIT:
                _RATE_HITS[ip] = hits
                self.send_json({"error": f"Too many requests from this address ({RATE_LIMIT} per 10 minutes); try again in a few minutes.",
                                "limited": True, "limit": RATE_LIMIT, "unlock": bool(BYPASS_PASSWORD)}, 429)
                return False
            hits.append(now)
            _RATE_HITS[ip] = hits
        return True

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        try:
            path = self.strip_base(parsed.path)
            if path is None or not self.authorized():
                return
            if path.startswith("/api/"):
                if path in ("/api/parcel/details", "/api/parcel/details/stream", "/api/owner/logo") and not self.within_rate_limit():
                    return
                return self.handle_api(path, q)
            return self.serve_static(path)
        except ValueError as exc:
            return self.send_json({"error": str(exc)}, 400)
        except urllib.error.URLError as exc:
            return self.send_json({"error": f"Upstream request failed: {exc.reason}"}, 502)
        except Exception as exc:  # keep the dev server alive and surface the error
            return self.send_json({"error": str(exc)}, 500)

    def stream_ndjson(self, work):
        """Run work(emit) while streaming {"progress": …} lines, then one
        {"result": …} or {"error": …} line. The connection closing ends the body."""
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        lock = threading.Lock()

        def emit(obj):
            with lock:
                try:
                    self.wfile.write((json.dumps(obj) + "\n").encode())
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
        try:
            emit({"result": work(emit)})
        except Exception as exc:
            emit({"error": str(exc)})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(n, 4_000_000)).decode("utf-8") or "{}") if n else {}
            path = self.strip_base(parsed.path)
            if path is None or not self.authorized():
                return
            if path == "/api/unlock":
                return self.handle_unlock(body)
            if not self.within_rate_limit():
                return
            parsed = parsed._replace(path=path)
            if parsed.path == "/api/parcel/score/stream":
                rec, nq = body.get("parcel") or {}, (body.get("newsQuery") or "").strip() or None
                return self.stream_ndjson(lambda emit: score_for(rec, Progress(emit), nq))
            if parsed.path == "/api/parcel/score":
                return self.send_json(score_for(body.get("parcel") or {}, None, (body.get("newsQuery") or "").strip() or None))
            if parsed.path == "/api/news":
                rec, nq = body.get("parcel") or {}, (body.get("q") or "").strip() or None
                return self.send_json(news_for(rec, nq))
            if parsed.path == "/api/incidents":
                return self.send_json(incidents_for(body.get("parcel") or {}, body.get("days") or 365))
            return self.send_json({"error": "Not found"}, 404)
        except ValueError as exc:
            return self.send_json({"error": str(exc)}, 400)
        except urllib.error.URLError as exc:
            return self.send_json({"error": f"Upstream request failed: {exc.reason}"}, 502)
        except Exception as exc:
            return self.send_json({"error": str(exc)}, 500)

    def point_from(self, q):
        try:
            return float(q["lat"]), float(q["lng"])
        except (KeyError, ValueError):
            raise ValueError("lat and lng query parameters are required, e.g. ?lat=39.99&lng=-83.01")

    def handle_api(self, path, q):
        if path == "/api/sources":
            return self.send_json({
                "sources": [public_source(s) for s in sources()],
                "capabilities": {"streetview": bool(GOOGLE_KEY), "regrid": bool(REGRID_KEY), "vision": bool(ANTHROPIC_KEY),
                                 "rateLimit": RATE_LIMIT, "unlock": bool(BYPASS_PASSWORD), "unlocked": self.unlocked(),
                                 "incidents": [s["id"] for s in incident_sources()]},
            })

        if path == "/api/parcel":
            lat, lng = self.point_from(q)
            rec, tried = find_parcel(lat, lng)
            if rec:
                return self.send_json({"parcel": rec, "tried": tried})
            if tried:
                hint = "The data sources covering this spot returned no parcel here (water, right-of-way, or a gap in their data)."
            else:
                hint = ("No configured data source covers this location yet. Add the county's ArcGIS parcel "
                        "layer to sources.json, or set REGRID_API_KEY in .env for nationwide coverage.")
            return self.send_json({"error": hint, "tried": tried}, 404)

        if path == "/api/parcel/by-id":
            src = next((s for s in sources() if s["id"] == q.get("source")), None)
            if not src:
                return self.send_json({"error": "Unknown source"}, 400)
            recs = arcgis_by_apn(src, q.get("apn", "").strip())
            return self.send_json({"parcels": recs})

        if path in ("/api/parcel/details", "/api/parcel/details/stream"):
            src = next((s for s in sources() if s["id"] == q.get("source")), None)
            if not src:
                return self.send_json({"error": "Unknown source"}, 400)
            ident = q.get("id", "").strip()
            if not ident:
                return self.send_json({"error": "id is required"}, 400)
            if path.endswith("/stream"):
                return self.stream_ndjson(lambda emit: fetch_details(src, ident, Progress(emit)))
            return self.send_json(fetch_details(src, ident))

        if path == "/api/photos/fetch":
            # Proxy a photo from the auditor's site (some block hot-linking); host must
            # match that source's details configuration.
            src = next((s for s in sources() if s["id"] == q.get("source")), None)
            url = q.get("url", "")
            if not src or not details_photo_allowed(src, url):
                return self.send_json({"error": "Photo host not allowed"}, 403)
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(),
                                                 urllib.request.HTTPSHandler(context=SSL_CONTEXT))
            with opener.open(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 " + UA}), timeout=30) as r:
                body, ctype = r.read(), r.headers.get("Content-Type", "image/jpeg")
            if not ctype.startswith("image/"):
                return self.send_json({"error": "Not an image"}, 502)
            return self.send_bytes(body, ctype)

        if path == "/api/owner/logo":
            name = q.get("name", "").strip()
            if not name:
                return self.send_json({"error": "name is required"}, 400)
            data = lookup_owner_logo(name, q.get("state", "").strip() or None)
            if data.get("logo"):
                data = dict(data, image="/api/owner/logo-image?url=" + urllib.parse.quote(data["logo"], safe=""))
            return self.send_json(data)

        if path == "/api/owner/logo-image":
            url = q.get("url", "")
            if urllib.parse.urlsplit(url).netloc not in LOGO_IMAGE_HOSTS:
                return self.send_json({"error": "Image host not allowed"}, 403)
            body, ctype = http_get(url, timeout=30)
            if not ctype.startswith("image/"):
                return self.send_json({"error": "Not an image"}, 502)
            return self.send_bytes(body, ctype, cache="public, max-age=86400")

        if path == "/api/imagery":
            lat, lng = self.point_from(q)
            return self.send_json({"layers": imagery_at(lat, lng)})

        if path == "/api/search":
            text = q.get("q", "").strip()
            if not text:
                return self.send_json({"results": []})
            return self.send_json({"results": geocode(text)})

        if path == "/api/photos/streetview":
            lat, lng = self.point_from(q)
            if not GOOGLE_KEY:
                return self.send_json({"error": "GOOGLE_MAPS_API_KEY not set"}, 404)
            img = streetview_image(lat, lng)
            if not img:
                return self.send_json({"error": "No Street View imagery near this parcel"}, 404)
            return self.send_bytes(img[0], img[1])

        return self.send_json({"error": "Not found"}, 404)

    def serve_static(self, path):
        rel = urllib.parse.unquote(path.lstrip("/")) or "index.html"
        target = (WEB / rel).resolve()
        if WEB.resolve() not in target.parents and target != WEB.resolve():
            return self.send_json({"error": "Forbidden"}, 403)
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            return self.send_json({"error": "Not found"}, 404)
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype == "application/javascript":
            ctype += "; charset=utf-8"
        body = target.read_bytes()
        if target.name == "index.html":
            # Relative URLs in the page resolve against the app's root, wherever it is mounted.
            body = body.replace(b"<head>", f'<head>\n  <base href="{BASE_PATH}/">'.encode(), 1)
        return self.send_bytes(body, ctype, cache="no-cache")


def keep_warm():
    """Requests the server's own public URL every 10 minutes. Hosts that stop idle
    free instances count that as traffic, so the next visitor skips the cold start."""
    def loop():
        time.sleep(60)
        while True:
            try:
                req = urllib.request.Request(KEEP_WARM_URL, headers={"User-Agent": UA + " keep-warm"})
                with urllib.request.urlopen(req, timeout=60, context=SSL_CONTEXT) as r:
                    r.read(512)
            except Exception as exc:
                sys.stderr.write("keep-warm: %s\n" % exc)
            time.sleep(600)
    threading.Thread(target=loop, name="keep-warm", daemon=True).start()


def main():
    mimetypes.add_type("application/javascript", ".js")
    if KEEP_WARM_URL:
        keep_warm()
        print(f"  Keep-warm: requesting {KEEP_WARM_URL} every 10 minutes")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    print(f"Parcel Explorer  ->  http://{'localhost' if HOST in ('127.0.0.1', 'localhost') else HOST}:{PORT}{BASE_PATH}/")
    if SITE_PASSWORD:
        print(f"  Sign-in required (user '{SITE_USER}')")
    if RATE_LIMIT:
        print(f"  Rate limit: {RATE_LIMIT} expensive calls per address per 10 minutes" + (", unlock password set" if BYPASS_PASSWORD else ""))
    print(f"  {len(sources())} parcel source(s) loaded from sources.json")
    print(f"  Street View photos: {'on' if GOOGLE_KEY else 'off (set GOOGLE_MAPS_API_KEY in .env)'}")
    print(f"  Nationwide fallback (Regrid): {'on' if REGRID_KEY else 'off (set REGRID_API_KEY in .env)'}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
