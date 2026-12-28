"""The ISO 13790 5R1C network of the building: its conductances, node temperatures, losses and theoretical demand.

Part of the ``hisim.components.building`` package: the network arithmetic of ``Building`` lives here so
``building.py`` keeps the component (its ports, its step and its state). ``BuildingRcNetwork`` is a mixin the
``Building`` inherits; its methods read the conductances the building sets in ``build`` and its configuration.
Based on the RC_BuildingSimulator project @[rc_buildingsimulator-jayathissa] and EN ISO 13790 annex C (see the package
``__init__``).
"""

from typing import Any, NamedTuple, Optional, Tuple

from hisim.components.building.config import BuildingConfig
from hisim.components.building.model_parameters import BuildingModelParameters


class BuildingHeatLossesInWatt(NamedTuple):
    """The heat flows by which the building's heated zone loses heat to the outside in one step, each in W.

    The 5R1C model of ISO 13790 (annex C) loses heat through three conductances to the outside temperature, each
    against the node temperature the step's solve used, through the share of the gains its gain split gives to no
    node, and by the radiation of the envelope to the sky, as far as the zone supplies its heat. Open windows add a
    conductance from the indoor air, so airing and the base ventilation lose heat against the same air temperature. A
    conductance flow is negative in a step in which its node is colder than the outside: the zone gains through it. The
    loss to the sky is never negative. The loss of gains is negative only in a step without enough sun in which cold
    devices, such as a tank colder than the room, take more heat out of the room than residents and appliances give off.
    """

    #: H_ve,base (theta_air - theta_e): the base ventilation's loss from the indoor air node, in W.
    ventilation_in_watt: float
    #: H_ve,airing (theta_air - theta_e): the loss through open windows from the indoor air node, in W.
    airing_in_watt: float
    #: H_tr_w (theta_s - theta_e): the transmission loss through windows and doors from the surface node, in W.
    windows_and_doors_in_watt: float
    #: H_tr_em (theta_m - theta_e): the transmission loss through the opaque elements from the thermal mass, in W.
    opaque_in_watt: float
    #: s (0.5 Phi_int + Phi_windows + Phi_opaque) with s = H_tr_w / (h_ms A_t): the gains on the window surfaces, which
    #: reach no node, in W.
    gains_lost_through_windows_in_watt: float
    #: (1 - s) Phi_sky: the heat the envelope's radiation to the sky takes out of the zone's nodes, in W.
    sky_radiation_in_watt: float


