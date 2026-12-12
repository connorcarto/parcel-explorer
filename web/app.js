/* Parcel Explorer front end. Plain browser JavaScript + Leaflet; no build step. */

const SUMMARY_LABELS = {
  address: 'Site address', owner: 'Owner', apn: 'Parcel number', county: 'County',
  landUse: 'Land use', propertyClass: 'Property class', zoning: 'Zoning',
  acres: 'Acres', yearBuilt: 'Year built', sqft: 'Building sq ft', units: 'Units',
  bedrooms: 'Bedrooms', bathrooms: 'Bathrooms',
  landValue: 'Land value', improvementValue: 'Improvement value', totalValue: 'Total value',
  annualTaxes: 'Annual taxes', saleDate: 'Last sale date', salePrice: 'Last sale price', neighborhood: 'Neighborhood',
  taxDistrict: 'Tax district', school: 'School district', mailing: 'Mailing address',
  legal: 'Legal description',
};
const MONEY_KEYS = new Set(['landValue', 'improvementValue', 'totalValue', 'salePrice', 'annualTaxes']);
const WIDE_KEYS = new Set(['address', 'owner', 'mailing', 'legal', 'landUse']);
const fmtMoney = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 });
const fmtNum = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 });

const $ = (sel) => document.querySelector(sel);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

// The app may be mounted under a path (connorcarto.com/parcels); the server puts a
// <base> tag in the page, and every app URL is built from it.
const ROOT = (() => { const b = document.querySelector('base'); return b ? new URL(b.href).pathname.replace(/\/?$/, '/') : '/'; })();
const url = (path) => (path.startsWith('/') ? ROOT + path.slice(1) : path);

async function api(path, body) {
  const full = url(path);
  const res = await fetch(full, body === undefined ? undefined
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const data = await res.json().catch(() => ({}));
  if (res.status === 429 && data.limited && await offerUnlock(data)) return api(path, body);
  if (!res.ok) throw Object.assign(new Error(data.error || res.statusText), { data });
  return data;
}

// ---------------------------------------------------------------------------
// Rate limit: the server allows a budget of expensive calls per address. When a
// call is refused it says whether an unlock password exists; if so, a glass
// prompt asks for it, the server answers with an exemption cookie, and the call
// that was refused is retried. One prompt at a time: concurrent refusals share it.
// ---------------------------------------------------------------------------
let unlockPending = null;
function offerUnlock(data) {
  if (!data.unlock) return Promise.resolve(false);
  if (unlockPending) return unlockPending;
  unlockPending = new Promise((resolve) => {
    const wrap = document.createElement('div');
    wrap.className = 'unlock-backdrop';
    wrap.innerHTML = `
      <form class="unlock glass" autocomplete="off">
        <h3>Request limit reached</h3>
        <p>This address has used its ${data.limit || ''} expensive requests for the last 10 minutes.
           Wait a few minutes, or enter the owner password to lift the limit on this browser.</p>
        <label class="unlock-field"><span>Owner password</span>
          <input type="password" name="password" autocomplete="current-password" required autofocus></label>
        <div class="unlock-msg" aria-live="polite"></div>
        <div class="unlock-actions">
          <button type="button" class="btn secondary" data-act="later">Not now</button>
          <button type="submit" class="btn">Unlock</button>
        </div>
      </form>`;
    const form = wrap.querySelector('form');
    const msg = wrap.querySelector('.unlock-msg');
    const finish = (ok) => { wrap.remove(); unlockPending = null; resolve(ok); };
    wrap.querySelector('[data-act="later"]').onclick = () => finish(false);
    wrap.addEventListener('click', (e) => { if (e.target === wrap) finish(false); });
    form.onsubmit = async (e) => {
      e.preventDefault();
      const btn = form.querySelector('[type="submit"]');
      btn.disabled = true; msg.textContent = 'Checking…';
      try {
        const res = await fetch(url('/api/unlock'), { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ password: form.password.value }) });
        const out = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(out.error || res.statusText);
        state.capabilities.unlocked = true;
        finish(true);
      } catch (err) {
        msg.textContent = err.message; btn.disabled = false; form.password.select();
      }
    };
    document.body.appendChild(wrap);
    setTimeout(() => form.password.focus(), 50);
  });
  return unlockPending;
}

// Streamed variant: the server sends one JSON object per line, {"progress": …}
// as it works and {"result": …} (or {"error": …}) at the end.
async function apiStream(path, body, onProgress) {
  const full = url(path);
  const res = await fetch(full, body === undefined ? undefined
    : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  if (!res.ok || !res.body) {
    const data = await res.json().catch(() => ({}));
    if (res.status === 429 && data.limited && await offerUnlock(data)) return apiStream(path, body, onProgress);
    throw new Error(data.error || res.statusText);
  }
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = '', result, error;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, i).trim();
      buf = buf.slice(i + 1);
      if (!line) continue;
      let msg;
      try { msg = JSON.parse(line); } catch { continue; }
      if (msg.progress && onProgress) onProgress(msg.progress);
      if (msg.result !== undefined) result = msg.result;
      if (msg.error) error = msg.error;
    }
  }
  if (error) throw new Error(error);
  if (result === undefined) throw new Error('the server closed the connection before finishing');
  return result;
}

// Progress bar with the current step underneath.
function progressHtml(title, step = 'Starting…') {
  return `
    <div class="progress" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0">
      <div class="progress-head"><span class="progress-title">${esc(title)}</span><span class="progress-count"></span></div>
      <div class="progress-track"><span class="progress-fill"></span></div>
      <div class="progress-step">${esc(step)}</div>
    </div>`;
}
function updateProgress(root, p) {
  const el = root && root.querySelector('.progress');
  if (!el) return;
  const pct = p.total ? Math.min(100, Math.round((100 * p.done) / p.total)) : 0;
  el.classList.toggle('indeterminate', !p.total || p.done === 0);
  el.querySelector('.progress-fill').style.width = `${Math.max(pct, 4)}%`;
  el.querySelector('.progress-step').textContent = p.step;
  el.querySelector('.progress-count').textContent = p.total ? `${Math.min(p.done, p.total)} of ${p.total}` : '';
  el.setAttribute('aria-valuenow', pct);
}

// ---------------------------------------------------------------------------
// Appearance: dark (default), light, or auto (follow the system).
// ---------------------------------------------------------------------------
const THEMES = ['dark', 'light', 'auto'];
const systemDark = window.matchMedia('(prefers-color-scheme: dark)');
function themeSetting() {
  const t = localStorage.getItem('theme');
  return THEMES.includes(t) ? t : 'dark';
}
function applyTheme() {
  const setting = themeSetting();
  const resolved = setting === 'auto' ? (systemDark.matches ? 'dark' : 'light') : setting;
  document.documentElement.dataset.theme = resolved;
  document.documentElement.style.colorScheme = resolved;
  for (const b of document.querySelectorAll('.seg[data-role="theme"] button')) b.classList.toggle('on', b.dataset.value === setting);
}
function setTheme(t) { localStorage.setItem('theme', t); applyTheme(); }
systemDark.addEventListener('change', applyTheme);
applyTheme();

// ---------------------------------------------------------------------------
// Glass: the displacement map behind the #lg-refract filter. Neutral grey in the
// middle; near the rim each pixel points inward with strength rising toward the
// edge, so the backdrop bends like it would through thick, rounded glass. One
// 256px map is stretched over every surface by the filter.
// ---------------------------------------------------------------------------
(function drawRefractionMap() {
  const el = document.getElementById('lg-refract-map');
  if (!el) return;
  // WebKit (Safari, the Mac app's web view) parses url() in backdrop-filter but
  // then renders no backdrop effect at all, leaving the glass clear instead of
  // frosted. Chromium is the engine that draws it, so only there do we opt in;
  // everyone else keeps the plain blur from style.css.
  const chromium = /Chrom(e|ium)\//.test(navigator.userAgent);
  if (!chromium || !window.CSS || !CSS.supports('backdrop-filter', 'url(#x)')) return;
  document.documentElement.classList.add('refract');
  const N = 256, band = 0.16;               // rim band as a fraction of the shorter side
  const c = document.createElement('canvas');
  c.width = c.height = N;
  const ctx = c.getContext('2d');
  const img = ctx.createImageData(N, N);
  for (let y = 0; y < N; y++) {
    for (let x = 0; x < N; x++) {
      const u = (x + 0.5) / N, v = (y + 0.5) / N;              // 0..1
      const dl = u, dr = 1 - u, dt = v, db = 1 - v;             // distance to each edge
      let dx = 0, dy = 0;
      const f = (d) => d < band ? Math.pow(1 - d / band, 2.2) : 0;   // 1 at the edge -> 0 at the band
      dx += f(dl) - f(dr);                                     // left edge pushes right (+), right edge pushes left (−)
      dy += f(dt) - f(db);
      const i = (y * N + x) * 4;
      img.data[i] = Math.round(128 + 127 * Math.max(-1, Math.min(1, dx)));
      img.data[i + 1] = Math.round(128 + 127 * Math.max(-1, Math.min(1, dy)));
      img.data[i + 2] = 128;
      img.data[i + 3] = 255;
    }
  }
  ctx.putImageData(img, 0, 0);
  el.setAttribute('href', c.toDataURL('image/png'));
  el.setAttributeNS('http://www.w3.org/1999/xlink', 'xlink:href', c.toDataURL('image/png'));
})();

