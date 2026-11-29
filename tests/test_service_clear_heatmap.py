"""Admin HA action eppgrid.clear_heatmap."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock
from unittest.mock import MagicMock

import attr
import pytest
import voluptuous as vol
import yaml
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import floor_registry as fr
from homeassistant.helpers import label_registry as lr
from homeassistant.helpers import selector
from homeassistant.helpers.service import async_call_from_config
from homeassistant.setup import async_setup_component

from custom_components.eppgrid import _async_register_services
from custom_components.eppgrid.const import DOMAIN
from tests.ha_harness import MockUser
from tests.test_websocket_api import setup_integration

SERVICES_YAML = Path(__file__).parent.parent / "custom_components" / "eppgrid" / "services.yaml"

needs_target_exclude = pytest.mark.skipif(
    not hasattr(cv, "TARGET_EXCLUDE_SCHEMA"), reason="this Home Assistant has no target exclude block"
)
needs_composite_devices = pytest.mark.skipif(
    not hasattr(dr.DeviceRegistry, "async_get_devices_for_composite_device_id"),
    reason="this Home Assistant has no composite device ids",
)
needs_child_devices = pytest.mark.skipif(
    not hasattr(dr, "async_entries_for_parent_device"), reason="this Home Assistant has no child devices"
)

INVALID_EXCLUDED_ENTITY_IDS = ["all", "bad syntax", "binary_sensor.aa,binary_sensor.bb"]


def _session(ok=True):
    s = MagicMock()
    s.async_clear_heatmap = AsyncMock(side_effect=None if ok else RuntimeError("boom"))
    return s


async def test_no_target_clears_all(hass, config_entry):
    mgr = await setup_integration(hass, config_entry)
    sessions = {"AA": _session(), "BB": _session()}
    mgr.devices = {"AA": MagicMock(), "BB": MagicMock()}
    mgr.get_session = MagicMock(side_effect=lambda mac: sessions.get(mac))

    await hass.services.async_call(DOMAIN, "clear_heatmap", {}, blocking=True)

    for s in sessions.values():
        s.async_clear_heatmap.assert_awaited_once_with()


async def test_empty_explicit_target_clears_nothing(hass, config_entry):
    """An explicitly-supplied but EMPTY target key (e.g. {"device_id": []} from a
    templated automation) must resolve to zero devices — NOT fall through to the
    "no target -> clear all" branch. Destructive, no-undo action; an empty target
    must be a no-op, not a surprise full sweep.
    """
    mgr = await setup_integration(hass, config_entry)
    sessions = {"AA": _session(), "BB": _session()}
    mgr.devices = {"AA": MagicMock(), "BB": MagicMock()}
    mgr.get_session = MagicMock(side_effect=lambda mac: sessions.get(mac))

    # Must not raise — an explicit target resolving to nothing has no failures
    # to report.
    await hass.services.async_call(DOMAIN, "clear_heatmap", {"device_id": []}, blocking=True)

    for s in sessions.values():
        s.async_clear_heatmap.assert_not_awaited()


async def test_explicit_device_target(hass, config_entry):
    mgr = await setup_integration(hass, config_entry)
    session = _session()
    mgr.mac_for_device_id = MagicMock(return_value="AA")
    mgr.get_session = MagicMock(return_value=session)

    await hass.services.async_call(DOMAIN, "clear_heatmap", {"device_id": ["dev1"]}, blocking=True)

    session.async_clear_heatmap.assert_awaited_once_with()


async def test_explicit_offline_raises(hass, config_entry):
    mgr = await setup_integration(hass, config_entry)
    mgr.mac_for_device_id = MagicMock(return_value="AA")
    mgr.get_session = MagicMock(return_value=None)  # offline

    # Match on the message so this can't pass vacuously via ServiceNotFound
    # (which is itself a HomeAssistantError subclass).
    with pytest.raises(HomeAssistantError, match="dev1"):
        await hass.services.async_call(DOMAIN, "clear_heatmap", {"device_id": ["dev1"]}, blocking=True)


async def test_explicit_execute_error_raises(hass, config_entry):
    """A device whose clear call raises is also collected into the failure error."""
    mgr = await setup_integration(hass, config_entry)
    mgr.mac_for_device_id = MagicMock(return_value="AA")
    session = _session(ok=False)
    mgr.get_session = MagicMock(return_value=session)

    with pytest.raises(HomeAssistantError, match="dev1"):
        await hass.services.async_call(DOMAIN, "clear_heatmap", {"device_id": ["dev1"]}, blocking=True)
    session.async_clear_heatmap.assert_awaited_once_with()


async def test_clear_all_skips_offline(hass, config_entry):
    mgr = await setup_integration(hass, config_entry)
    ok = _session()
    mgr.devices = {"AA": MagicMock(), "BB": MagicMock()}
    mgr.get_session = MagicMock(side_effect=lambda mac: ok if mac == "AA" else None)

    # Must NOT raise even though BB is offline.
    await hass.services.async_call(DOMAIN, "clear_heatmap", {}, blocking=True)
    ok.async_clear_heatmap.assert_awaited_once_with()


async def test_clear_all_skips_execute_error(hass, config_entry):
    """Clear-all never raises, even when a reachable device's clear call errors."""
    mgr = await setup_integration(hass, config_entry)
    ok = _session()
    bad = _session(ok=False)
    mgr.devices = {"AA": MagicMock(), "BB": MagicMock()}
    mgr.get_session = MagicMock(side_effect=lambda mac: {"AA": ok, "BB": bad}.get(mac))

    await hass.services.async_call(DOMAIN, "clear_heatmap", {}, blocking=True)
    ok.async_clear_heatmap.assert_awaited_once_with()
    bad.async_clear_heatmap.assert_awaited_once_with()


