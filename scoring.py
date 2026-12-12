"""Neglect / abandonment score.

Weighs what the county publishes about a parcel into a 0-100 estimate of how
actively it is being looked after: 0 is a clearly cared-for property, 100 is
one that looks abandoned on paper. Ten factors each add points toward neglect
or subtract points for signs of upkeep; every factor records the evidence it
used so the panel can show its work.

Inputs are the normalized record (summary + raw attributes), the parsed tables
from the auditor's site (if the source has them), and the assessor's values for
nearby parcels. The score is a heuristic over public records, not an
inspection: a well-kept house owned by an out-of-state LLC that pays late will
score worse than it deserves, and a tidy house whose county publishes little
will land in the middle with low confidence.
"""
import datetime
import re
import statistics

THIS_YEAR = datetime.date.today().year

BANDS = [
    (0, "Actively cared for"),
    (20, "Mostly fine, a few flags"),
    (40, "Signs of neglect"),
    (60, "Likely let go"),
    (80, "Likely abandoned"),
]

FACTORS = [
    ("taxes", "Property taxes"),
    ("foreclosure", "Foreclosure & distress"),
    ("owner", "Who owns it"),
    ("occupancy", "Owner occupancy"),
    ("condition", "Assessor's condition rating"),
    ("building", "Building value"),
    ("sales", "Sale history"),
    ("permits", "Permits & code activity"),
    ("landuse", "Land use"),
    ("neighbors", "Compared with neighbors"),
    ("osm", "Map data (OpenStreetMap)"),
    ("photos", "Photo assessment (AI)"),
    ("news", "News coverage"),
    ("calls", "Police & fire calls"),
]

SOURCE_STATES = {
    "oh": "OH", "ky": "KY", "ca": "CA", "indiana": "IN", "washington": "WA", "north-carolina": "NC",
    "florida": "FL", "utah": "UT", "virginia": "VA", "new-york": "NY",
}
STATE_NAMES = {
    "OH": "Ohio", "KY": "Kentucky", "CA": "California", "IN": "Indiana", "WA": "Washington",
    "NC": "North Carolina", "FL": "Florida", "UT": "Utah", "VA": "Virginia", "NY": "New York",
}

ORG_RX = re.compile(r"\b(llc|l\.l\.c|inc|corp|corporation|co|ltd|lp|llp|trust|bank|church|city|county|village|"
                    r"township|state|board|authority|association|assn|partners|properties|holdings|realty|group|"
                    r"company|university|school|district|ministries|foundation|fund|investments?|enterprises|"
                    r"development|homes|land|capital|ventures|management|usa|america|national)\b", re.I)
GOV_RX = re.compile(r"\b(city|county|village|township|state|board of (?:county )?commissioners|commissioners|"
                    r"metropolitan|port authority|united states|u s a|usa|department of|dept of|govt|government|"
                    r"school district|board of education|park district|public library)\b", re.I)
HOUSING_AUTH_RX = re.compile(r"housing authority|metropolitan housing|\bcmha\b|\bhousing\b.*\bauthority\b", re.I)
LAND_BANK_RX = re.compile(r"land ?bank|land reutilization|reutilization corp|landbank", re.I)
LENDER_RX = re.compile(r"\bbank\b|mortgage|\bfannie\b|federal national mortgage|federal home loan|freddie|\bhud\b|"
                       r"secretary of housing|housing and urban|veterans affairs|\bfnma\b|\bfhlmc\b|trustee for|"
                       r"as trustee|loan servic|\bservicing\b|wells fargo|deutsche|\bus bank\b|u s bank|\bpnc\b|"
                       r"fifth third|huntington|jpmorgan|chase\b|citibank|bank of america|nationstar|mr cooper|"
                       r"ocwen|select portfolio|wilmington (?:trust|savings)|bank of new york|bny|\bfsb\b|"
                       r"savings (?:bank|and loan)|credit union|\bn\.?a\.?$", re.I)
ESTATE_RX = re.compile(r"(?<!real )(?<!real-)\bestate\b|\bheirs?\b|\bdeceased\b|\bdecd\b|\bdec'd\b|\bexecutor\b|"
                       r"\bexecutrix\b|\badministrat(?:or|rix)\b|c/o estate", re.I)
LIEN_INVESTOR_RX = re.compile(r"tax ease|\blien\b|\btlf\b|tax certificate|propel financial|woods cove|"
                              r"\bcust(?:odian)? for\b|us bank cust|capital one cust|tower dbw|fig as custodian", re.I)
DISTRESS_RX = re.compile(r"sheriff|foreclos|forfeit|tax deed|auditor'?s deed|land ?bank|land reutilization|"
                         r"\bhud\b|fannie|freddie|federal national|in lieu of foreclosure|deed in lieu|"
                         r"\breo\b|bank owned|receiver", re.I)
VACANT_RX = re.compile(r"vacant|unimproved|\bvac\b|vacant land|lot only", re.I)
RESIDENTIAL_RX = re.compile(r"resid|dwell|single.?fam|two.?fam|three.?fam|multi.?fam|\bcondo|apart|duplex|triplex|"
                            r"house|home|\bsf\b|\bmf\b|\btf\b|\bres\b|mobile home|manufactured", re.I)
NONRES_BUILDING_RX = re.compile(r"commerc|industr|office|retail|store|warehouse|restaurant|hotel|motel|shop|"
                                r"garage|manufactur|church|school|hospital|bank|station|plant|mill|factory|"
                                r"charit|exempt|public|govern|courthouse|library|utility|\bind\b|\bcom\b", re.I)
AG_RX = re.compile(r"agricult|\bfarm|\bcauv\b|crop|pasture|timber|woodland|orchard|\bag\b", re.I)
EXEMPT_RX = re.compile(r"exempt|charit|public|govern|church|school|hospital|cemeter|\bE\b", re.I)

CONDITION_CODES = {
    "EX": "excellent", "VG": "very good", "GD": "good", "G": "good", "AV": "average", "A": "average",
    "N": "normal", "FR": "fair", "F": "fair", "PR": "poor", "P": "poor", "VP": "very poor", "UN": "unsound",
    "US": "unsound", "D": "dilapidated",
}
CONDITION_POINTS = [
    (re.compile(r"no value|\bnv\b", re.I), 18, "carrying no value (unfit or derelict)"),
    (re.compile(r"unsound|dilapidat|unlivab|uninhabit|condemn|very poor|vp\b", re.I), 20, "very poor"),
    (re.compile(r"\bpoor\b", re.I), 16, "poor"),
    (re.compile(r"\bfair\b|below (?:average|normal)", re.I), 9, "fair"),
    (re.compile(r"excellent|very good|\bvg\b|\bex\b", re.I), -8, "very good"),
    (re.compile(r"\bgood\b|above (?:average|normal)", re.I), -6, "good"),
    (re.compile(r"average|normal|\bavg\b", re.I), -2, "average"),
]

