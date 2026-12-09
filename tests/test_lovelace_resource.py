"""Lovelace card resource registration must not duplicate on lazy-loaded storage."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import custom_components.openthings as init_mod
from custom_components.openthings.const import CARD_URL, VERSION

CURRENT = f"{CARD_URL}?v={VERSION}"


class LazyResources:
    """Mimics HA's ResourceStorageCollection: items are empty until loaded."""

    def __init__(self, stored: list[dict[str, Any]]) -> None:
        self._stored = stored
        self.items: list[dict[str, Any]] = []
        self.loaded = False
        self.next_id = 100

    async def async_get_info(self) -> dict[str, int]:
        await self._ensure_loaded()
        return {"resources": len(self.items)}

    async def _ensure_loaded(self) -> None:
        if not self.loaded:
            self.items = [dict(i) for i in self._stored]
            self.loaded = True

    def async_items(self) -> list[dict[str, Any]]:
        return self.items

    async def async_create_item(self, data: dict[str, Any]) -> dict[str, Any]:
        await self._ensure_loaded()
        item = {"id": str(self.next_id), **data}
        self.next_id += 1
        self.items.append(item)
        return item

    async def async_update_item(self, item_id: str, data: dict[str, Any]) -> dict[str, Any]:
        for item in self.items:
            if item["id"] == item_id:
                item.update(data)
                return item
        raise KeyError(item_id)

    async def async_delete_item(self, item_id: str) -> None:
        self.items = [i for i in self.items if i["id"] != item_id]


def _run(resources: LazyResources) -> None:
    async def _noop(*_a: Any, **_k: Any) -> None:
        return None

    async def _exec(func: Any, *args: Any) -> Any:
        return func(*args)

    hass = SimpleNamespace(
        http=SimpleNamespace(
            register_view=lambda _v: None,
            async_register_static_paths=_noop,
        ),
        data={"lovelace": SimpleNamespace(resources=resources)},
        async_add_executor_job=_exec,
    )
    asyncio.run(init_mod._async_register_frontend_assets(hass))  # type: ignore[arg-type]


def test_existing_resource_in_unloaded_storage_is_not_duplicated() -> None:
    res = LazyResources([{"id": "a", "type": "module", "url": CURRENT}])
    _run(res)
    assert [i["url"] for i in res.items] == [CURRENT]


def test_missing_resource_is_created_once() -> None:
    res = LazyResources([{"id": "z", "type": "module", "url": "/other/card.js"}])
    _run(res)
    urls = [i["url"] for i in res.items]
    assert urls.count(CURRENT) == 1
    assert "/other/card.js" in urls


def test_duplicate_copies_collapse_to_one_current_version() -> None:
    res = LazyResources(
        [
            {"id": "a", "type": "module", "url": f"{CARD_URL}?v=0.0.1"},
            {"id": "b", "type": "module", "url": "/other/card.js"},
            {"id": "c", "type": "module", "url": f"{CARD_URL}?v=0.0.2"},
            {"id": "d", "type": "module", "url": f"{CARD_URL}"},
        ]
    )
    _run(res)
    card = [i for i in res.items if i["url"].split("?", 1)[0] == CARD_URL]
    assert [i["url"] for i in card] == [CURRENT]
    assert any(i["url"] == "/other/card.js" for i in res.items)
    assert len(res.items) == 2