async def test_non_eppgrid_target_ignored(hass, config_entry):
    mgr = await setup_integration(hass, config_entry)
    mgr.mac_for_device_id = MagicMock(return_value=None)  # not our device
    mgr.get_session = MagicMock()

    # Nothing to clear, no error.
    await hass.services.async_call(DOMAIN, "clear_heatmap", {"device_id": ["other"]}, blocking=True)
    mgr.get_session.assert_not_called()


async def test_area_target_resolved(hass, config_entry):
    """A device tied to an area is resolved via the device registry and cleared."""
    mgr = await setup_integration(hass, config_entry)

    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("esphome", "area_target_device")},
        name="Office",
    )
    area = ar.async_get(hass).async_create("Bedroom")
    dev_reg.async_update_device(device.id, area_id=area.id)

    session = _session()
    mgr.mac_for_device_id = MagicMock(side_effect=lambda did: "AA" if did == device.id else None)
    mgr.get_session = MagicMock(return_value=session)

    await hass.services.async_call(DOMAIN, "clear_heatmap", {"area_id": [area.id]}, blocking=True)

    session.async_clear_heatmap.assert_awaited_once_with()


async def test_label_target_resolved(hass, config_entry):
    """A device tagged with a label is resolved via the device registry and cleared."""
    mgr = await setup_integration(hass, config_entry)

    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("esphome", "label_target_device")},
        name="Kitchen",
    )
    label = lr.async_get(hass).async_create("Presence")
    dev_reg.async_update_device(device.id, labels={label.label_id})

    session = _session()
    mgr.mac_for_device_id = MagicMock(side_effect=lambda did: "AA" if did == device.id else None)
    mgr.get_session = MagicMock(return_value=session)

    await hass.services.async_call(DOMAIN, "clear_heatmap", {"label_id": [label.label_id]}, blocking=True)

    session.async_clear_heatmap.assert_awaited_once_with()


