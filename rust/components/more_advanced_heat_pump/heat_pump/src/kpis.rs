//! `heat_pump.py`'s post-processing half: `MoreAdvancedHeatPumpHPLib`'s KPI entries, operational and capital costs
//! (bead 4fhq.37.3).
//!
//! Python's class computes every KPI from the run's result columns, walking `all_outputs` and keeping its own
//! outputs; the twin walks [`ComponentRun::own_outputs`] in the same order. The energies of a power column go through
//! [`KpiHelperClass::compute_total_energy_from_power_timeseries`] (`Series.sum`), the rod's electricity through
//! numpy's `ndarray.sum`, and the flow and return temperatures through
//! [`KpiHelperClass::compute_mean_max_min_values`] (`np.mean`/`np.max`/`np.min`), exactly as Python spells them. The
//! opex consumptions alone use Python's builtin `sum` and `round`.
//!
//! Capital costs go through [`CapexComputationHelperFunctions`], whose figures are written back into the component's
//! configuration; `calc_maintenance_cost` inside the opex and every later capex read them from there, as Python's
//! `capital_cost_data` does.

use hisim_component::loadtypes::{ComponentType, LoadTypes, Units};
use hisim_component::numbers::{py_round, py_sum};
use hisim_component::numpy_reductions;
use hisim_component::{concrete_f64, Fields, Refusal, SimulationParameters};
use hisim_configuration::EmissionFactorsAndCostsForFuelsConfig;
use hisim_postprocessing::{
    CapexComputationHelperFunctions, CapexCostDataClass, ComponentKpis, ComponentRun, KpiEntry, KpiHelperClass,
    KpiTagEnumClass, KpiValue, OpexCostDataClass, OutputColumn,
};

use crate::heat_pump::HeatPumpTwin;
use crate::ports::{
    ELECTRICAL_INPUT_POWER_DHW, ELECTRICAL_INPUT_POWER_FOR_COOLING, ELECTRICAL_INPUT_POWER_HEATING_ROD,
    ELECTRICAL_INPUT_POWER_SH, ELECTRICAL_INPUT_POWER_TOTAL_HEAT_PUMP, HEAT_PUMP_ON_OFF_STATE, TEMPERATURE_INPUT_SH,
    TEMPERATURE_OUTPUT_SH, THERMAL_OUTPUT_POWER_DHW, THERMAL_OUTPUT_POWER_SH, TIME_OFF, TIME_ON_COOLING,
    TIME_ON_HEATING,
};

/// `3.6e6` W s per kWh, the divisor of `KpiHelperClass.compute_total_energy_from_power_timeseries` and of the rod's
/// energy in `heat_pump.py`.
const WATT_SECONDS_PER_KILOWATT_HOUR: f64 = 3.6e6;
/// `3600` s per hour, the divisor of the heating and cooling hours in `heat_pump.py`.
const SECONDS_PER_HOUR: f64 = 3600.0;
/// `100.0`, the percentage the rod's share of the heat pump's heat is stated in.
const PERCENT: f64 = 100.0;
/// `1e-3`, the W to kW conversion of `get_cost_capex`'s `size_of_energy_system`.
const KILOWATTS_PER_WATT: f64 = 1e-3;
/// The published on/off state of a step that heated domestic hot water.
const HOT_WATER_MODE: f64 = 2.0;

/// `MoreAdvancedHeatPumpHPLib.get_component_kpi_entries`: the machine's KPIs, from its own result columns.
impl ComponentKpis for HeatPumpTwin {
    /// The nine flow/return temperature KPIs come first when both temperature columns exist, then the fifteen
    /// machine KPIs in Python's order; an entry whose column is missing carries Python's `None`.
    ///
    /// # Errors
    /// Python's `ValueError` for a column the starts are counted in, or for a numpy extreme of no values; `IndexError`
    /// for a rod-power column without a matching on/off-state column.
    fn get_component_kpi_entries(&self, run: &ComponentRun<'_>) -> Result<Vec<KpiEntry>, Refusal> {
        let seconds = run.simulation_parameters().seconds_per_timestep as f64;
        let columns = read_columns(run)?;
        let mut entries = Vec::with_capacity(24);
        if !columns.flow_temperature_list_in_celsius.is_empty()
            && !columns.return_temperature_list_in_celsius.is_empty()
        {
            flow_and_return_temperature_entries(
                columns.flow_temperature_list_in_celsius,
                columns.return_temperature_list_in_celsius,
                &mut entries,
            )?;
        }
        let derived = derive(&columns, seconds)?;
        entries.extend(machine_entries(run.component_name(), &columns, &derived));
        Ok(entries)
    }