// ---------------------------------------------------------------------------
// Map
// ---------------------------------------------------------------------------
const map = L.map('map', { zoomControl: false }).setView([39.5, -98.35], 4);
L.control.zoom({ position: 'bottomright' }).addTo(map);
L.control.scale({ imperial: true, metric: false, position: 'bottomleft' }).addTo(map);

// Basemaps: all keyless. ---------------------------------------------------
const ESRI = 'https://server.arcgisonline.com/ArcGIS/rest/services';
const BASEMAPS = {
  streets: { name: 'Streets (OpenStreetMap)', url: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png', maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>' },
  aerial: { name: 'Aerial (Esri, current)', url: `${ESRI}/World_Imagery/MapServer/tile/{z}/{y}/{x}`, maxZoom: 19,
    attribution: 'Imagery &copy; Esri, Maxar, Earthstar Geographics' },
  hybrid: { name: 'Aerial with labels', url: `${ESRI}/World_Imagery/MapServer/tile/{z}/{y}/{x}`, maxZoom: 19,
    attribution: 'Imagery &copy; Esri, Maxar, Earthstar Geographics', labels: true },
  naip: { name: 'Aerial (USGS NAIP)', url: 'https://basemap.nationalmap.gov/arcgis/rest/services/USGSImageryOnly/MapServer/tile/{z}/{y}/{x}', maxZoom: 16,
    attribution: 'USGS The National Map, NAIP' },
  topo: { name: 'Topographic (Esri)', url: `${ESRI}/World_Topo_Map/MapServer/tile/{z}/{y}/{x}`, maxZoom: 19, attribution: 'Esri, HERE, Garmin, USGS, NGA' },
  usgstopo: { name: 'Topographic (USGS)', url: 'https://basemap.nationalmap.gov/arcgis/rest/services/USGSTopo/MapServer/tile/{z}/{y}/{x}', maxZoom: 16,
    attribution: 'USGS The National Map' },
  opentopo: { name: 'OpenTopoMap', url: 'https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png', maxZoom: 17,
    attribution: '&copy; OpenStreetMap, SRTM | &copy; <a href="https://opentopomap.org">OpenTopoMap</a>' },
  esristreets: { name: 'Streets (Esri)', url: `${ESRI}/World_Street_Map/MapServer/tile/{z}/{y}/{x}`, maxZoom: 19, attribution: 'Esri, HERE, Garmin' },
  light: { name: 'Light gray', url: 'https://{s}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}{r}.png', maxZoom: 20,
    attribution: '&copy; OpenStreetMap &copy; <a href="https://carto.com/attributions">CARTO</a>' },
  dark: { name: 'Dark', url: 'https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png', maxZoom: 20,
    attribution: '&copy; OpenStreetMap &copy; <a href="https://carto.com/attributions">CARTO</a>' },
  natgeo: { name: 'National Geographic', url: `${ESRI}/NatGeo_World_Map/MapServer/tile/{z}/{y}/{x}`, maxZoom: 16, attribution: 'Esri, National Geographic' },
};
const labelsLayer = L.tileLayer(`${ESRI}/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}`, { maxZoom: 19, pane: 'overlayPane' });
let basemapLayer = null;
function setBasemap(key) {
  const b = BASEMAPS[key] || BASEMAPS.streets;
  if (basemapLayer) map.removeLayer(basemapLayer);
  basemapLayer = L.tileLayer(b.url, { maxZoom: 19, maxNativeZoom: b.maxZoom, attribution: b.attribution, subdomains: 'abc' }).addTo(map);
  if (b.labels) labelsLayer.addTo(map); else map.removeLayer(labelsLayer);
  localStorage.setItem('basemap.v2', key);
  const sel = $('#basemap-select');
  if (sel && sel.value !== key) sel.value = key;
}
const coverage = L.layerGroup();

// ArcGIS services that are not tiled in Web Mercator: ask the server for an
// image of the current view (MapServer /export or ImageServer /exportImage).
const ArcGISExportLayer = L.Layer.extend({
  initialize(url, options) { this._url = url; L.setOptions(this, options); },
  onAdd(m) { this._map = m; this._overlay = null; m.on('moveend zoomend', this._update, this); this._update(); return this; },
  onRemove(m) { m.off('moveend zoomend', this._update, this); if (this._overlay) m.removeLayer(this._overlay); this._overlay = null; },
  setOpacity(o) { this.options.opacity = o; if (this._overlay) this._overlay.setOpacity(o); },
  _update() {
    const m = this._map; if (!m) return;
    const b = m.getBounds();
    const sw = L.CRS.EPSG3857.project(b.getSouthWest()), ne = L.CRS.EPSG3857.project(b.getNorthEast());
    const size = m.getSize();
    const params = new URLSearchParams({ bbox: `${sw.x},${sw.y},${ne.x},${ne.y}`, bboxSR: '3857', imageSR: '3857',
      size: `${size.x},${size.y}`, format: 'jpg', f: 'image' });
    if (!this._url.endsWith('exportImage')) params.set('transparent', 'false');
    const url = `${this._url}?${params}`;
    const img = L.imageOverlay(url, b, { opacity: this.options.opacity ?? 1, interactive: false, pane: 'tilePane', zIndex: 5 });
    img.once('load', () => { if (this._overlay && this._overlay !== img) this._map.removeLayer(this._overlay); this._overlay = img; });
    img.addTo(m);
  },
});

// Lambert Conformal Conic (2SP) on GRS80, in US survey feet: enough to place
// county tile caches published in State Plane. Add a zone here to support it.
const LCC_ZONES = {
  3735: { lat0: 38, lon0: -82.5, sp1: 38 + 44 / 60, sp2: 40 + 2 / 60, fe: 600000, fn: 0 },          // Ohio South
  102723: 3735,
  3734: { lat0: 39 + 40 / 60, lon0: -82.5, sp1: 40 + 26 / 60, sp2: 41 + 42 / 60, fe: 600000, fn: 0 },  // Ohio North
  102722: 3734,
  2246: { lat0: 37.5, lon0: -84.25, sp1: 37 + 58 / 60, sp2: 38 + 58 / 60, fe: 500000, fn: 0 },       // Kentucky North
  2891: 2246,
  2247: { lat0: 36 + 20 / 60, lon0: -85.75, sp1: 36 + 44 / 60, sp2: 37 + 56 / 60, fe: 500000, fn: 500000 }, // Kentucky South
  2892: 2247,
  3089: { lat0: 36 + 20 / 60, lon0: -85.75, sp1: 37 + 5 / 60, sp2: 38 + 40 / 60, fe: 1500000, fn: 1000000 }, // Kentucky single zone
  3090: 3089,
};
const LCC = (() => {
  const A = 6378137, E2 = 0.00669438002290, E = Math.sqrt(E2), FT = 0.3048006096012192, R = Math.PI / 180;
  const cache = {};
  function zone(wkid) {
    let z = LCC_ZONES[wkid]; if (typeof z === 'number') z = LCC_ZONES[z];
    if (!z) return null;
    if (cache[wkid]) return cache[wkid];
    const m = (p) => Math.cos(p) / Math.sqrt(1 - E2 * Math.sin(p) ** 2);
    const tf = (p) => Math.tan(Math.PI / 4 - p / 2) / ((1 - E * Math.sin(p)) / (1 + E * Math.sin(p))) ** (E / 2);
    const p0 = z.lat0 * R, p1 = z.sp1 * R, p2 = z.sp2 * R;
    const n = (Math.log(m(p1)) - Math.log(m(p2))) / (Math.log(tf(p1)) - Math.log(tf(p2)));
    const F = m(p1) / (n * tf(p1) ** n);
    return (cache[wkid] = { n, F, rho0: A * F * tf(p0) ** n, lon0: z.lon0 * R, fe: z.fe, fn: z.fn, tf });
  }
  return {
    supports: (wkid) => !!zone(wkid),
    forward(wkid, lng, lat) {   // -> [x, y] in US feet
      const P = zone(wkid); const rho = A * P.F * P.tf(lat * R) ** P.n; const th = P.n * (lng * R - P.lon0);
      return [(P.fe + rho * Math.sin(th)) / FT, (P.fn + P.rho0 - rho * Math.cos(th)) / FT];
    },
    inverse(wkid, x, y) {       // -> L.LatLng
      const P = zone(wkid); const dx = x * FT - P.fe, dy = P.rho0 - (y * FT - P.fn);
      const rho = Math.sign(P.n) * Math.hypot(dx, dy); const tp = (rho / (A * P.F)) ** (1 / P.n);
      const lng = Math.atan2(dx, dy) / P.n + P.lon0; let lat = Math.PI / 2 - 2 * Math.atan(tp);
      for (let i = 0; i < 6; i++) lat = Math.PI / 2 - 2 * Math.atan(tp * ((1 - E * Math.sin(lat)) / (1 + E * Math.sin(lat))) ** (E / 2));
      return L.latLng(lat / R, lng / R);
    },
  };
})();