async def test_entity_target_resolved(hass, config_entry):
    """An explicit entity target resolves to its owning device via the entity registry."""
    mgr = await setup_integration(hass, config_entry)

    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("esphome", "entity_target_device")},
        name="Hallway",
    )
    ent_reg = er.async_get(hass)
    entity = ent_reg.async_get_or_create(
        "binary_sensor",
        "esphome",
        "hallway_occupancy",
        config_entry=config_entry,
        device_id=device.id,
        suggested_object_id="hallway_occupancy",
    )

    session = _session()
    mgr.mac_for_device_id = MagicMock(side_effect=lambda did: "AA" if did == device.id else None)
    mgr.get_session = MagicMock(return_value=session)

    await hass.services.async_call(DOMAIN, "clear_heatmap", {"entity_id": [entity.entity_id]}, blocking=True)

    session.async_clear_heatmap.assert_awaited_once_with()


async def test_area_target_resolved_via_entity(hass, config_entry):
    """An entity whose OWN area_id (not its device's) matches is also resolved."""
    mgr = await setup_integration(hass, config_entry)

    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("esphome", "entity_area_device")},
        name="Study",
    )
    # Device itself has no area — only the entity does.
    ent_reg = er.async_get(hass)
    entity = ent_reg.async_get_or_create(
        "binary_sensor",
        "esphome",
        "study_occupancy",
        config_entry=config_entry,
        device_id=device.id,
        suggested_object_id="study_occupancy",
        # HA 2026.10+ only lets an entity with a name of its own have its own area.
        original_name="Occupancy",
    )
    area = ar.async_get(hass).async_create("Attic")
    ent_reg.async_update_entity(entity.entity_id, area_id=area.id)

    session = _session()
    mgr.mac_for_device_id = MagicMock(side_effect=lambda did: "AA" if did == device.id else None)
    mgr.get_session = MagicMock(return_value=session)

    await hass.services.async_call(DOMAIN, "clear_heatmap", {"area_id": [area.id]}, blocking=True)

    session.async_clear_heatmap.assert_awaited_once_with()


async def test_label_target_resolved_via_entity(hass, config_entry):
    """An entity labeled directly (not via its device) is also resolved."""
    mgr = await setup_integration(hass, config_entry)

    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={("esphome", "entity_label_device")},
        name="Garage",
    )
    # Device itself has no label — only the entity does.
    ent_reg = er.async_get(hass)
    entity = ent_reg.async_get_or_create(
        "binary_sensor",
        "esphome",
        "garage_occupancy",
        config_entry=config_entry,
        device_id=device.id,
        suggested_object_id="garage_occupancy",
    )
    label = lr.async_get(hass).async_create("Security")
    ent_reg.async_update_entity(entity.entity_id, labels={label.label_id})

    session = _session()
    mgr.mac_for_device_id = MagicMock(side_effect=lambda did: "AA" if did == device.id else None)
    mgr.get_session = MagicMock(return_value=session)

    await hass.services.async_call(DOMAIN, "clear_heatmap", {"label_id": [label.label_id]}, blocking=True)

    session.async_clear_heatmap.assert_awaited_once_with()