class BuildingRcNetwork:
    """The 5R1C network arithmetic of the building, a mixin of :class:`hisim.components.building.building.Building`.

    The building provides the attributes declared below: its configuration and model parameters, the step length, and the
    conductances and the gain share it computes in ``build``.
    """

    buildingconfig: BuildingConfig
    model_parameters: BuildingModelParameters
    seconds_per_timestep: int
    share_of_gains_lost_through_windows: float
    sky_radiation_loss_of_heated_zone_in_watt: float
    thermal_conductance_by_ventilation_in_watt_per_kelvin: float
    heat_transfer_coeff_indoor_air_and_internal_surface_in_watt_per_kelvin: float
    transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin: float
    internal_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin: float
    external_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin: float

    # =====================================================================================================================================
    # Calculation of the heat transfer coefficients or thermal conductances.
    # (**/*** Check header)

    def _transmission_heat_transfer_coeffs_in_watt_per_kelvin(
        self, ventilation_conductance_in_watt_per_kelvin: float
    ) -> Tuple[float, float, float]:
        """Return H_tr_1, H_tr_2 and H_tr_3 (ISO 13790 C.6 to C.8) for one ventilation conductance, in W/K."""
        transmission_heat_transfer_coeff_1_in_watt_per_kelvin = 1.0 / (
            1.0 / ventilation_conductance_in_watt_per_kelvin
            + 1.0 / self.heat_transfer_coeff_indoor_air_and_internal_surface_in_watt_per_kelvin
        )
        transmission_heat_transfer_coeff_2_in_watt_per_kelvin = (
            transmission_heat_transfer_coeff_1_in_watt_per_kelvin
            + self.transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin
        )
        transmission_heat_transfer_coeff_3_in_watt_per_kelvin = 1.0 / (
            1.0 / transmission_heat_transfer_coeff_2_in_watt_per_kelvin
            + 1.0 / self.internal_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin
        )
        return (
            transmission_heat_transfer_coeff_1_in_watt_per_kelvin,
            transmission_heat_transfer_coeff_2_in_watt_per_kelvin,
            transmission_heat_transfer_coeff_3_in_watt_per_kelvin,
        )

    def get_thermal_conductance_between_exterior_and_windows_and_door_in_watt_per_kelvin(
        self,
    ):
        """Based on the RC_BuildingSimulator project @[rc_buildingsimulator-jayathissa] (** Check header)."""
        # Long from for H_tr_w: Conductance between exterior temperature and surface temperature
        # Objects: Doors, windows, curtain walls and windowed walls ISO 7.2.2.2 (here Window 1, Window 2 and Door 1)
        transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin = (
            self.model_parameters.heat_conductance_window_in_watt_per_kelvin
            + self.model_parameters.heat_conductance_door_in_watt_per_kelvin
        )

        return transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin

    def get_thermal_conductance_thermal_mass_and_internal_surface_in_watt_per_kelvin(
        self,
        heat_transfer_coeff_thermal_mass_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin: float,
    ) -> float:
        """Based on the RC_BuildingSimulator project @[rc_buildingsimulator-jayathissa] (** Check header)."""
        # Long from for H_tr_ms, this is the same as internal pasrt of transmission heat transfer coefficient for opaque elements
        internal_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin = float(
            self.model_parameters.effective_mass_area_in_m2
            * heat_transfer_coeff_thermal_mass_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin
        )

        return internal_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin

    def get_thermal_conductance_of_opaque_surfaces_in_watt_per_kelvin(
        self,
        internal_part_of_transmission_coeff_opaque_elements_in_watt_per_kelvin: float,
    ) -> Tuple[float, float]:
        """Based on the RC_BuildingSimulator project @[rc_buildingsimulator-jayathissa] (** Check header)."""
        # Long from for H_tr_op: H_tr_op = 1/ (1/H_tr_ms + 1/H_tr_em) with
        # H_tr_ms: Conductance of opaque surfaces to interior [W/K] and H_tr_em: Conductance of opaque surfaces to exterior [W/K]
        # here opaque surfaces are Roof 1, Roof 2, Wall 1, Wall 2, Wall 3, Floor 1, Floor 2
        # here modification for scalability: instead of reading H_Transmission from buildingdata it will be calculated manually using
        # input values U_Actual, A_Calc and b_Transmission also given by TABULA buildingdata

        transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin = (
            self.model_parameters.heat_conductance_facade_in_watt_per_kelvin
            + self.model_parameters.heat_conductance_roof_in_watt_per_kelvin
            + self.model_parameters.heat_conductance_floor_in_watt_per_kelvin
        )

        # Neither conductance is 0 and the first is below the second: the model parameters refuse every other building.
        external_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin = 1 / (
            (1 / transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin)
            - (1 / internal_part_of_transmission_coeff_opaque_elements_in_watt_per_kelvin)
        )

        return (
            transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin,
            external_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin,
        )

    def get_thermal_conductance_indoor_air_and_internal_surface_in_watt_per_kelvin(
        self,
        heat_transfer_coeff_indoor_air_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin: float,
    ) -> float:
        """Based on the RC_BuildingSimulator project @[rc_buildingsimulator-jayathissa] (** Check header)."""
        # Long from for H_tr_is: Conductance between air temperature and surface temperature
        heat_transfer_coeff_indoor_air_and_internal_surface_in_watt_per_kelvin = float(
            self.model_parameters.total_internal_surface_area_in_m2
            * heat_transfer_coeff_indoor_air_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin
        )

        return heat_transfer_coeff_indoor_air_and_internal_surface_in_watt_per_kelvin

    def get_conductances(
        self,
    ) -> Tuple[float, float, float, float, float, float]:
        """Get the thermal conductances based on the norm EN ISO 13970.

        :key
        """
        # labeled as H_w in the paper [2] (*** Check header), before h_tr_w
        transmission_coeff_windows_and_door_in_watt_per_kelvin = (
            self.get_thermal_conductance_between_exterior_and_windows_and_door_in_watt_per_kelvin()
        )
        # labeled as H_tr_ms in paper [2] (*** Check header)
        internal_part_of_transmission_coeff_opaque_elements_in_watt_per_kelvin = self.get_thermal_conductance_thermal_mass_and_internal_surface_in_watt_per_kelvin(
            heat_transfer_coeff_thermal_mass_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin=(
                self.model_parameters.heat_transfer_coeff_thermal_mass_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin
            )
        )
        # external part of transmission heat transfer coeff opaque elements labeled as H_tr_em in paper [2] (*** Check header)
        (
            transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin,
            external_part_of_transmission_coeff_opaque_elements_in_watt_per_kelvin,
        ) = self.get_thermal_conductance_of_opaque_surfaces_in_watt_per_kelvin(
            internal_part_of_transmission_coeff_opaque_elements_in_watt_per_kelvin=internal_part_of_transmission_coeff_opaque_elements_in_watt_per_kelvin
        )
        # labeled as H_tr_is in paper [2] (** Check header)
        heat_transfer_coeff_indoor_air_and_internal_surface_in_watt_per_kelvin = self.get_thermal_conductance_indoor_air_and_internal_surface_in_watt_per_kelvin(
            heat_transfer_coeff_indoor_air_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin=(
                self.model_parameters.heat_transfer_coeff_indoor_air_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin
            )
        )
        thermal_conductance_by_ventilation_in_watt_per_kelvin = (
            self.model_parameters.heat_conductance_ventilation_in_watt_per_kelvin
        )

        return (
            transmission_coeff_windows_and_door_in_watt_per_kelvin,
            internal_part_of_transmission_coeff_opaque_elements_in_watt_per_kelvin,
            transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin,
            external_part_of_transmission_coeff_opaque_elements_in_watt_per_kelvin,
            heat_transfer_coeff_indoor_air_and_internal_surface_in_watt_per_kelvin,
            thermal_conductance_by_ventilation_in_watt_per_kelvin,
        )

    def get_building_params(
        self,
    ) -> Tuple[
        float,
        float,
        float,
        float,
        float,
        float,
        float,
        float,
        float,
        float,
    ]:
        """Get the building params from the model parameters."""
        floor_area_in_m2 = self.model_parameters.floor_area_in_m2
        facade_area_in_m2 = self.model_parameters.facade_area_in_m2
        roof_area_in_m2 = self.model_parameters.roof_area_in_m2
        window_area_in_m2 = self.model_parameters.window_area_in_m2
        door_area_in_m2 = self.model_parameters.door_area_in_m2
        floor_u_value_in_watt_per_m2_per_kelvin = self.model_parameters.floor_u_value_in_watt_per_m2_per_kelvin
        facade_u_value_in_watt_per_m2_per_kelvin = self.model_parameters.facade_u_value_in_watt_per_m2_per_kelvin
        roof_u_value_in_watt_per_m2_per_kelvin = self.model_parameters.roof_u_value_in_watt_per_m2_per_kelvin
        window_u_value_in_watt_per_m2_per_kelvin = self.model_parameters.window_u_value_in_watt_per_m2_per_kelvin
        door_u_value_in_watt_per_m2_per_kelvin = self.model_parameters.door_u_value_in_watt_per_m2_per_kelvin

        return (
            floor_area_in_m2,
            floor_u_value_in_watt_per_m2_per_kelvin,
            facade_area_in_m2,
            facade_u_value_in_watt_per_m2_per_kelvin,
            roof_area_in_m2,
            roof_u_value_in_watt_per_m2_per_kelvin,
            window_area_in_m2,
            window_u_value_in_watt_per_m2_per_kelvin,
            door_area_in_m2,
            door_u_value_in_watt_per_m2_per_kelvin,
        )

    # =====================================================================================================================================
    # Calculation of the heat flows from internal and solar heat sources.
    # (**/*** Check header)

    def net_solar_heat_gains_in_watt(self, through_windows_in_watt: float, through_opaque_elements_in_watt: float) -> float:
        """Return the building's net solar heat gains Phi_sol (ISO 13790 Eq. 42, the sum of Eq. 44 over the elements), in W.

        They are the solar gains through the windows and through the walls and the roof less the heat the envelope radiates
        to the sky, which is one number for the whole run. For example, 500 W through the windows and 80 W through the walls
        and the roof of a house that radiates 120 W give 460 W; at night they are -120 W.

        Args:
            through_windows_in_watt: The solar gains through the windows in this step.
            through_opaque_elements_in_watt: The solar gains through the walls and the roof in this step.
        """
        return through_windows_in_watt + through_opaque_elements_in_watt - self.model_parameters.sky_radiation_loss_in_watt

    def calc_internal_heat_flows_from_internal_gains_and_solar_gains(
        self,
        # this is labeled as Phi_int in paper [1] (** Check header)
        internal_heat_gains_in_watt,
        # this is labeled as Phi_sol in paper [1] (** Check header)
        solar_heat_gains_in_watt,
    ):
        """Calculate the heat flow from the solar gains, heating/cooling system, and internal gains into the building.

        The input of the building is split into the air node, surface node, and thermal mass node based on
        on the following equations

        #C.1 - C.3 in [C.3 ISO 13790]

        Note that this equation has diverged slightly from the standard
        as the heating/cooling node can enter any node depending on the
        emission system selected
        Based on the RC_BuildingSimulator project @[rc_buildingsimulator-jayathissa] (** Check header)
        """

        # Calculates the heat flows to various points of the building based on the breakdown in section C.2, formulas C.1-C.3

        # Heat flow to the air node in W, before labeled Phi_ia
        heat_flux_indoor_air_in_watt = 0.5 * internal_heat_gains_in_watt

        # Heat flow to the surface node in W, before labeled Phi_st. The share s = H_tr_w / (h_ms A_t) reaches no node:
        # that of the gains is lost (GainsLostThroughWindowsInWatt), and that of the radiation to the sky, which the
        # net solar gains contain, is not taken from the zone (SkyRadiationLossInWatt leaves it out).
        heat_flux_internal_room_surface_in_watt = (
            1
            - (
                self.model_parameters.effective_mass_area_in_m2
                / self.model_parameters.total_internal_surface_area_in_m2
            )
            - self.share_of_gains_lost_through_windows
        ) * (0.5 * internal_heat_gains_in_watt + solar_heat_gains_in_watt)

        # Heat flow to the thermal mass node in W, before labeled Phi_m
        heat_flux_thermal_mass_in_watt = (
            self.model_parameters.effective_mass_area_in_m2
            / self.model_parameters.total_internal_surface_area_in_m2
        ) * (0.5 * internal_heat_gains_in_watt + solar_heat_gains_in_watt)

        return (
            heat_flux_indoor_air_in_watt,
            heat_flux_internal_room_surface_in_watt,
            heat_flux_thermal_mass_in_watt,
        )

    # =====================================================================================================================================
    # Determination of different temperatures T_air, T_s, T_m,t and T_m and global heat transfer Phi_m_tot which are used in crank-nicolson method.
    # (**/*** Check header)

    def calc_next_thermal_mass_temperature_in_celsius(
        self,
        previous_thermal_mass_temperature_in_celsius: float,
        equivalent_heat_flux_in_watt: float,
        ventilation_conductance_in_watt_per_kelvin: float,
    ) -> float:
        """Primary Equation, calculates the temperature of the next time step: T_m,t.

        # (C.4) in [C.3 ISO 13790]
        Based on the RC_BuildingSimulator project @[rc_buildingsimulator-jayathissa] (** Check header)
        """
        transmission_heat_transfer_coeff_3_in_watt_per_kelvin = self._transmission_heat_transfer_coeffs_in_watt_per_kelvin(
            ventilation_conductance_in_watt_per_kelvin
        )[2]
        next_thermal_mass_temperature_in_celsius = float(
            (
                previous_thermal_mass_temperature_in_celsius
                * (
                    (
                        self.model_parameters.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin
                        / self.seconds_per_timestep
                    )
                    - 0.5
                    * (
                        transmission_heat_transfer_coeff_3_in_watt_per_kelvin
                        + self.external_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin
                    )
                )
            )
            + equivalent_heat_flux_in_watt
        ) / float(
            (
                self.model_parameters.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin
                / self.seconds_per_timestep
            )
            + 0.5
            * (
                transmission_heat_transfer_coeff_3_in_watt_per_kelvin
                + self.external_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin
            )
        )

        return next_thermal_mass_temperature_in_celsius

    def calc_total_thermal_mass_heat_flux_in_watt(
        self,
        temperature_outside_in_celsius: float,
        thermal_power_delivered_in_watt: float,
        heat_flux_thermal_mass_in_watt: float,
        heat_flux_internal_room_surface_in_watt: float,
        heat_flux_indoor_air_in_watt: float,
        ventilation_conductance_in_watt_per_kelvin: float,
    ) -> float:
        """Calculate a global heat transfer: Phi_m_tot.

        This is a definition used to simplify equation calc_t_m_next so it's not so long to write out
        # (C.5) in [C.3 ISO 13790]
        # h_ve = h_ve_adj and t_supply = t_out [9.3.2 ISO 13790]
        Based on the RC_BuildingSimulator project @[rc_buildingsimulator-jayathissa] (** Check header)
        """
        # ASSUMPTION: Supply air comes straight from the outside air
        # here Phi_HC,nd is not heating or cooling demand but thermal power delivered
        t_supply = temperature_outside_in_celsius
        (
            transmission_heat_transfer_coeff_1_in_watt_per_kelvin,
            transmission_heat_transfer_coeff_2_in_watt_per_kelvin,
            transmission_heat_transfer_coeff_3_in_watt_per_kelvin,
        ) = self._transmission_heat_transfer_coeffs_in_watt_per_kelvin(ventilation_conductance_in_watt_per_kelvin)

        equivalent_heat_flux_in_watt = float(
            heat_flux_thermal_mass_in_watt
            + self.external_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin
            * temperature_outside_in_celsius
            + transmission_heat_transfer_coeff_3_in_watt_per_kelvin
            * (
                heat_flux_internal_room_surface_in_watt
                + self.transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin
                * temperature_outside_in_celsius
                + transmission_heat_transfer_coeff_1_in_watt_per_kelvin
                * (
                    (
                        (heat_flux_indoor_air_in_watt + thermal_power_delivered_in_watt)
                        / ventilation_conductance_in_watt_per_kelvin
                    )
                    + t_supply
                )
            )
            / transmission_heat_transfer_coeff_2_in_watt_per_kelvin
        )

        return equivalent_heat_flux_in_watt

    def calc_thermal_mass_averag_bulk_temperature_in_celsius_used_for_calculations(
        self,
        previous_thermal_mass_temperature_in_celsius: float,
        next_thermal_mass_temperature_in_celsius: float,
    ) -> float:
        """Temperature used for the calculations, average between newly calculated and previous bulk temperature: T_m.

        # (C.9) in [C.3 ISO 13790]
        Based on the RC_BuildingSimulator project @[rc_buildingsimulator-jayathissa] (** Check header)
        """
        return (previous_thermal_mass_temperature_in_celsius + next_thermal_mass_temperature_in_celsius) / 2

    def calc_temperature_of_internal_room_surfaces_in_celsius(
        self,
        temperature_outside_in_celsius: float,
        thermal_mass_temperature_in_celsius: float,
        thermal_power_delivered_in_watt: float,
        heat_flux_internal_room_surface_in_watt: float,
        heat_flux_indoor_air_in_watt: float,
        ventilation_conductance_in_watt_per_kelvin: float,
    ) -> float:
        """Calculate the temperature of the inside room surfaces: T_s.

        # (C.10) in [C.3 ISO 13790]
        # h_ve = h_ve_adj and t_supply = t_out [9.3.2 ISO 13790]
        Based on the RC_BuildingSimulator project @[rc_buildingsimulator-jayathissa] (** Check header)
        """
        # ASSUMPTION: Supply air comes straight from the outside air
        # here Phi_HC,nd is not heating or cooling demand but thermal power delivered
        t_supply = temperature_outside_in_celsius
        transmission_heat_transfer_coeff_1_in_watt_per_kelvin = self._transmission_heat_transfer_coeffs_in_watt_per_kelvin(
            ventilation_conductance_in_watt_per_kelvin
        )[0]

        return float(
            self.internal_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin
            * thermal_mass_temperature_in_celsius
            + heat_flux_internal_room_surface_in_watt
            + self.transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin * temperature_outside_in_celsius
            + transmission_heat_transfer_coeff_1_in_watt_per_kelvin
            * (
                t_supply
                + (heat_flux_indoor_air_in_watt + thermal_power_delivered_in_watt)
                / ventilation_conductance_in_watt_per_kelvin
            )
        ) / float(
            self.internal_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin
            + self.transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin
            + transmission_heat_transfer_coeff_1_in_watt_per_kelvin
        )

    def calc_temperature_of_the_inside_air_in_celsius(
        self,
        temperature_outside_in_celsius: float,
        temperature_internal_room_surfaces_in_celsius: float,
        thermal_power_delivered_in_watt: float,
        heat_flux_indoor_air_in_watt: float,
        ventilation_conductance_in_watt_per_kelvin: float,
    ) -> float:
        """Calculate the temperature of the air node: T_air.

        # (C.11) in [C.3 ISO 13790]
        # h_ve = h_ve_adj and t_supply = t_out [9.3.2 ISO 13790]
        Based on the RC_BuildingSimulator project @[rc_buildingsimulator-jayathissa] (** Check header)
        """
        # ASSUMPTION: Supply air comes straight from the outside air
        # here Phi_HC,nd is not heating or cooling demand but thermal power delivered
        t_supply = temperature_outside_in_celsius

        return (
            self.heat_transfer_coeff_indoor_air_and_internal_surface_in_watt_per_kelvin
            * temperature_internal_room_surfaces_in_celsius
            + ventilation_conductance_in_watt_per_kelvin * t_supply
            + thermal_power_delivered_in_watt
            + heat_flux_indoor_air_in_watt
        ) / (
            self.heat_transfer_coeff_indoor_air_and_internal_surface_in_watt_per_kelvin
            + ventilation_conductance_in_watt_per_kelvin
        )

    def calc_crank_nicolson(
        self,
        internal_heat_gains_in_watt: float,
        solar_heat_gains_in_watt: float,
        outside_temperature_in_celsius: float,
        thermal_mass_temperature_prev_in_celsius: float,
        thermal_power_delivered_in_watt: float,
        ventilation_conductance_in_watt_per_kelvin: float,
    ) -> Tuple[float, float, float, float, float, float, float, float]:  # , float]:
        """Determine node temperatures and computes derivation to determine the new node temperatures.

        Used in: has_demand(), solve_energy(), calc_energy_demand()
        # section C.3 in [C.3 ISO 13790]
        Based on the RC_BuildingSimulator project @[rc_buildingsimulator-jayathissa] (** Check header)
        Alternatively, described in paper [2].
        """

        # Updates internal flows from internal and solar gains
        (
            heat_flux_to_indoor_air_in_watt,
            heat_flux_to_internal_room_surface_in_watt,
            heat_flux_to_thermal_mass_in_watt,
            # heat_loss_in_watt,
        ) = self.calc_internal_heat_flows_from_internal_gains_and_solar_gains(
            internal_heat_gains_in_watt,
            solar_heat_gains_in_watt,
        )

        # Updates total flow, this was denoted phi_m_tot before
        total_thermal_mass_heat_flux_in_watt = self.calc_total_thermal_mass_heat_flux_in_watt(
            outside_temperature_in_celsius,
            thermal_power_delivered_in_watt,
            heat_flux_indoor_air_in_watt=heat_flux_to_indoor_air_in_watt,
            heat_flux_internal_room_surface_in_watt=heat_flux_to_internal_room_surface_in_watt,
            heat_flux_thermal_mass_in_watt=heat_flux_to_thermal_mass_in_watt,
            ventilation_conductance_in_watt_per_kelvin=ventilation_conductance_in_watt_per_kelvin,
        )

        # calculates the new bulk temperature POINT from the old one # CHECKED Requires t_m_prev
        next_thermal_mass_temperature_in_celsius = self.calc_next_thermal_mass_temperature_in_celsius(
            thermal_mass_temperature_prev_in_celsius,
            equivalent_heat_flux_in_watt=total_thermal_mass_heat_flux_in_watt,
            ventilation_conductance_in_watt_per_kelvin=ventilation_conductance_in_watt_per_kelvin,
        )

        # calculates the AVERAGE bulk temperature used for the remaining
        thermal_mass_average_bulk_temperature_in_celsius = (
            self.calc_thermal_mass_averag_bulk_temperature_in_celsius_used_for_calculations(
                previous_thermal_mass_temperature_in_celsius=thermal_mass_temperature_prev_in_celsius,
                next_thermal_mass_temperature_in_celsius=next_thermal_mass_temperature_in_celsius,
            )
        )

        # keep these calculations if later you are interested in the indoor surface or air temperature
        # Updates internal surface temperature (t_s)
        internal_room_surface_temperature_in_celsius = self.calc_temperature_of_internal_room_surfaces_in_celsius(
            outside_temperature_in_celsius,
            thermal_mass_average_bulk_temperature_in_celsius,
            thermal_power_delivered_in_watt,
            heat_flux_indoor_air_in_watt=heat_flux_to_indoor_air_in_watt,
            heat_flux_internal_room_surface_in_watt=heat_flux_to_internal_room_surface_in_watt,
            ventilation_conductance_in_watt_per_kelvin=ventilation_conductance_in_watt_per_kelvin,
        )

        # Updates indoor air temperature (t_air)
        indoor_air_temperature_in_celsius = self.calc_temperature_of_the_inside_air_in_celsius(
            outside_temperature_in_celsius,
            internal_room_surface_temperature_in_celsius,
            thermal_power_delivered_in_watt,
            heat_flux_indoor_air_in_watt=heat_flux_to_indoor_air_in_watt,
            ventilation_conductance_in_watt_per_kelvin=ventilation_conductance_in_watt_per_kelvin,
        )

        return (
            thermal_mass_average_bulk_temperature_in_celsius,
            # heat_loss_in_watt,
            internal_room_surface_temperature_in_celsius,
            indoor_air_temperature_in_celsius,
            heat_flux_to_thermal_mass_in_watt,
            heat_flux_to_internal_room_surface_in_watt,
            next_thermal_mass_temperature_in_celsius,
            heat_flux_to_indoor_air_in_watt,
            total_thermal_mass_heat_flux_in_watt,
        )

    def indoor_air_response_in_kelvin_per_watt(self, ventilation_conductance_in_watt_per_kelvin: float) -> float:
        """Return how far one watt given to the indoor air node warms the indoor air of the same step, in K/W.

        The step's temperatures are linear in the heat delivered to the air node, so the response is the derivative of
        :meth:`calc_crank_nicolson`'s indoor air temperature, and a watt taken from the room cools it by the same amount.
        For example, with a response of 0.0008 K/W a unit that takes 2000 W from the room ends the step 1.6 K cooler than
        the room would be without it. It is larger with shut than with open windows and, because the thermal mass has
        more time to follow, in a long step than in a short one.

        Args:
            ventilation_conductance_in_watt_per_kelvin: The conductance of the step's ventilation, open windows included,
                in W/K.

        Returns:
            The response, in K/W, above 0.
        """
        coefficient_1, coefficient_2, coefficient_3 = self._transmission_heat_transfer_coeffs_in_watt_per_kelvin(
            ventilation_conductance_in_watt_per_kelvin
        )
        opaque_inside = self.internal_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin
        opaque_outside = self.external_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin
        air_to_surface = self.heat_transfer_coeff_indoor_air_and_internal_surface_in_watt_per_kelvin
        stored_in_watt_per_kelvin = (
            self.model_parameters.thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin / self.seconds_per_timestep
        )
        # each line is the derivative of one node equation: the mean temperature of the thermal mass, the surface, the air
        share_reaching_the_mass = coefficient_3 * coefficient_1 / (ventilation_conductance_in_watt_per_kelvin * coefficient_2)
        mass_in_kelvin_per_watt = 0.5 * share_reaching_the_mass / (stored_in_watt_per_kelvin + 0.5 * (coefficient_3 + opaque_outside))
        surface_in_kelvin_per_watt = (
            opaque_inside * mass_in_kelvin_per_watt + coefficient_1 / ventilation_conductance_in_watt_per_kelvin
        ) / (opaque_inside + coefficient_2)
        return (air_to_surface * surface_in_kelvin_per_watt + 1.0) / (air_to_surface + ventilation_conductance_in_watt_per_kelvin)

    def heat_losses_to_outside_in_watt(
        self,
        *,
        indoor_air_temperature_in_celsius: float,
        internal_surface_temperature_in_celsius: float,
        thermal_mass_temperature_in_celsius: float,
        outside_temperature_in_celsius: float,
        internal_heat_gains_in_watt: float,
        solar_heat_gains_in_watt: float,
        airing_conductance_in_watt_per_kelvin: float,
    ) -> BuildingHeatLossesInWatt:
        """Return the six heat flows by which the heated zone loses heat to the outside over one step, in W.

        The 5R1C model of ISO 13790 (annex C) connects its three nodes to the outside through three conductances: the
        ventilation from the indoor air (the supply air is outside air), H_tr_w through windows and doors from the
        internal surface, and the external part of the opaque elements H_tr_em from the thermal mass. Its gain split
        (C.2, C.3) puts the share s = H_tr_w / (h_ms A_t) of 0.5 Phi_int + Phi_sol on no node, where
        Phi_sol = Phi_windows + Phi_opaque - Phi_sky. The share of the gains is heat that enters the zone and leaves
        through the windows: a loss. The share of the radiation to the sky never was in the zone, so the zone loses only
        (1 - s) Phi_sky to the sky. Open windows add their own conductance from the indoor air to the outside. Over a
        step solved with these node temperatures, the heating, the internal gains and the sun through windows, walls and
        roof equal the six losses plus C_m times the mass's temperature change per second. For example, with the indoor
        air at 20 °C and 0 °C outside, the ventilation loses H_ve * 20 K; at night with 275 W of internal gains, s = 0.8 %
        and Phi_sky = 192 W, the zone loses 1.1 W of its gains through the windows and 190.5 W to the sky.

        Args:
            indoor_air_temperature_in_celsius: The indoor air temperature of the step's solve, in °C.
            internal_surface_temperature_in_celsius: The internal surface temperature of the step's solve, in °C.
            thermal_mass_temperature_in_celsius: The step's mean thermal mass temperature, (theta_m,t-1 + theta_m,t)
                / 2, the one the step's surface and air equations use, in °C.
            outside_temperature_in_celsius: The outside temperature, in °C.
            internal_heat_gains_in_watt: The internal heat gains of residents and devices, in W.
            solar_heat_gains_in_watt: The net solar heat gains (:meth:`net_solar_heat_gains_in_watt`), in W.
            airing_conductance_in_watt_per_kelvin: The conductance open windows added to the building's base ventilation
                in the step's solve, in W/K; 0 with shut windows.

        Returns:
            The six losses, each in W, with the signs :class:`BuildingHeatLossesInWatt` states.
        """
        indoor_air_minus_outside_in_kelvin = indoor_air_temperature_in_celsius - outside_temperature_in_celsius
        # positional, in the order of the fields: this runs in every pass, and keyword arguments cost more
        return BuildingHeatLossesInWatt(
            self.thermal_conductance_by_ventilation_in_watt_per_kelvin * indoor_air_minus_outside_in_kelvin,
            airing_conductance_in_watt_per_kelvin * indoor_air_minus_outside_in_kelvin,
            self.transmission_heat_transfer_coeff_windows_and_door_in_watt_per_kelvin
            * (internal_surface_temperature_in_celsius - outside_temperature_in_celsius),
            self.external_part_of_transmission_heat_transfer_coeff_opaque_elements_in_watt_per_kelvin
            * (thermal_mass_temperature_in_celsius - outside_temperature_in_celsius),
            # the gains alone: the net solar gains plus the heat radiated to the sky that they are reduced by
            self.share_of_gains_lost_through_windows
            * (0.5 * internal_heat_gains_in_watt + solar_heat_gains_in_watt + self.model_parameters.sky_radiation_loss_in_watt),
            self.sky_radiation_loss_of_heated_zone_in_watt,
        )

    # =====================================================================================================================================
    # Calculate theroretical thermal building demand according to ISO 13790 C.4

    def calc_theoretical_thermal_building_demand_for_building(
        self,
        *,
        is_heating_season: bool,
        set_heating_temperature_in_celsius: float,
        set_cooling_temperature_in_celsius: float,
        previous_thermal_mass_temperature_in_celsius: float,
        outside_temperature_in_celsius: float,
        next_thermal_mass_temperature_in_celsius: float,
        heat_flux_internal_room_surface_in_watt: float,
        heat_flux_indoor_air_in_watt: float,
        ventilation_conductance_in_watt_per_kelvin: float,
    ) -> float:
        """Return the thermal power that holds the room at its set temperature in this step, in W (ISO 13790 C.4).

        Step one computes the air temperature with no power delivered (C.4.2). By default, the heating season decides
        which set temperature applies: in the heating season the room is heated to the heating set temperature and never
        cooled; outside the heating season it is cooled to the cooling set temperature and never heated. A building
        configured with ``both_set_points_every_step`` holds both set temperatures on every day instead
        (:meth:`set_temperature_held_in_celsius`), as ISO 13790 C.4 and ANSI/ASHRAE Standard 140 prescribe. When the
        free room misses the active set temperature, step two interpolates the power that reaches it (C.13): positive
        heating, negative cooling. Otherwise the demand is 0 W. For example, with 20 °C heating and 25 °C cooling by
        default, a free room at 26 °C asks for nothing in the heating season and for cooling outside it, and a free room
        at 18 °C asks for heating in the heating season and for nothing outside it.

        Why the season decides by default and not the two set temperatures alone (owner decision of 2026-12-05): with
        only the set temperatures, a heating set temperature at or above the cooling one leaves a free room both too
        cold and too warm, and the building asks for cooling in one pass and heating in the next without converging
        (renovisorissues #126: 28 °C heating against 25 °C cooling, or the energy manager's PV-surplus raise of a
        23.3 °C house past 25 °C). With one band per day there is one set temperature per step, so the two may overlap:
        people may want it warmer in winter than they cool to in summer.

        Args:
            is_heating_season: Whether this day belongs to the heating season, the heating curve's ``HeatingSeason``.
            set_heating_temperature_in_celsius: The thermostat's effective heating set temperature of this step, in °C.
            set_cooling_temperature_in_celsius: The thermostat's effective cooling set temperature of this step, in °C.
            previous_thermal_mass_temperature_in_celsius: The thermal mass temperature at the start of the step, in °C.
            outside_temperature_in_celsius: The outside air temperature, in °C.
            next_thermal_mass_temperature_in_celsius: The thermal mass temperature at the end of the step, in °C.
            heat_flux_internal_room_surface_in_watt: The internal and solar gains reaching the room surfaces, in W.
            heat_flux_indoor_air_in_watt: The internal and solar gains reaching the indoor air, in W.
            ventilation_conductance_in_watt_per_kelvin: The step's conductance from the indoor air to the outside, base
                ventilation and airing together, in W/K.

        Returns:
            The theoretical thermal demand, in W: positive for heating, negative for cooling, 0 when neither is needed.
        """
        # step1, calculate air temperature when thermal power delivered is zero
        indoor_air_temperature_zero_in_celsius = self.calc_indoor_air_temperature_zero_step_one(
            previous_thermal_mass_temperature_in_celsius=previous_thermal_mass_temperature_in_celsius,
            outside_temperature_in_celsius=outside_temperature_in_celsius,
            next_thermal_mass_temperature_in_celsius=next_thermal_mass_temperature_in_celsius,
            heat_flux_indoor_air_in_watt=heat_flux_indoor_air_in_watt,
            heat_flux_internal_room_surface_in_watt=heat_flux_internal_room_surface_in_watt,
            ventilation_conductance_in_watt_per_kelvin=ventilation_conductance_in_watt_per_kelvin,
        )

        # The set temperature the free room misses in this step, if any.
        indoor_air_temperature_set_in_celsius = self.set_temperature_held_in_celsius(
            free_indoor_air_temperature_in_celsius=indoor_air_temperature_zero_in_celsius,
            set_heating_temperature_in_celsius=set_heating_temperature_in_celsius,
            set_cooling_temperature_in_celsius=set_cooling_temperature_in_celsius,
            is_heating_season=is_heating_season,
            both_set_points_every_step=self.buildingconfig.both_set_points_every_step,
        )
        if indoor_air_temperature_set_in_celsius is None:
            return 0.0

        # step2, heating or cooling is needed, calculate air temperature when thermal power delivered is 10 W/m2
        (
            indoor_air_temperature_ten_in_celsius,
            ten_thermal_power_delivered_in_watt,
        ) = self.calc_indoor_air_temperature_ten_step_two(
            previous_thermal_mass_temperature_in_celsius=previous_thermal_mass_temperature_in_celsius,
            outside_temperature_in_celsius=outside_temperature_in_celsius,
            next_thermal_mass_temperature_in_celsius=next_thermal_mass_temperature_in_celsius,
            heat_flux_indoor_air_in_watt=heat_flux_indoor_air_in_watt,
            heat_flux_internal_room_surface_in_watt=heat_flux_internal_room_surface_in_watt,
            ventilation_conductance_in_watt_per_kelvin=ventilation_conductance_in_watt_per_kelvin,
        )
        return float(
            self.calc_theoretical_thermal_building_demand_when_heating_or_cooling_needed_step_two(
                ten_thermal_power_delivered_in_watt=ten_thermal_power_delivered_in_watt,
                indoor_air_temperature_zero_in_celsius=indoor_air_temperature_zero_in_celsius,
                indoor_air_temperature_ten_in_celsius=indoor_air_temperature_ten_in_celsius,
                indoor_air_temperature_set_in_celsius=indoor_air_temperature_set_in_celsius,
            )
        )

    @staticmethod
    def set_temperature_held_in_celsius(
        *,
        free_indoor_air_temperature_in_celsius: float,
        set_heating_temperature_in_celsius: float,
        set_cooling_temperature_in_celsius: float,
        is_heating_season: bool,
        both_set_points_every_step: bool,
    ) -> Optional[float]:
        """Return the set temperature the room is brought to in this step, or ``None`` when it needs neither heating nor cooling.

        By default the heating season decides: on a day of it the room is heated up to the heating set temperature and
        never cooled, on a day outside it cooled down to the cooling set temperature and never heated. With
        ``both_set_points_every_step`` both hold on every day, as in ISO 13790 C.4 and ANSI/ASHRAE Standard 140: the
        room is heated below the heating set temperature and cooled above the cooling one. For example, with 20 °C
        heating and 27 °C cooling, a free room at 35 °C on a day of the heating season is left alone by default and
        cooled to 27 °C with both set points; a free room at 17 °C outside the heating season is left alone by default
        and heated to 20 °C with both.

        Args:
            free_indoor_air_temperature_in_celsius: The indoor air temperature with no power delivered (C.4.2), in °C.
            set_heating_temperature_in_celsius: The effective heating set temperature of this step, in °C.
            set_cooling_temperature_in_celsius: The effective cooling set temperature of this step, in °C.
            is_heating_season: Whether this day belongs to the heating season.
            both_set_points_every_step: The building configuration's ``both_set_points_every_step``.

        Returns:
            The heating or the cooling set temperature, in °C, or ``None``.

        Raises:
            ValueError: With both set points, if the heating set temperature lies above the cooling one: a free room
                between them would be too cold and too warm at once (renovisorissues #126).
        """
        if both_set_points_every_step:
            if set_heating_temperature_in_celsius > set_cooling_temperature_in_celsius:
                raise ValueError(
                    f"With both_set_points_every_step the heating set temperature, {set_heating_temperature_in_celsius} °C, "
                    f"must not lie above the cooling set temperature, {set_cooling_temperature_in_celsius} °C."
                )
            if free_indoor_air_temperature_in_celsius < set_heating_temperature_in_celsius:
                return set_heating_temperature_in_celsius
            if free_indoor_air_temperature_in_celsius > set_cooling_temperature_in_celsius:
                return set_cooling_temperature_in_celsius
            return None
        if is_heating_season:
            return set_heating_temperature_in_celsius if free_indoor_air_temperature_in_celsius < set_heating_temperature_in_celsius else None
        return set_cooling_temperature_in_celsius if free_indoor_air_temperature_in_celsius > set_cooling_temperature_in_celsius else None

    def calc_indoor_air_temperature_zero_step_one(
        self,
        previous_thermal_mass_temperature_in_celsius: float,
        outside_temperature_in_celsius: float,
        next_thermal_mass_temperature_in_celsius: float,
        heat_flux_internal_room_surface_in_watt: float,
        heat_flux_indoor_air_in_watt: float,
        ventilation_conductance_in_watt_per_kelvin: float,
    ) -> Any:
        """Calculate indoor air temperature for zero thermal power delivered (Phi_HC_nd) according to ISO 13790 (C.4.2)."""

        # step1: check if heating or cooling is needed
        zero_thermal_power_delivered_in_watt = 0

        # calculate temperatures (C.9 - C.11)
        thermal_mass_average_bulk_temperature_in_celsius = (
            self.calc_thermal_mass_averag_bulk_temperature_in_celsius_used_for_calculations(
                previous_thermal_mass_temperature_in_celsius=previous_thermal_mass_temperature_in_celsius,
                next_thermal_mass_temperature_in_celsius=next_thermal_mass_temperature_in_celsius,
            )
        )

        internal_room_surface_temperature_in_celsius = self.calc_temperature_of_internal_room_surfaces_in_celsius(
            temperature_outside_in_celsius=outside_temperature_in_celsius,
            thermal_mass_temperature_in_celsius=thermal_mass_average_bulk_temperature_in_celsius,
            thermal_power_delivered_in_watt=zero_thermal_power_delivered_in_watt,
            heat_flux_indoor_air_in_watt=heat_flux_indoor_air_in_watt,
            heat_flux_internal_room_surface_in_watt=heat_flux_internal_room_surface_in_watt,
            ventilation_conductance_in_watt_per_kelvin=ventilation_conductance_in_watt_per_kelvin,
        )

        # indoor air temperature named zero
        indoor_air_temperature_zero_in_celsius = self.calc_temperature_of_the_inside_air_in_celsius(
            temperature_outside_in_celsius=outside_temperature_in_celsius,
            temperature_internal_room_surfaces_in_celsius=internal_room_surface_temperature_in_celsius,
            thermal_power_delivered_in_watt=zero_thermal_power_delivered_in_watt,
            heat_flux_indoor_air_in_watt=heat_flux_indoor_air_in_watt,
            ventilation_conductance_in_watt_per_kelvin=ventilation_conductance_in_watt_per_kelvin,
        )
        return indoor_air_temperature_zero_in_celsius

    def calc_indoor_air_temperature_ten_step_two(
        self,
        previous_thermal_mass_temperature_in_celsius: float,
        outside_temperature_in_celsius: float,
        next_thermal_mass_temperature_in_celsius: float,
        heat_flux_internal_room_surface_in_watt: float,
        heat_flux_indoor_air_in_watt: float,
        ventilation_conductance_in_watt_per_kelvin: float,
    ) -> Any:
        """Calculate indoor air temperature for thermal power delivered (Phi_HC_nd) of 10 W/m2 according to ISO 13790 (C.4.2)."""
        heating_power_in_watt_per_m2 = 10
        ten_thermal_power_delivered_in_watt = (
            heating_power_in_watt_per_m2 * self.model_parameters.scaled_conditioned_floor_area_in_m2
        )

        # calculate temperatures (C.9 - C.11)
        thermal_mass_average_bulk_temperature_in_celsius = (
            self.calc_thermal_mass_averag_bulk_temperature_in_celsius_used_for_calculations(
                previous_thermal_mass_temperature_in_celsius=previous_thermal_mass_temperature_in_celsius,
                next_thermal_mass_temperature_in_celsius=next_thermal_mass_temperature_in_celsius,
            )
        )

        internal_room_surface_temperature_in_celsius = self.calc_temperature_of_internal_room_surfaces_in_celsius(
            temperature_outside_in_celsius=outside_temperature_in_celsius,
            thermal_mass_temperature_in_celsius=thermal_mass_average_bulk_temperature_in_celsius,
            thermal_power_delivered_in_watt=ten_thermal_power_delivered_in_watt,
            heat_flux_indoor_air_in_watt=heat_flux_indoor_air_in_watt,
            heat_flux_internal_room_surface_in_watt=heat_flux_internal_room_surface_in_watt,
            ventilation_conductance_in_watt_per_kelvin=ventilation_conductance_in_watt_per_kelvin,
        )

        # indoor air temperature named zero
        indoor_air_temperature_ten_in_celsius = self.calc_temperature_of_the_inside_air_in_celsius(
            temperature_outside_in_celsius=outside_temperature_in_celsius,
            temperature_internal_room_surfaces_in_celsius=internal_room_surface_temperature_in_celsius,
            thermal_power_delivered_in_watt=ten_thermal_power_delivered_in_watt,
            heat_flux_indoor_air_in_watt=heat_flux_indoor_air_in_watt,
            ventilation_conductance_in_watt_per_kelvin=ventilation_conductance_in_watt_per_kelvin,
        )

        return (
            indoor_air_temperature_ten_in_celsius,
            ten_thermal_power_delivered_in_watt,
        )

    def calc_theoretical_thermal_building_demand_when_heating_or_cooling_needed_step_two(
        self,
        ten_thermal_power_delivered_in_watt: float,
        indoor_air_temperature_set_in_celsius: float,
        indoor_air_temperature_zero_in_celsius: float,
        indoor_air_temperature_ten_in_celsius: float,
    ) -> Any:
        """Calculate theoretical thermal building demand to attain a certain set temperature according to ISO 13790 (C.4.2, Eq. C.13)."""

        theoretical_thermal_building_demand_in_watt = (
            ten_thermal_power_delivered_in_watt
            * (indoor_air_temperature_set_in_celsius - indoor_air_temperature_zero_in_celsius)
            / (indoor_air_temperature_ten_in_celsius - indoor_air_temperature_zero_in_celsius)
        )

        return theoretical_thermal_building_demand_in_watt