// A tile cache published in State Plane, drawn onto a canvas with each tile
// warped (affine, from its three corners) into the map's Web Mercator view.
const ReprojectedTileLayer = L.Layer.extend({
  initialize(item, options) { this._item = item; this._tiles = new Map(); L.setOptions(this, options); },
  onAdd(m) {
    this._map = m;
    this._canvas = L.DomUtil.create('canvas', 'leaflet-reproj-layer leaflet-zoom-hide');
    this._canvas.style.position = 'absolute'; this._canvas.style.pointerEvents = 'none';
    this._canvas.style.opacity = this.options.opacity ?? 1;
    m.getPanes().tilePane.appendChild(this._canvas);
    m.on('moveend zoomend resize', this._redraw, this);
    m.on('zoomstart', this._hide, this);
    this._redraw();
    return this;
  },
  onRemove(m) { m.off('moveend zoomend resize', this._redraw, this); m.off('zoomstart', this._hide, this); L.DomUtil.remove(this._canvas); },
  setOpacity(o) { this.options.opacity = o; if (this._canvas) this._canvas.style.opacity = o; },
  _hide() { if (this._canvas) this._canvas.style.visibility = 'hidden'; },
  _redraw() {
    const m = this._map, it = this._item, size = m.getSize();
    const topLeft = m.containerPointToLayerPoint([0, 0]);
    L.DomUtil.setPosition(this._canvas, topLeft);
    this._canvas.width = size.x; this._canvas.height = size.y; this._canvas.style.visibility = '';
    const ctx = this._canvas.getContext('2d');
    ctx.clearRect(0, 0, size.x, size.y);
    // Pick the LOD closest to the map's ground resolution (feet per screen pixel).
    const b = m.getBounds();
    const metersPerPx = 40075016.686 * Math.cos(m.getCenter().lat * Math.PI / 180) / (256 * 2 ** m.getZoom());
    const wantRes = metersPerPx / 0.3048006096;
    const maxLevel = this._maxLevel ?? (it.maxLOD ?? Infinity);
    const usable = it.lods.filter((l) => l.level <= maxLevel);
    if (!usable.length) return;
    const lod = usable.reduce((best, l) => (Math.abs(Math.log(l.resolution / wantRes)) < Math.abs(Math.log(best.resolution / wantRes)) ? l : best), usable[0]);
    const res = lod.resolution, T = it.tileSize, span = res * T;
    // State Plane bbox of the view (project all four corners).
    const corners = [b.getNorthWest(), b.getNorthEast(), b.getSouthWest(), b.getSouthEast()].map((c) => LCC.forward(it.wkid, c.lng, c.lat));
    const xs = corners.map((c) => c[0]), ys = corners.map((c) => c[1]);
    const c0 = Math.floor((Math.min(...xs) - it.origin.x) / span), c1 = Math.floor((Math.max(...xs) - it.origin.x) / span);
    const r0 = Math.floor((it.origin.y - Math.max(...ys)) / span), r1 = Math.floor((it.origin.y - Math.min(...ys)) / span);
    if ((c1 - c0 + 1) * (r1 - r0 + 1) > 400) return;  // too far out for this cache
    const gen = (this._gen = (this._gen || 0) + 1);
    for (let row = r0; row <= r1; row++) for (let col = c0; col <= c1; col++) {
      const key = `${lod.level}/${row}/${col}`;
      const x0 = it.origin.x + col * span, y0 = it.origin.y - row * span;
      const draw = (img) => {
        if (gen !== this._gen) return;
        const ul = m.latLngToContainerPoint(LCC.inverse(it.wkid, x0, y0));
        const ur = m.latLngToContainerPoint(LCC.inverse(it.wkid, x0 + span, y0));
        const ll = m.latLngToContainerPoint(LCC.inverse(it.wkid, x0, y0 - span));
        ctx.setTransform((ur.x - ul.x) / T, (ur.y - ul.y) / T, (ll.x - ul.x) / T, (ll.y - ul.y) / T, ul.x, ul.y);
        ctx.drawImage(img, 0, 0, T, T);
        ctx.setTransform(1, 0, 0, 1, 0, 0);
      };
      let img = this._tiles.get(key);
      if (img && img.complete && img.naturalWidth) { draw(img); continue; }
      if (!img) {
        img = new Image();
        img.src = it.tileUrl.replace('{z}', lod.level).replace('{y}', row).replace('{x}', col);
        this._tiles.set(key, img);
        if (this._tiles.size > 600) this._tiles.delete(this._tiles.keys().next().value);
      }
      img.addEventListener('load', () => draw(img), { once: true });
      img.addEventListener('error', () => {
        // Caches are often built only down to some level: drop to the next coarser one.
        this._tiles.delete(key);
        if (gen === this._gen && lod.level > usable[0].level && (this._maxLevel ?? Infinity) >= lod.level) {
          this._maxLevel = lod.level - 1;
          this._redraw();
        }
      }, { once: true });
    }
  },
});

// Historic imagery picker ------------------------------------------------------
const imagery = { layers: [], current: null, layerObj: null, opacity: 1 };
function makeImageryLayer(item) {
  if (item.mode === 'tile') {
    return L.tileLayer(item.tileUrl, { maxZoom: 21, minNativeZoom: item.minZoom, maxNativeZoom: item.maxZoom, attribution: item.attribution, opacity: imagery.opacity, zIndex: 5 });
  }
  if (item.mode === 'tile-reproject' && LCC.supports(item.wkid)) {
    return new ReprojectedTileLayer(item, { opacity: imagery.opacity, attribution: item.attribution });
  }
  return new ArcGISExportLayer(item.exportUrl, { opacity: imagery.opacity, attribution: item.attribution });
}
function setImagery(id) {
  if (imagery.layerObj) { map.removeLayer(imagery.layerObj); imagery.layerObj = null; }
  imagery.current = id || null;
  const item = imagery.layers.find((l) => l.id === id);
  $('#imagery-opacity').hidden = !item;
  $('#imagery-attrib').textContent = item ? item.attribution : '';
  if (!item) return;
  imagery.layerObj = makeImageryLayer(item).addTo(map);
}
let imageryTimer = null;
async function refreshImagery() {
  const c = map.getCenter();
  try {
    const { layers } = await api(`/api/imagery?lat=${c.lat.toFixed(4)}&lng=${c.lng.toFixed(4)}`);
    imagery.layers = layers;
  } catch (err) { return; }
  const sel = $('#imagery-select');
  const groups = {};
  for (const l of imagery.layers) (groups[l.group] = groups[l.group] || []).push(l);
  sel.innerHTML = '<option value="">Current (basemap)</option>' + Object.keys(groups).map((g) =>
    `<optgroup label="${esc(g)}">${groups[g].map((l) => `<option value="${esc(l.id)}">${esc(l.label)}</option>`).join('')}</optgroup>`).join('');
  if (imagery.current && imagery.layers.some((l) => l.id === imagery.current)) sel.value = imagery.current;
  else if (imagery.current) { setImagery(null); sel.value = ''; }
  $('#imagery-count').textContent = imagery.layers.length ? `${imagery.layers.length} years here` : 'none here';
}
map.on('moveend', () => { clearTimeout(imageryTimer); imageryTimer = setTimeout(refreshImagery, 600); });