class _Home:
    """Sensors AA (area a1) and BB (area a2) on floor f1, and CC (area a3) on no floor."""

    def __init__(self, hass, config_entry, mgr):
        self.hass = hass
        self.config_entry = config_entry
        self.mgr = mgr
        self.dev_reg = dr.async_get(hass)
        self.ent_reg = er.async_get(hass)
        self.area_reg = ar.async_get(hass)
        self.label = lr.async_get(hass).async_create("keep").label_id
        self.floor = fr.async_get(hass).async_create("f1").floor_id
        self.areas = {}
        self.devices = {}
        self.entities = {}
        self.sessions = {}
        for mac, floor in (("AA", self.floor), ("BB", self.floor), ("CC", None)):
            area = self.area_reg.async_create(f"area {mac}")
            self.area_reg.async_update(area.id, floor_id=floor)
            device = self.dev_reg.async_get_or_create(
                config_entry_id=config_entry.entry_id, identifiers={("esphome", mac)}, name=mac
            )
            self.dev_reg.async_update_device(device.id, area_id=area.id)
            entity = self.ent_reg.async_get_or_create(
                "binary_sensor",
                "esphome",
                mac,
                config_entry=config_entry,
                device_id=device.id,
                suggested_object_id=mac.lower(),
            )
            self.areas[mac] = area.id
            self.devices[mac] = device.id
            self.entities[mac] = entity.entity_id
            self.sessions[mac] = _session()
        self.macs = {device_id: mac for mac, device_id in self.devices.items()}
        mgr.devices = {mac: MagicMock() for mac in self.devices}
        mgr.mac_for_device_id = MagicMock(side_effect=self.macs.get)
        mgr.get_session = MagicMock(side_effect=self.sessions.get)

    async def add_old_style_groups(self, **members_by_name):
        """Set up old-style groups; the group component only reads its config once, so pass them all at once."""
        groups = {name: {"entities": members} for name, members in members_by_name.items()}
        assert await async_setup_component(self.hass, "group", {"group": groups})
        await self.hass.async_block_till_done()

    def register_group_to_device(self, object_id, mac):
        return self.ent_reg.async_get_or_create(
            "group",
            "group",
            object_id,
            config_entry=self.config_entry,
            device_id=self.devices[mac],
            suggested_object_id=object_id,
        ).entity_id

    def add_child_device(self, mac, parent_mac):
        child = self.dev_reg.async_get_or_create_child(
            config_entry_id=self.config_entry.entry_id,
            identifiers={("esphome", mac)},
            parent_device_id=self.devices[parent_mac],
        )
        self.devices[mac] = child.id
        self.macs[child.id] = mac
        self.mgr.devices[mac] = MagicMock()
        self.sessions[mac] = _session()

    async def clear(self, data):
        await self.hass.services.async_call(DOMAIN, "clear_heatmap", data, blocking=True)

    def cleared(self):
        return sorted(mac for mac, session in self.sessions.items() if session.async_clear_heatmap.await_count)


@pytest.fixture
async def home(hass, config_entry):
    return _Home(hass, config_entry, await setup_integration(hass, config_entry))


async def test_floor_target_clears_only_that_floor(home):
    await home.clear({"floor_id": [home.floor]})

    assert home.cleared() == ["AA", "BB"]


async def test_empty_floor_target_clears_nothing(home):
    await home.clear({"floor_id": []})

    assert home.cleared() == []


async def test_unknown_floor_target_clears_nothing(home):
    await home.clear({"floor_id": ["no_such_floor"]})

    assert home.cleared() == []


async def test_area_target_with_excluded_device(home):
    await home.clear({"area_id": [home.areas["AA"], home.areas["BB"]], "exclude": {"device_id": [home.devices["AA"]]}})

    assert home.cleared() == ["BB"]


async def test_excluded_entity_excludes_its_device(home):
    await home.clear({"floor_id": [home.floor], "exclude": {"entity_id": [home.entities["AA"]]}})

    assert home.cleared() == ["BB"]


async def test_excluded_area(home):
    await home.clear({"floor_id": [home.floor], "exclude": {"area_id": [home.areas["AA"]]}})

    assert home.cleared() == ["BB"]


async def test_excluded_floor(home):
    await home.clear(
        {"area_id": [home.areas["AA"], home.areas["CC"]], "exclude": {"floor_id": [home.floor]}},
    )

    assert home.cleared() == ["CC"]


async def test_label_on_device_in_exclude(home):
    home.dev_reg.async_update_device(home.devices["AA"], labels={home.label})

    await home.clear({"floor_id": [home.floor], "exclude": {"label_id": [home.label]}})

    assert home.cleared() == ["BB"]


async def test_label_on_entity_in_exclude(home):
    home.ent_reg.async_update_entity(home.entities["AA"], labels={home.label})

    await home.clear({"floor_id": [home.floor], "exclude": {"label_id": [home.label]}})

    assert home.cleared() == ["BB"]


async def test_label_on_area_in_exclude(home):
    home.area_reg.async_update(home.areas["AA"], labels={home.label})

    await home.clear({"floor_id": [home.floor], "exclude": {"label_id": [home.label]}})

    assert home.cleared() == ["BB"]


