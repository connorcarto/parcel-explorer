# Parcel Explorer

A map you click to see any parcel's boundary, its county assessor/auditor record,
and photos of the property. Works out of the box, with no accounts, for the areas
in `sources.json`; add a Regrid key for every parcel in the US.

```bash
python3 server.py
# open http://localhost:8000
```

Python 3.9+ is the only requirement. There is no build step and nothing to install.

## What you get per parcel

- **Boundary** drawn on the map (streets or aerial basemap).
- **Photos**: an aerial crop of the parcel (Esri World Imagery, no key needed),
  Google Street View when `GOOGLE_MAPS_API_KEY` is set (otherwise a link out to
  Street View), and any photo the county publishes by URL.
- **Key facts**: address, owner, parcel number, land use, acreage, year built,
  square footage, land / improvement / total value, last sale, tax district,
  school district, mailing address, legal description, as far as the source has them.
- **Every field** the county publishes, with the county's own field labels, a
  filter box, and a toggle for empty fields.
- **Links** to the official property record page where a deep link is known.
- **Upkeep score**: a 0–100 read of how actively the property is looked after,
  with the evidence behind it (see below).
- **News**: headlines about the property, tagged distress or renewal, with an
  editable search.

Search accepts an address or place (OpenStreetMap geocoding), bare coordinates
(`39.99, -83.01`), or a parcel number within one source. The URL hash holds the
map position and selected parcel, so a view can be bookmarked or shared.

## Data sources

There is no national, free source of assessor records: each county (or in some
states, the state GIS office) publishes its own. The app routes a clicked point
to every source whose bounding box contains it, county sources before statewide
ones, and uses the first that returns a parcel. Verified working on 2026-12-07 (county sources win over statewide ones where both cover a point):

| Source | Coverage | Depth |
| --- | --- | --- |
| Franklin County Auditor | Columbus, OH | Full CAMA record: owner, values, sale, dwelling details, deep link to auditor page, auditor-site histories |
| Cuyahoga County Fiscal Office | Cleveland + suburbs, OH | Full record: owner, certified values, transfer, land use, utilities |
| Hamilton County Auditor (via CAGIS) | Cincinnati, OH | Full record: owner, market values, sale, annual taxes, legal, deep link to auditor page |
| Clermont County Auditor | Batavia / Milford, OH | Full record: owner, appraised values, sale, dwelling details, deep link to auditor page |
| Warren County Auditor | Lebanon / Mason, OH | Owner, use, class, school district, legal (no values in the GIS layer) |
| Butler County (via County Engineer GIS) | Hamilton / West Chester, OH | Owner, address, acreage only; the Auditor's own map server was unreachable when tested |
| Boone County PVA (via BCPC GIS) | Florence / Burlington, KY | Owner, assessment, three sales, zoning, districts, legal |
| Campbell County PVA (via LINK-GIS) | Newport / Fort Thomas, KY | Owner, land/improvement/total assessment, sale, legal |
| Kenton County PVA (via LINK-GIS) | Covington, KY | Owner, land use, class, acreage, school district (no values) |
| Pendleton County PVA (via LINK-GIS) | Falmouth, KY | Owner, land/improvement values, deed date, legal |
| Los Angeles County Assessor | LA County, CA | Use, buildings, roll values, legal, deep link to assessor portal |
| Florida Dept. of Revenue | Florida statewide | Owner, just value, sales, year built, living area |
| NC OneMap | North Carolina statewide | Owner, values, sale date, legal |
| IndianaMap | Indiana statewide | Address, class code, tax districts (no owner) |
| WA Dept. of Revenue | Washington statewide | Address, land/building value, link to county assessor page |
| Utah UGRC | Utah statewide | Address, owner type, link to county |
| Virginia VGIN | Virginia statewide | Parcel ID and locality only |
| NYS GIS | New York statewide | Configured but disabled: service was down when tested |

Outside these areas the panel says so. Two ways to extend coverage:

