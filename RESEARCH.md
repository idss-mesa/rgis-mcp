# rgis-mcp — verified research

The facts below come from a multi-agent discovery run on 2026-12-02. It used three discovery agents and two local readers, then had an independent agent re-probe each of 30 claimed endpoints; 26 were confirmed live and as described. A synthesis pass and a completeness critic followed. The live probe (`scripts/probe_api.py`) re-checked the core routes the same day.

Every observation was a GET or HEAD request with tiny limits.

- **Raw dossier:** `research/2026-12-02-dossier.md`.
- **Structured evidence:** `research/evidence.json`. Internal hosts, paths and Elasticsearch internals are redacted.
- **Probe output:** `research/2026-12-02-probe.json`, from one `scripts/probe_api.py` run of 10 requests. It is the source of the single-run latencies quoted below.
- **Open questions for EDAC:** `research/questions.md`.

DESIGN.md cites these facts as `[E#]`.

"Inferred" marks claims nobody has observed on the wire. **Re-verify anything that contradicts observed behaviour.**

## 1. Systems

| # | Fact (verified 2026-12-02 unless noted) |
|---|---|
| E1 | **RGIS data API = EDAC GSToRE v3** at `https://gstore.unm.edu/apps/rgis/`. The RGIS6 viewer (`https://rgis.unm.edu/rgis6/`, a static jQuery/OpenLayers page) gets all of its data from it. **No account or API key is needed.** Read routes send `Access-Control-Allow-Origin: *`. The gstore.unm.edu "User Login" serves data managers and ingest (inferred from the `edac/GSToRE` source). |
| E2 | `https://rgis.unm.edu/gstore/` reverse-proxies the same API, with byte-identical bodies on every route tested (folders.json, search/categories.json, WMS GetCapabilities, search). That `/gstore/X` maps to `/apps/rgis/X` for every route is inferred. `rgis.unm.edu/robots.txt` disallows `*.zip`, `*.tif` and `*.shp`. `gstore.unm.edu/robots.txt` is 404. The proxy reaches the **same backend**, so it is not a resilience fallback. |
| E3 | Corpus: **91,619** records, of which `geoimage` = 89,645 (about 98%; mostly orthophoto tiles such as NAIP and DOQQ, inferred, not counted), `vector` = 956 and `file` = 1,018. The probe found the newest imagery `lastupdate` was 20250331. The research run saw vector records dated as recently as 2026-12-01 (NM911 monthly releases). |
| E4 | Sample datasets. The probe uses the first two (`scripts/probe_api.py`). The rest are reference datasets from the research run, given by uuid prefix only, so resolve each through search before use. |

Sample datasets for E4:
- NM911 Address Points `500d30ed-17c4-4350-aedb-0228f48a9f0d`, vector, typename `NM911_Address_202611`.
- 2024 NAIP tile `1019ba94-2978-4978-b584-668cde3f5f0d`, WMS layer `ortho_1-1_hm_s_nm003_2024_1`.
- County Boundaries `tl_2020_35_county20` (`1aa6acca…`). Its `services: []` is empty, but its WFS works.
- New Mexico Tribal Lands 2026 `a58fb290…`.
- AIANNH 2020 `c8d1a36f…`.
- Land Grant Boundaries `bd489bb4…`.
- PLSS township records `c2bc5cff…` and `a0468c5d…`.

## 2. Routes (all relative to `https://gstore.unm.edu/apps/rgis/`)