async def test_old_style_group_in_exclude(home):
    await home.add_old_style_groups(keep=[home.entities["AA"]])

    await home.clear({"floor_id": [home.floor], "exclude": {"entity_id": ["group.keep"]}})

    assert home.cleared() == ["BB"]


async def test_excluded_group_registered_to_a_device_keeps_that_device(home):
    assert home.register_group_to_device("keep", "AA") == "group.keep"
    await home.add_old_style_groups(keep=[home.entities["CC"]])

    await home.clear({"floor_id": [home.floor], "exclude": {"entity_id": ["group.keep"]}})

    assert home.cleared() == ["BB"]


async def test_excluded_group_keeps_a_nested_group_registered_to_a_device(home):
    assert home.register_group_to_device("inner", "AA") == "group.inner"
    await home.add_old_style_groups(outer=["group.inner"], inner=[home.entities["CC"]])

    await home.clear({"floor_id": [home.floor], "exclude": {"entity_id": ["group.outer"]}})

    assert home.cleared() == ["BB"]


async def test_excluded_lock_group_keeps_a_nested_lock_group_registered_to_a_device(home):
    """A lock group is a group without the `group.` prefix, and recent HA expands it differently."""
    home.hass.states.async_set("lock.front", "locked")
    config = [
        {"platform": "group", "name": "outer", "unique_id": "outer", "entities": ["lock.inner"]},
        {"platform": "group", "name": "inner", "unique_id": "inner", "entities": ["lock.front"]},
    ]
    assert await async_setup_component(home.hass, "lock", {"lock": config})
    await home.hass.async_block_till_done()
    home.ent_reg.async_update_entity("lock.inner", device_id=home.devices["AA"])

    await home.clear({"floor_id": [home.floor], "exclude": {"entity_id": ["lock.outer"]}})

    assert home.cleared() == ["BB"]


async def test_excluded_group_containing_itself_finishes_and_keeps_its_members(home):
    await home.add_old_style_groups(loop=["group.loop", home.entities["AA"]])

    await home.clear({"floor_id": [home.floor], "exclude": {"entity_id": ["group.loop"]}})

    assert home.cleared() == ["BB"]


async def test_label_on_area_does_not_widen_the_target(home):
    """The exclude side reads labels on areas; the target side must keep ignoring them."""
    home.area_reg.async_update(home.areas["AA"], labels={home.label})

    await home.clear({"label_id": [home.label]})

    assert home.cleared() == []


async def test_old_style_group_does_not_widen_the_target(home):
    """The exclude side expands groups; the target side must keep ignoring their members."""
    await home.add_old_style_groups(keep=[home.entities["AA"]])

    await home.clear({"entity_id": ["group.keep"]})

    assert home.cleared() == []


@pytest.mark.parametrize("key", ["device_id", "entity_id", "area_id", "floor_id", "label_id"])
async def test_exclude_only_clears_nothing(home, key):
    """Erasing has no undo: a call naming only what to keep must never reach the clear-all branch."""
    values = {
        "device_id": home.devices["AA"],
        "entity_id": home.entities["AA"],
        "area_id": home.areas["AA"],
        "floor_id": home.floor,
        "label_id": home.label,
    }

    await home.clear({"exclude": {key: [values[key]]}})

    assert home.cleared() == []


@pytest.mark.parametrize(
    "exclude",
    [{}, {"device_id": []}, {"device_id": [], "entity_id": [], "area_id": [], "floor_id": [], "label_id": []}],
)
async def test_empty_exclude_alone_clears_nothing(home, exclude):
    await home.clear({"exclude": exclude})

    assert home.cleared() == []


async def test_empty_exclude_leaves_the_target_alone(home):
    await home.clear({"area_id": [home.areas["AA"]], "exclude": {"device_id": []}})

    assert home.cleared() == ["AA"]


async def test_excluded_offline_device_is_not_a_failure(home):
    del home.sessions["AA"]

    await home.clear({"floor_id": [home.floor], "exclude": {"device_id": [home.devices["AA"]]}})

    assert home.cleared() == ["BB"]