    /// The electricity the machine bought, the CO2 it emitted and its maintenance over the period.
    ///
    /// # Errors
    /// Python's `KeyError` for a year or country without fuel factors, `UnboundLocalError` for an electricity column
    /// the run does not hold, and the refusals of [`ComponentKpis::calc_maintenance_cost`].
    fn get_cost_opex(&self, run: &ComponentRun<'_>) -> Result<OpexCostDataClass, Refusal> {
        let parameters = run.simulation_parameters();
        let seconds = parameters.seconds_per_timestep as f64;
        let mut total_consumption_in_kwh: Option<f64> = None;
        let mut space_heating_consumption_in_kwh: Option<f64> = None;
        let mut dhw_consumption_in_kwh: Option<f64> = None;
        for (output, column) in run.own_outputs() {
            if output.load_type != LoadTypes::Electricity.name() {
                continue;
            }
            let field = output.field_name.as_str();
            // Python's three independent `if`s each sum and round the column they match.
            let consumption = || py_round(py_sum(column) * seconds / WATT_SECONDS_PER_KILOWATT_HOUR, 1);
            match field {
                ELECTRICAL_INPUT_POWER_TOTAL_HEAT_PUMP => total_consumption_in_kwh = Some(consumption()),
                ELECTRICAL_INPUT_POWER_SH => space_heating_consumption_in_kwh = Some(consumption()),
                ELECTRICAL_INPUT_POWER_DHW => dhw_consumption_in_kwh = Some(consumption()),
                _ => {}
            }
        }
        let emissions_and_cost_factors =
            EmissionFactorsAndCostsForFuelsConfig::get_values_for_year(parameters.year, &parameters.country)?;
        let co2_per_unit = emissions_and_cost_factors.electricity_footprint_in_kg_per_kwh;
        let euro_per_unit = emissions_and_cost_factors.electricity_costs_in_euro_per_kwh;
        let total_consumption_in_kwh = total_consumption_in_kwh.ok_or_else(|| unbound("total_consumption_in_kwh"))?;
        let co2_per_simulated_period_in_kg = total_consumption_in_kwh * co2_per_unit;
        let opex_energy_cost_per_simulated_period_in_euro = total_consumption_in_kwh * euro_per_unit;
        let opex_maintenance_cost_in_euro = Self::calc_maintenance_cost(run)?;
        let consumption_for_domestic_hot_water_in_kwh =
            dhw_consumption_in_kwh.ok_or_else(|| unbound("dhw_consumption_in_kwh"))?;
        let consumption_for_space_heating_in_kwh =
            space_heating_consumption_in_kwh.ok_or_else(|| unbound("space_heating_consumption_in_kwh"))?;
        Ok(OpexCostDataClass {
            opex_energy_cost_in_euro: opex_energy_cost_per_simulated_period_in_euro,
            opex_maintenance_cost_in_euro,
            co2_footprint_in_kg: co2_per_simulated_period_in_kg,
            total_consumption_in_kwh,
            loadtype: LoadTypes::Electricity,
            consumption_for_space_heating_in_kwh,
            consumption_for_domestic_hot_water_in_kwh,
            kpi_tag: Some(KpiTagEnumClass::HeatpumpSpaceHeatingAndDomesticHotWater),
        })
    }