// Map control with both pickers.
const MapPicker = L.Control.extend({
  onAdd() {
    const div = L.DomUtil.create('div', 'map-picker leaflet-bar');
    div.innerHTML = `
      <label>Map <select id="basemap-select">${Object.entries(BASEMAPS).map(([k, b]) => `<option value="${k}">${esc(b.name)}</option>`).join('')}</select></label>
      <label>Aerial year <select id="imagery-select"><option value="">Current (basemap)</option></select> <small id="imagery-count"></small></label>
      <label id="imagery-opacity" hidden>Opacity <input id="imagery-opacity-range" type="range" min="0.2" max="1" step="0.1" value="1"></label>
      <label class="cov"><input id="coverage-toggle" type="checkbox"> Data coverage</label>
      <label class="appearance">Appearance
        <span class="seg" data-role="theme" role="group" aria-label="Appearance">
          <button type="button" data-value="dark">Dark</button><button type="button" data-value="light">Light</button><button type="button" data-value="auto">Auto</button>
        </span>
      </label>
      <small id="imagery-attrib"></small>`;
    L.DomEvent.disableClickPropagation(div);
    L.DomEvent.disableScrollPropagation(div);
    return div;
  },
});
new MapPicker({ position: 'topright' }).addTo(map);
$('#basemap-select').addEventListener('change', (e) => setBasemap(e.target.value));
$('#imagery-select').addEventListener('change', (e) => setImagery(e.target.value));
$('#imagery-opacity-range').addEventListener('input', (e) => {
  imagery.opacity = Number(e.target.value);
  if (imagery.layerObj && imagery.layerObj.setOpacity) imagery.layerObj.setOpacity(imagery.opacity);
});
$('#coverage-toggle').addEventListener('change', (e) => { if (e.target.checked) coverage.addTo(map); else map.removeLayer(coverage); });
for (const b of document.querySelectorAll('.seg[data-role="theme"] button')) b.addEventListener('click', () => setTheme(b.dataset.value));
applyTheme();
// Satellite with labels by default; the key changed when the default did, so an old saved choice doesn't override it.
setBasemap(localStorage.getItem('basemap.v2') || 'hybrid');

const state = { sources: [], capabilities: {}, parcelLayer: null, marker: null, point: null, record: null };
const panel = $('#panel');

// ---------------------------------------------------------------------------
// URL hash: #map=zoom/lat/lng&p=lat,lng  (shareable, survives reload)
// ---------------------------------------------------------------------------
function readHash() {
  const h = new URLSearchParams(location.hash.slice(1));
  const m = (h.get('map') || '').split('/').map(Number);
  const p = (h.get('p') || '').split(',').map(Number);
  return {
    map: m.length === 3 && m.every(Number.isFinite) ? m : null,
    p: p.length === 2 && p.every(Number.isFinite) ? p : null,
  };
}
function writeHash() {
  const c = map.getCenter();
  const h = new URLSearchParams();
  h.set('map', `${map.getZoom()}/${c.lat.toFixed(5)}/${c.lng.toFixed(5)}`);
  if (state.point) h.set('p', `${state.point.lat.toFixed(6)},${state.point.lng.toFixed(6)}`);
  history.replaceState(null, '', '#' + h.toString());
}

// ---------------------------------------------------------------------------
// Lookup
// ---------------------------------------------------------------------------
function setMarker(latlng) {
  if (!state.marker) {
    state.marker = L.circleMarker(latlng, { radius: 6, color: '#fff', weight: 2, fillColor: '#ef4444', fillOpacity: 1 }).addTo(map);
  } else {
    state.marker.setLatLng(latlng);
  }
}

async function lookupPoint(latlng, { fit = false } = {}) {
  state.point = latlng;
  setMarker(latlng);
  writeHash();
  renderLoading(`Looking up the parcel at ${latlng.lat.toFixed(5)}, ${latlng.lng.toFixed(5)}…`);
  try {
    const data = await api(`/api/parcel?lat=${latlng.lat}&lng=${latlng.lng}`);
    showRecord(data.parcel, data.tried, { fit });
  } catch (err) {
    clearParcel();
    renderNoParcel(latlng, err);
  }
}

function clearParcel() {
  if (state.parcelLayer) map.removeLayer(state.parcelLayer);
  state.parcelLayer = null;
  state.record = null;
  nativePost({ type: 'clear' });
}

function showRecord(rec, tried, { fit = false } = {}) {
  clearParcel();
  state.record = rec;
  if (rec.geometry) {
    state.parcelLayer = L.geoJSON(rec.geometry, {
      style: { color: '#f59e0b', weight: 3, fillColor: '#f59e0b', fillOpacity: 0.15 },
    }).addTo(map);
    if (fit) map.fitBounds(state.parcelLayer.getBounds().pad(0.6), { maxZoom: 19 });
  }
  renderRecord(rec, tried || []);
  nativePost(nativeParcelMessage(rec));
}

// ---------------------------------------------------------------------------
// Native host bridge (the Mac app). With ?embed=1 the page hides its own map,
// the host drives selection with window.embed.select(lat, lng), and the page
// reports the selected parcel's outline back through webkit.messageHandlers.
// ---------------------------------------------------------------------------
const EMBED = new URLSearchParams(location.search).get('embed') === '1';
if (EMBED) document.body.classList.add('embed');
function nativePost(msg) {
  try { window.webkit?.messageHandlers?.native?.postMessage(msg); } catch (_) { /* not hosted */ }
}
function nativeParcelMessage(rec) {
  const s = rec.summary || {};
  const polygons = [];
  const g = rec.geometry || {};
  const rings = g.type === 'Polygon' ? [g.coordinates] : g.type === 'MultiPolygon' ? g.coordinates : [];
  for (const poly of rings) if (poly && poly[0]) polygons.push(poly[0].map(([lng, lat]) => [lat, lng]));
  const b = state.parcelLayer ? state.parcelLayer.getBounds() : null;
  return {
    type: 'parcel',
    title: s.address || (s.apn ? `Parcel ${s.apn}` : 'Parcel'),
    lat: b ? b.getCenter().lat : state.point?.lat, lng: b ? b.getCenter().lng : state.point?.lng,
    bounds: b ? { s: b.getSouth(), w: b.getWest(), n: b.getNorth(), e: b.getEast() } : null,
    polygons,
  };
}
window.embed = {
  select(lat, lng) { const ll = L.latLng(lat, lng); map.setView(ll, Math.max(map.getZoom(), 17)); lookupPoint(ll, { fit: true }); },
  showWebMap(on) { document.body.classList.toggle('webmap', !!on); setTimeout(() => map.invalidateSize(), 50); if (on && state.parcelLayer) map.fitBounds(state.parcelLayer.getBounds().pad(0.6), { maxZoom: 19 }); },
  setTheme(t) { setTheme(t); },
  state() { return { point: state.point, hasRecord: !!state.record }; },
};

// ---------------------------------------------------------------------------
// Rendering
// ---------------------------------------------------------------------------
function renderLoading(msg) {
  panel.innerHTML = `<div class="panel-inner"><div class="loading"><span class="spinner"></span>${esc(msg)}</div></div>`;
}

function renderWelcome() {
  const list = state.sources.map((s) => `<li>${esc(s.name)}</li>`).join('');
  panel.innerHTML = `
    <div class="panel-inner welcome">
      <h1>Click any parcel</h1>
      <p>Click the map, or search an address above, to pull the county's assessor record for that parcel:
         boundary, owner, values, sale history, and every field the county publishes, plus photos.</p>
      <h2>Free data loaded</h2>
      <ul>${list || '<li>No sources configured yet — see sources.json</li>'}</ul>
      ${state.capabilities.regrid
        ? '<p class="notice info">Regrid nationwide fallback is <b>on</b>: any US parcel outside the free sources will resolve through Regrid.</p>'
        : '<p class="notice info">Outside these areas, add a county ArcGIS layer to <code>sources.json</code>, or set <code>REGRID_API_KEY</code> in <code>.env</code> for nationwide coverage.</p>'}
      ${state.capabilities.streetview
        ? ''
        : '<p>Street View photos are off. Set <code>GOOGLE_MAPS_API_KEY</code> in <code>.env</code> to show one for each parcel; until then the panel links out to Street View.</p>'}
      <p class="subtitle">Tip: the “Aerial year” picker on the map lists every historic flight available where you are looking, from the county, the state, and Esri's archive. “Data coverage” shows where the record sources reach.</p>
    </div>`;
}

