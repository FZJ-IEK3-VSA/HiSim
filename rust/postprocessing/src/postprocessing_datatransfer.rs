//! `hisim/postprocessing/postprocessing_datatransfer.py`: the run's result columns, each with the output it belongs to.
//!
//! Python hands its post-processing `all_outputs` and the results frame, one column per output in the same order
//! (`Simulator.prepare_post_processing`); a component's KPIs walk `all_outputs`, keep the outputs whose
//! `component_name` is its own and read the column at the same position (`postprocessing_results.iloc[:, index]`).
//! [`Results`] holds both in one value, so a column cannot be read beside the wrong output.

use hisim_component::loadtypes::{LoadTypes, Units};
use hisim_component::{Refusal, WireEnum};
use serde::Deserialize;

/// `ComponentOutput` as the post-processing reads it: whose output it is, its field, its load type and unit, and its
/// postprocessing flags.
#[derive(Debug, Clone, PartialEq, Eq, Deserialize)]
pub struct OutputColumn {
    /// `component_name`: the runtime name of the component the output belongs to.
    pub component_name: String,
    /// `building_label`: the building the post-processing counts the output under; empty where the JSON lacks it.
    #[serde(default)]
    pub building_label: String,
    /// `field_name`.
    pub field_name: String,
    /// The `LoadTypes` member name.
    pub load_type: String,
    /// The `Units` member name.
    pub unit: String,
    /// `postprocessing_flag`, each member qualified by its enum (`ComponentType.BATTERY`,
    /// `InandOutputType.ELECTRICITY_PRODUCTION`), in Python's order.
    pub postprocessing_flags: Vec<String>,
}

impl OutputColumn {
    /// Whether the output has the load type and the unit, as a component's KPI tests
    /// `output.load_type == lt.LoadTypes.HEATING and output.unit == lt.Units.WATT`.
    #[must_use]
    pub fn is(&self, load_type: LoadTypes, unit: Units) -> bool {
        self.load_type == load_type.name() && self.unit == unit.name()
    }

    /// Whether one of the output's postprocessing flags is the member, as `member in output.postprocessing_flag`.
    #[must_use]
    pub fn has_flag<E: WireEnum>(&self, member: E) -> bool {
        let qualified = format!("{}.{}", E::PYTHON_NAME, member.python_name());
        self.postprocessing_flags.contains(&qualified)
    }
}

/// `all_outputs` and the results frame of a run: every output's column, all of one length, and the step length.
#[derive(Debug, Clone, PartialEq)]
pub struct Results {
    outputs: Vec<OutputColumn>,
    columns: Vec<Vec<f64>>,
    seconds_per_timestep: i64,
}

impl Results {
    /// The results of a run from its outputs and their columns, in `all_outputs`' order.
    ///
    /// # Errors
    /// A `ValueError` refusal when the outputs and the columns differ in number, or the columns in length.
    pub fn new(outputs: Vec<OutputColumn>, columns: Vec<Vec<f64>>, seconds_per_timestep: i64) -> Result<Self, Refusal> {
        if outputs.len() != columns.len() {
            return Err(Refusal::value_error(format!(
                "The results hold {} outputs and {} columns; every output has one column.",
                outputs.len(),
                columns.len()
            )));
        }
        if let Some((output, column)) =
            outputs.iter().zip(&columns).find(|(_, column)| column.len() != columns[0].len())
        {
            return Err(Refusal::value_error(format!(
                "The column of {}.{} holds {} values, the first column {}: every column holds one value per step.",
                output.component_name,
                output.field_name,
                column.len(),
                columns[0].len()
            )));
        }
        Ok(Self { outputs, columns, seconds_per_timestep })
    }