    /// A heat pump is costed per kW of its set thermal output power, from the run's device table or from the
    /// configuration's own figures; the rounded figures are written back into `config` as Python's
    /// `overwrite_config_values_with_new_capex_values` writes them.
    ///
    /// # Errors
    /// The refusals of [`CapexComputationHelperFunctions::compute_capex_costs_and_emissions`] and of `concrete` for
    /// an unresolved or unreadable set thermal output power.
    fn get_cost_capex(config: &mut Fields, parameters: &SimulationParameters) -> Result<CapexCostDataClass, Refusal> {
        let size_of_energy_system = concrete_f64(config, "set_thermal_output_power_in_watt")? * KILOWATTS_PER_WATT;
        let capex_cost_data_class = CapexComputationHelperFunctions::compute_capex_costs_and_emissions(
            parameters,
            ComponentType::HeatPump,
            Units::Kilowatt,
            size_of_energy_system,
            config,
            Some(KpiTagEnumClass::HeatpumpSpaceHeatingAndDomesticHotWater),
        )?;
        CapexComputationHelperFunctions::overwrite_config_values_with_new_capex_values(config, &capex_cost_data_class);
        Ok(capex_cost_data_class)
    }
}

/// Python's `UnboundLocalError` for a consumption its loop over `all_outputs` never assigned.
fn unbound(name: &str) -> Refusal {
    Refusal::new(
        "UnboundLocalError",
        format!("cannot access local variable '{name}' where it is not associated with a value"),
    )
}

/// What `get_component_kpi_entries` keeps of one loop over `all_outputs`, each value initialized as Python
/// initializes it: energies without a column are `0.0` or `1.0`, everything optional is `None` or an empty series.
struct KpiColumns<'a> {
    output_heating_energy_in_kilowatt_hour: f64,
    output_cooling_energy_in_kilowatt_hour: f64,
    electrical_energy_for_heating_in_kilowatt_hour: f64,
    electrical_energy_for_cooling_in_kilowatt_hour: f64,
    number_of_heat_pump_starts: Option<i64>,
    number_of_space_heating_starts: Option<i64>,
    heating_time_in_hours: Option<f64>,
    cooling_time_in_hours: Option<f64>,
    flow_temperature_list_in_celsius: &'a [f64],
    return_temperature_list_in_celsius: &'a [f64],
    dhw_heat_pump_total_electricity_consumption_in_kilowatt_hour: Option<f64>,
    dhw_heat_pump_heating_energy_output_in_kilowatt_hour: Option<f64>,
    heating_rod_power_in_watt: &'a [f64],
    on_off_state: &'a [f64],
}

impl<'a> KpiColumns<'a> {
    /// Python's initial values, before it walks `all_outputs`.
    fn initial() -> Self {
        Self {
            output_heating_energy_in_kilowatt_hour: 0.0,
            output_cooling_energy_in_kilowatt_hour: 0.0,
            electrical_energy_for_heating_in_kilowatt_hour: 1.0,
            electrical_energy_for_cooling_in_kilowatt_hour: 1.0,
            number_of_heat_pump_starts: None,
            number_of_space_heating_starts: None,
            heating_time_in_hours: None,
            cooling_time_in_hours: None,
            flow_temperature_list_in_celsius: &[],
            return_temperature_list_in_celsius: &[],
            dhw_heat_pump_total_electricity_consumption_in_kilowatt_hour: None,
            dhw_heat_pump_heating_energy_output_in_kilowatt_hour: None,
            heating_rod_power_in_watt: &[],
            on_off_state: &[],
        }
    }

    /// The two independent `if`s of Python's loop: the rod's power and the published on/off state.
    fn read_series(&mut self, output: &OutputColumn, column: &'a [f64]) {
        if output.field_name == ELECTRICAL_INPUT_POWER_HEATING_ROD {
            self.heating_rod_power_in_watt = column;
        }
        if output.field_name == HEAT_PUMP_ON_OFF_STATE {
            self.on_off_state = column;
        }
    }

