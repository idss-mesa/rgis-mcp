"""Regression tests for the M4 review findings on rgis_render_map and the server adapter.

#3 no silent distortion, #4 no preview suggestion for imagery, #8 advertised endpoints,
#15 sanitized Content-Type, #17 resources/read error codes, #18 image size limit.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from rgis_mcp.config import Config
from rgis_mcp.context import Attachment
from rgis_mcp.errors import ToolError
from rgis_mcp.registry import get_tool
from rgis_mcp.server import RgisServer, resource_error_code
from rgis_mcp.tools.maps import _fit_image, _ground_ratio
from tests.fixture_router import (
    BASE,
    FIXTURES,
    IMAGE_LAYER,
    IMAGE_UUID,
    VECTOR_UUID,
    FixtureRouter,
    Reply,
    key_for,
)
from tests.helpers import call_err, call_ok
from tests.helpers.asgi import AppHarness, rpc

PNG = b"\x89PNG\r\n\x1a\n"
ABQ = [-106.70, 35.05, -106.60, 35.12]


def _cfg(tmp_path: Path, **limits: Any) -> Config:
    return Config.model_validate(
        {
            "cache": {"disk_dir": str(tmp_path / "c")},
            "upstream": {"requests_per_second": 5, "burst": 10},
            "catalog": {"index_refresh": False},
            "limits": limits,
        }
    )


def _getmap(router: FixtureRouter) -> httpx.URL:
    call = [c for c in router.calls if "GetMap" in c.url][-1]
    return httpx.URL(call.url)


# ====================================================================== #3


@pytest.mark.parametrize(
    ("box", "height"),
    [
        ((-106.0, 34.0, -105.99, 35.0), 1024),  # tall and thin: height clamped to cap
        ((-109.0, 34.0, -103.0, 34.01), 64),  # wide and flat: height clamped to 64
    ],
)
def test_clamped_height_widens_the_box_not_the_pixels(
    box: tuple[float, float, float, float], height: int
) -> None:
    drawn, h, widened = _fit_image(box, 512, None, 1024)
    assert h == height and widened
    assert abs(_ground_ratio(drawn) / (h / 512) - 1) < 0.01  # true proportions
    assert drawn[0] <= box[0] and drawn[1] <= box[1] and drawn[2] >= box[2] and drawn[3] >= box[3]


def test_unclamped_and_explicit_sizes() -> None:
    box = (-106.70, 35.05, -106.60, 35.12)
    assert _fit_image(box, 128, None, 1024) == (box, 109, False)
    drawn, h, widened = _fit_image(box, 100, 40, 1024)  # explicit, much flatter than the box
    assert h == 40 and widened and abs(_ground_ratio(drawn) / 0.4 - 1) < 0.01
    point, _, _ = _fit_image((-106.6, 35.1, -106.6, 35.1), 128, None, 1024)
    assert point[0] < point[2] and point[1] < point[3]


async def test_render_map_reports_the_widened_box(srv: RgisServer, router: FixtureRouter) -> None:
    await call_ok(srv, "rgis_render_map", {"uuid": VECTOR_UUID, "bbox": ABQ, "width": 128})
    router.inject(Reply(200, PNG + b"rest", "image/png"))
    thin = [-106.70, 35.0, -106.69, 35.12]
    out = await call_ok(srv, "rgis_render_map", {"uuid": VECTOR_UUID, "bbox": thin, "width": 128})
    assert out["height"] == 1024 and out["bbox"] != thin
    assert out["bbox"][0] < thin[0] and out["bbox"][2] > thin[2]
    assert any("widened" in n for n in out["notes"])
    sent = [float(v) for v in _getmap(router).params["BBOX"].split(",")]
    assert sent == pytest.approx(out["bbox"], abs=1e-6)
    drawn = tuple(out["bbox"])
    assert abs(_ground_ratio(drawn) / (out["height"] / out["width"]) - 1) < 0.02  # type: ignore[arg-type]


# ====================================================================== #4


async def test_imagery_map_does_not_suggest_feature_preview(srv: RgisServer) -> None:
    out = await call_ok(srv, "rgis_render_map", {"uuid": IMAGE_UUID, "width": 128})
    assert not any("rgis_preview_features" in s for s in out["nextSteps"])
    vector = await call_ok(srv, "rgis_render_map", {"uuid": VECTOR_UUID, "bbox": ABQ, "width": 128})
    assert any("rgis_preview_features" in s for s in vector["nextSteps"])


# ====================================================================== #8


def _template_regex(template: str) -> re.Pattern[str]:
    out = ""
    for part in re.split(r"(\{[^}]+\})", template):
        if part.startswith("{") and "," in part:
            out += "(?:" + "|".join(re.escape(p) for p in part[1:-1].split(",")) + ")"
        elif part.startswith("{"):
            out += "[^/]+"
        else:
            out += re.escape(part)
    return re.compile(out + "$")


def test_render_map_advertises_the_record_routes(srv: RgisServer) -> None:
    [tool] = [d for d in srv.tool_definitions() if d.name == "rgis_render_map"]
    endpoints = (tool.meta or {})["io.rgis-mcp/endpoints"]
    assert "GET gstore.edacnm.org/apps/rgis/datasets/{uuid}/services.json" in endpoints
    assert "GET gstore.edacnm.org/apps/rgis/search/datasets.json" in endpoints


async def test_render_map_calls_only_advertised_routes(
    srv: RgisServer, router: FixtureRouter
) -> None:
    caps = (FIXTURES / "wms" / "wms_GetCapabilities_200_e4b93bc6.xml").read_bytes()
    extra = (
        b'<Layer queryable="0"><Name>other_layer</Name><Title>x</Title>'
        b'<LatLonBoundingBox minx="-109" miny="33" maxx="-108" maxy="34" /></Layer>\n'
        b"  </Layer>\n</Capability>"
    )
    caps = caps.replace(b"  </Layer>\n</Capability>", extra)
    key = key_for(
        "GET",
        f"{BASE}datasets/{IMAGE_UUID}/services/ogc/wms",
        {"SERVICE": "WMS", "VERSION": "1.1.1", "REQUEST": "GetCapabilities"},
    )
    router.add(key, Reply(200, caps, "application/vnd.ogc.wms_xml"))
    out = await call_ok(srv, "rgis_render_map", {"uuid": IMAGE_UUID, "width": 128})
    assert out["layer"] == IMAGE_LAYER
    assert any(e.endswith("/services.json") for e in out["source"]["endpoints"])
    declared = [_template_regex(e) for e in get_tool("rgis_render_map").endpoints]
    for endpoint in out["source"]["endpoints"]:
        assert any(rx.match(endpoint) for rx in declared), endpoint


# ====================================================================== #15


async def test_non_png_content_type_is_sanitized(srv: RgisServer, router: FixtureRouter) -> None:
    await call_ok(srv, "rgis_render_map", {"uuid": IMAGE_UUID, "width": 128})  # caps cached
    router.inject(Reply(200, b"<html>x</html>", "text/html/10.0.0.12:9300; charset=x"))
    error = await call_err(
        srv, "rgis_render_map", {"uuid": IMAGE_UUID, "width": 96}, "upstream_error"
    )
    assert "10.0.0.12" not in json.dumps(error) and "9300" not in json.dumps(error)
    assert error["details"]["contentType"] is None
    router.inject(Reply(200, b"GIF89a....", "image/gif"))
    error = await call_err(
        srv, "rgis_render_map", {"uuid": IMAGE_UUID, "width": 100}, "upstream_error"
    )
    assert error["details"]["contentType"] == "image/gif"


# ====================================================================== #17


def test_resource_error_codes() -> None:
    assert resource_error_code("not_found") == -32602
    assert resource_error_code("invalid_argument") == -32602
    for code in ("upstream_error", "upstream_unavailable", "rate_limited", "internal_error"):
        assert resource_error_code(code) == -32603
    assert resource_error_code("call_budget_exceeded") == -32603


async def test_resource_read_outage_is_an_internal_error(
    make_server: Callable[..., RgisServer], tmp_path: Path
) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        return httpx.Response(520, content=b"busy", headers={"content-type": "text/plain"})

    server = make_server(transport="http", config=_cfg(tmp_path), handler=down)
    uri = "rgis://dataset/00000000-0000-4000-8000-000000000001"
    async with AppHarness(server) as client:
        response, message = await rpc(client, "resources/read", {"uri": uri})
        _, missing = await rpc(client, "resources/read", {"uri": "rgis://guide/nope"})
    assert response.status_code == 200, message
    error = message["error"]
    assert error["code"] == -32603
    assert error["data"]["code"].startswith("upstream_") and error["data"]["uri"] == uri
    assert missing["error"]["code"] == -32602 and missing["error"]["data"]["code"] == "not_found"


async def test_resource_read_crash_does_not_leak(
    make_server: Callable[..., RgisServer],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import rgis_mcp.resources as resource_mod

    async def boom(*_: Any, **__: Any) -> Any:
        raise RuntimeError("secret 10.0.0.12:9300 /geodata/private/x.shp")

    monkeypatch.setattr(resource_mod, "read_resource", boom)
    server = make_server(transport="http", config=_cfg(tmp_path))
    async with AppHarness(server) as client:
        _, message = await rpc(client, "resources/read", {"uri": "rgis://guide/agent-workflow"})
    error = message["error"]
    text = json.dumps(message)
    assert error["code"] == -32603 and error["data"]["code"] == "internal_error"
    assert "10.0.0.12" not in text and "/geodata/" not in text and "secret" not in text
    assert error["data"]["correlationId"]


# ====================================================================== #18


async def test_oversized_map_is_rejected(
    make_server: Callable[..., RgisServer], router: FixtureRouter, tmp_path: Path
) -> None:
    server = make_server(config=_cfg(tmp_path, max_image_bytes=10_000), handler=router.handle)
    await call_ok(server, "rgis_render_map", {"uuid": VECTOR_UUID, "bbox": ABQ, "width": 128})
    router.inject(Reply(200, PNG + b"\0" * 20_000, "image/png"))
    error = await call_err(
        server,
        "rgis_render_map",
        {"uuid": VECTOR_UUID, "bbox": ABQ, "width": 512},
        "result_too_large",
    )
    assert error["details"]["limit"] == 10_000 and "width" in error["hint"]


class _Log:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def info(self, event: str, **kw: Any) -> None:
        self.events.append({"event": event, **kw})

    def exception(self, event: str, **kw: Any) -> None:
        self.events.append({"event": event, **kw})


async def test_attachments_count_toward_the_result(
    make_server: Callable[..., RgisServer],
    router: FixtureRouter,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import rgis_mcp.server as server_mod

    server = make_server(config=_cfg(tmp_path), handler=router.handle)
    with pytest.raises(ToolError) as caught:
        server._check_attachments([Attachment(b"x" * 3_000_001, "image/png")])
    assert caught.value.code == "result_too_large"
    log = _Log()
    monkeypatch.setattr(server_mod, "log", log)
    outcome = await server.call("rgis_render_map", {"uuid": VECTOR_UUID, "bbox": ABQ, "width": 128})
    [image] = outcome.attachments
    [event] = [e for e in log.events if e["event"] == "tool.call"]
    assert event["attachment_bytes"] == len(image.data)
    assert event["result_bytes"] > len(image.data) * 4 // 3