    /// The results of a run from the loop's rows: `rows` holds `number_of_values` values per step, and the output at
    /// position `index` of `outputs` reads slot `slots[index]` of every row.
    ///
    /// # Errors
    /// A `ValueError` refusal when the outputs and the slots differ in number, a slot lies outside a row, or the rows
    /// do not divide into whole steps.
    pub fn from_rows(
        outputs: Vec<OutputColumn>,
        slots: &[usize],
        rows: &[f64],
        number_of_values: usize,
        seconds_per_timestep: i64,
    ) -> Result<Self, Refusal> {
        if outputs.len() != slots.len() {
            return Err(Refusal::value_error(format!(
                "The results hold {} outputs and {} slots; every output reads one slot.",
                outputs.len(),
                slots.len()
            )));
        }
        if number_of_values == 0 || !rows.len().is_multiple_of(number_of_values) {
            return Err(Refusal::value_error(format!(
                "{} values do not divide into steps of {number_of_values} values.",
                rows.len()
            )));
        }
        if let Some(slot) = slots.iter().find(|slot| **slot >= number_of_values) {
            return Err(Refusal::value_error(format!("Slot {slot} lies outside a row of {number_of_values} values.")));
        }
        let columns =
            slots.iter().map(|&slot| rows.chunks_exact(number_of_values).map(|row| row[slot]).collect()).collect();
        Self::new(outputs, columns, seconds_per_timestep)
    }

    /// The results of a run from its columns as one column-major block of little-endian float64 values, as
    /// `numpy.asfortranarray(frame, dtype=float64).tobytes(order="F")` writes the results frame: `timesteps` values
    /// of the first output, then of the second, and so on.
    ///
    /// # Errors
    /// A `ValueError` refusal when the block does not hold `timesteps` values for every output.
    pub fn from_column_major_bytes(
        outputs: Vec<OutputColumn>,
        bytes: &[u8],
        timesteps: usize,
        seconds_per_timestep: i64,
    ) -> Result<Self, Refusal> {
        let (values, rest) = bytes.as_chunks::<8>();
        if !rest.is_empty() || values.len() != outputs.len() * timesteps {
            return Err(Refusal::value_error(format!(
                "{} bytes are not {timesteps} float64 values for each of {} outputs.",
                bytes.len(),
                outputs.len()
            )));
        }
        let values: Vec<f64> = values.iter().map(|value| f64::from_le_bytes(*value)).collect();
        let columns = if timesteps == 0 {
            vec![Vec::new(); outputs.len()]
        } else {
            values.chunks_exact(timesteps).map(<[f64]>::to_vec).collect()
        };
        Self::new(outputs, columns, seconds_per_timestep)
    }

    /// `all_outputs`, in the columns' order.
    #[must_use]
    pub fn outputs(&self) -> &[OutputColumn] {
        &self.outputs
    }

    /// `postprocessing_results.iloc[:, index]`: the column at the output's position.
    ///
    /// # Panics
    /// When `index` is not the position of an output, as `iloc` raises.
    #[must_use]
    pub fn column(&self, index: usize) -> &[f64] {
        &self.columns[index]
    }

    /// Every output of one component with its column, in `all_outputs`' order: the loop a component's KPIs run,
    /// `for index, output in enumerate(all_outputs): if output.component_name == self.component_name`.
    pub fn of_component<'a>(&'a self, component_name: &'a str) -> impl Iterator<Item = (&'a OutputColumn, &'a [f64])> {
        self.outputs
            .iter()
            .zip(&self.columns)
            .filter(move |(output, _)| output.component_name == component_name)
            .map(|(output, column)| (output, column.as_slice()))
    }

    /// The number of steps: the length of every column.
    #[must_use]
    pub fn timesteps(&self) -> usize {
        self.columns.first().map_or(0, Vec::len)
    }

    /// `simulation_parameters.seconds_per_timestep`.
    #[must_use]
    pub fn seconds_per_timestep(&self) -> i64 {
        self.seconds_per_timestep
    }
}

#[cfg(test)]
mod tests {
    use hisim_component::loadtypes::ComponentType;

    use super::*;

    fn output(component_name: &str, field_name: &str) -> OutputColumn {
        OutputColumn {
            component_name: component_name.into(),
            building_label: String::new(),
            field_name: field_name.into(),
            load_type: LoadTypes::Heating.name().into(),
            unit: Units::Watt.name().into(),
            postprocessing_flags: vec![ComponentType::HeatPump.qualified_name().into()],
        }
    }

