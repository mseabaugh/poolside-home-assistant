"""Unit tests for entity edge behavior at the Home Assistant boundary."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest
from homeassistant.components.climate.const import HVACMode
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from custom_components.poolside.binary_sensor import PoolsideBinarySensor
from custom_components.poolside.binary_sensor import _entities as binary_entities
from custom_components.poolside.calendar import PoolsideCalendar
from custom_components.poolside.calendar import _entities as calendar_entities
from custom_components.poolside.climate import PoolsideHeaterClimate
from custom_components.poolside.climate import _entities as climate_entities
from custom_components.poolside.coordinator import PoolsideCoordinator
from custom_components.poolside.entity import PoolsideEntity, scalar_states, setup_dynamic_entities
from custom_components.poolside.fan import PoolsideBlowerFan
from custom_components.poolside.fan import _entities as fan_entities
from custom_components.poolside.light import PoolsideAllLights, PoolsideLight
from custom_components.poolside.light import _entities as light_entities
from custom_components.poolside.models import (
    BodyOfWater,
    Control,
    Equipment,
    PoolsideData,
    Site,
    Theme,
    apply_runtime,
    discover_sites,
)
from custom_components.poolside.number import (
    PoolsideControlNumber,
    PoolsideHeaterTemperature,
    _configured_power_level,
)
from custom_components.poolside.number import _entities as number_entities
from custom_components.poolside.select import (
    PoolsideActiveBodySelect,
    PoolsideRouteSelect,
    PoolsideThemeSelect,
    _theme_options,
)
from custom_components.poolside.select import _entities as select_entities
from custom_components.poolside.sensor import (
    PoolsideSensor,
    _display_value,
    _telemetry_is_applicable,
)
from custom_components.poolside.sensor import _entities as sensor_entities
from custom_components.poolside.switch import PoolsideRouteSwitch, PoolsideSwitch
from custom_components.poolside.switch import _entities as switch_entities

pytestmark = pytest.mark.unit


def test_base_entity_omits_body_scope_when_not_body_owned() -> None:
    """Site-level entities do not publish a fabricated body relationship."""
    site = Site(uuid="site", name="Site")
    entity = PoolsideEntity(StubCoordinator(site), site.uuid)
    assert entity.extra_state_attributes == {}


class StubCoordinator(PoolsideCoordinator):
    """Small coordinator double for deterministic entity property tests."""

    def __init__(self, site: Site) -> None:
        self.data = PoolsideData({site.uuid: site})
        self.last_update_success = True
        self.hass = cast("HomeAssistant", SimpleNamespace(config=SimpleNamespace(time_zone="UTC")))
        self.control_writes: list[tuple[str, str, dict[str, object]]] = []
        self.light_group_writes: list[tuple[str, tuple[str, ...], dict[str, object]]] = []
        self.theme_writes: list[tuple[str, str]] = []
        self._active_bodies: dict[tuple[str, str], str | None] = {}
        self._flow_transitions: dict[tuple[str, str], dict[str, object]] = {}
        self._dashboard_contexts: dict[tuple[str, str], str | None] = {}
        self._route_selections: dict[tuple[str, str], str | None] = {}
        self.listener: Any = None

    def site(self, site_uuid: str) -> Site:
        return self.data.sites[site_uuid]

    async def async_set_control(
        self, site_uuid: str, control_uuid: str, changes: dict[str, object]
    ) -> None:
        self.control_writes.append((site_uuid, control_uuid, changes))

    async def async_activate_theme(self, site_uuid: str, theme_uuid: str) -> None:
        self.theme_writes.append((site_uuid, theme_uuid))

    async def async_set_light_group(
        self,
        site_uuid: str,
        control_uuids: tuple[str, ...],
        changes: dict[str, object],
    ) -> None:
        self.light_group_writes.append((site_uuid, control_uuids, changes))

    async def async_run_flow_switch(
        self, site_uuid: str, group_key: str, body_uuid: str | None
    ) -> None:
        """Model a confirmed procedure without issuing equipment writes."""
        self.set_active_body(site_uuid, body_uuid, group_key)

    def async_add_listener(
        self, listener: Callable[[], None], _context: Any = None
    ) -> Callable[[], None]:
        self.listener = listener
        return lambda: None


def _coordinator(
    user_config: dict[str, Any],
    states_payload: dict[str, Any],
    desired_payload: dict[str, Any],
) -> StubCoordinator:
    site = discover_sites(user_config).sites["site-alpha"]
    return StubCoordinator(apply_runtime(site, states_payload, desired_payload))


def _route_coordinator(
    user_config: dict[str, Any],
    states_payload: dict[str, Any],
    desired_payload: dict[str, Any],
) -> tuple[StubCoordinator, str]:
    """Build a synthetic Pool/Spa feature-route topology for entity boundary tests."""
    coordinator = _coordinator(user_config, states_payload, desired_payload)
    site = coordinator.site("site-alpha")
    pool = BodyOfWater("pool", "Pool", "Pool", site.uuid)
    spa = BodyOfWater(
        "spa",
        "Spa",
        "Spa",
        site.uuid,
        {"Spillover": {"ConnectedThings": [{"UUID": "pool"}]}},
    )
    spillover = Control(
        "spillover-control",
        "Feature Spillover",
        "WaterFeature",
        site.uuid,
        desired={"Status": "ON", "PowerLevel": 60},
        raw={
            "BodyOfWater": pool.uuid,
            "ControlGroupUUID": "feature-group",
            "WaterFeature": True,
            "PowerLevelIncrements": [0, 50, 100],
        },
    )
    bubbler = replace(
        spillover,
        uuid="bubbler-control",
        name="Bubbler",
        desired={"Status": "OFF", "PowerLevel": 35},
    )
    coordinator.data = PoolsideData(
        {
            site.uuid: replace(
                site,
                bodies_of_water={pool.uuid: pool, spa.uuid: spa},
                controls={spillover.uuid: spillover, bubbler.uuid: bubbler},
                flow_procedure={
                    "ControlBasedProcedures": [
                        {
                            "FlowUUID": "feature-flow",
                            "Procedures": [
                                {"ControlUUID": spillover.uuid},
                                {"ControlUUID": bubbler.uuid},
                            ],
                        }
                    ],
                    "FlowBasedProcedures": [
                        {
                            "FlowUUID": "feature-flow",
                            "FlatFlowAndPumpSpeeds": [
                                {
                                    "FlatFlow": {
                                        "Pump": "feature-pump",
                                        "Return": [{"ActuatorUUID": "feature-return"}],
                                    }
                                }
                            ],
                        }
                    ],
                },
            )
        }
    )
    coordinator.async_update_listeners = lambda: None  # type: ignore[method-assign]
    group_key = coordinator.body_group_key(site.uuid, pool.uuid)
    coordinator.set_active_body(site.uuid, pool.uuid, group_key)
    return coordinator, coordinator.site(site.uuid).route_groups[0].key


def test_scalar_state_filter_and_dynamic_entity_deduplication(
    user_config: dict[str, Any],
    states_payload: dict[str, Any],
    desired_payload: dict[str, Any],
) -> None:
    """Complex values are ignored and repeated discoveries do not duplicate entities."""
    assert list(scalar_states({"nested": {}, "none": None, "value": 2}, boolean=False)) == [
        ("value", 2)
    ]
    coordinator = _coordinator(user_config, states_payload, desired_payload)
    entity = PoolsideLight(coordinator, "site-alpha", "light-one")
    added: list[PoolsideLight] = []

    def add_entities(
        entities: Iterable[Entity],
        _update_before_add: bool = False,  # noqa: FBT001, FBT002
    ) -> None:
        added.extend(cast("Iterable[PoolsideLight]", entities))

    remove = setup_dynamic_entities(
        coordinator,
        cast("AddEntitiesCallback", add_entities),
        lambda: [entity, entity],
        lambda item: str(item.unique_id),
    )
    assert added == [entity]
    coordinator.listener()
    assert added == [entity]
    remove()


def test_binary_sensor_handles_disappearing_equipment(
    user_config: dict[str, Any],
    states_payload: dict[str, Any],
    desired_payload: dict[str, Any],
) -> None:
    """A removed device makes its old registry entity unavailable instead of raising."""
    coordinator = _coordinator(user_config, states_payload, desired_payload)
    entity = PoolsideBinarySensor(coordinator, "site-alpha", "pump-one", "Online")
    site = coordinator.site("site-alpha")
    coordinator.data = PoolsideData({site.uuid: replace(site, equipment={})})
    assert entity.is_on is None
    assert not entity.available


def test_light_telemetry_filters_non_applicable_runtime_fields(
    user_config: dict[str, Any],
    states_payload: dict[str, Any],
    desired_payload: dict[str, Any],
) -> None:
    """Light-only runtime fields do not become misleading diagnostics."""
    coordinator = _coordinator(user_config, states_payload, desired_payload)
    site = coordinator.site("site-alpha")
    strip = Equipment(
        "strip-one",
        "Strip 1",
        "Light Strip",
        site.uuid,
        {"Moving": False, "Winterized": False, "Online": True, "Brightness": 90, "RPM": 1},
    )
    coordinator.data = PoolsideData({site.uuid: replace(site, equipment={strip.uuid: strip})})

    assert [entity.state_key for entity in binary_entities(coordinator)] == ["Online"]
    assert [entity.state_key for entity in sensor_entities(coordinator)] == ["Brightness"]


def test_temperature_sensor_values_are_rounded_for_home_assistant(
    user_config: dict[str, Any],
    states_payload: dict[str, Any],
    desired_payload: dict[str, Any],
) -> None:
    """Every HA surface receives temperature telemetry at two-decimal precision."""
    coordinator = _coordinator(user_config, states_payload, desired_payload)
    site = coordinator.site("site-alpha")
    thermistor = Equipment(
        "water-thermistor",
        "Water thermistor",
        "Temperature Sensor",
        site.uuid,
        {"Temperature": 87.327484},
    )
    coordinator.data = PoolsideData(
        {site.uuid: replace(site, equipment={thermistor.uuid: thermistor})}
    )
    entity = PoolsideSensor(coordinator, site.uuid, thermistor.uuid, "Temperature")

    assert entity.native_value == 87.33
    assert _display_value("Temperature", "unknown") == "unknown"
    assert _display_value("Pressure", 12.3456) == 12.3456

    coordinator.data = PoolsideData({site.uuid: replace(site, equipment={})})
    assert entity.native_value is None


async def test_calendar_fallback_empty_event_and_api(
    user_config: dict[str, Any],
    states_payload: dict[str, Any],
    desired_payload: dict[str, Any],
) -> None:
    """Invalid remote zones fall back locally and an empty schedule stays read-only."""
    coordinator = _coordinator(user_config, states_payload, desired_payload)
    site = coordinator.site("site-alpha")
    empty = replace(
        site,
        raw={**site.raw, "TimeZone": "Not/A_Zone"},
        schedule_document={"Schedule": []},
    )
    coordinator.data = PoolsideData({site.uuid: empty})
    calendar = PoolsideCalendar(coordinator, site.uuid)
    assert calendar._timezone == ZoneInfo("UTC")
    assert calendar.event is None
    start = datetime(2026, 1, 1, tzinfo=UTC)
    assert await calendar.async_get_events(coordinator.hass, start, start) == []
    coordinator.data = PoolsideData({site.uuid: replace(empty, schedule_document={})})
    assert list(calendar_entities(coordinator)) == []


async def test_light_edge_states_and_effect_validation(
    user_config: dict[str, Any],
    states_payload: dict[str, Any],
    desired_payload: dict[str, Any],
) -> None:
    """Malformed light state is unavailable and only discovered effects may be written."""
    coordinator = _coordinator(user_config, states_payload, desired_payload)
    site = coordinator.site("site-alpha")
    original = site.controls["light-one"]
    no_effects = replace(
        original,
        raw={"UUID": original.uuid, "Type": "Pool Light"},
        desired={"Brightness": True, "LightName": 10},
    )
    coordinator.data = PoolsideData(
        {site.uuid: replace(site, controls={**site.controls, original.uuid: no_effects})}
    )
    light = PoolsideLight(coordinator, site.uuid, original.uuid)
    assert light.brightness is None
    assert light.effect is None
    assert light.effect_list == []
    await light.async_turn_on()
    await light.async_turn_off()

    invalid_brightness = replace(no_effects, desired={"Brightness": 101})
    current = coordinator.site(site.uuid)
    coordinator.data = PoolsideData(
        {
            site.uuid: replace(
                current, controls={**current.controls, original.uuid: invalid_brightness}
            )
        }
    )
    assert light.brightness is None

    coordinator.data = PoolsideData({site.uuid: site})
    light = PoolsideLight(coordinator, site.uuid, original.uuid)
    await light.async_turn_on(effect="Blue")
    with pytest.raises(ValueError, match="not available"):
        await light.async_turn_on(effect="Unknown")
    assert coordinator.control_writes[-1][2]["LightName"] == "Blue"


async def test_all_lights_is_site_scoped_and_batches_safe_light_controls(
    user_config: dict[str, Any],
    states_payload: dict[str, Any],
    desired_payload: dict[str, Any],
) -> None:
    """The aggregate includes only discovered lights and uses one authorized batch."""
    coordinator = _coordinator(user_config, states_payload, desired_payload)
    entities = list(light_entities(coordinator))
    group = next(entity for entity in entities if isinstance(entity, PoolsideAllLights))

    assert group.unique_id == "site-alpha_all_lights"
    assert group.extra_state_attributes["light_count"] == 2
    assert group.extra_state_attributes["poolside_site_light_group"] is True
    assert group.extra_state_attributes["brightness_percent"] == 100
    initial_available = group.available
    assert initial_available
    assert group.is_on
    assert group.color_mode is not None
    initial_color = cast("Any", group).rgb_color
    assert initial_color is None
    await group.async_turn_on()
    await group.async_turn_on(brightness=128, rgb_color=(12, 34, 56))
    await group.async_turn_off()

    assert coordinator.light_group_writes[0][2] == {"Status": "ON"}
    site_uuid, control_uuids, changes = coordinator.light_group_writes[1]
    assert site_uuid == "site-alpha"
    assert control_uuids == ("light-combined", "light-one")
    assert changes == {
        "Status": "ON",
        "Brightness": 50,
        "Color": '#[{"duration":0,"RGB":"12|34|56","fadeIn":0}]',
        "LightName": '#[{"duration":0,"RGB":"12|34|56","fadeIn":0}]',
    }
    assert coordinator.light_group_writes[2][2] == {"Status": "OFF"}

    site = coordinator.site("site-alpha")
    encoded_color = '#[{"duration":0,"RGB":"12|34|56","fadeIn":0}]'
    same_color = {
        uuid: replace(control, desired={"Brightness": 101, "Color": encoded_color})
        for uuid, control in site.controls.items()
        if control.is_light
    }
    coordinator.data = PoolsideData(
        {
            site.uuid: replace(
                site,
                controls={**site.controls, **same_color},
                combined_controls={},
            )
        }
    )
    assert group.brightness is None
    assert cast("Any", group).rgb_color == (12, 34, 56)

    malformed = {
        uuid: replace(control, desired={"Brightness": True, "Color": "#GGGGGG"})
        for uuid, control in site.controls.items()
        if control.is_light
    }
    coordinator.data = PoolsideData(
        {
            site.uuid: replace(
                site,
                controls={
                    **site.controls,
                    **malformed,
                },
                combined_controls={},
            )
        }
    )
    assert group.brightness is None
    malformed_color = cast("Any", group).rgb_color
    assert malformed_color is None

    no_lights = replace(coordinator.site(site.uuid), controls={}, combined_controls={})
    coordinator.data = PoolsideData({site.uuid: no_lights})
    assert not group.available
    assert list(light_entities(coordinator)) == []


async def test_number_and_theme_failure_paths(
    user_config: dict[str, Any],
    states_payload: dict[str, Any],
    desired_payload: dict[str, Any],
) -> None:
    """Numbers reject invalid ranges and duplicate Theme names remain selectable."""
    coordinator = _coordinator(user_config, states_payload, desired_payload)
    site = coordinator.site("site-alpha")
    control = site.controls["filter-one"]
    coordinator.data = PoolsideData(
        {
            site.uuid: replace(
                site,
                controls={
                    **site.controls,
                    control.uuid: replace(control, desired={"PowerLevel": True}),
                },
            )
        }
    )
    number = PoolsideControlNumber(coordinator, site.uuid, control.uuid)
    assert number.native_value is None
    with pytest.raises(ValueError, match="between"):
        await number.async_set_native_value(101)

    assert (
        _configured_power_level(
            replace(control, desired={"PowerLevel": "65", "PowerLevelRunning": 80})
        )
        == 65
    )
    assert (
        _configured_power_level(
            replace(control, desired={"PowerLevel": None, "PowerLevelRunning": "80"})
        )
        == 80
    )
    assert (
        _configured_power_level(
            replace(control, desired={"PowerLevel": 101, "PowerLevelRunning": 70})
        )
        == 70
    )

    themes = {
        "theme-a": Theme("theme-a", "Party", site.uuid, {"isWorking": False}),
        "theme-b": Theme("theme-b", "Party", site.uuid, {"isWorking": True}),
    }
    current = coordinator.site(site.uuid)
    coordinator.data = PoolsideData({site.uuid: replace(current, themes=themes)})
    assert _theme_options(coordinator, site.uuid) == {
        "Party (1)": "theme-a",
        "Party (2)": "theme-b",
    }
    select = PoolsideThemeSelect(coordinator, site.uuid)
    assert select.current_option == "Party (2)"
    await select.async_select_option("Party (1)")
    with pytest.raises(ValueError, match="not available"):
        await select.async_select_option("Missing")

    coordinator.data = PoolsideData(
        {
            site.uuid: replace(
                current,
                themes={key: replace(theme, raw={}) for key, theme in themes.items()},
            )
        }
    )
    inactive = PoolsideThemeSelect(coordinator, site.uuid)
    assert inactive.current_option is None
    coordinator.data = PoolsideData({site.uuid: replace(current, themes={})})
    assert list(select_entities(coordinator)) == []


async def test_heater_temperature_entity_reads_and_writes_setpoint(
    user_config: dict[str, Any],
    states_payload: dict[str, Any],
    desired_payload: dict[str, Any],
) -> None:
    """Heating controls are temperature numbers and preserve SetPoint semantics."""
    coordinator = _coordinator(user_config, states_payload, desired_payload)
    heater = PoolsideHeaterTemperature(coordinator, "site-alpha", "heat-one")
    assert heater.native_value == 82
    await heater.async_set_native_value(85)
    assert coordinator.control_writes[-1] == ("site-alpha", "heat-one", {"SetPoint": 85})
    with pytest.raises(ValueError, match="between"):
        await heater.async_set_native_value(111)
    current = coordinator.site("site-alpha")
    control = current.controls["heat-one"]
    coordinator.data = PoolsideData(
        {
            current.uuid: replace(
                current,
                controls={
                    **current.controls,
                    "heat-one": replace(control, desired={"SetPoint": "bad"}),
                },
            )
        }
    )
    dynamic_heater: Any = heater
    assert dynamic_heater.native_value is None
    coordinator.data = PoolsideData(
        {
            current.uuid: replace(
                current, controls={**current.controls, "heat-one": replace(control, desired={})}
            )
        }
    )
    if dynamic_heater.native_value is not None:
        raise AssertionError("malformed setpoint should be unavailable")

    body = BodyOfWater("spa-body", "Spa", "Spa", current.uuid)
    spa_control = replace(control, raw={"BodyOfWater": body.uuid, "Type": "HeatingControl"})
    coordinator.data = PoolsideData(
        {
            current.uuid: replace(
                current,
                bodies_of_water={body.uuid: body},
                controls={**current.controls, control.uuid: spa_control},
            )
        }
    )
    assert PoolsideHeaterTemperature(coordinator, current.uuid, control.uuid).name == "Spa Heater"


async def test_native_climate_and_fan_preserve_high_level_control_boundary(
    user_config: dict[str, Any],
    states_payload: dict[str, Any],
    desired_payload: dict[str, Any],
) -> None:
    """Native HA controls use only confirmed Heater and Blower fields."""
    coordinator = _coordinator(user_config, states_payload, desired_payload)
    site = coordinator.site("site-alpha")
    blower = replace(
        site.controls["filter-one"],
        uuid="blower-one",
        name="Spa Blower",
        type="Blower",
        desired={"Status": "ON", "PowerLevel": 65},
    )
    coordinator.data = PoolsideData(
        {site.uuid: replace(site, controls={**site.controls, blower.uuid: blower})}
    )
    climate = PoolsideHeaterClimate(coordinator, site.uuid, "heat-one")
    fan = PoolsideBlowerFan(coordinator, site.uuid, blower.uuid)

    assert climate.target_temperature == 82
    assert climate.hvac_mode.value == "heat"
    assert climate.available
    assert fan.is_on
    assert fan.percentage == 65
    assert fan.available
    assert [entity.control_uuid for entity in climate_entities(coordinator)] == ["heat-one"]
    assert [entity.control_uuid for entity in fan_entities(coordinator)] == [blower.uuid]
    assert any(
        isinstance(entity, PoolsideSwitch) and entity.control_uuid == "heat-one"
        for entity in switch_entities(coordinator)
    )
    await climate.async_set_hvac_mode(HVACMode.OFF)
    await climate.async_turn_on()
    await climate.async_turn_off()
    await climate.async_set_temperature(temperature=86)
    with pytest.raises(ValueError, match="Only Off"):
        await climate.async_set_hvac_mode(HVACMode.COOL)
    with pytest.raises(ValueError, match="between"):
        await climate.async_set_temperature(temperature=True)
    await fan.async_turn_on()
    await fan.async_turn_on(percentage=72)
    await fan.async_turn_off()
    await fan.async_set_percentage(0)
    with pytest.raises(ValueError, match="between"):
        await fan.async_set_percentage(101)
    assert coordinator.control_writes[-8:] == [
        (site.uuid, "heat-one", {"Status": "OFF"}),
        (site.uuid, "heat-one", {"Status": "ON"}),
        (site.uuid, "heat-one", {"Status": "OFF"}),
        (site.uuid, "heat-one", {"SetPoint": 86}),
        (site.uuid, blower.uuid, {"Status": "ON"}),
        (site.uuid, blower.uuid, {"Status": "ON", "PowerLevel": 72}),
        (site.uuid, blower.uuid, {"Status": "OFF"}),
        (site.uuid, blower.uuid, {"Status": "OFF"}),
    ]

    disabled_heater = replace(
        site.controls["heat-one"], desired={"SetPoint": 90, "DisabledReasons": ["interlock"]}
    )
    coordinator.data = PoolsideData(
        {site.uuid: replace(site, controls={**site.controls, "heat-one": disabled_heater})}
    )
    assert [entity.control_uuid for entity in climate_entities(coordinator)] == ["heat-one"]
    assert PoolsideHeaterClimate(coordinator, site.uuid, "heat-one").available
    disabled_switch = next(
        entity
        for entity in switch_entities(coordinator)
        if isinstance(entity, PoolsideSwitch) and entity.control_uuid == "heat-one"
    )
    assert not disabled_switch.available
    malformed = replace(
        site.controls["heat-one"], desired={"Status": "OFF", "SetPoint": "bad", "Restricted": True}
    )
    unavailable_blower = replace(blower, desired={"PowerLevel": True, "Restricted": True})
    coordinator.data = PoolsideData(
        {
            site.uuid: replace(
                site,
                controls={
                    **site.controls,
                    malformed.uuid: malformed,
                    blower.uuid: unavailable_blower,
                },
            )
        }
    )
    assert str(climate.target_temperature) == "None"
    assert list(fan_entities(coordinator)) == []
    assert list(climate_entities(coordinator)) == []
    legacy_heater = replace(site.controls["heat-one"], desired={})
    coordinator.data = PoolsideData(
        {site.uuid: replace(site, controls={**site.controls, legacy_heater.uuid: legacy_heater})}
    )
    assert any(entity.control_uuid == legacy_heater.uuid for entity in number_entities(coordinator))


async def test_active_body_scope_exposes_options_and_filters_controls(  # noqa: PLR0915
    user_config: dict[str, Any],
    states_payload: dict[str, Any],
    desired_payload: dict[str, Any],
) -> None:
    """The dashboard body selector changes presentation without hiding entities."""
    coordinator = _coordinator(user_config, states_payload, desired_payload)
    site = coordinator.site("site-alpha")
    pool = BodyOfWater("pool", "Pool", "Pool", site.uuid)
    spa = BodyOfWater(
        "spa",
        "Spa",
        "Spa",
        site.uuid,
        {"Spillover": {"ConnectedThings": [{"UUID": "pool"}]}},
    )
    pool_light = replace(site.controls["light-one"], raw={"BodyOfWater": "pool", "Type": "Light"})
    spa_control = replace(site.controls["filter-one"], raw={"BodyOfWater": "spa", "Type": "Filter"})
    coordinator.data = PoolsideData(
        {
            site.uuid: replace(
                site,
                bodies_of_water={"pool": pool, "spa": spa},
                controls={"light-one": pool_light, "filter-one": spa_control},
            )
        }
    )
    coordinator.async_update_listeners = lambda: None  # type: ignore[method-assign]
    selector = PoolsideActiveBodySelect(coordinator, site.uuid)
    assert selector.options == ["Off", "Pool", "Spa"]
    assert selector.current_option == "Off"
    assert selector.device_info["model"] == "Body Group"
    assert selector.extra_state_attributes["flow_procedure_available"] is False
    body_ids = selector.extra_state_attributes["poolside_body_ids"]
    assert isinstance(body_ids, dict)
    assert body_ids["Off"] is None
    assert len(body_ids["Pool"]) == 12
    assert len(body_ids["Spa"]) == 12
    assert body_ids["Pool"] != body_ids["Spa"]
    assert selector.extra_state_attributes["flow_procedure_reason"] == (
        "Poolside has not reported flow-procedure metadata"
    )
    assert selector.available
    coordinator.data = PoolsideData(
        {
            site.uuid: replace(
                coordinator.site(site.uuid),
                bodies_of_water={
                    "pool": pool,
                    "spa": spa,
                    "spa-2": BodyOfWater("spa-2", "Spa", "Spa", site.uuid),
                },
            )
        }
    )
    assert selector.options == ["Off", "Pool", "Spa (1)"]
    disconnected = PoolsideActiveBodySelect(coordinator, site.uuid, frozenset({"spa-2"}))
    assert disconnected.options == ["Off", "Spa (1)"]
    assert disconnected.device_info["model"] == "Body of Water"
    coordinator.data = PoolsideData(
        {
            site.uuid: replace(
                coordinator.site(site.uuid),
                bodies_of_water={"pool": pool, "spa": spa},
                flow_procedure={"FlowBasedProcedures": [], "ControlBasedProcedures": []},
            )
        }
    )
    light = PoolsideLight(coordinator, site.uuid, "light-one")
    switch = PoolsideSwitch(coordinator, site.uuid, "filter-one")
    assert light.available
    assert switch.available
    assert light.device_info["name"] == "Pool"
    assert light.device_info["via_device"] == ("poolside", "site-alpha")
    assert switch.device_info["name"] == "Spa"
    await selector.async_select_option("Pool")
    coordinator.set_active_body(site.uuid, "pool")
    assert coordinator.active_body(site.uuid) == "pool"
    assert selector.current_option == "Pool"
    await selector.async_select_option("Pool")
    off_calls: list[tuple[str, str]] = []

    async def turn_off_flow_group(site_uuid: str, group_key: str) -> None:
        off_calls.append((site_uuid, group_key))

    coordinator.async_turn_off_flow_group = turn_off_flow_group  # type: ignore[method-assign]
    await selector.async_select_option("Off")
    assert off_calls == [(site.uuid, "pool|spa")]
    coordinator._flow_transitions[(site.uuid, "pool|spa")] = {"state": "Moving valves"}
    assert selector.extra_state_attributes["transition_state"] == "Moving valves"
    coordinator._flow_transitions.clear()
    assert light.available
    assert coordinator.body_is_visible(site.uuid, "spa")
    assert coordinator.body_is_visible(site.uuid, "pond")
    coordinator.data = PoolsideData(
        {
            site.uuid: replace(
                coordinator.site(site.uuid),
                bodies_of_water={
                    "pond": BodyOfWater("pond", "Pond", "Pond", site.uuid),
                    "pool": pool,
                    "spa": spa,
                },
            )
        }
    )
    assert coordinator.body_is_visible(site.uuid, "pond")
    coordinator._active_bodies.clear()
    assert any(
        isinstance(entity, PoolsideActiveBodySelect) for entity in select_entities(coordinator)
    )
    with pytest.raises(ValueError, match="not available"):
        await selector.async_select_option("Unknown")
    coordinator._dashboard_contexts.clear()
    coordinator._active_bodies[(site.uuid, "pool|spa")] = "missing"
    assert selector.current_option == "Off"
    assert coordinator.body_is_visible(site.uuid, "pond")
    with pytest.raises(ValueError, match="not available"):
        coordinator.set_active_body(site.uuid, "missing")
    with pytest.raises(ValueError, match="group is required"):
        coordinator.set_active_body(site.uuid, None)
    coordinator.last_update_success = False
    assert not light.available


async def test_controller_derived_route_entities_pair_selection_and_master_switch(
    user_config: dict[str, Any],
    states_payload: dict[str, Any],
    desired_payload: dict[str, Any],
) -> None:
    """A complete controller graph yields a route selector, switch, and percentages."""
    coordinator, route_key = _route_coordinator(user_config, states_payload, desired_payload)
    site = coordinator.site("site-alpha")
    route = site.route_groups[0]
    selector = PoolsideRouteSelect(coordinator, site.uuid, route)
    master = PoolsideRouteSwitch(coordinator, site.uuid, route)
    member = PoolsideSwitch(coordinator, site.uuid, "spillover-control")
    rate = PoolsideControlNumber(coordinator, site.uuid, "spillover-control")
    calls: list[tuple[str, str, bool]] = []

    async def set_route_enabled(site_uuid: str, selected_route_key: str, *, enabled: bool) -> None:
        calls.append((site_uuid, selected_route_key, enabled))

    coordinator.async_set_route_enabled = set_route_enabled  # type: ignore[assignment,method-assign]
    assert selector.name == "Pool water feature route"
    assert selector.options == ["Bubbler", "Feature Spillover", "Blend"]
    assert selector.current_option == "Feature Spillover"
    assert selector.extra_state_attributes["route_count"] == 2
    selector_body_id = selector.extra_state_attributes["poolside_body_id"]
    assert isinstance(selector_body_id, str)
    assert len(selector_body_id) == 12
    assert isinstance(selector.extra_state_attributes["poolside_route_group"], str)
    assert len(str(selector.extra_state_attributes["poolside_route_group"])) == 12
    await selector.async_select_option("Bubbler")
    assert selector.current_option == "Bubbler"
    with pytest.raises(ValueError, match="not available"):
        await selector.async_select_option("Unknown")
    await selector.async_select_option("Blend")
    assert selector.current_option == "Blend"

    assert rate.native_unit_of_measurement == "%"
    assert master.name == "Pool water feature routes"
    assert not master.is_on
    assert master.available
    assert master.extra_state_attributes["poolside_control_kind"] == "route_group"
    assert (
        master.extra_state_attributes["poolside_body_id"]
        == selector.extra_state_attributes["poolside_body_id"]
    )
    await master.async_turn_on()
    await master.async_turn_off()
    await member.async_turn_on()
    await member.async_turn_off()
    assert calls == [
        (site.uuid, route_key, True),
        (site.uuid, route_key, False),
        (site.uuid, route_key, True),
    ]
    assert member.extra_state_attributes["poolside_route_member"] is True
    assert rate.extra_state_attributes["poolside_route_member"] is True
    assert (
        member.extra_state_attributes["poolside_body_id"]
        == rate.extra_state_attributes["poolside_body_id"]
    )
    assert rate.native_value == 60
    assert any(isinstance(entity, PoolsideRouteSelect) for entity in select_entities(coordinator))
    assert any(isinstance(entity, PoolsideRouteSwitch) for entity in switch_entities(coordinator))

    group_key = coordinator.body_group_key(site.uuid, "pool")
    coordinator.set_active_body(site.uuid, "spa", group_key)
    inactive_rate = PoolsideControlNumber(coordinator, site.uuid, "spillover-control")
    assert inactive_rate.available
    assert master.available
    assert master.extra_state_attributes["poolside_requires_flow"] is True


async def test_switch_write_round_trip(
    user_config: dict[str, Any],
    states_payload: dict[str, Any],
    desired_payload: dict[str, Any],
) -> None:
    """Binary feature controls remain writable through the safety façade."""
    coordinator = _coordinator(user_config, states_payload, desired_payload)
    switch = PoolsideSwitch(coordinator, "site-alpha", "filter-one")
    await switch.async_turn_on()
    assert coordinator.control_writes[-1][2] == {"Status": "ON"}


def test_disabled_heater_is_hidden_from_number_entities(
    user_config: dict[str, Any],
    states_payload: dict[str, Any],
    desired_payload: dict[str, Any],
) -> None:
    """Restricted heaters are retained in data but omitted from UI discovery."""
    coordinator = _coordinator(user_config, states_payload, desired_payload)
    site = coordinator.site("site-alpha")
    heater = site.controls["heat-one"]
    existing_heater = PoolsideHeaterTemperature(coordinator, site.uuid, heater.uuid)
    existing_filter = PoolsideSwitch(coordinator, site.uuid, "filter-one")
    coordinator.data = PoolsideData(
        {
            site.uuid: replace(
                site,
                controls={
                    **site.controls,
                    heater.uuid: replace(heater, desired={"Restricted": True}),
                    "filter-one": replace(
                        site.controls["filter-one"], desired={"Restricted": True}
                    ),
                },
            )
        }
    )
    assert all(entity.control_uuid != heater.uuid for entity in number_entities(coordinator))
    assert not existing_heater.available
    assert not existing_filter.available


def test_light_telemetry_filters_generic_physical_fields() -> None:
    """LED strips keep light state but drop impossible movement fields."""
    assert _telemetry_is_applicable("LightDriver", "ActualBrightness")
    assert _telemetry_is_applicable("LED Strip", "ActualSpeed")
    assert not _telemetry_is_applicable("LED Strip", "Moving")
    assert not _telemetry_is_applicable("LED Strip", "Winterized")
    assert not _telemetry_is_applicable("LED Strip", "RPM")
    assert not _telemetry_is_applicable("Pump", "Brightness")
    assert not _telemetry_is_applicable("Three Way Actuator", "RPM")
    assert _telemetry_is_applicable("Pump", "RPM")


@pytest.mark.parametrize(
    "measurement",
    [
        ("Temperature", "°F", "temperature"),
        ("AmbientTemperatureF", "°F", "temperature"),
        ("DriveTemperature", "°F", "temperature"),
        ("PressurePSI", "psi", "pressure"),
        ("pressurePsi", "psi", "pressure"),
        ("PressureKPa", None, None),
        ("ORP", "mV", None),
        ("pH", None, "ph"),
        ("SpeedPercent", "%", None),
        ("OutputPercentage", "%", None),
        ("Brightness", "%", None),
        ("ActualBrightness", "%", None),
        ("PowerLevel", "%", None),
        ("PowerLevelRunning", "%", None),
        ("PowerLevelIdle", "%", None),
        ("RPM", "rpm", None),
        ("Unknown", None, None),
        ("Phase", None, None),
    ],
)
def test_sensor_measurement_metadata(
    hass: HomeAssistant,
    user_config: dict[str, Any],
    states_payload: dict[str, Any],
    desired_payload: dict[str, Any],
    measurement: tuple[str, str | None, str | None],
) -> None:
    """Units persist through stale, missing, and restored telemetry without writes."""
    key, unit, device_class = measurement
    coordinator = _coordinator(user_config, states_payload, desired_payload)
    site = coordinator.site("site-alpha")
    readings: dict[str, Any] = {key: 0}
    equipment = Equipment("probe", "Probe", "Sensor", site.uuid, readings)
    snapshot = PoolsideData({site.uuid: replace(site, equipment={equipment.uuid: equipment})})
    coordinator.data = snapshot
    entity = PoolsideSensor(coordinator, site.uuid, equipment.uuid, key)
    entity.hass = hass
    for value in (0, -1, 100, "042", None):
        readings[key] = value
        assert entity.native_value == value
        assert entity.native_unit_of_measurement == unit
        assert entity.device_class == device_class
    for value in ("unknown", True, "NaN"):
        readings[key] = value
        expected = None if unit or device_class else value
        assert entity.native_value == expected
        assert entity.state == expected
    coordinator.last_update_success = False
    assert not bool(entity.available)
    coordinator.data = PoolsideData({site.uuid: replace(site, equipment={})})
    assert entity.native_value is None
    assert entity.native_unit_of_measurement == unit
    coordinator.data = snapshot
    coordinator.last_update_success = True
    readings[key] = 42
    assert entity.available
    assert entity.native_unit_of_measurement == unit
