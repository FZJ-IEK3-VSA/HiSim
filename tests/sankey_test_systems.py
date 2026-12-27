"""Small synthetic energy systems for the tests of the matplotlib Sankey figure.

Each factory builds the ``SankeyInputs`` of one hand-made ``overall`` view whose numbers can be read off the code: the
case one rule of the drawn graph, the renderer or the automatic layout needs (a boiler fed twice by its meter, a
battery that charges and discharges, a storage without a discharge, a system without a building, two generators
into one buffer, three PV systems at one meter, a solar collector with its pump, an undeclared component with a gap, a car). No recorded run is
committed; the figures of every real twin are laid out in the golden jobs. Two of the systems have a hand-written
complete pin file (``heat_pump_house_pins``, ``boiler_fed_twice_pins``) that draws them with no overlap, for the
renderer's tests before the automatic layout exists.
"""

from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import yaml

from hisim.postprocessing.energy_balance.figure.inputs import SankeyInputs, ViewLink, ViewNode
from hisim.postprocessing.kpi_computation.kpi_address import KpiAddress, KpiFinder
from hisim.postprocessing.kpi_computation.kpi_structure import KpiEntry, KpiSource, KpiTagEnumClass
from tests import sankey_waste_heat_systems

#: One edge of a view: source, target, kWh, carrier, edge kind, port label.
Edge = sankey_waste_heat_systems.Edge
#: One KPI of a synthetic ``all_kpis.json``: building, tag, name, the reporting component (None: derived), value, unit.
Kpi = Tuple[str, KpiTagEnumClass, str, Optional[str], float, str]