function renderNoParcel(latlng, err) {
  const tried = (err.data && err.data.tried) || [];
  panel.innerHTML = `
    <div class="panel-inner">
      <h1>No parcel found</h1>
      <p class="subtitle">${latlng.lat.toFixed(6)}, ${latlng.lng.toFixed(6)}</p>
      <div class="notice">${esc(err.message || 'Lookup failed')}</div>
      <h2>Look around anyway</h2>
      <div class="links">${externalLinks(latlng)}</div>
      ${triedHtml(tried)}
    </div>`;
}

function externalLinks(latlng) {
  const { lat, lng } = latlng;
  return `
    <a class="btn secondary" target="_blank" rel="noopener" href="https://www.google.com/maps/@?api=1&map_action=pano&viewpoint=${lat},${lng}">Street View ↗</a>
    <a class="btn secondary" target="_blank" rel="noopener" href="https://www.google.com/maps/search/?api=1&query=${lat},${lng}">Google Maps ↗</a>`;
}

function triedHtml(tried) {
  if (!tried.length) return '';
  return `<div class="tried">Sources checked: ${tried.map((t) => `${esc(t.source)} (${esc(t.result)})`).join(' · ')}</div>`;
}

function formatValue(key, v) {
  if (v === null || v === undefined || v === '') return '—';
  if (MONEY_KEYS.has(key)) {
    const n = Number(v);
    return Number.isFinite(n) ? fmtMoney.format(n) : esc(v);
  }
  if (key === 'saleDate' && /^\d{4}-\d{2}-\d{2}[ T]00:00:00/.test(String(v))) return esc(String(v).slice(0, 10));
  if (key === 'acres' || key === 'sqft') {
    const n = Number(v);
    return Number.isFinite(n) ? fmtNum.format(n) : esc(v);
  }
  return esc(v);
}

function aerialUrl(bounds) {
  const c = bounds.getCenter();
  const cos = Math.max(Math.cos((c.lat * Math.PI) / 180), 0.2);
  const DEG_PER_M = 1 / 111320;
  // Esri's cached imagery renders down to roughly 1:1,100, so a 640px-wide export
  // must cover at least ~200 m of ground or it comes back empty. Small lots get
  // extra context rather than a blank image.
  let h = Math.max((bounds.getNorth() - bounds.getSouth()) * 1.8, 140 * DEG_PER_M);
  let w = Math.max((bounds.getEast() - bounds.getWest()) * 1.8 * cos, 230 * DEG_PER_M);
  if (w / h < 1.6) w = h * 1.6; else h = w / 1.6;
  const dLng = w / cos / 2, dLat = h / 2;
  const bbox = [c.lng - dLng, c.lat - dLat, c.lng + dLng, c.lat + dLat].join(',');
  return `https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/export?bbox=${bbox}&bboxSR=4326&imageSR=3857&size=640,400&format=jpg&f=image`;
}

function renderRecord(rec, tried) {
  const s = rec.summary || {};
  const bounds = state.parcelLayer ? state.parcelLayer.getBounds() : L.latLngBounds(state.point, state.point);
  const center = bounds.getCenter();
  const title = s.address || (s.apn ? `Parcel ${s.apn}` : 'Parcel');

  // Photos -----------------------------------------------------------------
  const photos = [];
  if (state.capabilities.streetview) {
    photos.push(`
      <figure>
        <img src="${ROOT}api/photos/streetview?lat=${center.lat}&lng=${center.lng}" alt="Street View of ${esc(title)}"
             onerror="this.closest('figure').remove()">
        <figcaption><span>Google Street View</span>
          <a target="_blank" rel="noopener" href="https://www.google.com/maps/@?api=1&map_action=pano&viewpoint=${center.lat},${center.lng}">open ↗</a></figcaption>
      </figure>`);
  }
  for (const p of rec.photos || []) {
    photos.push(`
      <figure>
        <img src="${esc(p.url)}" alt="${esc(p.label)}" referrerpolicy="no-referrer" onerror="this.closest('figure').remove()">
        <figcaption><span>${esc(p.label)}</span><a target="_blank" rel="noopener" href="${esc(p.url)}">open ↗</a></figcaption>
      </figure>`);
  }
  photos.push(`
    <figure>
      <img src="${aerialUrl(bounds)}" alt="Aerial view of ${esc(title)}" onerror="this.closest('figure').remove()">
      <figcaption><span>Aerial imagery (Esri)</span></figcaption>
    </figure>`);

  // Key facts --------------------------------------------------------------
  const facts = Object.keys(SUMMARY_LABELS)
    .filter((k) => s[k] !== undefined && s[k] !== null && s[k] !== '' && k !== 'address')
    .map((k) => `
      <div class="fact ${WIDE_KEYS.has(k) ? 'wide' : ''}${k === 'owner' ? ' owner' : ''}" ${k === 'owner' ? 'id="fact-owner"' : ''}>
        <dt>${esc(SUMMARY_LABELS[k])}</dt>
        <dd class="${String(s[k]).length > 28 ? 'small' : ''}">${formatValue(k, s[k])}</dd>
      </div>`).join('');

  // Links ------------------------------------------------------------------
  const links = (rec.links || [])
    .map((l) => `<a class="btn" target="_blank" rel="noopener" href="${esc(l.url)}">${esc(l.label)} ↗</a>`)
    .join('');
  const streetLinks = state.capabilities.streetview ? '' : externalLinks(center);

  // Every field the source publishes --------------------------------------
  const attrs = rec.attributes || {};
  const aliases = rec.aliases || {};
  const isTable = (v) => v && typeof v === 'object' && Array.isArray(v.rows) && Array.isArray(v.headers);
  const bulkTables = Object.keys(attrs).filter((k) => isTable(attrs[k])).map((k) => attrs[k]);
  const bulk = bulkTables.length || attrs._supplement ? `
      <h2>From the county's bulk export</h2>
      ${bulkTables.map((t, i) => `
        <details class="section" ${i < 2 ? 'open' : ''}>
          <summary>${esc(t.title || 'Table')} <small>(${t.rows.length})</small></summary>
          ${renderTable({ title: '', rows: [t.headers, ...t.rows], header: true })}
        </details>`).join('')}
      ${attrs._supplement ? `<div class="notice info">${esc(attrs._supplement)}</div>` : ''}` : '';
  const keys = Object.keys(attrs).filter((k) => !k.startsWith('_') && !isTable(attrs[k])).sort((a, b) => {
    const sa = /^(objectid|shape|globalid|st_area|st_perimeter)/i.test(a) ? 1 : 0;
    const sb = /^(objectid|shape|globalid|st_area|st_perimeter)/i.test(b) ? 1 : 0;
    return sa - sb || a.localeCompare(b);
  });
  const rows = keys.map((k) => {
    const v = attrs[k];
    const isEmpty = v === null || v === undefined || v === '';
    const alias = aliases[k] && aliases[k] !== k ? `<small>${esc(k)}</small>` : '';
    const label = esc(aliases[k] || k);
    const shown = isEmpty ? '<span style="color:#cbd5e1">—</span>' : esc(typeof v === 'object' ? JSON.stringify(v) : v);
    return `<tr class="${isEmpty ? 'empty' : ''}" data-text="${esc((label + ' ' + k + ' ' + (isEmpty ? '' : v)).toLowerCase())}"><td>${label}${alias}</td><td>${shown}</td></tr>`;
  }).join('');
  const emptyCount = keys.filter((k) => attrs[k] === null || attrs[k] === undefined || attrs[k] === '').length;

  panel.innerHTML = `
    <div class="panel-inner">
      <h1>${esc(title)}</h1>
      <p class="subtitle">
        ${s.apn ? `<span class="chip">APN ${esc(s.apn)}</span>` : ''}
        ${esc(rec.source.name)}
      </p>

      <section id="score" class="score pending" aria-label="Upkeep score">
        ${progressHtml('Upkeep score', rec.source.detailsIdField ? "Waiting for the auditor's pages…" : 'Starting…')}
      </section>

      <h2>Photos</h2>
      <div class="photos">${photos.join('')}</div>

      ${facts ? `<h2>Key facts</h2><dl class="facts">${facts}</dl>` : ''}

      ${(links || streetLinks) ? `<h2>Links</h2><div class="links">${links}${streetLinks}</div>` : ''}

      <section id="news" class="news">
        <h2>News</h2>
        ${progressHtml('News', 'Waiting for the score to pick a search…')}
      </section>

      <section id="calls" class="calls">
        <h2>Police &amp; fire calls</h2>
        ${progressHtml('Police & fire calls', 'Checking the public dispatch feeds…')}
      </section>

      <div id="details"></div>
      ${bulk}

      <h2>All fields from ${esc(rec.source.name)} (${keys.length})</h2>
      <div class="fields-tools">
        <input id="field-filter" type="search" placeholder="Filter fields…">
        <label><input id="show-empty" type="checkbox"> show ${emptyCount} empty</label>
      </div>
      <table class="fields" id="fields-table"><tbody>${rows}</tbody></table>

      <div class="attribution">
        Data: ${esc(rec.source.attribution || rec.source.name)}${rec.source.homepage ? ` · <a target="_blank" rel="noopener" href="${esc(rec.source.homepage)}">source site</a>` : ''}.
        Records are the county's own and may lag the current tax roll; verify with the county before relying on them.
      </div>
      ${triedHtml(tried)}
    </div>`;

  const table = $('#fields-table');
  $('#show-empty').addEventListener('change', (e) => table.classList.toggle('show-empty', e.target.checked));
  $('#field-filter').addEventListener('input', (e) => {
    const q = e.target.value.trim().toLowerCase();
    for (const tr of table.querySelectorAll('tr')) tr.classList.toggle('hidden', q && !tr.dataset.text.includes(q));
  });

  loadDetails(rec);
  loadOwnerLogo(rec);
}

