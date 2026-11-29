"""Unit tests for the device- and area-registry compat shim (`dr_compat`).

The entry-scoped registry lookups ``async_get_device_by_identifier`` /
``async_get_device_by_connection`` only exist in HA 2026.8+. eppgrid still
supports HA 2025.2 (see ``hacs.json``), so the helpers must feature-detect the
new API and fall back to the pre-2026.8 ``async_get_device(identifiers=…/
connections=…)`` lookup, which was globally unique before per-config-entry
uniqueness landed.

Fake registries — one that exposes the new methods (HA 2026.8+) and one that
does not (HA 2025.2) — pin that version choice, so both branches run on any
installed HA. The real-registry tests check behaviour on the installed HA.
"""

from __future__ import annotations

from types import SimpleNamespace

import homeassistant.helpers.device_registry as ha_dr
import pytest
from homeassistant.helpers import area_registry as ar

from custom_components.eppgrid.dr_compat import all_devices
from custom_components.eppgrid.dr_compat import config_entry_id_for_domain
from custom_components.eppgrid.dr_compat import device_by_connection
from custom_components.eppgrid.dr_compat import device_by_identifier
from custom_components.eppgrid.dr_compat import existing_area_id
from custom_components.eppgrid.dr_compat import with_related_devices
from tests.ha_harness import MockConfigEntry

_IDENTIFIER = ("eppgrid", "device_group:abc")
_CONNECTION = ("mac", "11:22:33:44:55:66")
_ENTRY_ID = "entry123"


class _NewRegistry:
    """HA 2026.8+ registry: exposes the entry-scoped lookups."""

    def __init__(self, result: object) -> None:
        self.result = result
        self.by_identifier_calls: list[tuple] = []
        self.by_connection_calls: list[tuple] = []
        self.any_entry_calls: list[tuple] = []
        self.bare_calls: list[tuple] = []

    def async_get_device_by_identifier(self, identifier, config_entry_id):
        self.by_identifier_calls.append((identifier, config_entry_id))
        return self.result

    def async_get_device_by_connection(self, connection, config_entry_id):
        self.by_connection_calls.append((connection, config_entry_id))
        return self.result

    def async_get_devices(self, *, identifiers=None, connections=None, config_entry_id=None):
        self.any_entry_calls.append((identifiers, connections, config_entry_id))
        return [self.result]

    def async_get_device(self, identifiers=None, connections=None):
        self.bare_calls.append((identifiers, connections))
        return self.result


class _OldRegistry:
    """HA 2025.2 registry: only the pre-2026.8 bare lookup exists."""

    def __init__(self, result: object) -> None:
        self.result = result
        self.bare_calls: list[tuple] = []

    def async_get_device(self, identifiers=None, connections=None):
        self.bare_calls.append((identifiers, connections))
        return self.result


class TestDeviceByIdentifier:
    def test_new_ha_uses_entry_scoped_lookup(self) -> None:
        sentinel = object()
        reg = _NewRegistry(sentinel)

        result = device_by_identifier(reg, _IDENTIFIER, _ENTRY_ID)

        assert result is sentinel
        assert reg.by_identifier_calls == [(_IDENTIFIER, _ENTRY_ID)]
        assert reg.bare_calls == []

    def test_old_ha_falls_back_to_bare_lookup(self) -> None:
        sentinel = object()
        reg = _OldRegistry(sentinel)

        result = device_by_identifier(reg, _IDENTIFIER, _ENTRY_ID)

        assert result is sentinel
        assert reg.bare_calls == [({_IDENTIFIER}, None)]

    def test_missing_entry_id_searches_every_entry(self) -> None:
        """Without a config entry to scope by, search every entry with the
        lookup that is not deprecated (the bare one is, from HA 2026.9)."""
        sentinel = object()
        reg = _NewRegistry(sentinel)

        result = device_by_identifier(reg, _IDENTIFIER, None)

        assert result is sentinel
        assert reg.by_identifier_calls == []
        assert reg.any_entry_calls == [({_IDENTIFIER}, None, None)]
        assert reg.bare_calls == []