    /// Python's `if TimeOff ... elif TemperatureInputSH` chain; a column belongs to at most one branch.
    ///
    /// # Errors
    /// The refusals of [`heatpump_cycles`] and [`space_heating_starts`].
    fn read_branch(
        &mut self,
        output: &OutputColumn,
        column: &'a [f64],
        seconds_per_timestep: f64,
    ) -> Result<(), Refusal> {
        let field = output.field_name.as_str();
        if field == TIME_OFF {
            self.number_of_heat_pump_starts = Some(heatpump_cycles(output, column)?);
        } else if field == HEAT_PUMP_ON_OFF_STATE {
            self.number_of_space_heating_starts = Some(space_heating_starts(output, column)?);
        } else if field == THERMAL_OUTPUT_POWER_SH && output.load_type == LoadTypes::Heating.name() {
            // Python takes the positive and the negative parts of this one column, and sums each with Series.sum.
            let heating: Vec<f64> = column.iter().copied().filter(|value| *value > 0.0).collect();
            self.output_heating_energy_in_kilowatt_hour =
                KpiHelperClass::compute_total_energy_from_power_timeseries(&heating, seconds_per_timestep);
            let cooling: Vec<f64> = column.iter().copied().filter(|value| *value < 0.0).collect();
            self.output_cooling_energy_in_kilowatt_hour =
                KpiHelperClass::compute_total_energy_from_power_timeseries(&cooling, seconds_per_timestep).abs();
        } else if field == THERMAL_OUTPUT_POWER_DHW {
            self.dhw_heat_pump_heating_energy_output_in_kilowatt_hour =
                Some(KpiHelperClass::compute_total_energy_from_power_timeseries(column, seconds_per_timestep));
        } else if field == ELECTRICAL_INPUT_POWER_SH {
            self.electrical_energy_for_heating_in_kilowatt_hour =
                KpiHelperClass::compute_total_energy_from_power_timeseries(column, seconds_per_timestep);
        } else if field == ELECTRICAL_INPUT_POWER_DHW {
            self.dhw_heat_pump_total_electricity_consumption_in_kilowatt_hour =
                Some(KpiHelperClass::compute_total_energy_from_power_timeseries(column, seconds_per_timestep));
        } else if field == ELECTRICAL_INPUT_POWER_FOR_COOLING {
            self.electrical_energy_for_cooling_in_kilowatt_hour =
                KpiHelperClass::compute_total_energy_from_power_timeseries(column, seconds_per_timestep);
        } else if field == TIME_ON_HEATING {
            self.heating_time_in_hours = Some(active_hours(column, seconds_per_timestep));
        } else if field == TIME_ON_COOLING {
            self.cooling_time_in_hours = Some(active_hours(column, seconds_per_timestep));
        } else if field == TEMPERATURE_OUTPUT_SH {
            self.flow_temperature_list_in_celsius = column;
        } else if field == TEMPERATURE_INPUT_SH {
            self.return_temperature_list_in_celsius = column;
        }
        Ok(())
    }
}

/// `for index, output in enumerate(all_outputs): if output.component_name == self.component_name`, on the run's own
/// outputs with their columns.
///
/// # Errors
/// The refusals of [`KpiColumns::read_branch`].
fn read_columns<'a>(run: &ComponentRun<'a>) -> Result<KpiColumns<'a>, Refusal> {
    let seconds = run.simulation_parameters().seconds_per_timestep as f64;
    let mut columns = KpiColumns::initial();
    for (output, column) in run.own_outputs() {
        columns.read_series(output, column);
        columns.read_branch(output, column, seconds)?;
    }
    Ok(columns)
}

/// `(series > 0).sum() * seconds_per_timestep / 3600`: the hours of a running timer, counted as active steps.
fn active_hours(column: &[f64], seconds_per_timestep: f64) -> f64 {
    let active_steps = column.iter().filter(|value| **value > 0.0).count() as f64;
    active_steps * seconds_per_timestep / SECONDS_PER_HOUR
}