1. **Add a county** to `sources.json`. Most counties publish an ArcGIS REST parcel
   layer; find the `.../MapServer/N` or `.../FeatureServer/N` URL, give it a bbox,
   and map its field names to the common keys (see any entry for the shape).
   `sources.json` reloads without restarting the server. Field specs can be a
   name, a list of fallbacks, or `{"join": [...], "sep": ", "}`. `recordUrl`
   takes `{FIELD}` placeholders; `linkFields` names attributes that already hold a URL.
2. **Set `REGRID_API_KEY`** in `.env` (copy `.env.example`). Regrid is a paid
   nationwide parcel API; the app falls back to it anywhere no free source hits.

## Auditor-site details (photos, histories, tax tables)

A county's GIS layer is a snapshot of the current record. The auditor's own
property pages hold more: photos and sketches, transfer and owner history,
value history, tax distributions, payment detail, levies, special assessments.
Sources with a `details` block in `sources.json` get those pulled in: after the
record loads, the server fetches each configured page, parses every table, and
the panel shows them as collapsible sections, with photos added to the Photos
grid (proxied through the server, since some sites block hot-linking).

```json
"details": {
  "idField": "AUDPTYID",
  "url": "https://wedge.hcauditor.org/view/re/{id}/2025/{tab}",
  "photos": [{"pattern": "/ASRIMG/[^\"'\\s<>]+\\.(?:jpe?g|png)", "label": "Auditor photo"}],
  "tabs": [{"label": "Transfer history", "path": "transfers"}, ...]
}
```

Configured today:

- **Hamilton County**: photos, sketches, and nine tabs (transfers, owner names,
  value history, tax distributions, payment detail, levies, special assessments).
- **Clermont County** (iasWorld): auditor photos, profile, sales history, value
  history, tax distribution, payment history, buildings, permits.
- **Franklin County** (iasWorld): profile, sales, value history, buildings, land,
  permits, tax payments, Board of Revision, rental registration. Its site was
  down for maintenance when this was configured, so the tab names were taken
  from the site's navigation and have not been seen with live data yet; the
  panel reports the outage until the site is back.

iasWorld sites (Clermont, Franklin) serve photos through their photo viewer:
the viewer page embeds a token, a documents API lists the parcel's photos, and
each is fetched by id. A `photoApi` block under `details` turns that on; it
needs the site's jurisdiction code (`jur`, found in the viewer URL on the site).

Pages are cached for ten minutes. The Hamilton URL has the tax year baked in.

## Upkeep / abandonment score

Every parcel panel opens with a 0–100 **upkeep score**: 0 reads as clearly
cared for, 100 as abandoned on paper. It is computed in `scoring.py` from four
inputs: the parcel record, the auditor-site tables (when the source has them),
the assessor's values for every parcel within about 150 m, and OpenStreetMap's
tags for the parcel. Each of thirteen
factors adds points toward "abandoned" or subtracts points for signs of upkeep,
and records the evidence it used; the card lists them under *How it was scored*.