async def test_nested_exclude_is_refused(home):
    with pytest.raises(vol.Invalid):
        await home.clear({"floor_id": [home.floor], "exclude": {"exclude": {"device_id": [home.devices["AA"]]}}})

    assert home.cleared() == []


@pytest.mark.parametrize("entity_id", INVALID_EXCLUDED_ENTITY_IDS)
async def test_invalid_excluded_entity_id_is_refused_and_clears_nothing(home, entity_id):
    """An exclusion that cannot name an entity would protect nothing, leaving the target to be erased."""
    with pytest.raises(vol.Invalid):
        await home.clear({"floor_id": [home.floor], "exclude": {"entity_id": entity_id}})

    assert home.cleared() == []


@pytest.mark.parametrize("entity_id", INVALID_EXCLUDED_ENTITY_IDS)
async def test_invalid_excluded_entity_id_in_action_data_is_refused_and_clears_nothing(home, entity_id):
    """Home Assistant validates `target:` for exclude blocks but passes `data:` through to the action's schema."""
    with pytest.raises(vol.Invalid):
        await async_call_from_config(
            home.hass,
            {
                "action": f"{DOMAIN}.clear_heatmap",
                "data": {"area_id": home.areas["AA"], "exclude": {"entity_id": entity_id}},
            },
            blocking=True,
        )

    assert home.cleared() == []


async def test_mixed_case_excluded_entity_id_keeps_its_device(home):
    await home.clear({"floor_id": [home.floor], "exclude": {"entity_id": home.entities["AA"].upper()}})

    assert home.cleared() == ["BB"]


async def test_entity_all_with_exclude_clears_nothing(home):
    await home.clear({"entity_id": ["all"], "exclude": {"entity_id": [home.entities["AA"]]}})

    assert home.cleared() == []


@needs_target_exclude
async def test_exclude_through_an_automation_action(home):
    await async_call_from_config(
        home.hass,
        {
            "action": f"{DOMAIN}.clear_heatmap",
            "target": {"floor_id": home.floor, "exclude": {"entity_id": home.entities["AA"]}},
        },
        blocking=True,
    )

    assert home.cleared() == ["BB"]


@needs_target_exclude
async def test_entity_all_with_exclude_through_an_automation_action_clears_nothing(home):
    await async_call_from_config(
        home.hass,
        {
            "action": f"{DOMAIN}.clear_heatmap",
            "target": {"entity_id": "all", "exclude": {"entity_id": home.entities["AA"]}},
        },
        blocking=True,
    )

    assert home.cleared() == []


async def test_template_target_rendering_to_nothing_clears_every_sensor(home):
    """The user guide warns about exactly this; if it ever stops being true, the warning must go."""
    await async_call_from_config(
        home.hass,
        {"action": f"{DOMAIN}.clear_heatmap", "target": "{{ {} }}"},
        blocking=True,
    )

    assert home.cleared() == ["AA", "BB", "CC"]


async def test_excluded_composite_device_id_covers_the_devices_split_from_it(home, monkeypatch):
    """HA 2026.8 split shared devices but still honours the old id, including in an exclude block."""
    aa = home.dev_reg.async_get(home.devices["AA"])
    monkeypatch.setattr(
        home.dev_reg,
        "async_get_devices_for_composite_device_id",
        lambda device_id: [aa] if device_id == "old_id" else [],
        raising=False,
    )

    await home.clear({"floor_id": [home.floor], "exclude": {"device_id": ["old_id"]}})

    assert home.cleared() == ["BB"]


@needs_composite_devices
async def test_excluded_composite_device_id_on_the_real_registry(home):
    device = home.dev_reg.async_get(home.devices["AA"])
    home.dev_reg._devices[device.id] = attr.evolve(device, composite_device_id="old_id")

    await home.clear({"floor_id": [home.floor], "exclude": {"device_id": ["old_id"]}})

    assert home.cleared() == ["BB"]


