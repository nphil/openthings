"""An event stamped in the future must never pin the bed state."""

from __future__ import annotations

import time

from custom_components.openthings.const import EVENT_IN_BED, EVENT_OUT_OF_BED
from custom_components.openthings.sleep_engine import EVENT_EPOCH_SKEW_S, SleepEngine, clamp_event_epoch

YEAR = 365 * 86400


def test_a_future_stamp_counts_as_now_and_later_real_events_still_apply() -> None:
    engine = SleepEngine()
    now = int(time.time())
    engine.ingest_event(EVENT_IN_BED, clamp_event_epoch(now + YEAR))  # a mat with a wrong clock
    assert engine.in_bed is True
    assert now - 5 <= engine.last_presence_ts <= now + 5, "stamped now, not a year ahead"

    # Without the clamp this out-of-bed event (honestly stamped) was dropped as older than the
    # pinned stamp and the bed stayed occupied for a year.
    engine.ingest_event(EVENT_OUT_OF_BED, int(time.time()))
    assert engine.in_bed is False


def test_a_few_minutes_of_clock_drift_is_kept_as_sent() -> None:
    now = 1_800_000_000
    assert clamp_event_epoch(now + EVENT_EPOCH_SKEW_S, now) == now + EVENT_EPOCH_SKEW_S
    assert clamp_event_epoch(now + EVENT_EPOCH_SKEW_S + 1, now) == now
    assert clamp_event_epoch(now - 3600, now) == now - 3600


def test_a_future_stamp_already_stored_is_repaired() -> None:
    now = int(time.time())
    engine = SleepEngine.from_storage_dict({"in_bed": True, "last_presence_ts": now + YEAR})
    assert engine.repair_future_presence() is True
    assert engine.last_presence_ts <= now + 5
    engine.ingest_event(EVENT_OUT_OF_BED, int(time.time()))
    assert engine.in_bed is False, "real events are accepted again after the repair"

    untouched = SleepEngine.from_storage_dict({"in_bed": False, "last_presence_ts": now - 600})
    assert untouched.repair_future_presence() is False
    assert untouched.last_presence_ts == now - 600


def test_the_hub_clamps_a_future_event_and_repairs_stored_state_on_load(tmp_path) -> None:
    import asyncio

    from custom_components.openthings.const import MODEL_WSM02
    from custom_components.openthings.hub import OpenThingsHub

    mac = "00:24:e4:aa:00:01"

    def build() -> OpenThingsHub:
        return OpenThingsHub(
            None, lan_host="127.0.0.1", tls_port=0, http_port=0, certs_dir=tmp_path / "certs",
            device_configs=[{"mac": mac, "name": "m", "model": MODEL_WSM02, "secret": "a" * 32, "user_id": 42, "user_name": "x"}],
        )

    class Req:
        remote = "192.0.2.10"
        secure = True
        transport = None
        headers: dict = {}
        content_type = "application/x-www-form-urlencoded"
        can_read_body = False

        def __init__(self, query: dict) -> None:
            self.query = query

    async def go() -> None:
        hub = build()
        hub._sessions["s"] = mac
        now = int(time.time())
        await hub._handle_event(Req({"action": "fire", "sessionid": "s", "type": "74", "epoch": str(now + YEAR)}))
        assert hub.devices[mac].engine.last_presence_ts <= now + 5
        await hub._handle_event(Req({"action": "fire", "sessionid": "s", "type": "75", "epoch": str(int(time.time()))}))
        assert hub.devices[mac].engine.in_bed is False

        stored = hub._build_storage_payload()
        stored["devices"][mac]["engine"]["last_presence_ts"] = now + YEAR
        stored["devices"][mac]["engine"]["in_bed"] = True

        class Store:
            async def async_load(self):
                return stored

            async def async_save(self, _d):
                return None

            def async_delay_save(self, *_a):
                return None

        again = build()
        again._store = Store()
        await again.async_load_storage()
        assert again.devices[mac].engine.last_presence_ts <= now + 5

    asyncio.run(go())