| # | Fact |
|---|---|
| E5 | **`search/datasets.json`**: always send **`version=3`**, because v2 returns truncated JSON. See the details below this table. |
| E6 | **`box=` means the dataset lies entirely *inside* the box, not that it overlaps it.** See the details below this table. |
| E7 | **No search parameter matches the dataset `name` (file or layer name).** `title=`, `query=` and `keywords=` with `tl_2020_35_county20` or `NM911_Address_202611` all return 0. `title=` searches description text: `title=County Boundaries` finds the layer. |
| E8 | Results contain **duplicates and repeated versions**. `title=AIANNH&limit=2` returned the same uuid twice on one page. There are two 2021 `PLSSTownship` records plus 2019 copies, and NM911 Address Points has 5 monthly versions. |
| E9 | **`folders.json`**: a static jsTree of about 31 KB whose root object has `text`, `state`, `id` and `children`. See the details below this table. |
| E10 | `search/categories.json?node=A__\|__B` is a lazy legacy tree of 19 themes. Its labels are noisy: the 2024 NAIP county mosaics are filed under "2018 NAIP", "2003 Color (CIR)" and "Census Data/2000 Census". |
| E11 | **Gazetteers** `search/{nm_counties,nm_quads,nm_gnis}.json?query=&limit=` answer 200. See the details below this table. |
| E12 | **`datasets/{uuid}/services.json`** returns the same 16 keys as a search hit. An unknown uuid gives an HTML 404. See the details below this table. |
| E13 | **Metadata** `datasets/{uuid}/metadata/{FGDC-STD-001-1998\|ISO-19115:2003\|GSTORE}.{xml\|html}` answers 200. See the details below this table. |
| E14 | **WMS** `datasets/{uuid}/services/ogc/wms` runs on MapServer 6.0.3 and supports 1.1.1 and 1.3.0. See the details below this table. |
| E15 | **OGC error behaviour.** Service failures come back as HTML **520** pages. Some WCS and WFS errors come back as `ServiceExceptionReport` or `ExceptionReport` with **HTTP 200**, so the client must check content type and root element. |
| E16 | **WFS** `datasets/{uuid}/services/ogc/wfs` supports 1.0.0 and 1.1.0 and outputs **GML only**. See the details below this table. |
| E17 | **WCS** `datasets/{uuid}/services/ogc/wcs` supports 1.1.2 (multipart) and 1.0.0 (plain GeoTIFF). See the details below this table. |
| E18 | **Downloads** `datasets/{uuid}/{name}.{original\|derived}.{ext}` are **all zip-wrapped** and range from KB to **23.7 GB**. See the details below this table. |
| E19 | **Broken or useless routes. Never call them.** See the list below this table. |
| E20 | **Leaks.** The 520 error pages echo an internal network address and port, Elasticsearch exception names and query DSL, and server filesystem paths under `/geodata/`. rgis-mcp sanitizes everything (DESIGN.md D11), and `research/` is redacted. A courtesy note to EDAC is queued (questions Q9). |

### Route details

**E5 `search/datasets.json`**
- Working filters: `query`, `title`, `keywords`, `author`, `folders=<one uuid>` (includes subfolders), `theme`, `subtheme`, `groupname`, `taxonomy=vector|geoimage|file`, `format`, `service`, `box=w,s,e,n` (WGS84), `uuid`, `limit`, `offset`.
- Sorting: `sort=lastupdate` with `dir=asc|desc`. `sort=lastupdate&dir=asc` returns 20180828 first. **`sort=text` returns HTTP 400 "Bad sort"** (re-checked 2026-12-02), so there is no upstream title sort.
- `start_time` and `end_time` take `YYYYMMDD`. They are documented at `gstore.unm.edu/docs/stable/search.html` and filter on `lastupdate` (the date added). Verified 2026-12-02: `start_time=20260101` gives 30 vector records, exactly the vector records in the local index with `lastupdate` ≥ 20260101.
- **`limit=0` returns `{"total": 0, "results": []}`**, not the count (2026-12-02). Counts must use `limit=1`.
- `folders=<id>&limit=1` answers in about 0.5 s (Climate: 834 records).
- A full crawl of the vector and file records at `limit=100`, `sort=lastupdate&dir=desc` took 21 requests and 447 s on 2026-12-02 (5–18 s per page). It saw 950 of 956 vector and all 1,018 file records: paging on tied `lastupdate` values is not perfectly stable.
- Filters are ANDed.
- Unfiltered queries take 12–19 s. Filtered ones take 0.2–1.8 s; one probe run saw 0.4 s for `taxonomy=vector&limit=1`.
- Hit keys include `author, categories, dataone_archive, description, downloads, lastupdate, metadata, name, services, spatial{bbox,epsg}, taxonomy, uuid`.