async def test_composite_device_id_does_not_widen_the_target(home, monkeypatch):
    """The exclude side follows a composite id to its split devices; the target side must not."""
    aa = home.dev_reg.async_get(home.devices["AA"])
    monkeypatch.setattr(
        home.dev_reg,
        "async_get_devices_for_composite_device_id",
        lambda device_id: [aa] if device_id == "old_id" else [],
        raising=False,
    )

    await home.clear({"device_id": ["old_id"]})

    assert home.cleared() == []


@needs_child_devices
async def test_child_device_does_not_widen_the_target(home):
    """The exclude side follows a device to its children; the target side must not."""
    home.add_child_device("KID", parent_mac="AA")

    await home.clear({"device_id": [home.devices["AA"]]})

    assert home.cleared() == ["AA"]


@needs_child_devices
async def test_excluded_device_keeps_its_child_device(home):
    home.add_child_device("KID", parent_mac="AA")

    await home.clear(
        {"device_id": [home.devices["BB"], home.devices["KID"]], "exclude": {"device_id": [home.devices["AA"]]}}
    )

    assert home.cleared() == ["BB"]


@needs_child_devices
async def test_device_excluded_through_a_label_keeps_its_child_device(home):
    home.add_child_device("KID", parent_mac="AA")
    home.dev_reg.async_update_device(home.devices["AA"], labels={home.label})

    await home.clear({"device_id": [home.devices["BB"], home.devices["KID"]], "exclude": {"label_id": [home.label]}})

    assert home.cleared() == ["BB"]


@needs_child_devices
async def test_child_device_is_cleared_when_nothing_excludes_it(home):
    home.add_child_device("KID", parent_mac="AA")

    await home.clear({"device_id": [home.devices["KID"]], "exclude": {"device_id": [home.devices["BB"]]}})

    assert home.cleared() == ["KID"]


async def test_register_services_is_idempotent(hass, config_entry):
    """Calling the registration helper again is a no-op (guarded by has_service)."""
    await setup_integration(hass, config_entry)

    # Should not raise (e.g. "service already registered") and should leave
    # the existing registration untouched.
    _async_register_services(hass)

    assert hass.services.has_service(DOMAIN, "clear_heatmap")


async def test_integration_not_loaded_raises(hass, config_entry):
    """Calling the service after the manager has been torn down raises cleanly."""
    await setup_integration(hass, config_entry)
    hass.data.pop(DOMAIN, None)

    with pytest.raises(HomeAssistantError, match="not loaded"):
        await hass.services.async_call(DOMAIN, "clear_heatmap", {}, blocking=True)


async def test_non_admin_rejected(hass, config_entry):
    """A non-admin caller is rejected by the admin-service gate."""
    await setup_integration(hass, config_entry)

    user = MockUser(groups=[]).add_to_hass(hass)
    non_admin_context = Context(user_id=user.id)

    with pytest.raises(Unauthorized):
        await hass.services.async_call(DOMAIN, "clear_heatmap", {}, blocking=True, context=non_admin_context)


def test_services_yaml_target_is_unrestricted_and_valid():
    """The target picker is deliberately unfiltered — no manufacturer/model/
    integration restriction on device or entity.

    The physical EPP sensors' entities are esphome-owned (not eppgrid-owned),
    so the picker can't be scoped to "EPP entities" via a static filter
    anyway. Filtering is delegated to the resolver instead:
    `_resolve_target_device_ids` + `manager.mac_for_device_id` already ignore
    any resolved device_id that isn't an eppgrid-managed device (see
    `test_non_eppgrid_target_ignored`), so a bare target is both simpler and
    exactly as safe.

    This test guards two things: (1) the target is still unrestricted (no
    filter key crept back in), and (2) it's still a structurally valid HA
    `TargetSelector` config — a plain "the key exists" check wouldn't have
    caught the earlier invalid `entity: {device: {...}}` shape, so we run it
    through the real selector, not just yaml.safe_load.
    """
    doc = yaml.safe_load(SERVICES_YAML.read_text())
    target = doc["clear_heatmap"].get("target")

    # Unrestricted: either absent (None) or an empty mapping — never a filter.
    assert target in (None, {})

    selector.TargetSelector(target)  # raises voluptuous.Invalid on a bad shape