// ---------------------------------------------------------------------------
// Owner logo: organizations only (the server decides), matched on Wikidata.
// ---------------------------------------------------------------------------
const SOURCE_STATES = {
  oh: 'Ohio', ky: 'Kentucky', ca: 'California', indiana: 'Indiana', washington: 'Washington',
  'north-carolina': 'North Carolina', florida: 'Florida', utah: 'Utah', virginia: 'Virginia', 'new-york': 'New York',
};
function sourceState(id) {
  if (SOURCE_STATES[id]) return SOURCE_STATES[id];
  const m = id.match(/-([a-z]{2})(?:-[a-z]+)?$/);
  return (m && SOURCE_STATES[m[1]]) || '';
}

async function loadOwnerLogo(rec) {
  const owner = rec.summary && rec.summary.owner;
  const fact = $('#fact-owner');
  if (!owner || !fact) return;
  try {
    const stateName = sourceState(rec.source.id);
    const d = await api(`/api/owner/logo?name=${encodeURIComponent(owner)}${stateName ? `&state=${encodeURIComponent(stateName)}` : ''}`);
    if (state.record !== rec || !d.image) return;
    const dd = fact.querySelector('dd');
    const kind = d.kind === 'favicon' ? 'website icon' : d.kind;
    dd.innerHTML = `
      <img class="owner-logo" src="${esc(d.image)}" alt="" onerror="this.remove()">
      <span>${esc(owner)}<small>${esc(d.label || '')} · ${esc(kind)} via Wikidata${d.website ? ` · <a target="_blank" rel="noopener" href="${esc(d.website)}">site ↗</a>` : ''}</small></span>`;
  } catch (err) {
    /* logos are decoration; ignore failures */
  }
}

// ---------------------------------------------------------------------------
// Auditor-site details: photos, sale/owner history, tax tables scraped from
// the county's own property pages (only for sources with a "details" config).
// ---------------------------------------------------------------------------
async function loadDetails(rec) {
  const field = rec.source.detailsIdField;
  const box = $('#details');
  const id = field ? rec.attributes[field] : null;
  if (!field || !box || id === null || id === undefined || id === '') {
    loadCalls(rec);
    loadScore(rec);  // nothing to scrape; score from the record alone
    return;
  }
  box.innerHTML = `<h2>From the auditor's site</h2>${progressHtml("Auditor's site", 'Contacting the auditor…')}`;
  try {
    const d = await apiStream(
      `/api/parcel/details/stream?source=${encodeURIComponent(rec.source.id)}&id=${encodeURIComponent(id)}`, undefined,
      (p) => { if (state.record === rec) updateProgress(box, p); });
    if (state.record !== rec) return;  // user has moved on to another parcel
    renderDetails(d, rec);
  } catch (err) {
    if (state.record !== rec) return;
    box.innerHTML = `<h2>From the auditor's site</h2><div class="notice">Couldn't load the auditor's pages: ${esc(err.message)}</div>`;
  } finally {
    // The score reads the same auditor pages (now cached server-side), so ask for it afterwards.
    if (state.record === rec) loadScore(rec);
  }
}

// ---------------------------------------------------------------------------
// Upkeep / abandonment score (server computes it; we show its work)
// ---------------------------------------------------------------------------
const FACTOR_ICONS = { risk: '▲', good: '▼', neutral: '•', unknown: '–' };

async function loadScore(rec, newsQuery) {
  const box = $('#score');
  if (!box) return;
  if (newsQuery !== undefined) {
    box.className = 'score pending';
    box.innerHTML = progressHtml('Upkeep score', 'Re-scoring with your news search…');
  }
  try {
    const sc = await apiStream('/api/parcel/score/stream', { parcel: rec, newsQuery },
      (p) => { if (state.record === rec) { updateProgress(box, p); updateProgress($('#news'), p); } });
    if (state.record !== rec) return;
    renderScore(sc, rec);
    renderNews(sc.news, rec);
  } catch (err) {
    if (state.record !== rec) return;
    box.className = 'score';
    box.innerHTML = `<div class="notice">Couldn't score this parcel: ${esc(err.message)}</div>`;
    const nb = $('#news');
    if (nb) nb.innerHTML = `<h2>News</h2><div class="notice">News search did not run: ${esc(err.message)}</div>`;
  }
}

// ---------------------------------------------------------------------------
// News about the property (from the score's news step; the query is editable)
// ---------------------------------------------------------------------------
const TONE_LABEL = { distress: 'distress', revival: 'renewal', mixed: 'mixed', neutral: '' };

async function searchNews(rec, q) {
  const box = $('#news');
  if (!box) return;
  box.innerHTML = `<h2>News</h2>${progressHtml('News', q ? `Searching for ${q}…` : 'Searching automatically…')}`;
  try {
    const n = await api('/api/news', { parcel: rec, q: q || undefined });
    if (state.record !== rec) return;
    renderNews(n, rec, { custom: !!q });
  } catch (err) {
    if (state.record !== rec) return;
    box.innerHTML = `<h2>News</h2><div class="notice">News search failed: ${esc(err.message)}</div>`;
  }
}

// Police and fire calls for service near the parcel, from public dispatch feeds.
const CALL_WINDOWS = [['day', 'Day', 1], ['week', 'Week', 7], ['month', 'Month', 30], ['year', 'Year', 365]];
const CALL_CATEGORY_LABEL = { fire: 'fire', alarm: 'alarm', medical: 'medical', property: 'property crime', disorder: 'disorder', traffic: 'traffic', admin: 'admin', other: '' };
async function loadCalls(rec) {
  const box = $('#calls');
  if (!box) return;
  try {
    const data = await api('/api/incidents', { parcel: rec, days: 365 });
    if (state.record !== rec) return;
    state.calls = data;
    renderCalls(data, rec, localStorage.getItem('calls.window') || 'month');
  } catch (err) {
    if (state.record !== rec) return;
    box.innerHTML = `<h2>Police &amp; fire calls</h2><div class="notice">Couldn't load the dispatch feeds: ${esc(err.message)}</div>`;
  }
}