| Factor | Pushes the score up when… | Pulls it down when… | Max |
| --- | --- | --- | --- |
| Property taxes | delinquent balance (scaled by years of tax owed), certified delinquent, lien sold or pending, payment plan | taxes current | +30 / −6 |
| Foreclosure & distress | county foreclosure flag; sheriff's sale, forfeiture, tax deed, land bank, HUD or lender in the transfer history (recent counts more) | explicit "no foreclosure" | +20 / −3 |
| Who owns it | land bank (+20), lender holding a home (+15), tax-lien investor (+12), estate or heirs (+10), government owning a residential-use lot (+10), single-purpose acquisition or redevelopment entity (+4), company-owned housing (+3) | — | +20 |
| Owner occupancy | tax bills go out of state (+10), to a PO box (+5), or elsewhere in the state (+4); no occupancy credit claimed (+3); company-owned from out of state (+3) | owner-occupancy credit (−12), homestead (−6), bills go to the property itself (−8) | +18 / −18 |
| Assessor's condition rating | unsound / very poor (+20), poor (+16), fair (+9), grade D or E (+4) | good (−6), very good or excellent (−8) | +24 / −8 |
| Building value | written down to $0 (+15), fell 50 % from its 15-year peak (+12) or 25 % (+8); no building value on a built class (+15); building worth under 25 % of the land (+8); owner contested the value at the Board of Revision (+4) | value rising (−3), healthy ratio (−2) | +20 / −3 |
| Sale history | 3+ transfers in 5 years (+6), recent nominal transfer (+4), estate with no transfer in 30 years (+4), sold for 30 %+ less than the previous sale (+6) | market-price sale in the last 3 years (−8; not credited to a flipping or non-residential company buyer, for whom a sale is a transition) | +12 / −8 |
| Permits & code activity | demolition, condemnation, board-up, vacant, unsafe or nuisance orders (+15 recent, +6 older) | improvement permit in the last 5 years (−10), within 12 (−4) | +15 / −10 |
| Land use | classed as vacant land (+8) | — | +8 |
| Compared with neighbors | building valued under 40 % of the median for similar parcels nearby (+10), under 65 % (+5) | above the median (−4) | +10 / −4 |
| Map data (OpenStreetMap) | features on the parcel tagged abandoned, disused, vacant or ruins (+12); buildings mapped as demolished (+10); construction or brownfield land use (+3); a Wikipedia article for a landmark on the parcel written in the past tense or describing it as closed or former (+12) | — | +20 |
| News coverage | headlines about the property (searched by landmark name, else street address plus town) that read as distress: abandoned, shuttered, demolition, lawsuits, foreclosure, fire, blight (+25 when a recent headline says it outright, +15 when two or more read as distress, +8 for one, +4 for an old one) | renewal coverage: reopening, renovation, redevelopment (−6, or −3 when distress coverage exists too) | +25 / −6 |
| Police & fire calls | public dispatch feeds for the past year: fire-type calls on the parcel (+6 each, up to +14), trespassing/vandalism/break-ins on it (+2.5 each, up to +10), calls mentioning a vacant or squatted building (+4 each, up to +8), repeated disorder calls (up to +6); block-level counts at half weight | two or more medical calls at a home with nothing else (−3) | +15 / −3 |
| Photo assessment (AI) | Claude reads current and older aerial imagery, the auditor's photos and Street View: derelict (+35 at confidence ≥ 0.6, else +20), declining (+12) | maintained (−10) | +35 / −10 |

**Direct evidence outranks paperwork.** Some factors are first-hand: a headline
that calls the property abandoned, shuttered, vacant or demolished (within the
last three years), a Wikipedia article that describes it in the past tense, an
OpenStreetMap tag marking it disused or demolished, or a photo assessment that
reads it as derelict. When any of those fires, the weak "cared for" credits
(taxes current, healthy building value, in line with neighbors, no foreclosure,
a recent market sale) are withdrawn, since an owner can keep paying taxes on a
derelict site, and the score is held at least at 45 ("Signs of neglect") for
one such source or 60 ("Likely let go") for two independent ones. The card
lists these as red flags above the explanation.

The sum is clamped to 0–100 and banded: *Actively cared for* (0–19), *Mostly
fine, a few flags* (20–39), *Signs of neglect* (40–59), *Likely let go* (60–79),
*Likely abandoned* (80+). Confidence reflects how many factors had data: high at
7 or more, medium at 4, low below that; a low-confidence score is drawn faded.

Where the signals come from:

- **Record attributes**, mapped per source in `sources.json` under `signals`
  (`delinquentTaxes`, `delinquentDate`, `taxesPaid`, `foreclosure`, `homestead`,
  `homesteadValue`, `ownerOccupied`, `rentalRegistered`, `condition`, `grade`,
  `deedType`). Hamilton, Clermont, Franklin, Campbell and Florida have mappings;
  add one for any layer that publishes such a field.
- **Auditor-site tables**, read generically: two-column rows such as
  "Owner Occupancy Credit | Yes", "Foreclosure | No", "Tax Lien Sold | No",
  "Certified Delinquent Year", "Condition"; header tables for value history,
  transfers and permits; any "Delq" or "Prior Delinquent" column.