/// `get_heatpump_cycles`: the starts of the machine, an idle step followed by a step with no idle time.
///
/// # Errors
/// Python's `ValueError` for a column other than `TimeOff`.
fn heatpump_cycles(output: &OutputColumn, column: &[f64]) -> Result<i64, Refusal> {
    if output.field_name != TIME_OFF {
        return Err(Refusal::value_error(format!(
            "The heat pump starts are counted in its {TIME_OFF} column, not in {}.",
            output.field_name
        )));
    }
    Ok(column.windows(2).filter(|pair| pair[0] != 0.0 && pair[1] == 0.0).count() as i64)
}

/// `get_space_heating_starts`: an off step followed by a step in space-heating mode.
///
/// # Errors
/// Python's `ValueError` for a column other than `OnOffStateHeatpump`.
fn space_heating_starts(output: &OutputColumn, column: &[f64]) -> Result<i64, Refusal> {
    if output.field_name != HEAT_PUMP_ON_OFF_STATE {
        return Err(Refusal::value_error(format!(
            "The space-heating starts are counted in the heat pump's {HEAT_PUMP_ON_OFF_STATE} column, not in {}.",
            output.field_name
        )));
    }
    Ok(column.windows(2).filter(|pair| pair[0] == 0.0 && pair[1] == 1.0).count() as i64)
}

/// `heating_rod_energies_in_kilowatt_hour`: the rod's electricity in space heating and in hot water, in kWh. A step
/// whose published on/off state is 2 heated the hot water, any other step the building; each part is summed with
/// numpy's `ndarray.sum` and then converted with the step length.
///
/// # Errors
/// Python's `IndexError` for an on/off-state column of another length, which cannot mask the rod's power.
fn heating_rod_energies_in_kilowatt_hour(
    heating_rod_power_in_watt: &[f64],
    on_off_state: &[f64],
    seconds_per_timestep: f64,
) -> Result<(f64, f64), Refusal> {
    if heating_rod_power_in_watt.is_empty() {
        return Ok((0.0, 0.0));
    }
    if on_off_state.len() != heating_rod_power_in_watt.len() {
        return Err(Refusal::new(
            "IndexError",
            format!(
                "boolean index did not match indexed array along axis 0; size of axis is {} but size of corresponding \
                 boolean axis is {}",
                heating_rod_power_in_watt.len(),
                on_off_state.len()
            ),
        ));
    }
    let mut space_heating = Vec::new();
    let mut hot_water = Vec::new();
    for (&power, &mode) in heating_rod_power_in_watt.iter().zip(on_off_state) {
        if mode == HOT_WATER_MODE {
            hot_water.push(power);
        } else {
            space_heating.push(power);
        }
    }
    Ok((
        numpy_reductions::sum(&space_heating) * seconds_per_timestep / WATT_SECONDS_PER_KILOWATT_HOUR,
        numpy_reductions::sum(&hot_water) * seconds_per_timestep / WATT_SECONDS_PER_KILOWATT_HOUR,
    ))
}

/// The KPIs computed after the loop over `all_outputs`: the rod's electricity joins the mode's electricity, and the
/// performance factors follow from the heating and cooling energies.
struct Derived {
    electrical_energy_for_heating_in_kilowatt_hour: f64,
    dhw_heat_pump_total_electricity_consumption_in_kilowatt_hour: Option<f64>,
    heating_rod_in_kilowatt_hour: f64,
    heating_rod_share_of_heat_in_percent: f64,
    seasonal_performance_factor: Option<f64>,
    seasonal_energy_efficiency_ratio: Option<f64>,
    total_electrical_energy_input_in_kilowatt_hour: f64,
}