function renderCalls(data, rec, win) {
  const box = $('#calls');
  if (!box) return;
  const days = (CALL_WINDOWS.find((w) => w[0] === win) || CALL_WINDOWS[2])[2];
  const cutoff = new Date(Date.now() - days * 86400e3).toISOString().slice(0, 19);
  const all = data.calls || [];
  const sel = all.filter((c) => c.time >= cutoff);
  const seg = `<div class="seg" role="tablist" aria-label="Time window">${CALL_WINDOWS.map(([k, label]) => {
    const w = (data.windows || {})[k];
    return `<button type="button" role="tab" class="${k === win ? 'on' : ''}" data-win="${k}" aria-selected="${k === win}">${label}${w ? `<span class="seg-n">${w.total}</span>` : ''}</button>`;
  }).join('')}</div>`;
  let body;
  if (!data.coverage) {
    body = `<div class="notice info">${esc(data.note || 'No public police or fire call feed covers this address yet.')}</div>`;
  } else {
    const police = sel.filter((c) => c.agency === 'police').length, fire = sel.length - police, on = sel.filter((c) => c.onParcel).length;
    const summary = `<p class="calls-summary">${sel.length ? `<strong>${sel.length}</strong> call${sel.length !== 1 ? 's' : ''} within ${data.radius || 45} m in the last ${days === 1 ? 'day' : days === 7 ? 'week' : days === 30 ? 'month' : 'year'}: ${police} police, ${fire} fire/EMS${on ? `; <strong>${on}</strong> on this parcel` : '; none on the parcel itself'}.` : `No calls within ${data.radius || 45} m in the last ${days === 1 ? 'day' : days === 7 ? 'week' : days === 30 ? 'month' : 'year'}.`}</p>`;
    const list = sel.length ? `<ul class="articles call-list">${sel.slice(0, 150).map((c) => `
      <li class="${esc(c.category)} ${c.onParcel ? 'on-parcel' : ''}">
        <div class="art-meta"><time>${esc(c.time.replace('T', ' ').slice(0, 16))}</time><span class="badge ${esc(c.agency)}">${c.agency === 'fire' ? 'Fire/EMS' : 'Police'}</span>${CALL_CATEGORY_LABEL[c.category] ? `<span class="tone">${CALL_CATEGORY_LABEL[c.category]}</span>` : ''}${c.onParcel ? '<span class="tone on">on this parcel</span>' : `<span class="dist">${c.distance} m</span>`}</div>
        <div class="call-type">${esc(c.type || 'Call')}${c.disposition ? ` <span class="disp">· ${esc(c.disposition)}</span>` : ''}${c.extra ? ` <span class="disp">· ${esc(c.extra)}</span>` : ''}</div>
        ${c.address ? `<div class="call-addr">${esc(c.address)}</div>` : ''}
      </li>`).join('')}</ul>${sel.length > 150 ? `<div class="notice info">Showing the latest 150 of ${sel.length}.</div>` : ''}` : '';
    body = summary + list;
  }
  const srcs = (data.sources || []).map((s) => `${s.homepage ? `<a target="_blank" rel="noopener" href="${esc(s.homepage)}">${esc(s.name)}</a>` : esc(s.name)}${s.latest ? ` (latest ${esc(s.latest.slice(0, 10))})` : ''}${s.error ? ` — unavailable` : ''}`).join(' · ');
  box.innerHTML = `
    <h2>Police &amp; fire calls</h2>
    ${seg}
    ${body}
    ${data.coverage ? `<div class="attribution">${esc(data.note || '')}${srcs ? ` Sources: ${srcs}.` : ''} These feed the "Police &amp; fire calls" factor in the score.</div>` : ''}`;
  for (const b of box.querySelectorAll('.seg button')) {
    b.addEventListener('click', () => {
      localStorage.setItem('calls.window', b.dataset.win);
      if (state.record === rec) renderCalls(data, rec, b.dataset.win);
    });
  }
}

function renderNews(n, rec, opts = {}) {
  const box = $('#news');
  if (!box) return;
  n = n || {};
  const cands = n.candidates || [];
  const chips = cands.map((c) => `<button type="button" class="chip-btn ${n.query === c.query ? 'on' : ''}" data-q="${esc(c.query)}" title="${esc(c.kind)}">${esc(c.label)}: ${esc(c.phrase)}</button>`).join('');
  const arts = n.articles || [];
  const sig = n.signal || {};
  const list = arts.length ? `<ul class="articles">${arts.map((a) => `
      <li class="${esc(a.tone)}">
        <div class="art-meta">${a.date ? `<time>${esc(a.date)}</time>` : ''}<span>${esc(a.source || '')}</span>${a.tone && TONE_LABEL[a.tone] ? `<span class="tone">${TONE_LABEL[a.tone]}${a.cue ? `: ${esc(a.cue)}` : ''}</span>` : ''}</div>
        <a target="_blank" rel="noopener" href="${esc(a.url)}">${esc(a.title)}</a>
      </li>`).join('')}</ul>`
    : `<div class="notice info">${n.query ? `No news found for ${esc(n.query)}.` : esc(n.note || 'Nothing to search the news for.')}${(n.errors || []).length ? ` (${esc(n.errors.join('; '))})` : ''}</div>`;
  const summary = arts.length
    ? `<p class="news-summary">${arts.length} article${arts.length > 1 ? 's' : ''}${n.total > arts.length ? ` of ${n.total}` : ''} mention it: ${sig.distress ? `${arts.filter((a) => a.tone === 'distress').length} about distress` : 'none about distress'}, ${arts.filter((a) => a.tone === 'revival').length} about renewal. ${opts.custom ? 'This is your search; the score above still uses the automatic one.' : 'These feed the "News coverage" factor above.'}</p>`
    : '';
  const custom = opts.custom ? `<div class="news-actions"><button type="button" class="btn secondary" data-act="rescore">Score with this search</button><button type="button" class="btn secondary" data-act="auto">Back to automatic search</button></div>` : '';
  box.innerHTML = `
    <h2>News</h2>
    <form class="news-query" autocomplete="off">
      <input type="search" name="q" value="${esc(n.query || '')}" placeholder="Search news for…" aria-label="News search query">
      <button type="submit">Search</button>
    </form>
    ${chips ? `<div class="chips">${chips}</div>` : ''}
    ${summary}
    ${custom}
    ${list}
    <div class="attribution">Headlines via Google News and Bing News RSS; tone is a keyword read of the headline, not a verdict.</div>`;
  const form = box.querySelector('.news-query');
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    const q = form.q.value.trim();
    if (q && state.record === rec) searchNews(rec, q);
  });
  for (const b of box.querySelectorAll('.chip-btn')) {
    b.addEventListener('click', () => { if (state.record === rec) searchNews(rec, b.dataset.q); });
  }
  for (const b of box.querySelectorAll('.news-actions button')) {
    b.addEventListener('click', () => {
      if (state.record !== rec) return;
      if (b.dataset.act === 'auto') searchNews(rec, '');
      else {
        box.innerHTML = `<h2>News</h2>${progressHtml('News', `Re-scoring with ${n.query}…`)}`;
        loadScore(rec, n.query);
      }
    });
  }
}