- **Neighbors**: an envelope query on the same ArcGIS layer for parcels within
  ~150 m, compared on improvement value (same property class when at least five
  match). Only for sources whose layer carries an improvement value.
- **News**: Google News RSS and Bing News RSS, both keyless. The query is the
  landmark's name when one is known (OpenStreetMap tags, the Wikipedia article
  geotagged inside the parcel via Wikipedia's geosearch, Nominatim's named
  feature at the center, plus "formerly known as" aliases from the Wikipedia
  summary), searched name by name and merged; otherwise the street address in
  quotes plus the town from a reverse geocode. Articles must mention the name
  (or the house number and street) to count. Each headline is tagged distress /
  renewal / mixed / neutral by keyword, recent articles weigh more, and the
  panel's News section lists them with the tags, the candidate queries as
  chips, and a box to run your own search; a button then re-scores the parcel
  with it (a custom search never changes the score on its own).
  Results are cached for six hours per query.
- **Photo assessment**: with `ANTHROPIC_API_KEY` set in `.env`, the server sends
  Claude (`claude-opus-5-5` by default; `VISION_MODEL` overrides) a current Esri
  aerial of the parcel, the block of up to six Esri Wayback tiles that covers it
  from about five years earlier, up to three auditor photos and, with a Google key, a Street View
  frame, and asks for a JSON condition read (maintained / declining / derelict /
  unclear, with confidence and observations). It costs a few cents per parcel;
  results are cached for 30 days in `cache/vision.json`. Without a key the
  factor is simply "no data". The call is plain HTTPS from the standard library
  so the app stays dependency-free; the request includes Anthropic's
  server-side refusal fallback.
- **OpenStreetMap**: an Overpass query for features inside the parcel's bounding
  box carrying `abandoned`, `disused:*`, `demolished:*`, `ruins`, `shop=vacant`
  or `landuse=construction` tags, plus any feature linked to Wikipedia or Wikidata,
  whose article summary is checked for past-tense or closure wording. Volunteer
  mappers often record a closed mall or razed plant long before the assessor does. Three public mirrors are tried;
  when all fail the factor is simply unknown.

It is a heuristic over public records, not an inspection. An out-of-state owner
who pays late will score worse than their tidy house deserves; a county that
publishes little lands everything in the middle with low confidence. Use the
factor list, the photos and the historic aerials together.

The score is served by `POST /api/parcel/score` with the parcel record as JSON
(`{"parcel": …}`) and returns the score, band, confidence, parcel kind
(residential / non-residential / vacant lot / exempt), and the factor list.
`POST /api/news` (`{"parcel": …, "q": optional}`) returns the candidate queries,
the merged articles with tone tags and the distress/renewal tally; the score
endpoints accept `newsQuery` to score with a custom search.
`POST /api/parcel/score/stream` and `GET /api/parcel/details/stream` return the
same payloads as newline-delimited JSON, preceded by `{"progress": {step, done,
total}}` lines as each auditor tab is fetched or each evidence source is read;
the panel's progress bars are driven by these.

## Police and fire calls

`incidents.json` lists public computer-aided-dispatch feeds (Socrata datasets;
to start, Cincinnati Police calls for service and Cincinnati Fire/EMS incidents,
updated daily and about weekly respectively). `POST /api/incidents` with the
parcel pulls a year of calls around it and returns them newest first with counts
for the last day, week, month and year. Addresses in these feeds are published
to the hundred block, so each call is matched by its coordinates: inside the
boundary is "on this parcel", within 45 m of it is "on this block". Call types
are classified (fire, alarm, medical, property crime, disorder, traffic, admin)
from the dispatch text.

The page and the iOS app show the list under a Day / Week / Month / Year switch.
The score gains a "Police & fire calls" factor (up to +15): fire-type calls on
the parcel, trespassing/vandalism/break-ins, and calls that mention a vacant or
squatted building count against it; repeated medical calls at a home count
slightly for it (someone lives there). Outside a feed's area the factor is
"unknown" and the section says so. Add a feed by appending to `incidents.json`
with its field names and service-area bbox.

## Local supplements (county bulk exports)