class TestDeviceByConnection:
    def test_new_ha_uses_entry_scoped_lookup(self) -> None:
        sentinel = object()
        reg = _NewRegistry(sentinel)

        result = device_by_connection(reg, _CONNECTION, _ENTRY_ID)

        assert result is sentinel
        assert reg.by_connection_calls == [(_CONNECTION, _ENTRY_ID)]
        assert reg.bare_calls == []

    def test_missing_entry_id_searches_every_entry(self) -> None:
        """Case 3: an ESPHome device not yet discovered has no known entry id;
        searching every entry stays correct because eppgrid never registers a
        MAC-connection device, so the match is unambiguous."""
        sentinel = object()
        reg = _NewRegistry(sentinel)

        result = device_by_connection(reg, _CONNECTION, None)

        assert result is sentinel
        assert reg.by_connection_calls == []
        assert reg.any_entry_calls == [(None, {_CONNECTION}, None)]
        assert reg.bare_calls == []

    def test_missing_entry_id_and_no_match_returns_none(self) -> None:
        reg = _NewRegistry(None)
        reg.async_get_devices = lambda **kwargs: []

        assert device_by_connection(reg, _CONNECTION, None) is None

    def test_old_ha_falls_back_to_bare_lookup(self) -> None:
        sentinel = object()
        reg = _OldRegistry(sentinel)

        result = device_by_connection(reg, _CONNECTION, _ENTRY_ID)

        assert result is sentinel
        assert reg.bare_calls == [(None, {_CONNECTION})]


class _EntriesView:
    """HA 2026.9+ ``DeviceRegistry.devices``: iterating yields ``DeviceEntry``
    values (the supported enumeration); mapping access such as ``.values()`` is
    deprecated and now raises in the test harness."""

    def __init__(self, entries: list[object]) -> None:
        self._entries = entries

    def __iter__(self):
        return iter(self._entries)

    def values(self):  # pragma: no cover - must never be called on new HA
        raise AssertionError("`.values()` is deprecated on the 2026.9 devices view; iterate instead")


class _ViewRegistry:
    """HA 2026.9+ registry: ``.devices`` is the entry-yielding view and the
    non-deprecated ``async_get_devices`` bulk lookup is present."""

    def __init__(self, entries: list[object]) -> None:
        self.devices = _EntriesView(entries)

    def async_get_devices(self, *, identifiers=None, connections=None, config_entry_id=None):
        return list(self.devices)


class _DictRegistry:
    """Floor HA (≤2025.2): ``.devices`` is a plain id->entry mapping and there is
    no ``async_get_devices``; entries are read via ``.values()``."""

    def __init__(self, mapping: dict[str, object]) -> None:
        self.devices = dict(mapping)


class _MiddleRegistry:
    """HA 2026.8.x: ``async_get_devices`` already exists, but ``.devices`` is
    still a plain id->entry mapping whose iteration yields *keys*, not entries —
    the entry-yielding view only lands in 2026.9. A shim that treats
    ``async_get_devices`` as a proxy for "iteration yields entries" reads device
    id *strings* here and hands them to callers expecting ``DeviceEntry`` objects."""

    def __init__(self, mapping: dict[str, object]) -> None:
        self.devices = dict(mapping)

    def async_get_devices(self, *, identifiers=None, connections=None, config_entry_id=None):
        return []


class TestAllDevices:
    def test_new_ha_iterates_view_entries(self) -> None:
        e1, e2 = object(), object()
        reg = _ViewRegistry([e1, e2])

        assert all_devices(reg) == [e1, e2]

    def test_old_ha_reads_mapping_values(self) -> None:
        e1, e2 = object(), object()
        reg = _DictRegistry({"id1": e1, "id2": e2})

        assert all_devices(reg) == [e1, e2]

    def test_ha_2026_8_has_async_get_devices_but_key_yielding_mapping(self) -> None:
        """HA 2026.8.x has ``async_get_devices`` yet still iterates keys — the
        helper must return entries (via ``.values()``), never the id strings."""
        e1, e2 = object(), object()
        reg = _MiddleRegistry({"id1": e1, "id2": e2})

        assert all_devices(reg) == [e1, e2]

    def test_returns_a_fresh_list_not_a_live_view(self) -> None:
        """Callers may mutate the registry while iterating the result, so the
        helper must return an independent list, not a live view/values object."""
        reg = _DictRegistry({"id1": object()})

        result = all_devices(reg)

        assert isinstance(result, list)