function renderScore(sc, rec) {
  const box = $('#score');
  const band = Math.min(4, Math.floor(sc.score / 20));
  const evaluated = sc.factors.filter((f) => f.kind !== 'unknown')
    .sort((a, b) => Math.abs(b.points) - Math.abs(a.points) || a.label.localeCompare(b.label));
  const unknown = sc.factors.filter((f) => f.kind === 'unknown');
  const rows = evaluated.map((f) => `
    <li class="${f.kind}">
      <span class="pts">${f.points > 0 ? '+' : ''}${f.points || FACTOR_ICONS.neutral}</span>
      <div><b>${esc(f.label)}</b><span>${esc(f.evidence)}</span></div>
    </li>`).join('');
  const missing = unknown.length
    ? `<li class="unknown"><span class="pts">–</span><div><b>No data for ${unknown.length} factor${unknown.length > 1 ? 's' : ''}</b>
         <span>${unknown.map((f) => `${esc(f.label)} (${esc(f.evidence.toLowerCase())})`).join('; ')}</span></div></li>`
    : '';
  const conf = { high: 'high confidence', medium: 'medium confidence', low: 'low confidence' }[sc.confidence];
  box.className = `score ${sc.insufficient ? 'band-none' : `band-${band}`}${sc.confidence === 'low' ? ' low-conf' : ''}`;
  box.innerHTML = `
    <div class="score-head">
      <div class="score-num" title="0 = clearly cared for, 100 = abandoned on paper">${sc.insufficient ? '–' : sc.score}</div>
      <div class="score-text">
        <div class="score-label">${esc(sc.label)}</div>
        <div class="score-sub">Upkeep score · ${conf}, ${sc.evaluated} of ${sc.total} factors had data · <span class="chip kind">${esc(sc.kind)}</span></div>
      </div>
    </div>
    <div class="score-bar" role="img" aria-label="Score ${sc.score} of 100">
      <span class="tick" style="left:20%"></span><span class="tick" style="left:40%"></span><span class="tick" style="left:60%"></span><span class="tick" style="left:80%"></span>
      ${sc.insufficient ? '' : `<span class="marker" style="left:${sc.score}%"></span>`}
    </div>
    ${(sc.flags || []).length ? `<ul class="score-flags">${sc.flags.map((f) => `<li>${esc(f)}</li>`).join('')}</ul>` : ''}
    <p class="score-why">${esc(sc.headline)}${sc.insufficient && (rec.links || []).length
      ? ` This county's map layer carries no values, tax status or sales; the <a href="${esc(rec.links[0].url)}" target="_blank" rel="noopener">${esc(rec.links[0].label)}</a> has them.` : ''}</p>
    <details class="score-factors" ${sc.score >= 40 ? 'open' : ''}>
      <summary>How it was scored <small>(${evaluated.length} factors${unknown.length ? `, ${unknown.length} without data` : ''})</small></summary>
      <ul class="factors">${rows}${missing}</ul>
      <p class="score-foot">A heuristic read of public records, not an inspection. Positive points push toward "abandoned", negative points toward "cared for"; the sum is clamped to 0–100.
        ${sc.inputs.auditorSite ? "Includes the auditor's tax, transfer, value and permit pages." : "This source has no auditor pages to read, so tax and permit history are missing."}
        ${sc.inputs.neighbors ? ` Compared with ${sc.inputs.neighbors} nearby parcels.` : ''}</p>
    </details>`;
}

function renderDetails(d, rec) {
  const box = $('#details');
  const photos = d.photos || [];
  if (photos.length) {
    // Auditor photos go in their own two-column grid above the aerial/Street View shots.
    const grid = document.createElement('div');
    grid.className = 'photos auditor';
    grid.innerHTML = photos.map((p) => {
      const src = `${ROOT}api/photos/fetch?source=${encodeURIComponent(rec.source.id)}&url=${encodeURIComponent(p.url)}`;
      return `
      <figure>
        <img src="${src}" alt="${esc(p.label)}" loading="lazy" onerror="this.closest('figure').remove()">
        <figcaption><span>${esc(p.label)}</span><a target="_blank" rel="noopener" href="${esc(p.url)}">open ↗</a></figcaption>
      </figure>`;
    }).join('');
    const main = document.querySelector('.photos');
    main.parentNode.insertBefore(grid, main);
  }

  const sections = (d.sections || []).filter((s) => s.tables.length || s.error);
  if (!sections.length && !(d.photos || []).length) {
    box.innerHTML = '';
    return;
  }
  const html = sections.map((s, i) => {
    const body = s.error
      ? `<div class="notice">Couldn't load this page: ${esc(s.error)}</div>`
      : s.tables.map(renderTable).join('');
    return `
      <details class="section" ${i < 3 ? 'open' : ''}>
        <summary>${esc(s.title)} <a class="ext" target="_blank" rel="noopener" href="${esc(s.url)}" title="Open on the auditor's site">↗</a></summary>
        ${body}
      </details>`;
  }).join('');
  box.innerHTML = `<h2>From the auditor's site</h2>${html}`;
}

function renderTable(t) {
  const rows = t.rows.map((r, i) => {
    const tag = (t.header && i === 0) ? 'th' : 'td';
    return `<tr>${r.map((c) => `<${tag}>${esc(c)}</${tag}>`).join('')}</tr>`;
  }).join('');
  const kv = t.rows.every((r) => r.length === 2) ? ' kv' : '';
  return `${t.title ? `<h3>${esc(t.title)}</h3>` : ''}<div class="dt-wrap"><table class="dt${kv}">${rows}</table></div>`;
}

// ---------------------------------------------------------------------------
// Search (address → point) and parcel-number lookup
// ---------------------------------------------------------------------------
const searchForm = $('#search-form');
const searchInput = $('#search-input');
const searchResults = $('#search-results');

searchForm.addEventListener('submit', async (e) => {
  e.preventDefault();
  const q = searchInput.value.trim();
  if (!q) return;
  // Bare coordinates: "39.96, -83.00"
  const m = q.match(/^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$/);
  if (m) {
    const ll = L.latLng(Number(m[1]), Number(m[2]));
    map.flyTo(ll, 18);
    lookupPoint(ll);
    return;
  }
  searchResults.innerHTML = '<li><small>Searching…</small></li>';
  searchResults.hidden = false;
  try {
    const { results } = await api(`/api/search?q=${encodeURIComponent(q)}`);
    if (!results.length) { searchResults.innerHTML = '<li><small>No matches</small></li>'; return; }
    searchResults.innerHTML = results.map((r, i) => `<li data-i="${i}">${esc(r.label)} <small>${esc(r.type || '')}</small></li>`).join('');
    searchResults.querySelectorAll('li').forEach((li) => li.addEventListener('click', () => {
      const r = results[Number(li.dataset.i)];
      searchResults.hidden = true;
      searchInput.value = r.label;
      const ll = L.latLng(r.lat, r.lng);
      map.flyTo(ll, 18, { duration: 1.2 });
      lookupPoint(ll);
    }));
  } catch (err) {
    searchResults.innerHTML = `<li><small>${esc(err.message)}</small></li>`;
  }
});
document.addEventListener('click', (e) => { if (!searchForm.contains(e.target)) searchResults.hidden = true; });

$('#apn-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const source = $('#apn-source').value;
  const apn = $('#apn-input').value.trim();
  if (!source || !apn) return;
  renderLoading(`Looking up parcel ${apn}…`);
  try {
    const { parcels } = await api(`/api/parcel/by-id?source=${encodeURIComponent(source)}&apn=${encodeURIComponent(apn)}`);
    if (!parcels.length) {
      panel.innerHTML = `<div class="panel-inner"><h1>Not found</h1><div class="notice">No parcel numbered “${esc(apn)}” in that source. Parcel numbers must match the county's format exactly.</div></div>`;
      return;
    }
    const rec = parcels[0];
    showRecord(rec, [], { fit: true });
    if (state.parcelLayer) { state.point = state.parcelLayer.getBounds().getCenter(); setMarker(state.point); writeHash(); }
  } catch (err) {
    panel.innerHTML = `<div class="panel-inner"><h1>Lookup failed</h1><div class="notice">${esc(err.message)}</div></div>`;
  }
});

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------
map.on('click', (e) => lookupPoint(e.latlng));
map.on('moveend', writeHash);
window.addEventListener('hashchange', () => {
  const h = readHash();
  if (!h.p) return;
  const ll = L.latLng(h.p[0], h.p[1]);
  if (state.point && map.distance(ll, state.point) < 0.5) return;  // our own writeHash
  if (h.map) map.setView([h.map[1], h.map[2]], h.map[0]);
  lookupPoint(ll, { fit: !h.map });
});

async function init() {
  try {
    const data = await api('/api/sources');
    state.sources = data.sources;
    state.capabilities = data.capabilities;
  } catch (err) {
    panel.innerHTML = `<div class="panel-inner"><div class="notice">Could not reach the server: ${esc(err.message)}</div></div>`;
    return;
  }
  for (const s of state.sources) {
    const [w, so, e, n] = s.bbox;
    L.rectangle([[so, w], [n, e]], { color: '#2563eb', weight: 1, fillOpacity: 0.07 })
      .bindTooltip(s.name, { className: 'coverage', sticky: true }).addTo(coverage);
  }
  const apnSelect = $('#apn-source');
  for (const s of state.sources.filter((x) => x.apnField)) {
    const o = document.createElement('option');
    o.value = s.id; o.textContent = s.name;
    apnSelect.appendChild(o);
  }
  renderWelcome();

  const h = readHash();
  if (h.map) map.setView([h.map[1], h.map[2]], h.map[0]);
  if (h.p) lookupPoint(L.latLng(h.p[0], h.p[1]), { fit: !h.map });
  refreshImagery();
}
init();