Some counties publish values, taxes and sales only as a bulk download rather
than on their GIS layer. A source can declare a `supplement`: a ZIP (or CSV)
under `data/` joined to the GIS record by a key column. Each table in the
supplement names the CSV, its join column, the record attribute to match
(which may be a column an earlier table merged in), the columns to keep, and
either `latestBy` (keep the newest row) or `all` (keep every row, optionally
joined to a second table and rendered as a titled table in the panel and read
by the scorer). Merged columns get a prefix (`WC_`, `WCR_`, `WCS_` …) and can
then be used in `fields` and `signals` like any layer column. The parsed
tables are written once to a SQLite file next to the archive (`DownloadData.sqlite`,
about 52 MB for Warren, rows packed and compressed) and read on demand, so the
server needs about 50 MB of memory for it and starts instantly; the SQLite
alone is enough on a server, the zip can stay behind.

**Warren County** uses this: `data/warren/DownloadData.zip` is the auditor's
nightly Public Data Export (auditor.warrencountyohio.gov/PropertySearch,
Public Data > Public Data Export, after accepting the terms). Five of its
fifteen tables are joined: SummaryData (values, tax charges, delinquency,
homestead), ResidentialBuildingData and CommercialBuldingData (condition,
grade, year built, remodel years), and ConveyanceParcelData +
ConveyanceMasterData (every transfer, with sheriff-sale, forfeiture and
arm's-length flags). Re-download the file to refresh; the join key is the
GIS layer's `MACCT` account number. The archive is not committed anywhere by
the app; it stays in `data/`.

## Map types and historic aerials

The picker in the map's top-right corner has two lists:

- **Map**: eleven keyless basemaps. OpenStreetMap and Esri streets, Esri
  current aerial (with or without labels), USGS NAIP aerial, Esri and USGS
  topographic, OpenTopoMap, CARTO light and dark, National Geographic. The
  choice is remembered.
- **Aerial year**: every historic flight that covers the spot you are looking
  at, grouped by who flew it, newest first. Pick one and it draws over the
  basemap; an opacity slider lets you fade it against the parcel lines and
  current map. The list refreshes as you pan.

Sources, all free and keyless, in `imagery.json`:

| Source | Years |
| --- | --- |
| Hamilton County (CAGIS) | 1932, 1938, 1950, 1956, 1962, 1968, 1975, 1977, 1990, 1996, 2001, 2006 (color and infrared), 2007, 2009, 2010, 2011, 2015, 2017, 2019–2026 |
| Northern Kentucky (LINK-GIS: Kenton, Campbell, Pendleton) | 1962, 1973, 1989, 1999, 2004, 2007, 2012, 2018, 2020, 2023, 2025, 2026 |
| Boone County | 1938, 1949, 1954, 1960, 1969, 1974, 1981, 1985, 1990, 1992, 1994, 1997, 1999, 2002, 2004, 2006, 2007, 2009, 2010, 2012, 2013, 2016, 2020 |
| Clermont County | 2003, 2006, 2009, 2017 |
| Kentucky statewide (KyFromAbove) | 1990s black-and-white, 2007 (NKY, Boone), 2012–2014, 2016–2018, 2019–2023 |
| Ohio statewide (OSIP) | see `imagery.json` for the services found on the state servers |
| Esri World Imagery Wayback | one snapshot per year, 2014 to now, anywhere in the US |

Each entry is a service URL plus a bounding box. The server reads the
service's metadata once to decide how to draw it: Web Mercator tile caches
are used as tiles; caches built in a State Plane projection (most of the
county historic flights) are fetched tile by tile and warped onto the map in
the browser, which knows the Ohio and Kentucky zones (add a zone in
`LCC_ZONES` in app.js for another state); everything else is requested as an
export image of the current view. `imagery.json` is re-read on every request, and
`GET /api/imagery?lat=&lng=` returns the layers for a point. To add a county,
find its aerial MapServer or ImageServer URLs in its ArcGIS services directory
(they are usually in a Basemaps or Aerials folder) and add one entry per year.

## Owner logos

When the owner looks like an organization (a company suffix, a government
body, a school, church, bank, utility and so on), the panel shows its logo
next to the name. The server searches Wikidata for the cleaned-up name, keeps
only non-person entities in the United States, prefers ones whose description
mentions the parcel's state (so Warren County, Ohio is not Warren County, New
York), and uses the entity's logo, seal or flag, or failing that the favicon
of its official website. The matched entity name is printed under the owner
so a wrong match is visible. Names that look like people, including personal
and family trusts, are never looked up. Results are cached in
`cache/owner-logos.json` for a week; Wikidata calls are spaced out and retried
on rate limits. No key needed.