/// The rod's electricity, the SPF, the SEER and the total electrical input energy, in Python's order.
///
/// # Errors
/// The refusals of [`heating_rod_energies_in_kilowatt_hour`].
fn derive(columns: &KpiColumns<'_>, seconds_per_timestep: f64) -> Result<Derived, Refusal> {
    let (heating_rod_space_heating_in_kilowatt_hour, heating_rod_hot_water_in_kilowatt_hour) =
        heating_rod_energies_in_kilowatt_hour(
            columns.heating_rod_power_in_watt,
            columns.on_off_state,
            seconds_per_timestep,
        )?;
    let electrical_energy_for_heating_in_kilowatt_hour =
        columns.electrical_energy_for_heating_in_kilowatt_hour + heating_rod_space_heating_in_kilowatt_hour;
    let dhw_heat_pump_total_electricity_consumption_in_kilowatt_hour = columns
        .dhw_heat_pump_total_electricity_consumption_in_kilowatt_hour
        .map(|electricity| electricity + heating_rod_hot_water_in_kilowatt_hour);
    let heating_rod_in_kilowatt_hour =
        heating_rod_space_heating_in_kilowatt_hour + heating_rod_hot_water_in_kilowatt_hour;
    // Python's `dhw_heat_pump_heating_energy_output_in_kilowatt_hour or 0.0`: None (and 0.0) gives 0.0.
    let heat_pump_heat_in_kilowatt_hour = columns.output_heating_energy_in_kilowatt_hour
        + columns.dhw_heat_pump_heating_energy_output_in_kilowatt_hour.unwrap_or(0.0);
    let heating_rod_share_of_heat_in_percent = if heat_pump_heat_in_kilowatt_hour > 0.0 {
        PERCENT * heating_rod_in_kilowatt_hour / heat_pump_heat_in_kilowatt_hour
    } else {
        0.0
    };
    let seasonal_performance_factor = (electrical_energy_for_heating_in_kilowatt_hour != 0.0)
        .then(|| columns.output_heating_energy_in_kilowatt_hour / electrical_energy_for_heating_in_kilowatt_hour);
    let seasonal_energy_efficiency_ratio = (columns.electrical_energy_for_cooling_in_kilowatt_hour != 0.0).then(|| {
        columns.output_cooling_energy_in_kilowatt_hour / columns.electrical_energy_for_cooling_in_kilowatt_hour
    });
    let total_electrical_energy_input_in_kilowatt_hour =
        columns.electrical_energy_for_cooling_in_kilowatt_hour + electrical_energy_for_heating_in_kilowatt_hour;
    Ok(Derived {
        electrical_energy_for_heating_in_kilowatt_hour,
        dhw_heat_pump_total_electricity_consumption_in_kilowatt_hour,
        heating_rod_in_kilowatt_hour,
        heating_rod_share_of_heat_in_percent,
        seasonal_performance_factor,
        seasonal_energy_efficiency_ratio,
        total_electrical_energy_input_in_kilowatt_hour,
    })
}

/// `get_flow_and_return_temperatures`: the mean, maximum and minimum of the flow, the return and their difference,
/// in Python's order of entries. Python constructs these nine without a description.
///
/// # Errors
/// The refusals of [`KpiHelperClass::compute_mean_max_min_values`] for a series with no values.
fn flow_and_return_temperature_entries(
    flow_temperature_list_in_celsius: &[f64],
    return_temperature_list_in_celsius: &[f64],
    entries: &mut Vec<KpiEntry>,
) -> Result<(), Refusal> {
    let difference: Vec<f64> = flow_temperature_list_in_celsius
        .iter()
        .zip(return_temperature_list_in_celsius)
        .map(|(flow, back)| flow - back)
        .collect();
    let (mean_difference, max_difference, min_difference) = KpiHelperClass::compute_mean_max_min_values(&difference)?;
    let (mean_flow, max_flow, min_flow) =
        KpiHelperClass::compute_mean_max_min_values(flow_temperature_list_in_celsius)?;
    let (mean_return, max_return, min_return) =
        KpiHelperClass::compute_mean_max_min_values(return_temperature_list_in_celsius)?;
    for (name, value) in [
        ("Mean flow temperature of SH heat pump", mean_flow),
        ("Mean return temperature of SH heat pump", mean_return),
        ("Mean temperature difference of SH heat pump", mean_difference),
        ("Max flow temperature of SH heat pump", max_flow),
        ("Max return temperature of SH heat pump", max_return),
        ("Max temperature difference of SH heat pump", max_difference),
        ("Min flow temperature of SH heat pump", min_flow),
        ("Min return temperature of SH heat pump", min_return),
        ("Min temperature difference of SH heat pump", min_difference),
    ] {
        entries.push(temperature_entry(name, value));
    }
    Ok(())
}

