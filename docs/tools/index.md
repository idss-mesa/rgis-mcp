# Tools

* [Tool reference](reference.md) - Every tool with its inputs, result fields, upstream endpoints, transports and annotations, generated from the tool registry.
* [Places](places.md) - rgis_resolve_place: counties, tribal areas, USGS quads, GNIS names and PLSS townships and sections to WGS84 boxes; accents, name variants and projected boxes (bbox_crs).
* [Discovery](discovery.md) - rgis_browse_themes and rgis_search_datasets: the theme tree, filters, the gstore, index and gstore+filter strategies, area overlap, cursors and hints.
* [Search parameters](search-parameters.md) - How rgis_search_datasets applies each filter, by strategy (a mirror of the rgis://reference/search-parameters resource).
* [Datasets](datasets.md) - rgis_get_dataset: the record, services, downloads and sizes, the FGDC/ISO metadata summary, fields, citation, licence block and STAC Items.
* [Maps](maps.md) - rgis_render_map: WMS PNG maps in EPSG:4326 with layer names from GetCapabilities, size caps and identify at a point.
* [Features](features.md) - rgis_preview_features: up to 50 WFS features as GeoJSON for a small area, chosen columns, client-side where, optional counts, nextBoxes and the feature-stream fallback.
* [Resources and prompts](resources-and-prompts.md) - The guides, reference resources, dataset templates and prompts (generated table), and rgis_ping.
* [Roadmap](roadmap.md) - What v0.2 adds (built in the private repository), the raster tool in v0.3 and the rgis-stac backend in v0.4.