## Photos

- Aerial: always on, from Esri's World Imagery service.
- Street View: set `GOOGLE_MAPS_API_KEY` (Street View Static API enabled). The
  server checks for imagery near the parcel, aims the camera at it, and proxies
  the image so the key never reaches the browser. Google bills per image.
- County photos: add a `photos` entry to a source with a `{FIELD}` URL template
  if the county serves property photos by parcel number.

## Mac app (Apple Maps 3D)

`mac/` holds a native macOS app (SwiftUI, macOS 26+) that puts Apple's map with
realistic 3D terrain and buildings on the left and this project's record panel
on the right. Nothing is duplicated: the panel is the web app in an embedded
web view (`?embed=1` hides its own map), and the two sides talk through a small
JavaScript bridge. Click the 3D map and the panel looks up that parcel; select
a parcel in the panel (click, search, parcel number) and the 3D map draws its
outline, flies to it with a 62° pitch, and loads Apple's Look Around street
imagery for it. The toolbar switches Satellite / Hybrid / Standard 3D, orbits,
looks straight down, toggles Look Around, and can swap in the web map for the
county and state historic aerials. The controls use the system Liquid Glass
(`glassEffect`), so they match the web skin.

A `Parcel Explorer.app` shortcut at the top of the project folder points at the
built app, so it can be launched from Finder or the Dock. Build and run with no
Xcode project:

```bash
mac/build.sh --run
```

It compiles with `swiftc`, bakes in the path of this folder so the app can start
`python3 server.py` itself if nothing answers on port 8000, bundles a copy of
the server as a fallback, and signs with your Apple Development identity when
one exists (MapKit's data service would not serve an ad-hoc-signed build on
this machine; it did after signing with the identity). `PARCEL_SERVER_DIR`
overrides the server location, `SIGN_IDENTITY` the certificate. `mac/Package.swift`
lets Xcode open the sources as a package for editing.

## iPhone and iPad app (native Liquid Glass)

`ios/` is a SwiftUI app for iPhone and iPad that talks to the hosted server
(parcels.connorcarto.com by default; `SERVER_URL` or the `serverURL` default
overrides it). Nothing from the web front end is reused: the map is Apple's,
with realistic 3D buildings, the parcel outline and Look Around, and every
control, sheet and card is the system's own Liquid Glass. It calls the same
JSON routes as the page: parcel lookup, auditor details and the upkeep score
as NDJSON streams with native progress bars, news search, owner logos, and the
rate-limit unlock (a glass sheet that asks for the owner password and keeps
the exemption cookie).

The layout follows the window, never the device:

- compact width (any iPhone upright, the closed iPhone Duo): the map fills the
  window and the record rides in a bottom sheet with three detents;
- regular width of 700 points or more (the open Duo, iPad, split view): map
  and record side by side. The seam is a glass grip you drag to resize, and it
  snaps to the centre line with a tick of haptics, which on the Duo is the
  hinge. The sidebar menu moves the record to the other side or re-centres it,
  and a button hides it so the map has the whole screen (a glass button brings
  it back). Side and width are remembered;