class SankeySystems:
    """Factories of synthetic views, one per case."""

    @staticmethod
    def inputs(
        kinds: Mapping[str, str],
        edges: Sequence[Edge],
        kpis: Optional[Sequence[Kpi]] = None,
        peak: Optional[Dict[str, float]] = None,
        undeclared: Tuple[str, ...] = (),
    ) -> SankeyInputs:
        """Return the inputs of a view with the given node kinds and edges, over one year at 900 s steps.

        ``kpis`` are the entries of the run's ``all_kpis.json`` (:meth:`kpi_document`); None is a run without the file.
        """
        nodes = tuple(ViewNode(name, kind) for name, kind in kinds.items())
        links = tuple(ViewLink(s, t, v, c, k, label) for s, t, v, c, k, label in edges)
        return SankeyInputs(
            nodes=nodes,
            links=links,
            class_of={},
            verdict_of={},
            undeclared=undeclared,
            verdict="closes",
            run_hours=8760.0,
            seconds_per_timestep=900,
            kpis=None if kpis is None else KpiFinder(SankeySystems.kpi_document(kpis)),
            peak_power_in_watt=peak or {},
            title="test",
        )

    @staticmethod
    def kpi_document(kpis: Sequence[Kpi]) -> Dict[str, Dict[str, Dict[str, Any]]]:
        """Return an ``all_kpis.json`` document holding the given KPIs, keyed as the KPI preparation keys them.

        Example: ``[("BUI1", KpiTagEnumClass.BUILDING, "Conditioned floor area", "Building", 150.0, "m2")]`` gives
        ``{"BUI1": {"Building": {"Conditioned floor area (Building)": {... "source": {"name": "Building", ...}}}}}``.
        """
        document: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for building, tag, name, component, value, unit in kpis:
            source = None if component is None else KpiSource(name=component)
            entry = KpiEntry(name=name, unit=unit, value=value, tag=tag, source=source, name_of_source_component=component)
            document.setdefault(building, {}).setdefault(tag.value, {})[KpiAddress.key_for(name, source)] = entry.to_dict()
        return document

    @staticmethod
    def heat_pump_house() -> SankeyInputs:
        """Return a heat pump house: a PV and the grid feed a meter, which feeds a heat pump, a household and a battery.

        The heat pump heats a buffer, the buffer the building; the household's appliances heat the building too; the
        battery charges from and discharges to the meter (a loop).
        """
        kinds = {
            "sun": "boundary",
            "grid import": "boundary",
            "grid export": "boundary",
            "ambient heat source": "boundary",
            "outdoors": "boundary",
            "PV": "component",
            "PV · Loss": "loss",
            "Meter": "meter",
            "HeatPump": "component",
            "Buffer": "component",
            "Buffer · stored": "storage",
            "Buffer · Loss": "loss",
            "Building": "component",
            "Building · Opaque": "loss",
            "Building · Vent": "loss",
            "Household": "component",
            "Household · Rest": "loss",
            "Battery": "component",
            "Battery · stored": "storage",
            "Battery · Loss": "loss",
        }
        edges: List[Edge] = [
            ("sun", "PV", 500.0, "solar", "boundary", "PV.Sun"),
            ("PV", "PV · Loss", 400.0, "solar", "loss", "PV.Loss"),
            ("PV · Loss", "outdoors", 400.0, "solar", "loss", "PV.Loss"),
            ("PV", "Meter", 100.0, "electricity", "metered", "PV.ElectricityOutput"),
            ("grid import", "Meter", 50.0, "electricity", "meter_boundary", "Meter.ElectricityFromGridInWatt"),
            ("Meter", "grid export", 45.0, "electricity", "meter_boundary", "Meter.ElectricityToGridInWatt"),
            ("Meter", "HeatPump", 40.0, "electricity", "metered", "HeatPump.ElectricalInputPowerSH"),
            ("ambient heat source", "HeatPump", 120.0, "ambient_heat", "boundary", "HeatPump.Ambient"),
            ("HeatPump", "Buffer", 160.0, "space_heating_heat", "transfer", "Buffer.loop"),
            ("Buffer", "Buffer · Loss", 8.0, "space_heating_heat", "loss", "Buffer.StandbyHeatLoss"),
            ("Buffer", "Buffer · stored", 2.0, "space_heating_heat", "storage", "Buffer.Stored"),
            ("Buffer", "Building", 150.0, "space_heating_heat", "transfer", "Building.HeatReceivedInWatt"),
            ("Meter", "Household", 60.0, "electricity", "metered", "Household.ElectricalPowerConsumption"),
            ("Household", "Building", 45.0, "room_heat", "transfer", "Building.HeatingByDevices"),
            ("Household", "Household · Rest", 15.0, "electricity", "loss", "Household.Rest"),
            ("Building", "Building · Opaque", 130.0, "room_heat", "loss", "Building.Opaque"),
            ("Building", "Building · Vent", 65.0, "room_heat", "loss", "Building.Vent"),
            ("Meter", "Battery", 30.0, "electricity", "metered", "Battery.ChargingPower"),
            ("Battery", "Meter", 25.0, "electricity", "metered", "Battery.DischargingPower"),
            ("Battery", "Battery · Loss", 4.0, "electricity", "loss", "Battery.InverterLossInWatt"),
            ("Battery", "Battery · stored", 1.0, "electricity", "storage", "Battery.Stored"),
        ]
        floor_area: Kpi = ("BUI1", KpiTagEnumClass.BUILDING, "Conditioned floor area", "Building", 150.0, "m2")
        return SankeySystems.inputs(kinds, edges, kpis=[floor_area], peak={"PV": 10_000.0})

    @staticmethod
    def three_pv_systems() -> SankeyInputs:
        """Return the heat pump house with its PV system split over three roof sides: 20, 50 and 30 of its 100 kWh.

        The one listed first is not the largest, so a test sees which of them stands in front of the meter.
        """
        house = SankeySystems.heat_pump_house()
        shares = {"PV": 0.2, "PV south": 0.5, "PV west": 0.3}
        nodes = [node for node in house.nodes if node.name != "PV"] + [ViewNode(name, "component") for name in shares]
        links = [link for link in house.links if "PV" not in (link.source, link.target)]
        for name, share in shares.items():
            for link in house.links:
                if "PV" in (link.source, link.target):
                    ends = {end: name if getattr(link, end) == "PV" else getattr(link, end) for end in ("source", "target")}
                    label = link.label.replace("PV.", f"{name}.")
                    links.append(ViewLink(ends["source"], ends["target"], link.value_kwh * share, link.carrier, link.kind, label))
        return replace(house, nodes=tuple(nodes), links=tuple(links))

    @staticmethod
    def heat_pump_with_defrost_and_solar_thermal() -> SankeyInputs:
        """Return a heat pump with an antiparallel defrost return from its buffer alongside solar-thermal DHW.

        Reproduces the PR #1373 topology where ``SimpleHotWaterStorage -> MoreAdvancedHeatPumpHPLib`` runs
        antiparallel to the main-chain space-heating link while a second electricity link enters the heat pump from
        the meter and a solar collector feeds the DHW tank above the chain.
        """
        base = SankeySystems.heat_pump_house()
        kinds = {node.name: node.kind for node in base.nodes}
        kinds.update(
            {
                "taps": "boundary",
                "DHWStorage": "component",
                "DHWStorage · Loss": "loss",
                "SolarThermalSystem": "component",
                "SolarThermalSystem · Loss": "loss",
                "HeatPump · Defrost": "loss",
            }
        )
        edges: List[Edge] = [
            (link.source, link.target, link.value_kwh, link.carrier, link.kind, link.label) for link in base.links
        ]
        # Add second electricity link (DHW) from Meter -> HeatPump, DHW tank + solar collector above,
        # and antiparallel defrost return Buffer -> HeatPump.
        edges.extend(
            [
                ("Meter", "HeatPump", 15.0, "electricity", "metered", "HeatPump.ElectricalInputPowerDHW"),
                ("grid import", "Meter", 16.0, "electricity", "meter_boundary", "Meter.FromGridExtra"),
                ("ambient heat source", "HeatPump", 35.0, "ambient_heat", "boundary", "HeatPump.AmbientDhw"),
                ("HeatPump", "DHWStorage", 47.0, "domestic_hot_water_heat", "transfer", "DHWStorage.hp_loop"),
                ("Buffer", "HeatPump", 12.0, "cooling", "transfer", "HeatPump.loop_defrost"),
                ("HeatPump", "HeatPump · Defrost", 15.0, "ambient_heat", "loss", "HeatPump.DefrostToAmbient"),
                ("sun", "SolarThermalSystem", 40.0, "solar", "boundary", "SolarThermalSystem.Sun"),
                ("Meter", "SolarThermalSystem", 1.0, "electricity", "metered", "SolarThermalSystem.Pump"),
                ("SolarThermalSystem", "SolarThermalSystem · Loss", 25.0, "solar", "loss", "SolarThermalSystem.Loss"),
                ("SolarThermalSystem", "DHWStorage", 16.0, "domestic_hot_water_heat", "transfer", "DHWStorage.solar_loop"),
                ("DHWStorage", "DHWStorage · Loss", 8.0, "domestic_hot_water_heat", "loss", "DHWStorage.Loss"),
                ("DHWStorage", "taps", 55.0, "domestic_hot_water_heat", "boundary", "DHWStorage.Taps"),
            ]
        )
        # Rebalance HeatPump -> Buffer (+12 kWh for the defrost draw)
        balanced: List[Edge] = [
            (s, t, v + 12.0, c, k, label) if (s == "HeatPump" and t == "Buffer" and c == "space_heating_heat") else (s, t, v, c, k, label)
            for s, t, v, c, k, label in edges
        ]
        return SankeySystems.inputs(
            kinds,
            balanced,
            kpis=[("BUI1", KpiTagEnumClass.BUILDING, "Conditioned floor area", "Building", 150.0, "m2")],
            peak={"PV": 10_000.0},
        )

    @staticmethod
    def boiler_fed_twice() -> SankeyInputs:
        """Return a gas boiler fed twice by its meter (space heating and hot water) and an electricity meter apart.

        The boiler heats the building and a hot-water tank; the electricity meter, linked to nothing of the heat chain,
        feeds a household that heats the building: the case of a further tree below the chain.
        """
        kinds = {
            "gas": "boundary",
            "grid": "boundary",
            "out": "boundary",
            "taps": "boundary",
            "G": "meter",
            "B": "component",
            "B · L": "loss",
            "T": "component",
            "Bld": "component",
            "E": "meter",
            "H": "component",
        }
        edges: List[Edge] = [
            ("gas", "G", 14.0, "natural_gas", "meter_boundary", "G.in"),
            ("G", "B", 11.0, "natural_gas", "metered", "B.EnergyDemandSh"),
            ("G", "B", 3.0, "natural_gas", "metered", "B.EnergyDemandDhw"),
            ("B", "B · L", 1.0, "natural_gas", "loss", "B.Loss"),
            ("B", "Bld", 10.5, "space_heating_heat", "transfer", "Bld.in"),
            ("B", "T", 2.5, "domestic_hot_water_heat", "transfer", "T.in"),
            ("T", "taps", 2.5, "domestic_hot_water_heat", "boundary", "T.taps"),
            ("grid", "E", 3.0, "electricity", "meter_boundary", "E.in"),
            ("E", "H", 3.0, "electricity", "metered", "H.in"),
            ("H", "Bld", 3.0, "room_heat", "transfer", "Bld.gains"),
            ("Bld", "out", 13.5, "room_heat", "boundary", "Bld.out"),
        ]
        return SankeySystems.inputs(kinds, edges)

    @staticmethod
    def storage_without_discharge() -> SankeyInputs:
        """Return a meter feeding a household and a battery that only charges in the run (it stores everything)."""
        kinds = {"grid": "boundary", "M": "meter", "H": "component", "H · L": "loss", "Bat": "component", "Bat · stored": "storage"}
        edges: List[Edge] = [
            ("grid", "M", 10.0, "electricity", "meter_boundary", "M.in"),
            ("M", "H", 8.0, "electricity", "metered", "H.in"),
            ("H", "H · L", 8.0, "electricity", "loss", "H.L"),
            ("M", "Bat", 2.0, "electricity", "metered", "Bat.ChargingPower"),
            ("Bat", "Bat · stored", 2.0, "electricity", "storage", "Bat.Stored"),
        ]
        return SankeySystems.inputs(kinds, edges)

    @staticmethod
    def no_building() -> SankeyInputs:
        """Return a system without a building: a wind transformer and the grid feed a meter, the meter an electrolyzer."""
        kinds = {
            "wind": "boundary",
            "grid": "boundary",
            "export": "boundary",
            "T": "component",
            "M": "meter",
            "Elz": "component",
            "Elz · L": "loss",
            "HM": "meter",
            "h2 out": "boundary",
        }
        edges: List[Edge] = [
            ("wind", "T", 20.0, "wind_electricity", "boundary", "T.in"),
            ("T", "M", 19.0, "electricity", "metered", "T.out"),
            ("grid", "M", 1.0, "electricity", "meter_boundary", "M.in"),
            ("M", "Elz", 18.0, "electricity", "metered", "Elz.in"),
            ("M", "export", 2.0, "electricity", "meter_boundary", "M.out"),
            ("Elz", "Elz · L", 6.0, "electricity", "loss", "Elz.L"),
            ("Elz", "HM", 12.0, "hydrogen", "metered", "HM.in"),
            ("HM", "h2 out", 12.0, "hydrogen", "meter_boundary", "HM.out"),
        ]
        return SankeySystems.inputs(kinds, edges)

    @staticmethod
    def boiler_house_with_waste_heat() -> SankeyInputs:
        """Return a January week of a gas boiler house whose hot-water tank and PV inverter warm the rooms.

        Both waste heats are thin bands beside a wide row, and each leaves a node with another output at its head.
        """
        kinds = {
            **dict.fromkeys(("supply", "sun", "grid", "taps", "outdoors"), "boundary"),
            **dict.fromkeys(("GM", "M"), "meter"),
            **dict.fromkeys(("Boiler", "Buffer", "Tank", "PV", "House", "Building"), "component"),
            **{f"{name} · L": "loss" for name in ("Boiler", "PV", "House", "Building")},
        }
        edges: List[Edge] = [
            ("supply", "GM", 1356.0, "natural_gas", "meter_boundary", "GM.in"),
            ("GM", "Boiler", 1277.0, "natural_gas", "metered", "Boiler.fuel"),
            ("GM", "Boiler", 79.0, "natural_gas", "metered", "Boiler.fuel DHW"),
            ("Boiler", "Buffer", 1134.0, "space_heating_heat", "transfer", "Buffer.in"),
            ("Boiler", "Tank", 70.0, "domestic_hot_water_heat", "transfer", "Tank.in"),
            ("Boiler", "Boiler · L", 152.0, "natural_gas", "loss", "Boiler.L"),
            ("Buffer", "Building", 1134.0, "space_heating_heat", "transfer", "Building.heat"),
            ("Tank", "taps", 65.0, "domestic_hot_water_heat", "boundary", "Tank.taps"),
            ("Tank", "Building", 5.0, "room_heat", "transfer", "Building.from tank"),
            ("sun", "PV", 16.0, "solar", "boundary", "PV.in"),
            ("PV", "M", 14.0, "electricity", "metered", "PV.out"),
            ("PV", "Building", 2.0, "room_heat", "transfer", "Building.from PV"),
            ("grid", "M", 45.0, "electricity", "meter_boundary", "M.in"),
            ("M", "House", 59.0, "electricity", "metered", "House.in"),
            ("House", "Building", 54.0, "room_heat", "transfer", "Building.appliances"),
            ("House", "House · L", 5.0, "electricity", "loss", "House.L"),
            ("Building", "Building · L", 1195.0, "room_heat", "loss", "Building.L"),
        ]
        return SankeySystems.inputs(kinds, edges)

    @staticmethod
    def two_chps_and_two_batteries() -> SankeyInputs:
        """Return a January week without a building: two CHPs, a PV system and two batteries at one electricity meter.

        The chain runs from the hydrogen meter over the larger CHP to the electricity meter, so the PV system, the
        second CHP and the batteries all have to find a side of their own. The heat of the CHPs is linked to nothing.
        """
        kinds = {
            "supply": "boundary",
            "sun": "boundary",
            "grid": "boundary",
            "export": "boundary",
            "unlinked": "boundary",
            "HM": "meter",
            "CHP1": "component",
            "CHP2": "component",
            "PV": "component",
            "M": "meter",
            "House": "component",
            "Bat1": "component",
            "Bat2": "component",
            **{f"{name} · L": "loss" for name in ("CHP1", "CHP2", "PV", "House", "Bat1", "Bat2")},
            "Bat1 · S": "storage",
            "Bat2 · S": "storage",
        }
        edges: List[Edge] = [
            ("supply", "HM", 764.0, "hydrogen", "meter_boundary", "HM.in"),
            ("HM", "CHP1", 681.0, "hydrogen", "metered", "CHP1.fuel"),
            ("HM", "CHP2", 83.0, "hydrogen", "metered", "CHP2.fuel"),
            ("CHP1", "M", 68.0, "electricity", "metered", "CHP1.out"),
            ("CHP1", "unlinked", 207.0, "space_heating_heat", "boundary", "CHP1.heat"),
            ("CHP1", "CHP1 · L", 406.0, "hydrogen", "loss", "CHP1.L"),
            ("CHP2", "M", 8.0, "electricity", "metered", "CHP2.out"),
            ("CHP2", "unlinked", 25.0, "space_heating_heat", "boundary", "CHP2.heat"),
            ("CHP2", "CHP2 · L", 50.0, "hydrogen", "loss", "CHP2.L"),
            ("sun", "PV", 180.0, "solar", "boundary", "PV.in"),
            ("PV", "PV · L", 146.0, "solar", "loss", "PV.sun loss"),
            ("PV", "M", 31.0, "electricity", "metered", "PV.out"),
            ("PV", "PV · L", 3.0, "electricity", "loss", "PV.L"),
            ("grid", "M", 0.7, "electricity", "meter_boundary", "M.in"),
            ("M", "House", 58.5, "electricity", "metered", "House.in"),
            ("M", "export", 49.5, "electricity", "meter_boundary", "M.out"),
            ("House", "House · L", 58.5, "electricity", "loss", "House.L"),
            ("M", "Bat1", 0.2, "electricity", "metered", "Bat1.charge"),
            ("Bat1 · S", "Bat1", 4.6, "electricity", "storage", "Bat1.S"),
            ("Bat1", "Bat1 · L", 4.2, "electricity", "loss", "Bat1.L"),
            ("Bat1", "M", 0.6, "electricity", "metered", "Bat1.discharge"),
            ("M", "Bat2", 0.4, "electricity", "metered", "Bat2.charge"),
            ("Bat2 · S", "Bat2", 2.5, "electricity", "storage", "Bat2.S"),
            ("Bat2", "Bat2 · L", 2.7, "electricity", "loss", "Bat2.L"),
            ("Bat2", "M", 0.2, "electricity", "metered", "Bat2.discharge"),
        ]
        return SankeySystems.inputs(kinds, edges)

    @staticmethod
    def several_generators() -> SankeyInputs:
        """Return a heat pump and a gas boiler both heating one buffer: the larger is on the chain."""
        kinds = {
            "grid": "boundary",
            "gas": "boundary",
            "ambient heat source": "boundary",
            "out": "boundary",
            "E": "meter",
            "G": "meter",
            "HP": "component",
            "Boiler": "component",
            "Buf": "component",
            "Buf · stored": "storage",
            "Bld": "component",
        }
        edges: List[Edge] = [
            ("grid", "E", 3.0, "electricity", "meter_boundary", "E.in"),
            ("E", "HP", 3.0, "electricity", "metered", "HP.el"),
            ("ambient heat source", "HP", 9.0, "ambient_heat", "boundary", "HP.amb"),
            ("HP", "Buf", 12.0, "space_heating_heat", "transfer", "Buf.hp"),
            ("gas", "G", 5.0, "natural_gas", "meter_boundary", "G.in"),
            ("G", "Boiler", 5.0, "natural_gas", "metered", "Boiler.in"),
            ("Boiler", "Buf", 5.0, "space_heating_heat", "transfer", "Buf.boiler"),
            ("Buf", "Buf · stored", 0.5, "space_heating_heat", "storage", "Buf.stored"),
            ("Buf", "Bld", 16.5, "space_heating_heat", "transfer", "Bld.in"),
            ("Bld", "out", 16.5, "room_heat", "boundary", "Bld.out"),
        ]
        return SankeySystems.inputs(kinds, edges)

    @staticmethod
    def solar_collector_with_pump() -> SankeyInputs:
        """Return a boiler and a solar collector heating a hot-water tank; the collector's pump takes meter electricity."""
        kinds = {
            "sun": "boundary",
            "gas": "boundary",
            "grid": "boundary",
            "taps": "boundary",
            "out": "boundary",
            "G": "meter",
            "B": "component",
            "Bld": "component",
            "T": "component",
            "T · stored": "storage",
            "C": "component",
            "C · L": "loss",
            "C · P": "loss",
            "E": "meter",
        }
        edges: List[Edge] = [
            ("gas", "G", 13.0, "natural_gas", "meter_boundary", "G.in"),
            ("G", "B", 13.0, "natural_gas", "metered", "B.in"),
            ("B", "Bld", 10.0, "space_heating_heat", "transfer", "Bld.in"),
            ("B", "T", 3.0, "domestic_hot_water_heat", "transfer", "T.boiler"),
            ("sun", "C", 4.0, "solar", "boundary", "C.sun"),
            ("C", "C · L", 3.0, "solar", "loss", "C.L"),
            ("grid", "E", 0.1, "electricity", "meter_boundary", "E.in"),
            ("E", "C", 0.1, "electricity", "metered", "C.pump"),
            ("C", "C · P", 0.1, "electricity", "loss", "C.P"),
            ("C", "T", 1.0, "domestic_hot_water_heat", "transfer", "T.solar"),
            ("T", "taps", 3.9, "domestic_hot_water_heat", "boundary", "T.taps"),
            ("T", "T · stored", 0.1, "domestic_hot_water_heat", "storage", "T.stored"),
            ("Bld", "out", 10.0, "room_heat", "boundary", "Bld.out"),
        ]
        return SankeySystems.inputs(kinds, edges)

    @staticmethod
    def undeclared_with_gap() -> SankeyInputs:
        """Return a gas chain whose heat distribution declares no ports: it receives 10.0 kWh and gives 10.6 kWh."""
        kinds = {"gas": "boundary", "out": "boundary", "G": "meter", "B": "component", "B · L": "loss", "undeclared: D": "undeclared", "Bld": "component"}
        edges: List[Edge] = [
            ("gas", "G", 11.0, "natural_gas", "meter_boundary", "G.in"),
            ("G", "B", 11.0, "natural_gas", "metered", "B.in"),
            ("B", "B · L", 1.0, "natural_gas", "loss", "B.L"),
            ("B", "undeclared: D", 10.0, "space_heating_heat", "transfer", "D.in"),
            ("undeclared: D", "Bld", 10.6, "space_heating_heat", "transfer", "Bld.in"),
            ("Bld", "out", 10.6, "room_heat", "boundary", "Bld.out"),
        ]
        return SankeySystems.inputs(kinds, edges, undeclared=("D",))

    @staticmethod
    def car() -> SankeyInputs:
        """Return a meter feeding a household and a car battery, the car battery a car that drives."""
        kinds = {"grid": "boundary", "drive": "boundary", "M": "meter", "H": "component", "H · L": "loss", "CB": "component", "CB · L": "loss", "Car": "component"}
        edges: List[Edge] = [
            ("grid", "M", 10.0, "electricity", "meter_boundary", "M.in"),
            ("M", "H", 7.0, "electricity", "metered", "H.in"),
            ("H", "H · L", 7.0, "electricity", "loss", "H.L"),
            ("M", "CB", 3.0, "electricity", "metered", "CB.in"),
            ("CB", "CB · L", 0.3, "electricity", "loss", "CB.L"),
            ("CB", "Car", 2.7, "vehicle_electricity", "transfer", "Car.in"),
            ("Car", "drive", 2.7, "driving", "boundary", "Car.out"),
        ]
        return SankeySystems.inputs(kinds, edges)

    @staticmethod
    def summer_tank() -> SankeyInputs:
        """Return a summer week of a gas and solar-thermal house: the collector covers most of the hot water.

        Without space heating the chain is meter, household, building; the tank's largest heat input is the
        collector, so the tank hangs from the collector's tree, and the boiler's little hot-water heat is a connector
        from the gas meter's tree into the tank's south side (the tank's tail holds the collector).
        """
        kinds = {
            "sun": "boundary",
            "gas": "boundary",
            "grid": "boundary",
            "taps": "boundary",
            "out": "boundary",
            "S": "component",
            "S · L": "loss",
            "G": "meter",
            "B": "component",
            "B · L": "loss",
            "T": "component",
            "E": "meter",
            "H": "component",
            "Bld": "component",
        }
        edges: List[Edge] = [
            ("sun", "S", 10.0, "solar", "boundary", "S.sun"),
            ("S", "S · L", 4.0, "solar", "loss", "S.loss"),
            ("S", "T", 6.0, "domestic_hot_water_heat", "transfer", "T.solar"),
            ("gas", "G", 2.0, "natural_gas", "meter_boundary", "G.in"),
            ("G", "B", 2.0, "natural_gas", "metered", "B.in"),
            ("B", "B · L", 0.2, "natural_gas", "loss", "B.loss"),
            ("B", "T", 1.8, "domestic_hot_water_heat", "transfer", "T.boiler"),
            ("T", "taps", 7.8, "domestic_hot_water_heat", "boundary", "T.taps"),
            ("grid", "E", 5.0, "electricity", "meter_boundary", "E.in"),
            ("E", "H", 5.0, "electricity", "metered", "H.in"),
            ("H", "Bld", 5.0, "room_heat", "transfer", "Bld.gains"),
            ("Bld", "out", 5.0, "room_heat", "boundary", "Bld.out"),
        ]
        return SankeySystems.inputs(kinds, edges)

    @staticmethod
    def hot_water_only() -> SankeyInputs:
        """Return a hot-water system without a building: gas meter, boiler and tank on the chain, a collector beside.

        The tank is on the chain, so the boiler's heat holds its tail; the collector's heat comes in from the north.
        """
        kinds = {
            "sun": "boundary",
            "gas": "boundary",
            "taps": "boundary",
            "S": "component",
            "S · L": "loss",
            "G": "meter",
            "B": "component",
            "B · L": "loss",
            "T": "component",
        }
        edges: List[Edge] = [
            ("sun", "S", 10.0, "solar", "boundary", "S.sun"),
            ("S", "S · L", 4.0, "solar", "loss", "S.loss"),
            ("S", "T", 6.0, "domestic_hot_water_heat", "transfer", "T.solar"),
            ("gas", "G", 2.0, "natural_gas", "meter_boundary", "G.in"),
            ("G", "B", 2.0, "natural_gas", "metered", "B.in"),
            ("B", "B · L", 0.2, "natural_gas", "loss", "B.loss"),
            ("B", "T", 1.8, "domestic_hot_water_heat", "transfer", "T.boiler"),
            ("T", "taps", 7.8, "domestic_hot_water_heat", "boundary", "T.taps"),
        ]
        return SankeySystems.inputs(kinds, edges)

    @staticmethod
    def heat_inside_chain_tree() -> SankeyInputs:
        """Return a cooled house whose PV releases heat into the building: a connector inside the chain's tree.

        The PV feeds the meter, the meter an air conditioner and a household, the air conditioner the building, and
        the household heats the building twice. The PV's 5.7 kWh of heat to the building join two nodes of the
        chain's tree, which never slides: from the PV's head the stub ends against the meter's tail, so it leaves to
        the south, and its way to the building's south side is open only outside the household's heat.
        """
        kinds = {
            "sun": "boundary",
            "grid import": "boundary",
            "grid export": "boundary",
            "ambient heat source": "boundary",
            "body heat": "boundary",
            "outdoors": "boundary",
            "PV": "component",
            "PV · Loss": "loss",
            "Meter": "meter",
            "AirConditioner": "component",
            "Household": "component",
            "Household · Rest": "loss",
            "Building": "component",
            "Building · Opaque": "loss",
            "Building · Vent": "loss",
            "Building · Windows": "loss",
            "Building · stored": "storage",
        }
        edges: List[Edge] = [
            ("sun", "PV", 1041.2, "solar", "boundary", "PV.Sun"),
            ("PV", "PV · Loss", 900.9, "solar", "loss", "PV.Loss"),
            ("PV · Loss", "outdoors", 900.9, "solar", "loss", "PV.Loss"),
            ("PV", "Meter", 134.6, "electricity", "metered", "PV.ElectricityOutput"),
            ("grid import", "Meter", 202.7, "electricity", "meter_boundary", "Meter.ElectricityFromGridInWatt"),
            ("Meter", "grid export", 62.1, "electricity", "meter_boundary", "Meter.ElectricityToGridInWatt"),
            ("Meter", "AirConditioner", 216.6, "electricity", "metered", "AirConditioner.ElectricalPowerConsumption"),
            ("ambient heat source", "AirConditioner", 525.3, "ambient_heat", "boundary", "AirConditioner.HeatFromAmbientInWatt"),
            ("AirConditioner", "Building", 741.9, "space_heating_heat", "transfer", "Building.HeatReceivedInWatt"),
            ("Meter", "Household", 58.5, "electricity", "metered", "Household.ElectricalPowerConsumption"),
            ("body heat", "Household", 32.4, "room_heat", "boundary", "Household.BodyHeat"),
            ("Household", "Building", 53.4, "room_heat", "transfer", "Building.HeatingByDevices"),
            ("Household", "Building", 32.4, "room_heat", "transfer", "Building.HeatingByResidents"),
            ("Household", "Household · Rest", 5.1, "electricity", "loss", "Household.Rest"),
            ("PV", "Building", 5.7, "room_heat", "transfer", "Building.HeatToHeatedZoneInWattFromPV"),
            ("sun", "Building", 58.1, "solar", "boundary", "Building.SolarGainThroughWindows"),
            ("Building · stored", "Building", 38.5, "room_heat", "storage", "Building.Stored"),
            ("Building", "Building · Opaque", 710.1, "room_heat", "loss", "Building.Opaque"),
            ("Building", "Building · Vent", 134.1, "room_heat", "loss", "Building.Vent"),
            ("Building", "Building · Windows", 84.9, "room_heat", "loss", "Building.Windows"),
        ]
        return SankeySystems.inputs(kinds, edges)

    @staticmethod
    def heat_inside_chain_tree_below_a_line() -> SankeyInputs:
        """Return a house in a cooling week: the meter's line to the air conditioner closes the chain's north side.

        The PV feeds the meter, the meter the household and the air conditioner, the household heats the building
        twice, and the air conditioner takes the building's heat to the outdoors. The PV's 6 kWh of heat to the
        building find no route north of the chain, where the air conditioner's line spans the building; they run
        south of it, below the household's heat.
        """
        kinds = {
            "sun": "boundary",
            "grid import": "boundary",
            "grid export": "boundary",
            "body heat": "boundary",
            "outdoors": "boundary",
            "PV": "component",
            "PV · Loss": "loss",
            "Meter": "meter",
            "Household": "component",
            "Household · Rest": "loss",
            "Building": "component",
            "Building · Opaque": "loss",
            "Building · Vent": "loss",
            "Building · Windows": "loss",
            "Building · stored": "storage",
            "AirConditioner": "component",
            "AirConditioner · Rejected": "loss",
        }
        edges: List[Edge] = [
            ("sun", "PV", 1041.0, "solar", "boundary", "PV.Sun"),
            ("PV", "PV · Loss", 897.0, "solar", "loss", "PV.Loss"),
            ("PV · Loss", "outdoors", 897.0, "solar", "loss", "PV.Loss"),
            ("PV", "Meter", 138.0, "electricity", "metered", "PV.ElectricityOutput"),
            ("grid import", "Meter", 56.0, "electricity", "meter_boundary", "Meter.ElectricityFromGridInWatt"),
            ("Meter", "grid export", 98.0, "electricity", "meter_boundary", "Meter.ElectricityToGridInWatt"),
            ("Meter", "AirConditioner", 33.0, "electricity", "metered", "AirConditioner.ElectricalPowerConsumption"),
            ("Meter", "Household", 63.0, "electricity", "metered", "Household.ElectricalPowerConsumption"),
            ("body heat", "Household", 29.0, "room_heat", "boundary", "Household.BodyHeat"),
            ("Household", "Building", 56.0, "room_heat", "transfer", "Building.HeatingByDevices"),
            ("Household", "Building", 29.0, "room_heat", "transfer", "Building.HeatingByResidents"),
            ("Household", "Household · Rest", 7.0, "electricity", "loss", "Household.Rest"),
            ("PV", "Building", 6.0, "room_heat", "transfer", "Building.HeatToHeatedZoneInWattFromPV"),
            ("sun", "Building", 75.0, "solar", "boundary", "Building.SolarGainThroughWindows"),
            ("Building · Opaque", "Building", 37.0, "room_heat", "loss", "Building.Opaque"),
            ("Building · Vent", "Building", 18.0, "room_heat", "loss", "Building.Vent"),
            ("Building · Windows", "Building", 7.0, "room_heat", "loss", "Building.Windows"),
            ("Building", "Building · stored", 21.0, "room_heat", "storage", "Building.Stored"),
            ("Building", "AirConditioner", 207.0, "cooling", "transfer", "AirConditioner.HeatRemovedFromBuildingInWatt"),
            ("AirConditioner", "AirConditioner · Rejected", 240.0, "ambient_heat", "loss", "AirConditioner.HeatRejected"),
        ]
        return SankeySystems.inputs(kinds, edges)

    @staticmethod
    def air_conditioner_heating_and_cooling() -> SankeyInputs:
        """Return a house over a year whose only heater is an air conditioner that also cools it.

        The air conditioner gives the building 5,789 kWh and takes 6,262 kWh from it, so a wide band runs back from the
        building to the node before it, while the household and the PV system heat the building from below.
        """
        boundaries = ("sun", "grid import", "grid export", "ambient heat source", "body heat", "outdoors")
        losses = ("PV · Loss", "Household · Rest", "Building · Opaque", "Building · Vent", "Building · Sky", "Building · Windows")
        kinds = {
            **dict.fromkeys(boundaries, "boundary"),
            **dict.fromkeys(losses, "loss"),
            **dict.fromkeys(("PV", "AirConditioner", "Household", "Building"), "component"),
            "Meter": "meter",
            "Building · stored": "storage",
        }
        edges: List[Edge] = [
            ("sun", "PV", 46000.0, "solar", "boundary", "PV.Sun"),
            ("PV", "PV · Loss", 39080.0, "solar", "loss", "PV.Loss"),
            ("PV", "Meter", 6610.0, "electricity", "metered", "PV.ElectricityOutput"),
            ("grid import", "Meter", 3090.0, "electricity", "meter_boundary", "Meter.ElectricityFromGridInWatt"),
            ("Meter", "grid export", 4645.0, "electricity", "meter_boundary", "Meter.ElectricityToGridInWatt"),
            ("Meter", "AirConditioner", 2081.0, "electricity", "metered", "AirConditioner.ElectricalPowerConsumption"),
            ("ambient heat source", "AirConditioner", 4731.0, "ambient_heat", "boundary", "AirConditioner.HeatFromAmbientInWatt"),
            ("AirConditioner", "Building", 5789.0, "space_heating_heat", "transfer", "Building.HeatDeliveredByAirConditionerInWatt"),
            ("Building", "AirConditioner", 6262.0, "cooling", "transfer", "AirConditioner.HeatDrawnForCoolingInWatt"),
            ("AirConditioner", "outdoors", 7285.0, "ambient_heat", "boundary", "AirConditioner.HeatToAmbientInWatt"),
            ("Meter", "Household", 2974.0, "electricity", "metered", "Household.ElectricalPowerConsumption"),
            ("body heat", "Household", 1443.0, "room_heat", "boundary", "Household.BodyHeat"),
            ("Household", "Building", 2706.0, "room_heat", "transfer", "Building.HeatingByDevices"),
            ("Household", "Building", 1443.0, "room_heat", "transfer", "Building.HeatingByResidents"),
            ("Household", "Household · Rest", 268.0, "electricity", "loss", "Household.Rest"),
            ("PV", "Building", 310.0, "room_heat", "transfer", "Building.HeatToHeatedZoneInWattFromPV"),
            ("sun", "Building", 3739.0, "solar", "boundary", "Building.SolarGainThroughWindows"),
            ("sun", "Building", 2921.0, "solar", "boundary", "Building.SolarGainThroughOpaqueElementsInWatt"),
            ("Building · stored", "Building", 18.0, "room_heat", "storage", "Building.Stored"),
            ("Building", "Building · Opaque", 5795.0, "room_heat", "loss", "Building.Opaque"),
            ("Building", "Building · Vent", 2057.0, "room_heat", "loss", "Building.Vent"),
            ("Building", "Building · Sky", 1893.0, "room_heat", "loss", "Building.Sky"),
            ("Building", "Building · Windows", 919.0, "room_heat", "loss", "Building.Windows"),
        ]
        return SankeySystems.inputs(kinds, edges)

    @staticmethod
    def worked_example_dhw_waste_heat() -> SankeyInputs:
        """Return the RenoVisor worked example (HP + PV + buffer + HDS + DHW tank) with waste heat to rooms."""
        return sankey_waste_heat_systems.worked_example_dhw_waste_heat(SankeySystems.inputs)

    @staticmethod
    def electric_heating_pv_solar_battery_waste_heat() -> SankeyInputs:
        """Return electric heating + PV + solar collector + battery with PV/DHW/battery waste heat to rooms."""
        return sankey_waste_heat_systems.electric_heating_pv_solar_battery_waste_heat(SankeySystems.inputs)

    @staticmethod
    def district_heating_pv_solar_battery_undeclared_hds() -> SankeyInputs:
        """Return district heating + PV + solar collector + battery; the heat distribution declares no ports and lacks 3.5 kWh."""
        inputs = sankey_waste_heat_systems.district_heating_pv_solar_battery_undeclared_hds(SankeySystems.inputs)
        return replace(inputs, undeclared=("HDS",), class_of={"undeclared: HDS": "HeatDistribution"})

    @staticmethod
    def nothing_to_draw() -> SankeyInputs:
        """Return a view without a component, meter or undeclared node."""
        return SankeySystems.inputs({"sun": "boundary"}, [])

    @staticmethod
    def heat_pump_house_pins() -> Dict[str, Any]:
        """Return a complete pin file for :meth:`heat_pump_house`: the PV upstream of the meter, the chain east of it.

        The household hangs below the meter and heats the building through a connector; the battery hangs below the
        meter and discharges back into it through a second connector. Drawn, it has no fault and no overlap.
        """
        return {
            "schema": "hisim.sankey_pins/1",
            "diagrams": [
                {
                    "component": "PV",
                    "trunklength": 3.5,
                    "cut": True,
                    "flows": [
                        {
                            "link": "PV.ElectricityOutput",
                            "orientation": 0,
                            "pathlength": 3.0,
                            "label": [-2.0, -2.0],
                            "inside": True,
                            "color": "#1a1a1a",
                            "on_bands": ["PV", "Meter"],
                        }
                    ],
                },
                {
                    "component": "Meter",
                    "prior": "PV",
                    "connect": "PV.ElectricityOutput",
                    "at": [0.0, 0.0],
                    "trunklength": 9.6,
                    "flows": [
                        {"link": "PV.ElectricityOutput", "orientation": 0, "pathlength": 0.8},
                        {"link": "Meter.ElectricityFromGridInWatt", "orientation": 1, "pathlength": 1.92},
                        {"link": "Battery.DischargingPower", "orientation": -1, "pathlength": 0.48},
                        {"link": "Meter.ElectricityToGridInWatt", "orientation": 1, "pathlength": 2.88},
                        {"link": "HeatPump.ElectricalInputPowerSH", "orientation": 0, "pathlength": 8.0, "label": [-4.16, 0.75], "ha": "center", "va": "bottom"},
                        {"link": "Household.ElectricalPowerConsumption", "orientation": -1, "pathlength": 5.6, "label": [0.9, 2.88], "ha": "left"},
                        {"link": "Battery.ChargingPower", "orientation": -1, "pathlength": 9.6, "label": [-0.8, 4.48], "ha": "right"},
                    ],
                },
                {
                    "component": "HeatPump",
                    "prior": "Meter",
                    "connect": "HeatPump.ElectricalInputPowerSH",
                    "trunklength": 4.8,
                    "flows": [
                        {"link": "HeatPump.ElectricalInputPowerSH", "orientation": 0, "pathlength": 0.8},
                        {"link": "HeatPump.Ambient", "orientation": -1, "pathlength": 1.92},
                        {"link": "Buffer.loop", "orientation": 0, "pathlength": 7.2, "label": [-4.0, 0.0], "inside": True, "on_bands": ["HeatPump", "Buffer"]},
                    ],
                },
                {
                    "component": "Buffer",
                    "prior": "HeatPump",
                    "connect": "Buffer.loop",
                    "trunklength": 3.52,
                    "flows": [
                        {"link": "Buffer.loop", "orientation": 0, "pathlength": 0.48},
                        {"link": "Buffer.Stored", "orientation": -1, "pathlength": 1.28},
                        {"link": "Buffer.StandbyHeatLoss", "orientation": 1, "pathlength": 1.6},
                        {
                            "link": "Building.HeatReceivedInWatt",
                            "orientation": 0,
                            "pathlength": 6.08,
                            "label": [-3.36, 0.0],
                            "inside": True,
                            "on_bands": ["Buffer", "Building"],
                        },
                    ],
                },
                {
                    "component": "Building",
                    "prior": "Buffer",
                    "connect": "Building.HeatReceivedInWatt",
                    "trunklength": 6.4,
                    "title_offset": [1.8, 0.0],
                    "flows": [
                        {"link": "Building.HeatReceivedInWatt", "orientation": 0, "pathlength": 0.48},
                        {"link": "Building.HeatingByDevices", "orientation": -1, "pathlength": 0.48},
                        {"link": "Building.Vent", "orientation": 1, "pathlength": 2.4},
                        {"link": "Building.Opaque", "orientation": 0, "pathlength": 2.4},
                    ],
                },
                {
                    "component": "Household",
                    "prior": "Meter",
                    "connect": "Household.ElectricalPowerConsumption",
                    "trunklength": 6.72,
                    "title_offset": [0.0, 0.8],
                    "flows": [
                        {"link": "Household.ElectricalPowerConsumption", "orientation": 1, "pathlength": 0.8},
                        {"link": "Building.HeatingByDevices", "orientation": 0, "pathlength": 0.48},
                        {"link": "Household.Rest", "orientation": -1, "pathlength": 2.56},
                    ],
                },
                {
                    "component": "Battery",
                    "prior": "Meter",
                    "connect": "Battery.ChargingPower",
                    "trunklength": 4.0,
                    "title_offset": [-1.92, -1.12],
                    "flows": [
                        {"link": "Battery.ChargingPower", "orientation": 0, "pathlength": 0.48},
                        {"link": "Battery.Stored", "orientation": -1, "pathlength": 0.96},
                        {"link": "Battery.DischargingPower", "orientation": -1, "pathlength": 0.48},
                        {"link": "Battery.InverterLossInWatt", "orientation": 1, "pathlength": 1.28},
                    ],
                },
            ],
            "connectors": [
                {"link": "Battery.DischargingPower", "turns": [], "label": {"segment": 0, "side": "below"}},
                {"link": "Building.HeatingByDevices", "turns": [], "label": {"segment": 0, "side": "above"}},
            ],
        }

    @staticmethod
    def boiler_fed_twice_pins() -> Dict[str, Any]:
        """Return a complete pin file for :meth:`boiler_fed_twice`, the hot-water fuel drawn as an arrow of its own.

        The gas meter's second link into the boiler is a parallel connector below the tree connection; the
        electricity meter's tree is placed below the chain by its at. Drawn, it has no fault and no overlap.
        """
        return {
            "schema": "hisim.sankey_pins/1",
            "canvas": {"kwh_per_unit": 4.0},
            "diagrams": [
                {
                    "component": "G",
                    "trunklength": 4.0,
                    "flows": [
                        {"link": "G.in", "orientation": 0, "pathlength": 1.0},
                        {"link": "B.EnergyDemandSh", "orientation": 0, "pathlength": 3.0, "label": [-1.5, 0.0], "inside": True, "on_bands": ["G", "B"]},
                        {"link": "B.EnergyDemandDhw", "orientation": -1, "pathlength": 0.6},
                    ],
                },
                {
                    "component": "B",
                    "prior": "G",
                    "connect": "B.EnergyDemandSh",
                    "trunklength": 4.0,
                    "flows": [
                        {"link": "B.EnergyDemandSh", "orientation": 0, "pathlength": 0.5},
                        {"link": "B.EnergyDemandDhw", "orientation": -1, "pathlength": 0.6},
                        {"link": "B.Loss", "orientation": -1, "pathlength": 1.0},
                        {"link": "T.in", "orientation": 1, "pathlength": 2.0},
                        {"link": "Bld.in", "orientation": 0, "pathlength": 3.0},
                    ],
                },
                {
                    "component": "T",
                    "prior": "B",
                    "connect": "T.in",
                    "trunklength": 2.0,
                    "flows": [{"link": "T.in", "orientation": -1, "pathlength": 0.5}, {"link": "T.taps", "orientation": 0, "pathlength": 1.0}],
                },
                {
                    "component": "Bld",
                    "prior": "B",
                    "connect": "Bld.in",
                    "trunklength": 3.0,
                    "flows": [
                        {"link": "Bld.in", "orientation": 0, "pathlength": 0.5},
                        {"link": "Bld.gains", "orientation": -1, "pathlength": 0.6},
                        {"link": "Bld.out", "orientation": 0, "pathlength": 1.5},
                    ],
                },
                {
                    "component": "E",
                    "at": [0.0, -9.0],
                    "trunklength": 5.0,
                    "flows": [{"link": "E.in", "orientation": 0, "pathlength": 1.0}, {"link": "H.in", "orientation": 0, "pathlength": 2.0}],
                },
                {
                    "component": "H",
                    "prior": "E",
                    "connect": "H.in",
                    "trunklength": 2.0,
                    "flows": [{"link": "H.in", "orientation": 0, "pathlength": 0.5}, {"link": "Bld.gains", "orientation": 0, "pathlength": 0.6}],
                },
            ],
            "connectors": [
                {"link": "B.EnergyDemandDhw", "parallel": True, "turns": ["-2.0"], "label": {"segment": 1, "side": "below"}},
                {"link": "Bld.gains", "turns": [], "label": {"segment": 0, "side": "below"}},
            ],
        }

    @staticmethod
    def pin_file(document: Mapping[str, Any], directory: Path) -> Path:
        """Write a pin document as pins.yaml into a directory and return its path."""
        path = directory / "pins.yaml"
        path.write_text(yaml.safe_dump(dict(document), sort_keys=False), encoding="utf-8")
        return path
