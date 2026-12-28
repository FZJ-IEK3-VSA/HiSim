"""How large a heat pump is that is not given a rated power: the building's heating load and a margin for defrosting.

An air/water machine loses heat to its frosted evaporator and to the reverse cycles that melt the ice, so one rated at
the bare heating load falls short of it at the design temperature. :class:`DefrostSizing` holds the margin and the
sizing law of ``MoreAdvancedHeatPumpHPLibConfig.set_thermal_output_power_in_watt`` that applies it.
"""

from typing import ClassVar, Optional

from hisim.components.more_advanced_heat_pump.carnot_cop import CarnotCopHeatPump, CarnotEfficiencyCop, HeatSourceType
from hisim.components.more_advanced_heat_pump.cycling import CompressorControl, PartLoadRating
from hisim.components.more_advanced_heat_pump.defrost import AirSourceDefrost
from hisim.components.more_advanced_heat_pump.seasonal_cop import ScopCalibration
from hisim.config import ConfigurationRefusedError, OwnFields, Size, SizingLaw, law


class DefrostSizing:
    """The margin for defrosting and the sizing law of the heat pump's rated power."""

    @classmethod
    def margin(
        cls,
        *,
        group_id: int,
        compressor_control: CompressorControl,
        heating_reference_temperature_in_celsius: float,
        flow_temperature_in_celsius: float,
        standardized_scop_en14825_w35: Optional[float],
        standardized_scop_en14825_w55: Optional[float],
    ) -> float:
        """Return by how much larger than the heating load a heat pump is rated to cover it while defrosting, dimensionless.

        An air/water machine (groups 1 and 4) gets the inverse of :meth:`AirSourceDefrost.integrated_capacity_factor`
        at its rating point: the design temperature and the flow temperature its rated power is stated at. For example,
        -7 °C and 52 °C give 1.0673, and -3 °C and 45 °C give 1.1039. A machine with stated SCOPs takes another share
        of its heat from the air, so its margin follows the COP it is calibrated to: at -3 °C and 45 °C SCOPs of 6.0
        and 4.5 give 1.1188. The calibration depends on neither the rated power nor the minimum output, so it is
        solved for a machine of 1 W before the power is known.

        The margin is 1 where no frost grows at the design temperature (from 5 °C on, and below about -38 °C, where the
        coil stays above the dew point), and always for brine/water and water/water machines, whose other values are
        not read. The simulated machine stops frosting at 5 °C all at once, and the margin steps with it: 35 °C water
        gives 1.24 just below 5 °C and 1 from there on. A house designed for 5 °C or more hardly has colder hours; in
        those the backup rod covers what the defrosts take.

        Args:
            group_id: The heat pump's device group, 1 to 6.
            compressor_control: How the compressor follows a load below its capacity, which the rating of a SCOP reads.
            heating_reference_temperature_in_celsius: Outside design temperature, in °C.
            flow_temperature_in_celsius: Condenser outlet temperature the machine is rated at, in °C.
            standardized_scop_en14825_w35: The stated W35 SCOP, or ``None``.
            standardized_scop_en14825_w55: The stated W55 SCOP, or ``None``.

        Returns:
            The margin, 1 or more.

        Raises:
            ValueError: If the group is not 1 to 6, or, for an air/water machine, if the temperatures are no design
                point, or if a stated SCOP is out of range or its COP cannot be calibrated to it
                (:meth:`ScopCalibration.of`).
        """
        if CarnotEfficiencyCop.source_type_of(group_id) is not HeatSourceType.AIR:
            return 1.0
        machine = CarnotCopHeatPump(
            group_id=group_id,
            rated_thermal_power_in_watt=1.0,
            rating_source_temperature_in_celsius=heating_reference_temperature_in_celsius,
            rating_outlet_temperature_in_celsius=flow_temperature_in_celsius,
        )
        calibration = ScopCalibration.of(
            heatpump=machine,
            scop_w35=standardized_scop_en14825_w35,
            scop_w55=standardized_scop_en14825_w55,
            part_load=PartLoadRating(compressor_control),
        )
        return 1.0 / AirSourceDefrost.integrated_capacity_factor(
            outdoor_temperature_in_celsius=heating_reference_temperature_in_celsius,
            flow_temperature_in_celsius=flow_temperature_in_celsius,
            cop_calibration_factor=calibration.factor(outlet_temperature_in_celsius=flow_temperature_in_celsius),
        )

    @classmethod
    def rated_power_in_watt(cls, *, heating_load_in_watt: float, own: OwnFields) -> float:
        """Return the rated thermal power of a machine: the heating load times its :meth:`margin`, in W.

        Args:
            heating_load_in_watt: The heating load of the building, in W.
            own: The fields of the machine's configuration.

        Raises:
            ConfigurationRefusedError: If the stated W55 SCOP exceeds the W35 one, naming the component.
        """
        try:
            margin = cls.margin(
                group_id=own.value_of("group_id"),
                compressor_control=CompressorControl(own.value_of("compressor_control")),
                heating_reference_temperature_in_celsius=float(own.value_of("heating_reference_temperature_in_celsius")),
                flow_temperature_in_celsius=float(own.value_of("flow_temperature_in_celsius")),
                standardized_scop_en14825_w35=own.value_of("standardized_scop_en14825_w35"),
                standardized_scop_en14825_w55=own.value_of("standardized_scop_en14825_w55"),
            )
        except ConfigurationRefusedError as error:
            raise ConfigurationRefusedError(f"{own.value_of('component_id').name}: {error}") from error
        return heating_load_in_watt * margin

    #: Sizing law of the rated thermal power: the building's heating load times :meth:`margin`, so the machine still
    #: covers the load while it defrosts.
    THERMAL_OUTPUT_POWER_LAW: ClassVar[SizingLaw] = law(
        lambda ctx, own: DefrostSizing.rated_power_in_watt(heating_load_in_watt=float(ctx.one("heating_load_in_watt")), own=own),
        reads=(Size.HEATING_LOAD_IN_WATT,),
        fields=(
            "group_id",
            "compressor_control",
            "heating_reference_temperature_in_celsius",
            "flow_temperature_in_celsius",
            "standardized_scop_en14825_w35",
            "standardized_scop_en14825_w55",
        ),
        description=(
            "building heating load times the defrost margin of an air/water machine at its rating point, with the COP its stated "
            "SCOPs give (1.0 for brine and water sources, from 5 °C on and below about -38 °C)"
        ),
    )

    #: The source the sized field names.
    SOURCE_NOTE: ClassVar[str] = (
        "the inverse of the delivered heat over whole frosting cycles (AirSourceDefrost.integrated_capacity_factor), in air of "
        f"{AirSourceDefrost.DESIGN_RELATIVE_HUMIDITY_IN_PERCENT:g} % humidity (EN 14511-2 A2) and "
        f"{AirSourceDefrost.STANDARD_ATMOSPHERIC_PRESSURE_IN_PASCAL:.0f} Pa (ISO 2533, sea level)"
    )