**E6 `box=` semantics**
- A box around Albuquerque returns 0 for `title=New Mexico Address Points`, and so does a box covering half the state. Only a box larger than NM returns all 5 versions.
- County Boundaries, Tribal Lands and PRISM also return 0 against city-sized boxes.
- The public `edac/GSToRE` source uses the Elasticsearch default (intersects), so the deployed code differs from GitHub (inferred).

**E9 `folders.json`**
- 366 nodes and 22 themes; root id `d2b7bf1e-d466-11e7-8325-cf521938ae66`.
- It is absent from the public GSToRE source.
- `folders=<id>` in search includes subfolders.

**E11 Gazetteers**
- `epsg` is ignored and `dir` is inverted.
- With no `query`, `nm_counties.json?limit=40` returns all 33 counties with their boxes (re-checked 2026-12-02; this is the county snapshot's source).
- **Any other gazetteer name returns a 520 that leaks Elasticsearch internals.** Re-recorded on 2026-12-02 (`nm_places`); the fixture is stored sanitized.
- **Accented names fail**: "Española", "Peñasco" and "Doña" return nothing, while "Espanola" and "Dona" work.
- Stored text is garbled in places ("Ca?ito Reservation").
- `nm_counties` has no tribal areas. GNIS "Jicarilla Apache Nation Reservation - Civil" is a single point, and "Navajo Nation" returns nothing.
- GNIS text is `"<name> - <class> - <GNIS id>"` and quad text is `"<name> - <code>"` (`Albuquerque East - 35106-A5`, whose box matches the USGS 7.5' grid exactly).

**E12 `services.json` and `attributes.json`**
- `datasets/{uuid}.json` is also 404.
- `services[]` can be **empty** even when the OGC endpoints work (`tl_2020_35_county20`).
- **Latency: 28.8 s** for NM911 in one probe run (`research/2026-12-02-probe.json`).
- `datasets/{uuid}/attributes.json` (labelled experimental) answers 200 for vector and an HTML 404 for geoimage and file.
- Confirmed again on 2026-12-03 (fixture recording): `tl_2020_35_county20` lists `services: []` and a single zip download, yet its WMS and WFS GetCapabilities, DescribeFeatureType and GetFeature all answer 200.

**E13 Metadata**
- The 76 KB ISO document for NM911 took **16.6 s** in one probe run. It appears to be regenerated on every request (inferred: its dateStamp equals today).
- FGDC-012, ISO-19110 and ISO-19119 are 404. The ISO document links to a dead ISO-19110 URL.
- FGDC carries `origin`, `useconst`, `datacred` and `distliab`. NM911 has "Use Constraints: None" and a "reference purposes only" disclaimer. Tribal Lands 2026 lists the Census Bureau, NM Indian Affairs Department and the 19 Pueblos District as originators and asks for acknowledgement.

**E14 WMS**
- Maximum image size is 2048 px.
- Layer names starting with a digit get a `g_` prefix, so always resolve them from GetCapabilities.
- GetMap with EPSG:4326 at 64 px returned a PNG in 4.8–7.7 s (evidence) and 5.4 s (probe).
- `SRS=EPSG:32113` (NM State Plane) gives 520 "Invalid SRS".
- Verified 2026-12-03: the DOQQ index dataset named `2003usgsdoqqindex` is served as layer and typename `g_2003usgsdoqqindex`. Vector GetCapabilities lists GetFeatureInfo formats `text/plain` and `application/vnd.ogc.gml`; the GML answer is an `msGMLOutput` document in ISO-8859-1 with one `{layer}_feature` per hit and empty elements for null attributes. A 128 px GetMap of the ABQ address points was 4 KB; a 128 x 165 px NAIP overview was 36 KB.

**E16 WFS**
- 1.0.0 supports BBOX in lon/lat, MAXFEATURES, PROPERTYNAME and SRSNAME, but **SRSNAME is silently ignored, so output stays 4326**. The probe returned 1 feature in 1.1 s.
- 1.1.0 returns **lat/lon** axis order. It also accepts a BBOX in `EPSG::32113` but refuses that as SRSNAME.
- **FILTER and FEATUREID are broken.** There is no stable FID, and every attribute is typed as string.
- `resultType=hits` on a layer with about 1M features took 13.6 s. Verified 2026-12-03: hits **honours BBOX** (NM911 in -106.70,35.05,-106.60,35.12 gave `numberOfFeatures="36146"`; the whole PLSSTownship layer gave 3302). The answer is a `wfs:FeatureCollection` with the count attribute and no members.
- Verified 2026-12-03: **STARTINDEX is unreliable** (E27).
- Verified 2026-12-03 (fixture recording): NAIP quarter-quad (DOQQ) imagery records are named like `m_3510659_sw_13_1_20140609` (quad cell, quarter, UTM zone, resolution, acquisition date) and titled "Albuquerque West, SW, NM, 2014 NAIP m_…". An imagery `box=` search inside the Albuquerque West quad matched 1,084 records (DEM, US Topo, PWT and 2011/2014 NAIP quarter quads). `query=quarter quad` matches nothing.
- Verified 2026-12-03: GML output declares `encoding="ISO-8859-1"` in its XML declaration, so decoding must follow the declaration when Content-Type names no charset. With `PROPERTYNAME` listing attributes only, features come back without geometry. MapServer adds an XML comment "FeatureId item 'FID' not found" to collections. Lines arrive as `gml:LineString`, DOQQ index cells as `gml:Polygon`. Asking for `VERSION=2.0.0` gives an HTTP 200 `ServiceExceptionReport` ("does not support VERSION 2.0.0").

**E17 WCS**
- Worked on the NAIP and DOQQ datasets tested.
- **520 on all 4 LiDAR rasters tested**, because the backing files are missing.
- FORMAT must come from DescribeCoverage (e.g. `GEOTIFF_16`).
- The 10 m DEM has not been tested.

**E18 Downloads**
- An unknown uuid gives 500.
- A HEAD on the sample NAIP tile's `.original.sid` reported 23,714,807,719 bytes (`application/x-zip-compressed`): that is the 23.7 GB upper end.
- A HEAD on a derived file can stall for more than 30 s.
- `datasets/{uuid}/dataset.{geojson|json|csv}?limit=` streams features. It works on some datasets and fails with 400, 404 or 500 on many legacy ones. Verified 2026-12-03: on NM911 `limit=3` answers `application/json` (Point features, lon/lat, an `id` property) and `offset` is honoured, 0-based, in a stable order; the legacy b6b22969 answers 400. It has no bbox filter, and without `limit` it dumps the whole dataset.

**E19 Broken or useless routes**
- `search/tileindexes.json` returns a 520 that leaks internals.
- `search/collections.json` is always `total:0`.
- `search/features.json`, `features.json`, `statistics`, `schema`, `facets`, `prov` and `dc` time out or return a stub, 404 or 500.
- The search `epsg` parameter with a projected CRS (26913, 32113) returned a 520 in the research run. On 2026-12-02 `epsg=26913` with a WGS84 `box` answered 200 (426 hits), so the 520 may need projected coordinates in `box`. Either way, send only 4326.

## 3. Other EDAC / RGIS systems (not used by v0.1)

| # | Fact |
|---|---|
| E21 | Other EDAC systems, described in the list below this table. None is used by v0.1. |
| E22 | **No STAC, OGC API (Features or Records), CSW, CKAN or ArcGIS catalog of the RGIS corpus exists.** `https://rgismetadata.unm.edu/19115/collections/`, the data.gov ISO WAF harvest source, is dead (404 and a certificate mismatch). The retired ERDAS APOLLO portal `https://rgis-data.unm.edu/rgisportal/` times out. **The gap rgis-stac would fill is real.** |
| E23 | **Licence:** rgis.unm.edu has no terms of use (About, FAQ and Resources were checked). The GSToRE Terms of Service page, `https://gstore.unm.edu/docs/tos.html`, says only "Coming soon", and the footer reads "© 2015 EDAC". The CC BY 3.0 link on edac.unm.edu covers site icons only. The ISO metadata says "Use Constraints: None" in places, and constraints vary by originator. |

Other EDAC systems (E21):
- **`gstore.unm.edu/apps/rgisarchive/`**: 107,135 legacy records. Search answers 200, but metadata, downloads and raster OGC mostly return 500 or 520.
- **`apps/epscor`, `apps/elseweb`**: search answers 200; data access is mostly broken. Only epscor records carry `valid_dates`.
- **`gstore.unm.edu/dataone/v1/`**: a frozen 2014 EPSCoR snapshot of 1,075 objects.
- **`edacarc20.unm.edu/arcgis/rest/services/RGIS`**: ArcGIS Server 10.8.1 with only the LasVegas and Ruidoso project MapServers; its ImageServers hang.
- **EDAC ArcGIS Online** (`edac.maps.arcgis.com`, org `BACyfsAaJBcJ33md`): 368 public items, including 73 hosted Feature Services, among them:
  - `NM911_Road_Centerlines`, with `where`, GeoJSON output and maxRecordCount 2000
  - `lidar_project_areas`
  - a "New Mexico PLSS Finder" app
  - an "RGIS Survey October 2025"
- **`rgis.unm.edu/wp-json/`**: WordPress CMS pages only; the newest post is from 2018.

## 4. Data semantics

| # | Fact |
|---|---|
| E24 | **CRS.** `spatial.bbox` is WGS84. `spatial.epsg` is the serving CRS for vectors (inferred): NM911 reports 4326 while its ISO metadata says 26913. It is correct for the NAIP raster (26912). NM State Plane NAD83 zones are East 32112, Central 32113 and West 32114 in metres, plus 2257, 2258 and 2259 in US survey feet; all are Transverse Mercator. EPSG:32113 is refused by WMS and by WFS 1.1.0 SRSNAME. The other zones were not tested and are assumed to behave the same. |
| E25 | **NM-specific layers exist** for tribal lands (2026 statewide, AIANNH 2020, AITS), PLSS (township and First/Second Division), land grants, NM911, PRISM normals, NAIP and DOQQ. The `PLSSTownship` WFS works, with `TWNSHPLAB` "19S 15W" and `PLSSID` "NM230190S0150W0". NM uses more than one principal meridian (inferred). The AIANNH 2020 layer (`tl_2020_35_aiannh20`, uuid `c8d1a36f-…`) has 38 features: 24 reservations and pueblos, 12 off-reservation trust lands (`LSAD20` OT) and 2 joint-use areas (83). Its fields end in `20` (`NAMELSAD20`); `PROPERTYNAME=NAMELSAD` gives a 520 "Invalid PROPERTYNAME". A GetFeature of all 38 geometries is 2.3 MB and took 1 s (2026-12-02); it is the source of the bundled tribal snapshot. |
| E26 | **Dates.** RGIS records have no `valid_dates`. `lastupdate` is the publication or ingest date: PRISM 1971–2000 normals show 20180928. True temporal extent has to come from the ISO metadata or from the title. |
| E27 | **WFS 1.1.0 STARTINDEX is unreliable** on GSToRE's MapServer 6.0.3 (recorded 2026-12-03). County layer, one box: 1.0.0 `MAXFEATURES=2` gave [Sandoval, Cibola]; 1.1.0 `STARTINDEX=0` gave [Torrance, Bernalillo, Valencia, Sandoval, Cibola] and `STARTINDEX=1` the same first four. NM911 in the ABQ box: 1.0.0 and 1.1.0 `STARTINDEX=0` agree, but `STARTINDEX=4` returns features not among the first 11. So neither base is consistent and versions can order differently: no WFS paging (D6). **PLSS layers:** `PLSSTownship` (c2bc5cff…, 3302 townships; PLSSID `NM230100N0040E0` = state, meridian 23, township 010, fraction, N, range 004, fraction, E, duplicate; label `10N 4E`) and `PLSSFirstDivision` (eab0d833…; `FRSTDIVID` = PLSSID + `SN` + section + duplicate digit). With PROPERTYNAME excluding the geometry, MapServer emits **no per-feature `gml:boundedBy`**, so a township box needs the geometry (about 5 KB a township). | fixtures `wfs/*` recorded 2026-12-03 |
| E28 | **Outage.** From at least 2026-12-04 18:10 UTC every GSToRE route (both hosts) answered Apache's "503 Service Unavailable … maintenance downtime or capacity problems", while the rgis.unm.edu home page stayed up; still down on 2026-12-05. The fallbacks (index, snapshots) answered; the nightly check now reports this as UPSTREAM OUTAGE. | nightly run 2026-12-04 |
