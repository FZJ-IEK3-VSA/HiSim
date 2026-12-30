"""The RenoVisor translation layer: one calculation request into one HiSim simulation.

RenoVisor is a renovation-advice product whose backend asks HiSim what a given renovation of a
given dwelling would do to its energy use, its emissions and its costs. This package is the
layer that turns its vocabulary into HiSim's. One request (schema version 2) is one home inventory
plus one package of catalogue measures, both in the RenoVisor contract's own form, and the
baseline is the same request with an empty package.

The pipeline, and the module that owns each step::

    request ──validate──▶ Request ──apply──▶ renovated house ──translate──▶ *.energy_system.yaml
                                                     │                              │
                                                     └──────▶ mapping_report.json   └──▶ run ──▶ result.json

*the vocabulary* -- :mod:`~hisim.renovisor.vocabulary` holds every closed string set a request
may carry, spelled as the measure catalogue spells it and named as HiSim would name it.

*the contract* (:mod:`hisim.renovisor.contract`) -- vendored copies of the measure catalogue,
the material database, the home inventory schema with its resolver and resolved document, the
request's wrapper schema, the worked mockup and the capability document's own shape, each pinned
to the revision it was taken from.

*the pure layers* -- :mod:`~hisim.renovisor.inventory` (every request path, and the inputs the
contract lacks), :mod:`~hisim.renovisor.request` (the two schemas, the contract triple, the
contract's cross-statement rules, the frozen catalogue table and every semantic check),
:mod:`~hisim.renovisor.apply` (one function per measure, which builds the house model from the
inventory's occurrences and applies the package to a deep copy of it), :mod:`~hisim.renovisor.envelope` (the insulation arithmetic),
:mod:`~hisim.renovisor.tabula` (which archetype a dwelling is simulated as),
:mod:`~hisim.renovisor.composer` (the starting energy system, put together from a site template and assemblies),
:mod:`~hisim.renovisor.translate` (the house written into it),
:mod:`~hisim.renovisor.emitters` (the emitters a package keeps or replaces, the heat pump's rating
at their design-day supply, and the result's flag of a generator that cannot reach it),
:mod:`~hisim.renovisor.report` (the account of every leaf) and
:mod:`~hisim.renovisor.whitelist` (the one list of what is accepted and not acted on). Nothing
here runs a simulation.

*the run* -- :mod:`~hisim.renovisor.simulation` (the release's own parameters) and
:mod:`~hisim.renovisor.run` (validate, translate, simulate, assemble), which
:mod:`hisim.renovisor.__main__` exposes as seven commands.

*the result* -- :mod:`~hisim.renovisor.result`, :mod:`~hisim.renovisor.kpis`,
:mod:`~hisim.renovisor.costs`, :mod:`~hisim.renovisor.layers` and
:mod:`~hisim.renovisor.provenance`: ``result.json``, every value carrying where it came from.

*the announcement* -- :mod:`~hisim.renovisor.capabilities` runs the whole probe set through the
pure layers and aggregates it into the document the backend serves per image;
:mod:`~hisim.renovisor.map` renders the same probe run as one committed HTML page, and
:mod:`~hisim.renovisor.verify` diffs every probe against its base, stage by stage (path
verification, tier 1).

*the refurbishment variants* -- :mod:`~hisim.renovisor.variants` writes, without simulating, what each
``retrofit_status`` means for every house a request can be placed in, as occurrences of the catalogue's
measures, mapped from TABULA's measure codes by ``tabula_measures.yaml``.

*the interface bundle* -- :mod:`hisim.renovisor.interface` holds the spec, schema and worked example of
each interface HiSim owns, shipped with every image and served by the backend per version.

The rule the whole package rests on: **fail loudly, except for what is written down.** An
invalid request is refused by name with every problem at once; a feature the translator has not
implemented is a note and the calculation runs, but only if
``hisim/renovisor/not_implemented_yet.yaml`` says so; anything else that cannot be mapped fails
the translator's own build rather than a user's request.
"""

