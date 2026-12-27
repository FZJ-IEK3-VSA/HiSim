"""What the installation year of an existing heat pump says about it: its refrigerant, and so its highest supply temperature.

The request states when a heat pump was installed, never what it is filled with. Units of a period mostly share a
refrigerant, and the refrigerant sets how hot the compressor makes the water, so the translator writes the typical one of
that year into the energy system (:class:`~hisim.components.more_advanced_heat_pump.refrigerant.HeatPumpRefrigerant`).
"""

from typing import Optional

from hisim.components.more_advanced_heat_pump.refrigerant import HeatPumpRefrigerant
from hisim.renovisor import write_provenance
from hisim.renovisor.inventory import InventoryPaths
from hisim.renovisor.report import MappingReport
from hisim.renovisor.roles import RoleWriter, WriteRole
from hisim.renovisor.translate_editor import TranslateError


def write_refrigerant(
    stated: write_provenance.StatedLookup, writer: RoleWriter, report: MappingReport, installation_year: Optional[int]
) -> None:
    """Write the typical refrigerant of an existing heat pump's installation year and say so on the year's report line.

    Example: a heat pump of 2015 gets ``R410A``, whose compressor heats the supply to 55 °C at most. Without a year,
    which is also the case of a heat pump the package installs, nothing is written and the 75 °C default holds. The mapping
    report states the refrigerant as inferred from the year, because the request cannot state it.

    Args:
        stated: Looks up what the request states at a path.
        writer: Writes the value into the energy system.
        report: The mapping report, which holds the line of the installation year.
        installation_year: The year the renovated house carries for its heat pump, or ``None``.

    Raises:
        TranslateError: If the energy system has no heating import that takes the refrigerant.
    """
    if installation_year is None:
        return
    path = InventoryPaths.occurrence_option("heating_system", "installation_year")
    refrigerant = HeatPumpRefrigerant.for_installation_year(int(installation_year))
    limit_in_celsius = HeatPumpRefrigerant.default_maximal_space_heating_supply_temperature_in_celsius(refrigerant)
    target = writer.target_of(WriteRole.HEATING_REFRIGERANT)
    landed = writer.write(
        WriteRole.HEATING_REFRIGERANT,
        refrigerant.value,
        source=path,
        note=f"heat-pump refrigerant inferred from vintage {installation_year}",
        provenance=write_provenance.heat_pump_refrigerant(
            stated, path, int(installation_year), refrigerant.value, limit_in_celsius
        ),
    )
    if not landed:
        raise TranslateError(
            f"the energy system has no target {target} for the heat pump's refrigerant",
            "a heat pump comes with a heating import; give the generator's blueprint one",
        )
    report.append_note(
        path,
        f"it also infers refrigerant {refrigerant.value} ({target}), setting the compressor space-heating supply "
        f"limit to {limit_in_celsius:g} °C",
    )