class _FallbackHass:
    """Floor HA (<2026.9): resolves a config entry id to an entry with a domain,
    the way ``hass.config_entries.async_get_entry`` does."""

    def __init__(self, entries: dict[str, str]) -> None:
        # entry_id -> domain
        self.config_entries = SimpleNamespace(
            async_get_entry=lambda entry_id: (
                SimpleNamespace(entry_id=entry_id, domain=entries[entry_id]) if entry_id in entries else None
            )
        )


class TestConfigEntryIdForDomain:
    def test_new_ha_uses_module_helper(self, monkeypatch) -> None:
        """HA 2026.9+: use ``async_get_device_and_config_entry_for_domain`` and
        return the matching entry's id — never touching ``device.config_entries``."""
        entry = SimpleNamespace(entry_id="esphome1", domain="esphome")
        calls: list[tuple] = []

        def fake(hass, device_id, *, domain):
            calls.append((device_id, domain))
            return (SimpleNamespace(id=device_id), entry)

        monkeypatch.setattr(ha_dr, "async_get_device_and_config_entry_for_domain", fake, raising=False)

        # A device whose .config_entries access blows up proves the new path
        # never falls back to iterating it (the deprecated read).
        class _GuardDevice:
            id = "dev1"

            @property
            def config_entries(self):
                raise AssertionError("must not read config_entries on new HA")

        result = config_entry_id_for_domain(object(), _GuardDevice(), "esphome")

        assert result == "esphome1"
        assert calls == [("dev1", "esphome")]

    def test_new_ha_returns_none_when_no_entry_for_domain(self, monkeypatch) -> None:
        """The helper returns ``(device, None)`` when the device has no config
        entry for the domain; the shim surfaces that as ``None``."""
        monkeypatch.setattr(
            ha_dr,
            "async_get_device_and_config_entry_for_domain",
            lambda hass, device_id, *, domain: (SimpleNamespace(id=device_id), None),
            raising=False,
        )

        assert config_entry_id_for_domain(object(), SimpleNamespace(id="dev1"), "esphome") is None

    def test_old_ha_iterates_config_entries(self, monkeypatch) -> None:
        """Floor HA lacks the module helper, so the shim iterates the device's
        ``config_entries`` (non-deprecated there) and returns the id of the entry
        owned by the requested domain."""
        monkeypatch.delattr(ha_dr, "async_get_device_and_config_entry_for_domain", raising=False)
        hass = _FallbackHass({"other1": "mqtt", "esphome1": "esphome"})
        device = SimpleNamespace(id="dev1", config_entries=["other1", "esphome1"])

        assert config_entry_id_for_domain(hass, device, "esphome") == "esphome1"

    def test_old_ha_returns_none_when_no_matching_domain(self, monkeypatch) -> None:
        monkeypatch.delattr(ha_dr, "async_get_device_and_config_entry_for_domain", raising=False)
        hass = _FallbackHass({"other1": "mqtt"})
        device = SimpleNamespace(id="dev1", config_entries=["other1"])

        assert config_entry_id_for_domain(hass, device, "esphome") is None


class _CompositeRegistry:
    """HA 2026.8+ registry: a composite id resolves to the devices split from it."""

    def __init__(self, splits: dict[str, list[str]]) -> None:
        self.splits = splits

    def async_get_devices_for_composite_device_id(self, composite_device_id):
        return [SimpleNamespace(id=device_id) for device_id in self.splits.get(composite_device_id, [])]


def _fake_children(children: dict[str, list[str]], registry_seen: list[object] | None = None):
    """HA with child devices: ``dr.async_entries_for_parent_device`` over a fixed map."""

    def async_entries_for_parent_device(registry, parent_device_id):
        if registry_seen is not None:
            registry_seen.append(registry)
        return [SimpleNamespace(id=device_id) for device_id in children.get(parent_device_id, [])]

    return async_entries_for_parent_device