NEGLECT_PERMIT_RX = re.compile(r"demol|raze|razing|wreck|condemn|board(?:ed|ing)?[- ]?up|vacant|unsafe|nuisance|"
                               r"emergency|order to|abate|barricade|secure", re.I)
UPKEEP_PERMIT_RX = re.compile(r"roof|remodel|renov|hvac|furnace|heat|a/?c\b|air cond|electric|plumb|addition|deck|"
                              r"siding|window|garage|solar|kitchen|bath|\bnew\b|alter|repair|fence|pool|driveway|"
                              r"water heater|sewer|porch|patio|basement|insulat|dwelling|residential|commercial|"
                              r"fire (?:alrm|alarm|supr|suppression)|sign|mechanical|rehab", re.I)

DATE_RX = re.compile(r"(?:\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b)|(?:\b(\d{4})-(\d{2})-(\d{2}))|"
                     r"(?:\b(\d{1,2})-([A-Za-z]{3})-(\d{4})\b)|(?:\b(19\d{2}|20\d{2})\b)")


# ----------------------------------------------------------------------------
# small parsers
# ----------------------------------------------------------------------------
def money(v):
    """'$1,234.56' / '1,234' / 1234 -> float, else None."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    neg = s.startswith("-") or s.startswith("(")
    s = re.sub(r"[^\d.]", "", s)
    if not s or s == ".":
        return None
    try:
        n = float(s)
    except ValueError:
        return None
    return -n if neg else n


def year_of(v):
    """Pull a year out of a date in any of the formats the counties use."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        if v > 1e11:  # epoch milliseconds (ArcGIS date fields)
            y = datetime.datetime.fromtimestamp(v / 1000, datetime.UTC).year
            return y if 1900 < y <= THIS_YEAR + 1 else None
        if 1700 < v < 2200:
            return int(v)
        return None
    m = DATE_RX.search(str(v))
    if not m:
        return None
    for g in (3, 4, 9, 10):
        if m.group(g):
            y = int(m.group(g))
            return y if 1900 < y <= THIS_YEAR + 1 else None   # 1/1/1900 and far-future dates are placeholders
    return None


def flag(v):
    """'Y'/'YES'/1/True -> True, 'N'/'NO'/0/False -> False, else None."""
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return v
    s = str(v).strip().upper()
    if s in ("Y", "YES", "TRUE", "1", "T", "X"):
        return True
    if s in ("N", "NO", "FALSE", "0", "F"):
        return False
    return None


def state_of_source(src_id):
    if src_id in SOURCE_STATES:
        return SOURCE_STATES[src_id]
    m = re.search(r"-([a-z]{2})(?:-[a-z]+)?$", src_id or "")
    return SOURCE_STATES.get(m.group(1)) if m else None


def pct(a, b):
    return round(100 * a / b) if b else None


def fmt_money(n):
    return "${:,.0f}".format(n)


# ----------------------------------------------------------------------------
# views over the auditor-site tables
# ----------------------------------------------------------------------------
class Details:
    """Convenience views over fetch_details() output: label->value pairs from
    two-column tables, and header tables as (title, headers, rows)."""

    def __init__(self, details):
        self.kv = []       # (label, value, table title, section title)
        self.tables = []   # (section title, table title, headers, rows)
        self.cells = []    # every cell of every table, for free-text sniffing
        self.ok = False
        for sec in (details or {}).get("sections", []):
            if sec.get("error"):
                continue
            for t in sec.get("tables", []):
                self.ok = True
                rows = t.get("rows") or []
                if not rows:
                    continue
                self.cells.extend(c for r in rows for c in r if c)
                if all(len(r) == 2 for r in rows):
                    for lab, val in rows:
                        self.kv.append((lab.strip().rstrip(":").strip(), val.strip(), t.get("title", ""), sec["title"]))
                if len(rows) > 1 and len(rows[0]) >= 3:
                    self.tables.append((sec["title"], t.get("title", ""), [h.strip() for h in rows[0]], rows[1:]))

    def value(self, label_rx):
        rx = re.compile(label_rx, re.I)
        for lab, val, _t, _s in self.kv:
            if rx.fullmatch(lab):
                return val
        return None

    def values(self, label_rx):
        rx = re.compile(label_rx, re.I)
        return [val for lab, val, _t, _s in self.kv if rx.search(lab)]

    def find_tables(self, title_rx=None, header_rx=None):
        trx = re.compile(title_rx, re.I) if title_rx else None
        hrx = re.compile(header_rx, re.I) if header_rx else None
        out = []
        for sec, title, headers, rows in self.tables:
            if trx and not (trx.search(title or "") or trx.search(sec or "")):
                continue
            if hrx and not any(hrx.search(h) for h in headers):
                continue
            out.append((sec, title, headers, rows))
        return out


def column(headers, rx):
    r = re.compile(rx, re.I)
    for i, h in enumerate(headers):
        if r.search(h):
            return i
    return None


