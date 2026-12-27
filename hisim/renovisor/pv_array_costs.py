"""What the economic context says about the solar arrays: the building's in its register, and the ones a plan buys."""

from __future__ import annotations

from typing import Any, Callable, ClassVar, Dict, List, Mapping, Optional, Tuple

from hisim.economics.bridge import SubjectCostOverride
from hisim.economics.facts import ExistingAsset, InstallationYearOrigin
from hisim.economics.staged_record import PvArrayDevice
from hisim.loadtypes import ComponentType, Units
from hisim.renovisor.asset_age import UnknownAge
from hisim.renovisor.cost_origins import PvCostBand
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.pv_arrays import ArrayWork, PvInstallation


class SolarArrayCosts:
    """The register entries, prices and subjects of the arrays of one calculation.

    Every array is a cost subject of its own, named by its component. An array of the building has a register entry bound
    to it: bound to the array itself while the house keeps it, bound to the new array of the same face when the plan
    replaces it. One the plan takes down keeps its entry, which nothing replaces, and a line of the report says so.

    Args:
        installation: The arrays before and after the plan.
        is_planned: Whether the package has a photovoltaic measure. It stands for the arrays it buys, or for the kept ones
            when it buys none.
        cost_block: The price block of the plan's measure, or None.
        cost_path: Its request path.
    """

    MEASURE_ID: ClassVar[str] = PvInstallation.MEASURE_ID
    WATT_PER_KILOWATT: ClassVar[float] = 1000.0

    #: What the mapping report says of an array the plan takes down.
    TAKEN_DOWN_NOTE: ClassVar[str] = (
        "in the house before the package and taken down by photovoltaic_system, whose records leave its face empty: the "
        "engine books no removal cost and no written-off book value for a part removed without replacement"
    )

    #: What it says of a price block that prices nothing.
    NOTHING_BOUGHT_NOTE: ClassVar[str] = "read by nothing: the plan buys no array, so there is nothing to price"

    def __init__(self, installation: PvInstallation, is_planned: bool, cost_block: Any = None, cost_path: str = "") -> None:
        """Read the price block, if the measure has one."""
        self._installation = installation
        self._of_measure = (installation.bought or installation.after) if is_planned else ()
        self._band = PvCostBand.of_block(cost_block)
        self._cost_block = cost_block
        self._cost_path = cost_path

    @classmethod
    def of_request(cls, document: Mapping[str, Any], cost_key: str, is_planned: bool) -> "SolarArrayCosts":
        """Return the costs of one request's arrays.

        Args:
            document: The request as read.
            cost_key: The key of a measure's price block.
            is_planned: Whether the package has a photovoltaic measure the translation acts on.
        """
        occurrence = (document[InventoryPaths.ROOT].get("already_performed_measures") or {}).get(PvInstallation.MEASURE_ID)
        if not is_planned:
            return cls(PvInstallation.of(occurrence), is_planned)
        path = InventoryPaths.package_measure_of(document, PvInstallation.MEASURE_ID)
        measure = next(raw for raw in document[InventoryPaths.PACKAGE]["measures"] if raw.get("id") == PvInstallation.MEASURE_ID)
        return cls(PvInstallation.of(occurrence, measure["options"]), is_planned, measure.get(cost_key), f"{path}.{cost_key}")

    def register_entries(
        self,
        size_of_undescribed: Callable[[str], Optional[float]],
        year_of_undated: Callable[[], Tuple[int, str]],
        approximations: List[Tuple[str, Any, str]],
    ) -> List[ExistingAsset]:
        """Return one register entry per array the building has.

        Args:
            size_of_undescribed: Gives the peak power in kilowatt of an installation stated without records, by its
                component; None when HiSim simulates none.
            year_of_undated: Gives the year an array without one is taken to be from, with the reason.
            approximations: The mapping report's lines, extended with an assumed year and with an array taken down.
        """
        entries: List[ExistingAsset] = []
        for old in self._installation.before:
            size_in_kilowatt = size_of_undescribed(old.component) if old.power_in_watt is None else old.power_in_watt / self.WATT_PER_KILOWATT
            if size_in_kilowatt is None:
                continue
            year_path = f"{old.record_path}{'' if old.record else '.faces[]'}.{UnknownAge.INSTALLATION_YEAR_KEY}"
            year, origin = old.installation_year, InstallationYearOrigin.REQUEST
            pointer = InventoryPaths.pointer(year_path) if year is not None else None
            if year is None:
                year, note = year_of_undated()
                origin = InstallationYearOrigin.MID_LIFE_DEFAULT
                approximations.append((year_path, year, note))
            successor = self._installation.successor_of(old)
            if old in self._installation.taken_down:
                size = {"size": size_in_kilowatt, "size_unit": Units.KILOWATT.name}
                self._add_to_line(approximations, f"economic_context.existing_assets.{old.component}", size, self.TAKEN_DOWN_NOTE)
            entries.append(
                ExistingAsset(
                    asset_class=ComponentType.PV, size=size_in_kilowatt, size_unit=Units.KILOWATT, installation_year=year, is_functional=True,
                    replaced_by_asset_classes=[] if successor is None else [ComponentType.PV],
                    subject=(successor or old).component,
                    installation_year_origin=origin,
                    installation_year_request_pointer=pointer,
                )
            )
        return entries

    @staticmethod
    def _add_to_line(lines: List[Tuple[str, Any, str]], path: str, value: Any, note: str) -> None:
        """Add a note to the line a path has, or a line with this value and note where it has none.

        The report keeps one line per path. Example: an installation of unstated size has a line that says how its size was
        found, and a plan that takes it down adds to that line.
        """
        for index, (line_path, line_value, line_note) in enumerate(lines):
            if line_path == path:
                lines[index] = (path, line_value, f"{line_note}; {note}")
                return
        lines.append((path, value, note))

    def overrides(self) -> Dict[str, SubjectCostOverride]:
        """Return what the cost facts of the bought arrays take from the plan.

        A price block prices every one of them by its power. An extension is part of the array it enlarges, so it neither
        replaces that array nor is written off on its own. Example: 1,000 to 1,400 EUR per kW on an array of 2,000 W is
        2,000 to 2,800 EUR.
        """
        overrides: Dict[str, SubjectCostOverride] = {}
        for array in self._installation.bought:
            is_extension = array.work is ArrayWork.EXTENSION
            if self._band is None:
                if is_extension:
                    overrides[array.component] = SubjectCostOverride(own_register_entry=True)
                continue
            power_in_kilowatt = float(array.power_in_watt or 0.0) / self.WATT_PER_KILOWATT
            overrides[array.component] = SubjectCostOverride(
                installed_price_in_euro=self._band.investment_in_euro(power_in_kilowatt),
                price_source=self._band.override_source(power_in_kilowatt),
                price_origin=self._band.investment_provenance(self._cost_path),
                own_register_entry=is_extension,
            )
        return overrides

    def unread_block(self) -> List[Tuple[str, Any, str]]:
        """Return the report line of a price block that prices nothing; empty when there is none."""
        return [(self._cost_path, self._cost_block, self.NOTHING_BOUGHT_NOTE)] if self._band is not None and not self._installation.bought else []

    def attributes(self, name: str) -> Dict[str, Dict[str, Any]]:
        """Return the peak power in kilowatt of every array that states one, by component, under the attribute's name."""
        arrays = [(array.component, array.power_in_watt) for array in self._installation.after]
        return {component: {name: power_in_watt / self.WATT_PER_KILOWATT} for component, power_in_watt in arrays if power_in_watt is not None}

    def subjects(self) -> Dict[str, str]:
        """Return the measure of every array the photovoltaic measure stands for, by component."""
        return {array.component: PvInstallation.MEASURE_ID for array in self._of_measure}

    def replaced_subjects(self) -> Dict[str, List[str]]:
        """Return, for every array of the measure, the array of the building it replaces, if any."""
        replaced: Dict[str, List[str]] = {}
        for array in self._of_measure:
            old = self._installation.replaced_by(array)
            replaced[array.component] = [] if old is None else [old.component]
        return replaced

    def devices(self) -> Dict[str, PvArrayDevice]:
        """Return the face record of every array present after the plan, keyed by its component name."""
        return {
            array.component: PvArrayDevice(face={name: value for name, value in array.record.items() if value is not None})
            for array in self._installation.after
        }
