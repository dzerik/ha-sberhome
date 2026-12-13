"""Panel only receives safe labels, never device ids or executable cloud tasks."""

import httpx

from ..fake_cloud import FakeSberCloud
from .conftest import Panel


async def test_catalogue(setup_sberhome, fake_cloud: FakeSberCloud, panel: Panel) -> None:
    await setup_sberhome(options={})
    fake_cloud.on("GET", "/scenario-templates/hide", [{"id": "hidden"}])
    fake_cloud.on(
        "GET",
        "/scenario-templates/short",
        {
            "result": {
                "templates": [
                    {"id": "hidden", "name": "private"},
                    {
                        "id": "ok",
                        "title": " Утро ",
                        "description": "Свет",
                        "phrases": ["Свет", 1],
                        "token": "sensitive",
                        "tasks": [{}],
                    },
                    {"id": "empty"},
                    {"name": ""},
                ]
            }
        },
    )
    fake_cloud.on(
        "GET", "/scenario-templates/group", [{"id": "ok", "title": "Дубль"}, {"name": "Вечер"}]
    )
    fake_cloud.on("GET", "/scenario-templates/device", httpx.Response(405))
    fake_cloud.on("GET", "/scenario-templates/rooms", httpx.ConnectError("private"))
    fake_cloud.on("GET", "/scenario-templates/screen/", [{"name": "Ночь", "phrases": "unexpected"}])
    r = await panel("scenario_templates")
    assert r["success"], r
    assert {t["name"] for t in r["result"]["items"]} == {"Утро", "Вечер", "Ночь"}
    assert r["result"]["items"][0] == {
        "category": "short",
        "name": "Утро",
        "description": "Свет",
        "phrases": ["Свет"],
    }
    assert r["result"]["unavailable"] == {"device": 405, "rooms": 0}
    assert "private" not in str(r)


async def test_unavailable_catalogue(
    setup_sberhome, fake_cloud: FakeSberCloud, panel: Panel
) -> None:
    await setup_sberhome(options={})
    for path in ["hide", "short", "device", "group", "rooms", "screen/"]:
        fake_cloud.on("GET", "/scenario-templates/" + path, httpx.Response(404))
    result = (await panel("scenario_templates"))["result"]
    assert not result["items"]
    assert len(result["unavailable"]) == 6