- a half-open Duo (UIKit's `UIHingeInteraction`, iOS 27.1) held like a laptop:
  map on the upper half, record on the lower half, so the fold is the seam.

Historic aerials are a second map mode (the clock button): a flat MapKit view
with one of the server's imagery layers drawn over current satellite tiles and
a glass year control (older / newer, or a menu grouped by source). Esri Wayback
layers are plain XYZ tiles; county and state services without a Web Mercator
cache are drawn through an `MKTileOverlay` that asks the ArcGIS export endpoint
for each 256-pixel tile's bounding box in EPSG:3857, which replaces the web
app's client-side State Plane reprojection.

`ios/build.sh` compiles it with `swiftc` for the simulator (no Xcode project;
`--install` puts it on every booted simulator). It links against the iOS SDK
sysroot and stamps the usual `DT*` keys, which matters: without them iOS runs
the app letterboxed on the Duo's inner screen. Tested on the iPhone Duo in all
three postures and on an iPhone 17 in dark mode.

## Look and feel

The interface is a "liquid glass" skin written in plain CSS, inspired by
Liquid Glass UI (liquidglass.onemorethink.dev, which itself is React + WebGL
and so not used directly). The map runs full-bleed; the search bar, the record
sheet, the map picker and the zoom and scale controls float over it as
translucent frosted surfaces with a specular rim. The lens bend at each rim is
an SVG `feDisplacementMap` filter (`#lg-refract` in `index.html`) whose
displacement map `app.js` draws on a canvas at startup. Only Chromium renders
`url()` inside `backdrop-filter`; WebKit accepts the syntax but then paints no
backdrop effect at all, so `app.js` adds the `refract` class to `<html>` on
Chromium only and Safari, the Mac app's web view and Firefox keep the plain
blur. Browsers without backdrop filters fall back to solid surfaces. Cards inside the
sheet are simple translucent tiles, since a second blur over a frosted sheet
adds nothing. The default appearance is an Apple-style dark palette over the
satellite-with-labels basemap; the map picker's Appearance switch offers Dark,
Light (the frosted white look) and Auto (follow the system), remembered in the
browser. Motion follows `prefers-reduced-motion`. Below 900 px the sheet becomes a bottom sheet and the
zoom buttons give way to pinch zoom.

## Layout

```
server.py        stdlib HTTP server: static files + /api/* (parcel lookup, search, Street View proxy)
sources.json     registry of parcel data sources and their field mappings
web/index.html   page shell (Leaflet from CDN)
web/app.js       map, lookup, panel rendering
web/style.css
.env.example     optional keys
```

API: `GET /api/parcel?lat=&lng=`, `GET /api/parcel/by-id?source=&apn=`,
`GET /api/parcel/details?source=&id=`, `GET /api/search?q=`, `GET /api/sources`,
`GET /api/photos/streetview?lat=&lng=`, `GET /api/photos/fetch?source=&url=`,
`GET /api/owner/logo?name=&state=`.

## Hosting it on a domain

`deploy/README.md` covers the options for putting the app at
connorcarto.com/parcels (or parcels.connorcarto.com), with a Dockerfile, a
Fly.io config, a Caddy config and a systemd unit. The server takes `HOST`,
`BASE_PATH` (for example `/parcels`), `SITE_PASSWORD` (HTTP basic auth) and
`RATE_LIMIT` for a public deployment, plus `BYPASS_PASSWORD`, which a visitor can
enter on the "Request limit reached" prompt to exempt their browser from the
limit (a year-long cookie signed with the password); the page builds every URL from a `<base>`
tag the server injects, so a path mount needs no front-end changes.

## Caveats

- Records are whatever the county publishes to its GIS layer; some lag the live
  tax roll by weeks. Verify with the county before relying on a value.
- Statewide layers often carry fewer fields than the county's own site. Adding
  the county's layer with a lower `priority` number makes it win.
- Warren County's GIS layer has no values, sales or tax status, and the auditor's
  property search sits behind a Cloudflare bot check, so it cannot be scraped;
  those fields come from the bulk export under `data/warren/` (see Local
  supplements) and the panel links to the record page keyed by `MACCT`.
- The OpenStreetMap factor depends on public Overpass mirrors, which are often
  at capacity; the score waits at most 8 s for them and otherwise marks the
  factor unknown (the lookup finishes in the background and is cached for an hour).
- The macOS python.org build ships without root certificates; the server exports
  the system roots itself. If HTTPS calls fail elsewhere, `pip3 install certifi`.