/// One flow/return temperature KPI: `°C`, the space-heating tag and no description.
fn temperature_entry(name: &str, value: f64) -> KpiEntry {
    let mut entry = KpiEntry::new(name, "°C", Some(KpiValue::Number(value)), KpiTagEnumClass::HeatpumpSpaceHeating, "");
    entry.description = None;
    entry
}

/// The fifteen machine KPIs, in the order Python appends them after the temperature KPIs.
fn machine_entries(component_name: &str, columns: &KpiColumns<'_>, derived: &Derived) -> Vec<KpiEntry> {
    let number = |value: Option<f64>| value.map(KpiValue::Number);
    let sh = |name: &str, unit: &str, value: Option<KpiValue>| {
        KpiEntry::new(name, unit, value, KpiTagEnumClass::HeatpumpSpaceHeating, component_name)
    };
    let dhw = |name: &str, unit: &str, value: Option<KpiValue>| {
        KpiEntry::new(name, unit, value, KpiTagEnumClass::HeatpumpDomesticHotWater, component_name)
    };
    let both = |name: &str, unit: &str, value: Option<KpiValue>| {
        KpiEntry::new(name, unit, value, KpiTagEnumClass::HeatpumpSpaceHeatingAndDomesticHotWater, component_name)
    };
    vec![
        dhw(
            "Heating output energy of DHW heat pump",
            "kWh",
            number(columns.dhw_heat_pump_heating_energy_output_in_kilowatt_hour),
        ),
        dhw(
            "DHW heat pump total electricity consumption",
            "kWh",
            number(derived.dhw_heat_pump_total_electricity_consumption_in_kilowatt_hour),
        ),
        sh("Number of heat pump starts", "-", columns.number_of_heat_pump_starts.map(KpiValue::Integer)),
        sh("Number of space-heating starts", "-", columns.number_of_space_heating_starts.map(KpiValue::Integer)),
        sh("Seasonal performance factor of SH heat pump", "-", number(derived.seasonal_performance_factor)),
        sh("Seasonal energy efficiency ratio of SH heat pump", "-", number(derived.seasonal_energy_efficiency_ratio)),
        sh(
            "Heating output energy of SH heat pump",
            "kWh",
            number(Some(columns.output_heating_energy_in_kilowatt_hour)),
        ),
        sh(
            "Cooling output energy of SH heat pump",
            "kWh",
            number(Some(columns.output_cooling_energy_in_kilowatt_hour)),
        ),
        sh(
            "Electrical input energy for heating of SH heat pump",
            "kWh",
            number(Some(derived.electrical_energy_for_heating_in_kilowatt_hour)),
        ),
        sh(
            "Electrical input energy for cooling of SH heat pump",
            "kWh",
            number(Some(columns.electrical_energy_for_cooling_in_kilowatt_hour)),
        ),
        sh(
            "Total electrical input energy of SH heat pump",
            "kWh",
            number(Some(derived.total_electrical_energy_input_in_kilowatt_hour)),
        ),
        both(
            "Electrical input energy of the backup heating rod",
            "kWh",
            number(Some(derived.heating_rod_in_kilowatt_hour)),
        ),
        both(
            "Share of the heat pump's heat from the backup heating rod",
            "%",
            number(Some(derived.heating_rod_share_of_heat_in_percent)),
        ),
        sh("Heating hours of SH heat pump", "h", number(columns.heating_time_in_hours)),
        sh("Cooling hours of SH heat pump", "h", number(columns.cooling_time_in_hours)),
    ]
}

#[cfg(test)]
#[path = "../tests/unit/kpis.rs"]
mod tests;