# ----------------------------------------------------------------------------
# the scorer
# ----------------------------------------------------------------------------
class Scorer:
    def __init__(self, src, record, details=None, neighbors=None, osm=None, vision=None, news=None, calls=None):
        self.src = src or {}
        self.rec = record or {}
        self.news = news  # None = not searched, else {"query", "articles", "signal", ...}
        self.calls = calls  # None = not fetched, else incidents_for() output
        self.osm = osm  # None = not queried / failed, else list of {type,id,tags}
        self.vision = vision  # None = not run, else {"status": ..., "condition": ..., ...}
        self.summary = self.rec.get("summary") or {}
        self.attrs = self.rec.get("attributes") or {}
        self.signals = self.src.get("signals") or {}
        self.d = Details(details)
        self.neighbors = neighbors or []
        self.state = state_of_source(self.src.get("id", ""))
        self.factors = []
        self.owner = str(self.summary.get("owner") or "").strip()
        self.owner_kind = self._owner_kind()
        self.residential = self._looks_residential()
        self.vacant_use = self._looks_vacant()

    # -- helpers ------------------------------------------------------------
    def sig(self, name):
        field = self.signals.get(name)
        if not field:
            return None
        if isinstance(field, list):
            for f in field:
                v = self.attrs.get(f)
                if v not in (None, ""):
                    return v
            return None
        return self.attrs.get(field)

    def add(self, key, points, evidence, kind=None, cap=None, direct=None):
        """Record a factor. kind: risk (adds), good (subtracts), neutral, unknown.
        direct: a short phrase when this is first-hand evidence of abandonment
        (a headline, a photo read, a map tag), as opposed to paperwork."""
        if kind is None:
            kind = "risk" if points > 0 else "good" if points < 0 else "neutral"
        if cap is not None:
            points = max(-cap, min(cap, points))
        label = dict(FACTORS)[key]
        f = {"key": key, "label": label, "points": int(round(points)), "kind": kind, "evidence": evidence}
        if direct:
            f["direct"] = direct
        self.factors.append(f)

    def unknown(self, key, why):
        self.add(key, 0, why, "unknown")

    LAND_USE_RX = re.compile(r"land use(?: code)?\s*:?\s*(\d{3}(?:-[A-Z])?\b\s*-?\s*[^|]{3,80}?)(?:\s+(?:Sales|Images)\b|$)", re.I)

    def site_land_use(self):
        """Land-use description scraped from the auditor page, if any."""
        if not hasattr(self, "_site_lu"):
            self._site_lu = None
            for cell in self.d.cells:
                m = self.LAND_USE_RX.search(cell)
                if m:
                    self._site_lu = re.sub(r"\s+", " ", m.group(1)).strip(" -")
                    break
        return self._site_lu

    def use_text(self):
        """Best human-readable land use: the auditor page's description, else the record's."""
        return self.site_land_use() or str(self.summary.get("landUse") or self.summary.get("propertyClass") or "").strip()

    def class_text(self):
        return " ".join([str(self.summary.get(k) or "") for k in ("propertyClass", "landUse", "zoning")] + [self.site_land_use() or ""])

    def _looks_vacant(self):
        txt = self.class_text()
        cls = str(self.summary.get("propertyClass") or "").strip()
        if cls in ("100", "300", "400", "500", "600"):   # Ohio vacant-land classes
            return True
        if VACANT_RX.search(txt) and not re.search(r"\d+\s*(?:units?|apts?)", txt, re.I):
            return True
        return False

    def _looks_residential(self):
        txt = self.class_text()
        cls = str(self.summary.get("propertyClass") or "").strip()
        if re.fullmatch(r"5\d\d", cls):
            return True
        if re.fullmatch(r"[1346]\d\d", cls):
            return False
        return bool(RESIDENTIAL_RX.search(txt)) and not NONRES_BUILDING_RX.search(txt.replace("RES", ""))

    def _should_have_building(self):
        if self.vacant_use:
            return False
        txt = self.class_text()
        cls = str(self.summary.get("propertyClass") or "").strip()
        if re.fullmatch(r"[345]\d[1-9]", cls) or re.fullmatch(r"[345][1-9]\d", cls):
            return True
        if self.summary.get("yearBuilt") or self.summary.get("sqft"):
            return True
        return bool(RESIDENTIAL_RX.search(txt) or NONRES_BUILDING_RX.search(txt))

    def _owner_kind(self):
        n = self.owner
        if not n:
            return None
        if LAND_BANK_RX.search(n):
            return "landbank"
        if HOUSING_AUTH_RX.search(n):
            return "housing-authority"
        if GOV_RX.search(n) and not LENDER_RX.search(n):
            return "government"
        if LIEN_INVESTOR_RX.search(n):
            return "lien-investor"
        if LENDER_RX.search(n):
            return "lender"
        if ESTATE_RX.search(n):
            return "estate"
        if re.search(r"\b(llc|l\.l\.c|inc|corp|ltd|lp|llp|properties|holdings|realty|investments?|rentals?|homes)\b", n, re.I):
            return "company"
        if ORG_RX.search(n):
            return "organization"
        return "person"

    # -- factors ------------------------------------------------------------
    def f_taxes(self):
        delinquent = money(self.sig("delinquentTaxes"))
        annual = money(self.summary.get("annualTaxes")) or money(self.sig("annualTaxes"))
        notes, pts, had_data = [], 0, delinquent is not None

        # Auditor-site tables: "Delinquent Real Estate $x", "Prior Delinquent" columns, Clermont's "Delq Taxes".
        site_delq = 0.0
        for val in self.d.values(r"delinq|delq|past due|prior due"):
            m = money(val)
            if m is not None:
                had_data = True
                if m > 0:
                    site_delq = max(site_delq, m)
        for _sec, title, headers, rows in self.d.find_tables(header_rx=r"delq|delinq"):
            col = column(headers, r"delq|delinq")
            for r in rows:
                if len(r) > col and not re.search(r"paid|credit", r[0], re.I):
                    m = money(r[col])
                    if m is not None:
                        had_data = True
                        if m > 0:
                            site_delq = max(site_delq, m)
        if site_delq and (delinquent is None or site_delq > delinquent):
            delinquent = site_delq

        lien = any(flag(v) for v in self.d.values(r"tax lien (?:pending|sold)|lien sold|lien pending"))
        certified = any(re.search(r"\d{4}", v or "") for v in self.d.values(r"certified delinquent"))
        plan = any(flag(v) for v in self.d.values(r"delinquent payment plan|payment plan"))
        delq_date = self.sig("delinquentDate")
        if delq_date not in (None, ""):
            had_data = True

        if delinquent and delinquent > 0:
            years = delinquent / annual if annual and annual > 0 else None
            if years is not None and years >= 2:
                pts = 30 if years >= 5 else 25
                notes.append(f"{fmt_money(delinquent)} delinquent, about {years:.1f} years of taxes")
            elif years is not None and years >= 1:
                pts = 18
                notes.append(f"{fmt_money(delinquent)} delinquent, more than a full year of taxes")
            elif years is not None:
                pts = 10 if years >= 0.4 else 6
                notes.append(f"{fmt_money(delinquent)} delinquent ({years:.0%} of a year's taxes)")
            else:
                pts = 12 if delinquent > 500 else 6
                notes.append(f"{fmt_money(delinquent)} in delinquent taxes")
        elif certified or (delq_date not in (None, "")):
            pts = 15
            notes.append("Certified delinquent")
            if delq_date not in (None, ""):
                y = year_of(delq_date)
                if y:
                    notes[-1] += f" since {y}"
        if lien:
            pts = max(pts, 18) + 5
            notes.append("a tax lien has been sold or is pending")
        if plan:
            pts = max(pts, 8)
            notes.append("on a delinquent payment plan")

        if pts > 0:
            return self.add("taxes", pts, "; ".join(notes), cap=30)
        if had_data or self.d.find_tables(header_rx=r"1st half|first half|tax year"):
            paid = money(self.sig("taxesPaid"))
            if paid is not None and annual and paid >= annual * 0.95:
                return self.add("taxes", -6, f"Taxes are current ({fmt_money(paid)} of {fmt_money(annual)} paid this year)")
            return self.add("taxes", -5, "No delinquent taxes on record")
        self.unknown("taxes", "This source does not publish tax payment status")

    def f_foreclosure(self):
        fc = flag(self.sig("foreclosure"))
        site_fc = flag(self.d.value(r"foreclosure|in foreclosure|foreclosure status"))
        if fc or site_fc:
            return self.add("foreclosure", 25, "The county flags this parcel as being in foreclosure")
        # Distress language in the transfer / sales tables and the deed type.
        hits = []
        for sec, title, headers, rows in self.d.find_tables(title_rx=r"transfer|sale|conveyance|deed", header_rx=r"date|year|price|owner|deed|type|conveyance"):
            ycol = column(headers, r"year|date")
            for r in rows:
                text = " ".join(r)
                m = DISTRESS_RX.search(text)
                if m:
                    y = year_of(r[ycol]) if ycol is not None and len(r) > ycol else year_of(text)
                    hits.append((y or 0, m.group(0)))
        deed = str(self.sig("deedType") or self.d.value(r"deed type|conveyance type|sale type|instrument") or "")
        if DISTRESS_RX.search(deed):
            hits.append((year_of(self.summary.get("saleDate")) or THIS_YEAR, deed))
        if flag(self.sig("sheriffSale")):
            hits.append((year_of(self.summary.get("saleDate")) or THIS_YEAR, "sheriff's sale"))
        if flag(self.sig("forfeitedLand")):
            hits.append((year_of(self.summary.get("saleDate")) or THIS_YEAR, "forfeited land sale"))
        if hits:
            hits.sort(reverse=True)
            y, word = hits[0]
            recent = y >= THIS_YEAR - 10
            desc = f"Transfer records mention '{word.strip()}'" + (f" in {y}" if y else "")
            return self.add("foreclosure", 15 if recent else 5, desc + ("" if recent else " (more than 10 years ago)"))
        if fc is False or site_fc is False:
            return self.add("foreclosure", -3, "No foreclosure on record")
        if self.d.ok:
            return self.add("foreclosure", 0, "Nothing in the transfer history points to a distressed sale", "neutral")
        self.unknown("foreclosure", "No foreclosure or transfer-history data from this source")

    def f_owner(self):
        k = self.owner_kind
        n = self.owner
        if not n:
            return self.unknown("owner", "Owner name not published")
        if k == "landbank":
            return self.add("owner", 20, f"Owned by a land bank ({n}), which takes title to tax-foreclosed and abandoned property")
        if k == "lien-investor":
            return self.add("owner", 12, f"Owner looks like a tax-lien investor or custodian ({n})")
        if k == "lender":
            if self.residential:
                return self.add("owner", 15, f"Held by a lender ({n}): a home in a bank's name is usually a foreclosure")
            return self.add("owner", 0, f"Owned by a financial institution ({n}); on a commercial parcel that is usually its own premises", "neutral")
        if k == "estate":
            return self.add("owner", 10, f"Owner is an estate or heirs ({n}); property may be sitting in probate")
        if k == "housing-authority":
            return self.add("owner", 0, f"Public housing authority ({n})", "neutral")
        if k == "government":
            if self.residential:
                return self.add("owner", 10, f"A government body ({n}) owns a residential-use parcel, often the result of tax foreclosure or a demolition program")
            return self.add("owner", 0, f"Government-owned ({n})", "neutral")
        if k == "company":
            if self.residential:
                return self.add("owner", 3, f"Held through a company ({n}); investor-owned housing is more often left to slide")
            if re.search(r"acquisition|repurpos|redevelop|opportunit|land holdings|site holdings|\bland\b", n, re.I):
                return self.add("owner", 4, f"Held by a single-purpose acquisition or redevelopment entity ({n}); such parcels are usually idle between uses")
            return self.add("owner", 0, f"Company-owned ({n})", "neutral")
        if k == "organization":
            return self.add("owner", 0, f"Owned by an organization ({n})", "neutral")
        return self.add("owner", 0, "Owned by an individual", "neutral")

    def f_occupancy(self):
        occ = flag(self.sig("ownerOccupied"))
        if occ is None:
            occ = flag(self.d.value(r"owner occupancy credit|owner occupied|owner occupancy|2\.5% reduction|2\.5% rollback"))
        hs = flag(self.sig("homestead"))
        if hs is None:
            hs = flag(self.d.value(r"homestead|homestead exemption|homestead reduction"))
            if hs is None:
                v = money(self.sig("homesteadValue"))
                hs = (v > 0) if v is not None else None
        rental = flag(self.sig("rentalRegistered"))
        if rental is None:
            rental = flag(self.d.value(r"rental registration|registered rental|rental"))

        notes, pts = [], 0
        if occ:
            pts -= 10
            notes.append("receives the owner-occupancy tax credit")
        if hs:
            pts -= 5
            notes.append("has a homestead exemption (owner lives here)")

        mailing = str(self.summary.get("mailing") or "")
        address = str(self.summary.get("address") or "")
        if mailing and (self.owner_kind in (None, "person", "estate") or (self.owner_kind == "company" and self.residential)):
            m_num = re.match(r"\s*(?:[A-Z .&'-]+,\s*)?(\d+[A-Z]?)\s+([A-Z0-9 .'-]+?)(?:,|$)", mailing.upper())
            a_num = re.match(r"\s*(\d+[A-Z]?)\s+([A-Z0-9 .'-]+?)(?:,|$)", address.upper())
            m_state = None
            sm = re.search(r"\b([A-Z]{2})\b[ ,]*\d{5}(?:-\d{4})?\s*$", mailing.upper()) or re.search(r"[ ,]\b([A-Z]{2})\s*$", mailing.upper().strip())
            if sm:
                m_state = sm.group(1)
            po_box = bool(re.search(r"\bP\.?\s*O\.?\s*BOX\b|\bPO BOX\b|\bBOX \d", mailing, re.I))
            same_house = bool(m_num and a_num and m_num.group(1) == a_num.group(1)
                              and m_num.group(2).split()[0] == a_num.group(2).split()[0])
            if same_house and not occ:
                pts -= 6
                notes.append("tax bills go to the property itself")
            elif same_house:
                notes.append("tax bills go to the property itself")
            elif po_box:
                pts += 5
                notes.append("tax bills go to a PO box")
            elif m_state and self.state and m_state != self.state and m_state in STATE_NAMES:
                pts += 10
                notes.append(f"tax bills go out of state, to {STATE_NAMES[m_state]}")
            elif m_num and a_num and not occ:
                pts += 4
                notes.append(f"tax bills go to a different address ({mailing.title()})")
        elif mailing and self.owner_kind == "company":
            sm = re.search(r"\b([A-Z]{2})\b[ ,]*\d{5}(?:-\d{4})?\s*$", mailing.upper()) or re.search(r"[ ,]\b([A-Z]{2})\s*$", mailing.upper().strip())
            m_state = sm.group(1) if sm else None
            if m_state and self.state and m_state != self.state and m_state in STATE_NAMES:
                pts += 3
                notes.append(f"company-owned from out of state ({STATE_NAMES[m_state]})")
            elif re.search(r"\bP\.?\s*O\.?\s*BOX\b|\bPO BOX\b", mailing, re.I):
                pts += 2
                notes.append("company-owned, tax bills go to a PO box")
            else:
                notes.append("company-owned, so the mailing address says little about occupancy")
        elif mailing:
            notes.append("organization-owned, so the mailing address says little about occupancy")

        if rental:
            notes.append("registered with the county as a rental (an engaged landlord, not owner-occupied)")
            pts = max(pts, 0) if pts > 0 else pts
        if occ is False and hs is False and not notes:
            pts += 3
            notes.append("no owner-occupancy or homestead credit claimed")

        if not notes:
            return self.unknown("occupancy", "No mailing address or occupancy credits published")
        text = "; ".join(notes)
        return self.add("occupancy", pts, text[0].upper() + text[1:], cap=18)

    def f_condition(self):
        raw = self.sig("condition")
        if raw in (None, ""):
            raw = self.d.value(r"condition|cdu|physical condition|cond|bldg condition|building condition")
        if raw in (None, ""):
            for _sec, _title, headers, rows in self.d.find_tables(header_rx=r"^(condition|cdu|cond)$"):
                col = column(headers, r"^(condition|cdu|cond)$")
                vals = [r[col] for r in rows if len(r) > col and r[col].strip()]
                if vals:
                    raw = vals[0]
                    break
        grade = self.sig("grade")
        if grade in (None, ""):
            grade = self.d.value(r"grade|quality grade|bldg grade")
        notes, pts, found = [], 0, False
        if raw not in (None, ""):
            text = re.sub(r"\s+", " ", str(raw)).strip()
            word = CONDITION_CODES.get(text.upper(), text)
            m = re.match(r"^([A-Z]{1,2})\s*-\s*(.+)$", text)
            if m:
                word = m.group(2) if m.group(2).upper() != "NO VALUE" else "no value"
            for rx, p, name in CONDITION_POINTS:
                if rx.search(word):
                    pts += p
                    notes.append(f"assessor rates the building's condition as {name} ('{text}')")
                    found = True
                    break
            if not found:
                notes.append(f"condition code '{text}' (not interpreted)")
        if grade not in (None, ""):
            g = re.sub(r"^\d+\s*-\s*", "", str(grade).strip().upper()).strip()
            if re.match(r"^[DE]", g):
                pts += 4
                notes.append(f"low construction grade '{g}'")
                found = True
            elif found:
                notes.append(f"grade {g}")
        if not notes:
            return self.unknown("condition", "This source does not publish a condition rating")
        text = "; ".join(notes)
        return self.add("condition", pts, text[0].upper() + text[1:], None if found else "neutral", cap=24)

    def f_building(self):
        imp = money(self.summary.get("improvementValue"))
        land = money(self.summary.get("landValue"))
        notes, pts = [], 0
        use = self.use_text() or "this class"

        # Value history from the auditor's site: latest improvement value against its recent peak.
        hist = []
        for _sec, _title, headers, rows in self.d.find_tables(title_rx=r"value", header_rx=r"improvement|building|bldg"):
            ycol, icol = column(headers, r"year"), column(headers, r"improvement|building|bldg")
            if ycol is None or icol is None:
                continue
            for r in rows:
                if len(r) > max(ycol, icol):
                    y, v = year_of(r[ycol]), money(r[icol])
                    if y and v is not None:
                        hist.append((y, v))
        if hist:
            hist.sort()
            latest_y, latest = hist[-1]
            recent = [(y, v) for y, v in hist if y >= latest_y - 15]
            peak_y, peak = max(recent, key=lambda t: t[1])
            if peak > 0 and latest == 0 and peak_y < latest_y:
                pts += 15
                notes.append(f"building value written down from {fmt_money(peak)} ({peak_y}) to $0 in {latest_y}")
            elif peak > 0 and latest < peak * 0.5:
                pts += 12
                notes.append(f"building value fell {pct(peak - latest, peak)}% from its {peak_y} peak of {fmt_money(peak)}")
            elif peak > 0 and latest < peak * 0.75:
                pts += 8
                notes.append(f"building value down {pct(peak - latest, peak)}% since {peak_y}")
            elif len(recent) > 1 and latest > recent[0][1] * 1.1:
                pts -= 3
                notes.append(f"building value has risen since {recent[0][0]}")
            if imp is None:
                imp = latest

        bor = flag(self.sig("boardOfRevision"))
        bor_site = self.d.value(r"board of revision")
        if bor_site and (flag(bor_site) or re.match(r"yes", bor_site, re.I)):
            bor = True
        if bor:
            pts += 4
            m = re.search(r"\((\d{2})\)", bor_site or "")
            notes.append("the owner contested the valuation at the Board of Revision" + (f" (20{m.group(1)})" if m else ""))
        if imp is not None and imp <= 0 and not land and not hist:
            return self.unknown("building", "The county shows no valuation at all (new or split parcel?)")
        if imp is not None:
            if imp <= 0 and self._should_have_building():
                if not hist or hist[-1][1] != 0 or len(hist) < 2:
                    pts += 15
                    notes.append(f"the county carries no building value on a parcel classed as '{use}': the structure may be gone or condemned")
            elif imp > 0 and land and land > 0 and not self.vacant_use:
                ratio = imp / land
                if ratio < 0.25:
                    pts += 8
                    notes.append(f"the building is valued at only {pct(imp, land)}% of the land ({fmt_money(imp)} vs {fmt_money(land)})")
                elif ratio < 0.6:
                    pts += 3
                    notes.append(f"building worth {pct(imp, land)}% of the land value")
                elif not notes:
                    pts -= 2
                    notes.append(f"building value ({fmt_money(imp)}) is healthy relative to the land ({fmt_money(land)})")
        if not notes:
            if imp is None:
                return self.unknown("building", "No building value published")
            return self.add("building", 0, f"Building value {fmt_money(imp)}", "neutral")
        text = "; ".join(notes)
        return self.add("building", pts, text[0].upper() + text[1:], cap=20)

    def f_sales(self):
        transfers = []  # (year, price)
        for _sec, _title, headers, rows in self.d.find_tables(title_rx=r"transfer|sale", header_rx=r"date|year"):
            ycol, pcol = column(headers, r"date|year"), column(headers, r"price|amount|consideration")
            for r in rows:
                if len(r) > ycol:
                    y = year_of(r[ycol])
                    p = money(r[pcol]) if pcol is not None and len(r) > pcol else None
                    if y:
                        transfers.append((y, p))
        sy, sp = year_of(self.summary.get("saleDate")), money(self.summary.get("salePrice"))
        if sy and not any(y == sy for y, _p in transfers):
            transfers.append((sy, sp))
        if not transfers:
            return self.unknown("sales", "No sale history published")
        transfers.sort(reverse=True)
        latest_y, latest_p = transfers[0]
        total = money(self.summary.get("totalValue"))
        notes, pts = [], 0
        recent5 = [t for t in transfers if t[0] >= THIS_YEAR - 5]
        flipping = len(recent5) >= 3
        if flipping:
            pts += 6
            notes.append(f"changed hands {len(recent5)} times in the last five years")
        priced = [(y, p) for y, p in transfers if p and p > 10000]
        if len(priced) >= 2 and priced[0][0] >= THIS_YEAR - 10:
            (y1, p1), (y0, p0) = priced[0], priced[1]
            if p0 > 0 and p1 < p0 * 0.7 and y1 > y0:
                pts += 6
                notes.append(f"sold for {fmt_money(p1)} in {y1}, {pct(p0 - p1, p0)}% less than the {fmt_money(p0)} paid in {y0}")
        if latest_y >= THIS_YEAR - 3 and latest_p and latest_p > 10000 and (not total or latest_p >= total * 0.5):
            if flipping or (not self.residential and self.owner_kind != "person"):
                notes.append(f"sold for {fmt_money(latest_p)} in {latest_y} (a property in transition, not evidence of upkeep)")
            else:
                pts -= 8
                notes.append(f"sold at a market price ({fmt_money(latest_p)}) in {latest_y}")
        elif latest_y >= THIS_YEAR - 5 and latest_p is not None and latest_p <= 1000 and self.owner_kind in ("person", "company", "estate", None):
            pts += 4
            notes.append(f"last transfer in {latest_y} was for {fmt_money(latest_p)} (not an arm's-length sale)")
        elif latest_y <= THIS_YEAR - 30:
            notes.append(f"same owner on record since {latest_y}")
            if self.owner_kind == "estate":
                pts += 4
        else:
            notes.append(f"last transfer {latest_y}" + (f" for {fmt_money(latest_p)}" if latest_p else ""))
        text = "; ".join(notes)
        return self.add("sales", pts, text[0].upper() + text[1:], None if pts else "neutral", cap=12)

    def f_permits(self):
        tables = self.d.find_tables(title_rx=r"permit", header_rx=r"date|year|purpose|description|type|number")
        if not tables:
            if self.d.ok and any(re.search(r"permit", s or "", re.I) for s, _t, _h, _r in self.d.tables):
                return self.add("permits", 0, "No permits on file", "neutral")
            return self.unknown("permits", "This source does not publish permits")
        neglect, upkeep = [], []
        for _sec, _title, headers, rows in tables:
            ycol = column(headers, r"date|year")
            for r in rows:
                text = " ".join(r)
                y = year_of(r[ycol]) if ycol is not None and len(r) > ycol else year_of(text)
                purpose = " ".join(c for i, c in enumerate(r) if i != ycol and not re.fullmatch(r"[\d$,.\-A-Z]*\d[\d$,.\-A-Z]*", c)).strip()
                if NEGLECT_PERMIT_RX.search(text):
                    neglect.append((y or 0, purpose or text))
                elif UPKEEP_PERMIT_RX.search(text) or money(" ".join(r)) :
                    upkeep.append((y or 0, purpose or text))
        notes, pts = [], 0
        if neglect:
            neglect.sort(reverse=True)
            y, what = neglect[0]
            recent = y >= THIS_YEAR - 10
            pts += 15 if recent else 6
            notes.append(f"permit or order for '{what.strip()[:60]}'" + (f" in {y}" if y else ""))
        if upkeep:
            upkeep.sort(reverse=True)
            y, what = upkeep[0]
            if y >= THIS_YEAR - 5:
                pts -= 10
                notes.append(f"improvement permit in {y} ({what.strip()[:60] or 'work on the building'})")
            elif y >= THIS_YEAR - 12:
                pts -= 4
                notes.append(f"most recent improvement permit {y}")
            else:
                pts += 2
                notes.append(f"no permits since {y}" if y else "old permits only")
        if not notes:
            return self.add("permits", 0, "No permits on file", "neutral")
        text = "; ".join(notes)
        return self.add("permits", pts, text[0].upper() + text[1:], cap=15)

    def f_landuse(self):
        txt = self.class_text().strip()
        use = self.use_text()
        if not txt:
            return self.unknown("landuse", "No land-use class published")
        if self.vacant_use:
            return self.add("landuse", 8, f"Classed as vacant land ('{use}'): no structure to maintain, but vacant lots are where neglect shows first")
        if AG_RX.search(txt) and not self.residential:
            return self.add("landuse", 0, f"Agricultural use ('{use}')", "neutral")
        if EXEMPT_RX.search(txt) and not self.residential:
            return self.add("landuse", 0, f"Tax-exempt use ('{use}')", "neutral")
        if self.residential:
            return self.add("landuse", 0, f"Residential ('{use}')", "neutral")
        return self.add("landuse", 0, f"'{use}'", "neutral")

    def f_neighbors(self):
        imp = money(self.summary.get("improvementValue"))
        if not self.neighbors:
            return self.unknown("neighbors", "Neighbor comparison not available for this source")
        if imp is None or (imp <= 0 and not money(self.summary.get("landValue"))):
            return self.unknown("neighbors", "No building value to compare with neighbors")
        if self.vacant_use:
            return self.add("neighbors", 0, "Vacant land: no building to compare", "neutral")
        cls = str(self.summary.get("propertyClass") or "")
        same = [n for n in self.neighbors if str(n.get("propertyClass") or "") == cls and money(n.get("improvementValue")) is not None]
        pool = same if len(same) >= 5 else [n for n in self.neighbors if money(n.get("improvementValue")) is not None]
        vals = [money(n["improvementValue"]) for n in pool]
        vals = [v for v in vals if v is not None]
        if len(vals) < 5:
            return self.unknown("neighbors", "Too few comparable parcels nearby")
        nonzero = [v for v in vals if v > 0] or vals
        med = statistics.median(nonzero)
        what = f"{len(vals)} {'similar ' if pool is same else ''}parcels within ~150 m"
        if med <= 0:
            return self.add("neighbors", 0, f"Neighbors carry no building value either ({what})", "neutral")
        ratio = imp / med
        if imp <= 0:
            return self.add("neighbors", 10, f"No building value, while the median of {what} is {fmt_money(med)}")
        if ratio < 0.4:
            return self.add("neighbors", 10, f"Building valued at {pct(imp, med)}% of the median ({fmt_money(med)}) for {what}")
        if ratio < 0.65:
            return self.add("neighbors", 5, f"Building valued at {pct(imp, med)}% of the median ({fmt_money(med)}) for {what}")
        if ratio > 1.25:
            return self.add("neighbors", -4, f"Building valued above its neighbors ({pct(imp, med)}% of the {fmt_money(med)} median for {what})")
        return self.add("neighbors", -1, f"In line with neighbors ({pct(imp, med)}% of the {fmt_money(med)} median for {what})")

    def f_osm(self):
        """Volunteer mappers tag closed and demolished places: disused:shop=mall,
        abandoned=yes, demolished:building=yes, shop=vacant, landuse=construction."""
        if self.osm is None:
            return self.unknown("osm", "OpenStreetMap could not be queried")
        unavailable = any(el.get("type") == "_osm_unavailable" for el in self.osm)
        gone, idle, redevelop, names = [], [], [], []
        for el in self.osm:
            if el.get("type") == "_osm_unavailable":
                continue
            t = el.get("tags") or {}
            name = t.get("name") or t.get("disused:name") or t.get("old_name") or ""
            label = name or " ".join(f"{k}={v}" for k, v in t.items() if re.match(r"^(disused|abandoned|demolished|was|razed|ruins|shop|building|landuse)(:|$)", k))[:60]
            if any(k.startswith(("demolished:", "razed:", "destroyed:", "removed:", "was:")) for k in t):
                gone.append(label)
            elif any(k.startswith(("abandoned", "disused", "ruins")) or k == "ruins" for k in t) or t.get("shop") == "vacant" or t.get("vacant") \
                    or t.get("building") in ("ruins", "collapsed", "abandoned", "disused"):
                idle.append(label)
            elif t.get("landuse") in ("construction", "brownfield", "greenfield") or any(k.startswith("construction:") for k in t):
                redevelop.append(label)
            if name:
                names.append(name)
        notes, pts = [], 0
        closed = []
        for el in self.osm:
            w = el.get("wiki") or {}
            text = (w.get("extract") or "")[:400]
            if text and re.search(r"\b(?:was|were) (?:a|an|the)\b|\bformer(?:ly)?\b|\bclosed (?:in|on|permanently|down)\b|"
                                  r"\bdemolished\b|\babandoned\b|\bdefunct\b|\bceased\b|\bshut (?:down|its doors)\b", text, re.I):
                closed.append(w.get("title") or el.get("tags", {}).get("name") or "the landmark")
        if closed:
            pts += 12
            notes.append(f"Wikipedia describes {'; '.join(dict.fromkeys(closed))} in the past tense (closed or former)")
        if idle:
            pts += 12
            notes.append(f"mapped as abandoned, disused or vacant ({len(idle)} feature{'s' if len(idle) > 1 else ''}: {'; '.join(dict.fromkeys(idle))[:120]})")
        if gone:
            pts += 10 if not idle else 4
            notes.append(f"{len(gone)} building{'s' if len(gone) > 1 else ''} mapped as demolished")
        if redevelop:
            pts += 3 if not (idle or gone) else 0
            notes.append("mapped as a construction or brownfield site (redevelopment under way)")
        if not notes:
            if unavailable:
                return self.unknown("osm", "OpenStreetMap could not be queried; Wikipedia had nothing to add")
            return self.add("osm", 0, "Nothing on the parcel is tagged abandoned, disused or demolished in OpenStreetMap", "neutral")
        text = "; ".join(notes)
        direct = None
        if closed:
            direct = f"Wikipedia describes {closed[0]} as closed or former"
        elif idle:
            direct = "Mapped as abandoned or disused in OpenStreetMap"
        elif gone:
            direct = "Buildings mapped as demolished in OpenStreetMap"
        return self.add("osm", pts, text[0].upper() + text[1:], cap=20, direct=direct)

    def f_photos(self):
        """Claude's read of the aerial imagery (current vs. a few years back), the
        auditor's photos and Street View. Only when the server has an API key."""
        v = self.vision
        if not v:
            return self.unknown("photos", "Set ANTHROPIC_API_KEY in .env for a photo-based condition read")
        if v.get("status") != "ok":
            return self.unknown("photos", v.get("error") or "Photo assessment unavailable")
        cond = (v.get("condition") or "unclear").lower()
        conf = float(v.get("confidence") or 0)
        obs = "; ".join(str(o) for o in (v.get("observations") or [])[:4])
        imgs = v.get("images") or 0
        tail = f" ({imgs} image{'s' if imgs != 1 else ''}, {v.get('model', 'Claude')}, confidence {conf:.0%})"
        if cond == "derelict":
            pts = 35 if conf >= 0.6 else 20
            return self.add("photos", pts, f"Imagery reads as derelict: {obs or 'no detail given'}{tail}", cap=35,
                            direct=f"Imagery reads as derelict ({obs.split(';')[0] if obs else 'photo assessment'})" if conf >= 0.6 else None)
        if cond == "declining":
            pts = 12 if conf >= 0.5 else 6
            return self.add("photos", pts, f"Imagery shows decline: {obs or 'no detail given'}{tail}", cap=35)
        if cond == "maintained":
            pts = -10 if conf >= 0.5 else -4
            return self.add("photos", pts, f"Imagery looks maintained: {obs or 'no detail given'}{tail}", cap=35)
        return self.add("photos", 0, f"Imagery inconclusive: {obs or v.get('summary') or 'no clear read'}{tail}", "neutral")

    def f_news(self):
        """Headlines about the property: closures, demolition, lawsuits and
        blight push the score up; reopenings and renovations pull it down."""
        n = self.news
        if n is None:
            return self.unknown("news", "News not searched")
        if n.get("error"):
            return self.unknown("news", f"News search failed ({n['error'][:60]})")
        if not n.get("query"):
            return self.unknown("news", n.get("note") or "No name or address to search the news for")
        arts = n.get("articles") or []
        sig = n.get("signal") or {}
        q = n["query"]
        if not arts:
            return self.add("news", 0, f"No news coverage found for {q}", "neutral")
        d, r = float(sig.get("distress") or 0), float(sig.get("revival") or 0)
        distress_arts = [a for a in arts if a.get("tone") in ("distress", "mixed")]
        explicit_rx = re.compile(r"abandon|derelict|shutter|vacant|condemn|demoli|razed|blight|dilapidat|eyesore|\bempty\b|"
                                 r"\bclosed\b|\bclos(?:es|ing)\b|dead mall|torn down|\bruins?\b", re.I)
        explicit = [a for a in distress_arts if explicit_rx.search(a["title"]) and (a.get("date") or "0")[:4] >= str(THIS_YEAR - 3)]
        top = (explicit + [a for a in distress_arts if a not in explicit])[:2]
        top_r = [a for a in arts if a.get("tone") == "revival"][:1]
        quote = lambda a: f"\u201c{a['title'][:90]}\u201d ({a.get('source') or 'news'}, {(a.get('date') or '')[:4]})"
        pts, notes, direct = 0, [], None
        if explicit and d >= 1:
            pts += 25
            m = explicit_rx.search(explicit[0]["title"])
            words = {"abandon": "abandoned", "demoli": "demolished", "shutter": "shuttered", "condemn": "condemned",
                     "closes": "closing", "closing": "closing", "dilapidat": "dilapidated", "razed": "razed"}
            word = words.get(m.group(0).lower(), m.group(0).lower())
            direct = f"News calls it {word}: {quote(explicit[0])}"
        elif d >= 2:
            pts += 15
        elif d >= 1:
            pts += 8
        elif d > 0:
            pts += 4
        if top:
            lead = f"; {len(explicit)} headline{'s' if len(explicit) != 1 else ''} say{'s' if len(explicit) == 1 else ''} it outright: " if explicit else ", e.g. "
            notes.append(f"{len(distress_arts)} of {len(arts)} articles describe distress" + lead + "; ".join(quote(a) for a in top))
        if r >= 1:
            pts -= 6 if d == 0 else 3
            notes.append(("renewal coverage too: " if d else "coverage is about renewal: ") + "; ".join(quote(a) for a in top_r))
        if not notes:
            return self.add("news", 0, f"{len(arts)} article{'s' if len(arts) != 1 else ''} about {q}, none pointing either way", "neutral")
        text = "; ".join(notes)
        return self.add("news", pts, text[0].upper() + text[1:], cap=25, direct=direct)

    # -- run ------------------------------------------------------------------
    def f_calls(self):
        """Police and fire calls for service over the past year. Structure fires,
        trespassing, vandalism, break-ins and 'vacant' calls at the address push the
        score up; routine medical calls at a home say someone lives there."""
        c = self.calls
        if c is None:
            return self.unknown("calls", "Police and fire call feeds not checked")
        if c.get("error"):
            return self.unknown("calls", f"Call feeds unavailable ({str(c['error'])[:60]})")
        if not c.get("coverage"):
            return self.unknown("calls", c.get("note") or "No public police or fire call feed covers this address")
        calls = c.get("calls") or []
        on = [x for x in calls if x.get("onParcel")]
        near = [x for x in calls if not x.get("onParcel")]
        if not calls:
            return self.add("calls", 0, "No police or fire calls at or next to this address in the past year", "neutral")

        def count(sel, cats):
            return sum(1 for x in sel if x.get("category") in cats)

        def vac(sel):
            return sum(1 for x in sel if re.search(r"vacant|squat|abandon", (x.get("type") or "") + " " + (x.get("disposition") or ""), re.I))

        pts, notes = 0.0, []
        fires_on, fires_near = count(on, ("fire",)), count(near, ("fire",))
        prop_on, prop_near = count(on, ("property",)), count(near, ("property",))
        dis_on, dis_near = count(on, ("disorder",)), count(near, ("disorder",))
        med_on = count(on, ("medical",))
        vac_all = vac(calls)
        if fires_on:
            pts += min(14, 6 * fires_on)
            ex = next((x for x in on if x.get("category") == "fire"), None)
            notes.append(f"{fires_on} fire-type call{'s' if fires_on != 1 else ''} on the parcel" + (f" (e.g. {ex['type']}, {ex['time'][:10]})" if ex else ""))
        elif fires_near >= 2:
            pts += min(6, 2 * fires_near)
            notes.append(f"{fires_near} fire-type calls on this block")
        if prop_on:
            pts += min(10, 2.5 * prop_on)
            kinds = sorted({x["type"] for x in on if x.get("category") == "property"})[:3]
            notes.append(f"{prop_on} trespassing/vandalism/break-in call{'s' if prop_on != 1 else ''} on the parcel ({', '.join(kinds)})")
        elif prop_near >= 3:
            pts += min(5, prop_near)
            notes.append(f"{prop_near} trespassing/vandalism/break-in calls on this block")
        if vac_all:
            pts += min(8, 4 * vac_all)
            notes.append(f"{vac_all} call{'s mention' if vac_all != 1 else ' mentions'} a vacant or squatted building")
        if dis_on >= 3:
            pts += min(6, dis_on)
            notes.append(f"{dis_on} disorder calls on the parcel")
        elif dis_near >= 8:
            pts += 3
            notes.append(f"{dis_near} disorder calls on this block")
        if self.residential and med_on >= 2 and not (fires_on or prop_on):
            pts -= 3
            notes.append(f"{med_on} medical calls on the parcel: someone lives here")
        total_on, total_all = len(on), len(calls)
        head = f"{total_all} call{'s' if total_all != 1 else ''} within {int(c.get('radius') or 45)} m in the past year, {total_on} on the parcel"
        if not notes:
            return self.add("calls", 0, head + "; nothing pointing at neglect", "neutral")
        return self.add("calls", pts, head + ": " + "; ".join(notes), cap=15)

    def run(self):
        for fn in (self.f_taxes, self.f_foreclosure, self.f_owner, self.f_occupancy, self.f_condition,
                   self.f_building, self.f_sales, self.f_permits, self.f_landuse, self.f_neighbors, self.f_osm,
                   self.f_photos, self.f_news, self.f_calls):
            try:
                fn()
            except Exception as exc:  # one bad table must not sink the whole score
                key = fn.__name__[2:]
                self.unknown(key, f"Could not evaluate ({exc.__class__.__name__})")
        direct = [f for f in self.factors if f.get("direct")]
        if direct:
            # First-hand evidence (a headline, a photo, a map tag) outweighs paperwork: an LLC
            # can keep paying taxes on a derelict site. Withdraw the weak "cared for" credits.
            for f in self.factors:
                if f["key"] in ("taxes", "building", "neighbors", "foreclosure", "sales") and f["points"] < 0:
                    f["evidence"] += " (not credited: direct evidence of abandonment outweighs the paperwork)"
                    f["points"], f["kind"] = 0, "neutral"
        raw = sum(f["points"] for f in self.factors)
        score = max(0, min(100, raw))
        floor = 60 if len(direct) >= 2 else 45 if direct else 0
        if score < floor:
            score = floor
        evaluated = [f for f in self.factors if f["kind"] != "unknown"]
        label = next(lab for lo, lab in reversed(BANDS) if score >= lo)
        n = len(evaluated)
        confidence = "high" if n >= 7 else "medium" if n >= 4 else "low"
        insufficient = confidence == "low" and abs(raw) < 10   # a lone weak flag is not a verdict
        if insufficient:
            label = "Not enough data"
        if self.vacant_use:
            kind = "vacant lot"
        elif self.owner_kind in ("government", "housing-authority") or (EXEMPT_RX.search(self.class_text()) and not self.residential):
            kind = "exempt / public"
        elif self.residential:
            kind = "residential"
        else:
            kind = "non-residential"
        risks = sorted((f for f in evaluated if f["points"] > 0), key=lambda f: -f["points"])
        goods = sorted((f for f in evaluated if f["points"] < 0), key=lambda f: f["points"])
        flags = [f["direct"] for f in direct]
        if flags:
            headline = "Direct evidence of abandonment. " + ("Score held at least at %d because %s." % (
                floor, "two independent sources agree" if len(direct) >= 2 else "one first-hand source says so") if raw < floor else
                "Main flags: " + " · ".join(f["label"].lower() for f in risks[:3]) + ".")
        elif score >= 40 and risks:
            headline = "Main flags: " + " · ".join(f["label"].lower() for f in risks[:3]) + "."
        elif risks and score >= 20:
            headline = "Mostly fine. Flags: " + " · ".join(f["label"].lower() for f in risks[:2]) + "."
        elif goods:
            headline = "Signs of upkeep: " + " · ".join(f["label"].lower() for f in goods[:3]) + "."
        else:
            headline = "Not enough published data to say much either way."
        return {
            "score": score,
            "raw": raw,
            "insufficient": insufficient,
            "label": label,
            "flags": flags,
            "floor": floor,
            "headline": headline,
            "confidence": confidence,
            "evaluated": n,
            "total": len(self.factors),
            "kind": kind,
            "ownerKind": self.owner_kind,
            "factors": self.factors,
            "inputs": {
                "auditorSite": self.d.ok,
                "neighbors": len(self.neighbors),
                "osm": None if self.osm is None else len(self.osm),
                "photos": (self.vision or {}).get("status"),
                "news": (self.news or {}).get("query"),
                "signals": sorted(k for k in self.signals if self.sig(k) not in (None, "")),
            },
        }


def score_parcel(src, record, details=None, neighbors=None, osm=None, vision=None, news=None, calls=None):
    return Scorer(src, record, details, neighbors, osm, vision, news, calls).run()