    /// A column taken from the rows is that slot of every row, whatever the outputs' order.
    #[test]
    fn a_column_reads_its_slot_of_every_row() {
        let rows: Vec<f64> = (0..12).map(f64::from).collect();
        let outputs = vec![output("A", "x"), output("B", "y"), output("A", "z")];
        let results = Results::from_rows(outputs, &[2, 0, 1], &rows, 3, 900).unwrap();
        assert_eq!(results.timesteps(), 4);
        for (position, slot) in [2, 0, 1].into_iter().enumerate() {
            let expected: Vec<f64> = rows.as_chunks::<3>().0.iter().map(|row| row[slot]).collect();
            assert_eq!(results.column(position), expected.as_slice());
        }
    }

    /// A component's outputs come with their own columns, in all_outputs' order, and no other component's.
    #[test]
    fn a_component_reads_only_its_own_outputs() {
        let rows: Vec<f64> = (0..12).map(f64::from).collect();
        let outputs = vec![output("A", "x"), output("B", "y"), output("A", "z")];
        let results = Results::from_rows(outputs, &[0, 1, 2], &rows, 3, 60).unwrap();
        let fields: Vec<&str> = results.of_component("A").map(|(output, _)| output.field_name.as_str()).collect();
        assert_eq!(fields, ["x", "z"]);
        let (_, column) = results.of_component("A").nth(1).unwrap();
        assert_eq!(column, results.column(2));
        assert_eq!(results.of_component("C").count(), 0);
    }

    /// The load type, unit and flags are tested by member, as Python tests them.
    #[test]
    fn an_output_is_tested_by_its_members() {
        let heat = output("A", "x");
        assert!(heat.is(LoadTypes::Heating, Units::Watt));
        assert!(!heat.is(LoadTypes::Electricity, Units::Watt));
        assert!(heat.has_flag(ComponentType::HeatPump));
        assert!(!heat.has_flag(ComponentType::Battery));
    }

    /// The run's JSON of `all_outputs` gives an output its building label; a component's own columns, which lack it,
    /// read as no building.
    #[test]
    fn a_building_label_is_read_when_written_and_empty_otherwise() {
        let read = |json: &str| serde_json::from_str::<OutputColumn>(json).unwrap().building_label;
        let base = r#""component_name":"PV","field_name":"Power","load_type":"ELECTRICITY","unit":"WATT","postprocessing_flags":[]"#;
        assert_eq!(read(&format!(r#"{{{base},"building_label":"BUI1"}}"#)), "BUI1");
        assert_eq!(read(&format!("{{{base}}}")), "");
    }

    /// A column-major block gives each output its own run of values, and a block of the wrong size is refused.
    #[test]
    fn a_column_major_block_gives_each_output_its_run() {
        let bytes: Vec<u8> = (0..6).flat_map(|value| f64::from(value).to_le_bytes()).collect();
        let results =
            Results::from_column_major_bytes(vec![output("A", "x"), output("B", "y")], &bytes, 3, 60).unwrap();
        assert_eq!(results.column(0), [0.0, 1.0, 2.0]);
        assert_eq!(results.column(1), [3.0, 4.0, 5.0]);
        assert!(Results::from_column_major_bytes(vec![output("A", "x")], &bytes, 3, 60).is_err());
        assert!(Results::from_column_major_bytes(vec![output("A", "x")], &bytes[..23], 3, 60).is_err());
    }

    /// Rows that do not make whole steps, a slot outside a row, and a count mismatch are refused.
    #[test]
    fn malformed_results_are_refused() {
        let rows = [0.0; 7];
        assert!(Results::from_rows(vec![output("A", "x")], &[0], &rows, 3, 60).is_err());
        assert!(Results::from_rows(vec![output("A", "x")], &[3], &[0.0; 6], 3, 60).is_err());
        assert!(Results::from_rows(vec![output("A", "x")], &[0, 1], &[0.0; 6], 3, 60).is_err());
        assert!(Results::new(vec![output("A", "x"), output("B", "y")], vec![vec![0.0; 2], vec![0.0; 3]], 60).is_err());
    }
}