#: The version of the translation layer itself, distinct from the contract revision
#: ``contract/PINNED.yaml`` records and from the HiSim version. It is echoed in the mapping
#: report and in the capability document so a result can be traced back to the rules that
#: produced it, and the backend gates artifact requirements on it. Meaning of the steps:
#: ``2.0.0`` the v2 request and outputs of the frontend spec; ``2.1.0`` every run writes the three
#: economics artifacts (``economic_inputs.json``, ``lifecycle_costs.json``,
#: ``cost_provenance.json``) also inside a container, because post-processing no longer strips
#: options there (shared todo H2); ``2.2.0`` the emitter spec's PR 2 (bead
#: hisim-renovisor-base-emitters-dwm9): the country's design temperature reaches the sizing, a
#: package without the emitter measure keeps the base case's emitters, a heat pump is rated at
#: max(T_dd, 52 °C), and ``result.json`` gains ``kpis.underheating`` and ``kpis.generator_reach``;
#: with the amendment of 2026-12-08, before 2.2.0 shipped, new emitters are rated and T_dd is derived
#: for the room's set temperature.
#: ``3.0.0`` the measure catalogue of contract ``12da9bb`` (route E, bead hisim-route-e-catalogue-90f4):
#: seven measures renamed with no alias (32 ids became 50: seven gone, 25 new), so a request naming
#: an old id is refused, eighteen measures added, and the envelope cost subjects named by the new ids (``windows``, ``external_doors``);
#: ``4.0.0`` the calculation request's schema version 2 (bead hisim-route-e-request-wrapper-16cb):
#: the request wraps the contract's home inventory and package, states the contract triple it is
#: written against, and a v1 body is refused (``schema_version.unsupported``); the mapping report
#: speaks the request's new paths and flags the inputs the contract lacks (``missing_from_contract``);
#: ``5.0.0`` the contract of ``7df3b02`` (2026-12-10): every measure is a key of the inventory and
#: five keys are required, no option has to be stated on the building, ``electric_vehicle`` is
#: ``vehicles`` (every car, an array of records) with no alias, so a request naming the old id is
#: refused, a cavity fill states its extent and no ``thickness_in_mm``, a combi boiler is no longer
#: refused beside a heat pump or district heating, and four inputs leave ``missing_from_contract``.
#: The backend reads no version and requires no artifact (owner decision of 2026-09-20); the step
#: is a changelog marker, nothing keys off it.
#: ``5.1.0`` the room heating set point is written on the house's room thermostat,
#: ``RoomThermostat.config.set_heating_temperature_in_celsius``, instead of the ``Building``
#: (bead hisim-component-physics-4g9.37); requests, result KPIs and their addresses are unchanged.
#: ``6.0.0`` the contract of ``a2dc2f4`` (2026-12-14): ``roof.faces`` replaces ``roof.pv_potential``,
#: a PV installation is one record per roof face (``faces``, every record stating its
#: ``power_in_watt``) and ``arrays`` and ``size_in_percent_of_roof_area`` are refused with no alias,
#: several faces are summed into one PV system oriented as the largest record that names a face, a
#: collector is one record per face whose area is its share of the face, access levels are
#: ``basic``/``advanced``/``expert`` and only ``basic`` options decide a measure's status, and an
#: integer written with a decimal point (``2.0``) is refused.
#: ``6.1.0`` the emitters' design point follows their generator (bead
#: hisim-renovisor-kept-emitter-design-point-f080, emitter spec D11 and D12): a heat pump's own
#: radiators and new radiators beside a heat pump are 55/45 °C instead of 70/55 °C, so its T_dd,
#: its rating point and its electricity fall, while radiators a package keeps stay at the design
#: point of the base case's generator, also when the package replaces a heat pump by a boiler;
#: the class every translated file states as ``emitter_design_supply_class`` follows the emitters'
#: origin, and the mapping report's rating and T_dd notes name the design point.
#: ``6.2.0`` a plan that installs the ``heat_distribution_system`` measure in a house no water circuit
#: heats after the package -- beside a planned ``electric_heating`` or ``electric_storage_heater``, or
#: alone in a house that states one -- is refused with ``heat_distribution.no_water_circuit`` (exit 2)
#: instead of ending at exit 3 (bead hisim-renovisor-translator-epc.32, owner decision D15 of 2026-12-14),
#: and the capability document announces every emitter value ``unsupported`` beside each planned such
#: generator; the building's emitters stated as ``{}`` beside ``electric_heating`` or
#: ``electric_storage_heater`` are ``not_implemented_yet`` instead of ``used``.
#: ``6.3.0`` the heat pump is rated at the emitters' design-day supply T_dd itself, dropping the 52 °C
#: floor (bead hisim-renovisor-drop-52c-rating-floor-3c7r, emitter spec §4.6): a floor-heated house rates
#: at 35 °C, the mapping report's T_dd line carries the heat pump's ``flow_temperature_in_celsius`` as its
#: target, and the run takes the stated W35/W55 output nearer the plan's rating flow temperature. The
#: economic register keeps the output nearer the rating flow temperature before any measure, so a kept
#: heat pump costs the same with and without the package. A T_dd outside the heat pump assemblies' 12 to
#: 90 °C ``flow_temperature_in_celsius`` range ends the translation with exit 3.
#: ``6.4.0`` low-temperature radiators are written as themselves instead of as floor heating, since the Irish cost
#: database has a row for them: beside a heat pump they are designed for 45/35 °C instead of floor heating's 35/28 °C, so the heat pump uses more
#: electricity, and the capability document announces them as ``used``. Insulation of the basement's walls counts the assumed area of those
#: walls, on the inside with the floor, in its cost and its embodied CO2, no longer the ground floor's area.
#: The price and the embodied CO2 of an insulation layer follow its installed thickness.
#: An insulation layer whose thickness the request leaves open is as thick as the country's grant needs, where that is more than the usual one.
#: A new door in Ireland whose U-value the request leaves open is as good as the country's grant needs: 1.4 instead of 1.8 W/(m2K) with two panes.
#: The economics count an insulation layer's own embodied CO2, as result.json does, instead of its cost class's.
#: Insulation above the rafters books no yearly upkeep where the covering on it, new or kept, books its own.
#: The mapping report gains ``writes``, one entry per value written into the energy-system file with the request paths it came
#: from and how, and ``fields[].value`` is the value as sent, or the default taken, no longer the written one.
#: ``7.0.0`` the translator starts from the base files composed of assemblies (``*.composed.energy_system.yaml``).
#: The cost subjects are the members' addresses (``heating-HeatPump``, ``pv-pv_system-PVSystem``), and the mapping
#: report's targets name the assemblies' parameters. A boiler replaced by another boiler is one cost subject in both stages.
#: A house without photovoltaics has no array instead of one of 0 W, and the array's ``location`` label is no longer written.
#: The cylinder is simulated after the buffer, no longer before it, in most houses.
#: ``result.json`` gains ``component_addresses``, the parts of every member's address.
#: ``7.1.0`` every face record of a PV installation is an array of its own, named by its face
#: (``pv-azimuth_180_tilt_30-PVSystem``), where several were one system of their summed power. A plan's records are compared
#: with the building's face by face: an equal record keeps the array, one with a larger share and more power extends it, any
#: other difference replaces it. Only what a plan buys is paid for, and the measure's ``cost`` block, in euro per kWp, prices it.
#: ``7.2.0`` the economics count the embodied CO2 of an ``external_foundation_insulation`` that states its material and its
#: thickness, planned or in the house, as that material's at that thickness, no longer as its cost class's figure per m2.
#: ``7.3.0`` the starting energy system is put together from a site template and assemblies instead of read from
#: ``energy_systems/``. No simulated value changes. ``base_file`` of the mapping report and of ``result.json`` names the site
#: template (``hydronic_buffer.site.yaml``), the line of the heat generator names the imported assembly as its target, the line
#: of a house without a solar thermal collector has the target ``imports.solar`` and a shorter note, and the command-line option
#: ``--base-files`` is gone.
#: ``7.4.0`` a solar thermal collector is simulated beside every heat generator, no longer only beside a gas boiler and an
#: air-source heat pump. With a battery, the energy manager also shifts the heat pump of a house with a collector into the photovoltaic
#: surplus, as it does without one, so such a house buys less electricity.
#: The mapping report names ``imports.solar`` as the target of a planned collector, as it does for a house without one.
#: ``7.5.0`` an air conditioner is simulated: it cools the house outside the heating season to the cooling set point, which
#: ``temperature_setpoints`` now sets too, and the house's windows stay shut. An evaporative cooler is priced and not
#: simulated, as before. The unit is priced by the capacity of its cooling point nearest 35 °C instead of its largest one, and
#: one that states no cooling point at the 2 kW it is simulated with. A cooling set point outside 16 to 35 °C and a cooling
#: point rated outside 15 to 55 °C outdoors are refused.
#: ``7.6.0`` the measure ``optimize_behaviour_for_self_consumption_of_pv`` is simulated in a house with a heat pump and
#: photovoltaics: a house without a battery gets an energy manager, which uses surplus solar power for the heat pump and, unless the heating control is one, is priced as
#: a device. In a house without a heat pump the measure stays ``not_implemented_yet``.
#: ``7.7.0`` an air conditioner that states no cooling point is sized for its house instead of always having 2 kW: the cooling
#: the house needs at its cooling set point on all but the three days with the highest load, rounded up to 2.0, 2.5, 3.5, 5.0
#: or 7.1 kW, above that to the next 0.5 kW. A planned unit is sized for the house after the package, one the house has for the
#: house before it. The simulation and the price use the same size.
#: ``7.8.0`` the occupants also open the windows in the heating season when it is too warm inside and cooler outside. In a
#: house with an air conditioner they keep them shut outside the heating season only.
#: ``7.9.0`` in a house without an air conditioner the occupants also open the windows when the cooling set point is 22 °C or
#: lower, the temperature they air down to; before, they never opened them there.
#: ``7.10.0`` an air conditioner is simulated with every stated cooling point, no longer only the one nearest 35 °C, and with a
#: minimum power, a ramp and minimum run and idle times. In the energy-system file it is the component
#: ``cooling-AirConditioner`` of the assembly ``cooling/air_conditioner``, whose parameters are ``cooling_points`` and
#: ``minimum_power_share`` instead of ``nominal_cooling_power_in_watt`` and ``rated_energy_efficiency_ratio``. The size of a
#: unit, its price and the cost subjects are unchanged. Because every cooling point is simulated, one whose efficiency converted
#: to 35 °C is below 1 is refused at any temperature, no longer only at the one nearest 35 °C.
#: ``7.11.0`` an air conditioner is more efficient at part load than at full power, by the ratio of a common split unit of its
#: size, and a cooling point rated at part load holds at its own power. Such a point of ``cooling_points`` has a ``power_share``.
#: ``7.12.0`` a planned measure that states only its ``condition``, with or without an ``installation_year`` or a battery's
#: ``state_of_health_in_percent``, is refused (``measure.option.missing`` at the measure's ``options``), and so is a planned
#: collector whose ``faces`` state nothing else: it can mean servicing the device, which HiSim does not calculate,
#: or buying a new one. ``facade_surface``, a repair itself, still may.
#: ``7.13.0`` in the heating season the occupants no longer air out the heat that the energy manager stored in the house: they
#: air down to the closing temperature, 22 °C unless stated, or to 1 K above the highest heating set temperature of the season,
#: whichever is higher. Before, that 1 K counted from the set temperature of the moment.
#: ``7.14.0`` a heating control that is an energy management system (``temperature_control_system``), planned or in place, is
#: simulated in a house with a heat pump and photovoltaics: it runs the heat pump on surplus solar power. Before, a planned one
#: only cost its price, and one in place only spared the purchase of another energy manager. The price of the measure is unchanged.
#: ``7.15.0`` a planned insulation measure the stated house contradicts is refused (``inventory.contradiction`` at
#: ``package.measures[i].id``), as one already performed is: a basement stated as ``none`` beside the insulation of its ceiling.
#: The fill of a cavity wall is refused beside ``cavity_wall_exists: false``, beside a ``wall_type`` without a cavity unless
#: ``cavity_wall_exists`` is true, and beside a cavity width of 0. Where the request does not state the attic, the basement, the
#: shape of the roof, the kind of ground floor or the cavity wall, or states null, HiSim assumes what the measure needs and says so
#: in the mapping report; two measures that need different houses are both refused. A house with a roof stated as flat has no attic. A new
#: roof covering beside a planned insulation of the attic floor is as large as the pitched roof, also where the attic is not stated.
#: ``7.15.1`` the air conditioner is run by a room thermostat that holds the set temperature on average, so the same request gives 3 to
#: 14 % less heat moved by the unit. The request and its translation are unchanged.
#: ``7.16.0`` what a request does not state about an air conditioner is typical of 32 split units of 8 makers, no longer that of one
#: maker's series: the smallest power, the ratio of the efficiency there to that at full power and, for a unit sized for its house, the efficiency at 35 °C.
#: ``7.16.1`` window opening moved out of ``Building`` into its own L1 controller ``WindowController`` (present in every generated
#: energy-system file), modulating the open share from physical room and outdoor air temperatures. The request format is unchanged.
TRANSLATOR_VERSION: str = "7.16.1"