class TestWithRelatedDevices:
    def test_old_ha_returns_only_the_ids_given(self, monkeypatch) -> None:
        monkeypatch.delattr(ha_dr, "async_entries_for_parent_device", raising=False)

        assert with_related_devices(_OldRegistry(None), ["a", "b", "a"]) == {"a", "b"}

    def test_adds_split_devices_without_child_support(self, monkeypatch) -> None:
        monkeypatch.delattr(ha_dr, "async_entries_for_parent_device", raising=False)
        reg = _CompositeRegistry({"old": ["split1", "split2"]})

        assert with_related_devices(reg, ["old", "plain"]) == {"old", "split1", "split2", "plain"}

    def test_adds_child_devices_without_composite_support(self, monkeypatch) -> None:
        seen: list[object] = []
        monkeypatch.setattr(
            ha_dr, "async_entries_for_parent_device", _fake_children({"parent": ["kid"]}, seen), raising=False
        )
        reg = _OldRegistry(None)

        assert with_related_devices(reg, ["parent", "plain"]) == {"parent", "kid", "plain"}
        assert seen == [reg, reg]

    def test_composite_id_reaches_the_children_of_its_split_devices(self, monkeypatch) -> None:
        monkeypatch.setattr(
            ha_dr, "async_entries_for_parent_device", _fake_children({"split1": ["kid"]}), raising=False
        )
        reg = _CompositeRegistry({"old": ["split1", "split2"]})

        assert with_related_devices(reg, ["old"]) == {"old", "split1", "split2", "kid"}

    def test_empty_input_stays_empty(self, monkeypatch) -> None:
        monkeypatch.setattr(ha_dr, "async_entries_for_parent_device", _fake_children({}), raising=False)

        assert with_related_devices(_CompositeRegistry({}), []) == set()


class TestRealRegistry:
    async def test_lookups_without_entry_id_log_no_deprecation(self, hass, caplog) -> None:
        """On a real registry, a lookup with no config entry to scope by finds the
        device without HA reporting a deprecated call from eppgrid."""
        entry = MockConfigEntry(domain="esphome")
        entry.add_to_hass(hass)
        reg = ha_dr.async_get(hass)
        device = reg.async_get_or_create(
            config_entry_id=entry.entry_id,
            connections={_CONNECTION},
            identifiers={("esphome", "abc")},
        )

        assert device_by_connection(reg, _CONNECTION, None).id == device.id
        assert device_by_identifier(reg, ("esphome", "abc"), None).id == device.id
        assert device_by_connection(reg, ("mac", "00:00:00:00:00:00"), None) is None
        assert "deprecated" not in caplog.text

    async def test_shared_identifier_prefers_the_identifiers_own_domain(self, hass) -> None:
        """When two config entries share an identifier, HA's own lookup picks the
        device whose entry belongs to the identifier's domain, not the first one
        registered."""
        mqtt_entry = MockConfigEntry(domain="mqtt")
        mqtt_entry.add_to_hass(hass)
        esphome_entry = MockConfigEntry(domain="esphome")
        esphome_entry.add_to_hass(hass)
        reg = ha_dr.async_get(hass)
        mqtt_device = reg.async_get_or_create(config_entry_id=mqtt_entry.entry_id, identifiers={("esphome", "abc")})
        esphome_device = reg.async_get_or_create(
            config_entry_id=esphome_entry.entry_id, identifiers={("esphome", "abc")}
        )
        if esphome_device.id == mqtt_device.id:
            pytest.skip("identifiers are unique across config entries on this HA, so both entries share one device")

        assert device_by_identifier(reg, ("esphome", "abc"), None).id == esphome_device.id


class TestExistingAreaId:
    async def test_none_stays_none(self, hass) -> None:
        assert existing_area_id(hass, None) is None

    async def test_unknown_area_gives_none(self, hass) -> None:
        assert existing_area_id(hass, "no_such_area") is None

    async def test_existing_area_comes_back_unchanged(self, hass) -> None:
        area = ar.async_get(hass).async_create("Office")

        assert existing_area_id(hass, area.id) == area.id
