//! `hisim/components/building/information.py`: `BuildingInformation` and its ordered derivation pipeline.
//!
//! A whole building reads the TABULA row its configuration names from the shipped housing table below the run's
//! `inputs_directory`, scales every envelope area to the conditioned floor area, derives the U-values, adjustment
//! factors, conductances and thermal-mass constants, and keeps the per-direction window areas the solar-gains key
//! needs. Python reads the table with `pandas.read_csv(decimal=",", sep=";", encoding="cp1252")`; the reader here
//! parses the same fields as Python's floats, left-associated sums included, so the last bits of a window area and
//! of a conductance agree.
//!
//! Of the TABULA reference indicators that only the KPIs and reports read (`q_sol`, `q_ht`, ...), only `q_h_nd` is
//! kept here, because `get_building_kpis_from_building_information` reports it; the others, the cellar-code lookup
//! and the technical room's location, which configuration sizing has already resolved, stay Python's.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use hisim_component::loadtypes::InstallationLocation;
use hisim_component::numbers::py_max;
use hisim_component::{py_str_repr, Refusal, SimulationParameters};

use crate::config::BuildingConfig;

/// The housing table below `utils.HISIMPATH["housing"]`'s inputs directory.
pub const HOUSING_RELATIVE_PATH: &str = "housing/data_processed/episcope-tabula.csv";
/// `BuildingInformation.WINDOWS_DIRECTIONS`, in the order the per-direction scaling and `get_windows` read them.
pub const WINDOWS_DIRECTIONS: [&str; 5] = ["South", "East", "North", "West", "Horizontal"];

/// Heat transfer coefficient between the thermal-mass node and the internal-surface node, W/(m² K): ISO 13790's h_ms.
pub const HEAT_TRANSFER_COEFF_THERMAL_MASS_AND_INTERNAL_SURFACE_IN_WATT_PER_M2_PER_KELVIN: f64 = 9.1;
/// Dimensionless ratio of the total internal surface area to the conditioned floor area, ISO 13790's A_at.
pub const RATIO_BETWEEN_INTERNAL_SURFACE_AREA_AND_FLOOR_AREA: f64 = 4.5;
/// Heat transfer coefficient between the indoor-air node and the internal-surface node, W/(m² K): ISO 13790's h_is.
pub const HEAT_TRANSFER_COEFF_INDOOR_AIR_AND_INTERNAL_SURFACE_IN_WATT_PER_M2_PER_KELVIN: f64 = 3.45;
/// Volumetric heat capacity of air, Wh/(m³ K).
pub const HEAT_CAPACITY_OF_AIR_PER_VOLUME_IN_WATT_HOUR_PER_M3_PER_KELVIN: f64 = 0.34;
/// Average living area per apartment in Germany in 2021, m² (the table's source is in `information.py`).
pub const AVERAGE_LIVING_AREA_PER_APARTMENT_IN_2021_IN_M2: f64 = 92.1;
/// Joule per watt-hour.
pub const JOULE_PER_WATT_HOUR: f64 = 3.6e3;
/// The conditioned floor area used when TABULA's `A_C_Ref` is zero and the configuration states no target area, m².
pub const FALLBACK_CONDITIONED_FLOOR_AREA_IN_M2: f64 = 500.0;
/// The thermal-bridging surcharge substituted when the TABULA row reports zero, W/(m² K).
pub const THERMAL_BRIDGING_DELTA_U_WHEN_TABULA_IS_ZERO_IN_WATT_PER_M2_PER_KELVIN: f64 = 0.1;
/// The floor's adjustment factor when its U-value comes from the configuration rather than TABULA.
pub const FLOOR_ADJUSTMENT_FACTOR_FOR_CONFIGURED_U_VALUE: f64 = 0.5;
/// The door U-value of TABULA's Irish door construction, used when no national row states one, W/(m² K).
pub const DEFAULT_ESTIMATED_DOOR_U_VALUE_IN_WATT_PER_M2_PER_KELVIN: f64 = 3.0;

/// The TABULA column that names a row.
const CODE_COLUMN: &str = "Code_BuildingVariant";
/// `BuildingInformation.CELLAR_CONDITION_COLUMN`: the row's cellar condition code.
const CELLAR_CONDITION_COLUMN: &str = "Code_CellarCond";
/// `BuildingInformation.TECHNICAL_ROOM_LOCATION_BY_CELLAR_CONDITION`'s known codes, in Python's order.
const KNOWN_CELLAR_CODES: [&str; 6] = ["N", "C", "P", "-", "NI", "0"];
/// The per-direction window-area columns, parallel to [`WINDOWS_DIRECTIONS`].
const WINDOW_AREA_COLUMNS: [&str; 5] =
    ["A_Window_South", "A_Window_East", "A_Window_North", "A_Window_West", "A_Window_Horizontal"];
/// Every numeric column the derivation pipeline reads, in the table's column order.
const NUMERIC_COLUMNS: &[&str] = &[
    "A_C_Ref",
    "A_Roof_1",
    "A_Roof_2",
    "A_Wall_1",
    "A_Wall_2",
    "A_Wall_3",
    "A_Floor_1",
    "A_Floor_2",
    "A_Window_1",
    "A_Window_2",
    "A_Door_1",
    "A_Window_Horizontal",
    "A_Window_East",
    "A_Window_South",
    "A_Window_West",
    "A_Window_North",
    "A_Estim_Door",
    "U_Actual_Roof_1",
    "U_Actual_Roof_2",
    "U_Actual_Wall_1",
    "U_Actual_Wall_2",
    "U_Actual_Wall_3",
    "U_Actual_Floor_1",
    "U_Actual_Floor_2",
    "U_Actual_Window_1",
    "U_Actual_Window_2",
    "U_Actual_Door_1",
    "b_Transmission_Roof_1",
    "b_Transmission_Roof_2",
    "b_Transmission_Wall_1",
    "b_Transmission_Wall_2",
    "b_Transmission_Wall_3",
    "b_Transmission_Floor_1",
    "b_Transmission_Floor_2",
    "delta_U_ThermalBridging",
    "n_air_use",
    "n_air_infiltration",
    "h_room",
    "F_w",
    "F_f",
    "F_sh_vert",
    "g_gl_n",
    "n_Apartment",
    // `set_reference_data_from_tabula`'s `q_h_nd`: the TABULA reference energy need for heating of the KPI report.
    "q_h_nd",
];

/// One row of `BuildingInformation.EnvelopeElement`: the columns and configuration fields of one envelope element.
#[derive(Debug, Clone, Copy)]
struct EnvelopeElement {
    /// The element's key in `element_values()`.
    name: &'static str,
    /// The TABULA reference sub-areas, in summation order.
    area_columns: &'static [&'static str],
    /// The TABULA U-values, parallel to `area_columns`.
    u_value_columns: &'static [&'static str],
    /// The TABULA transmission adjustment factors; empty for window and door.
    transmission_adjustment_columns: &'static [&'static str],
    /// The configuration field that overrides the element's area.
    configured_area_field: &'static str,
    /// The configuration field that overrides the element's U-value.
    configured_u_value_field: &'static str,
    /// The adjustment factor used when TABULA's b_Transmission columns are not consulted.
    fixed_adjustment_factor: f64,
    /// Whether a zero total reference area keeps the first raw U-value instead of dividing the average by zero.
    keep_u_value_when_reference_area_is_zero: bool,
}

/// `BuildingInformation.FLOOR_ELEMENT`.
const FLOOR_ELEMENT: EnvelopeElement = EnvelopeElement {
    name: "floor",
    area_columns: &["A_Floor_1", "A_Floor_2"],
    u_value_columns: &["U_Actual_Floor_1", "U_Actual_Floor_2"],
    transmission_adjustment_columns: &["b_Transmission_Floor_1", "b_Transmission_Floor_2"],
    configured_area_field: "floor_area_in_m2",
    configured_u_value_field: "floor_u_value_in_watt_per_m2_per_kelvin",
    fixed_adjustment_factor: FLOOR_ADJUSTMENT_FACTOR_FOR_CONFIGURED_U_VALUE,
    keep_u_value_when_reference_area_is_zero: false,
};
/// `BuildingInformation.WALL_ELEMENT`, whose derived attributes are named `facade`.
const WALL_ELEMENT: EnvelopeElement = EnvelopeElement {
    name: "wall",
    area_columns: &["A_Wall_1", "A_Wall_2", "A_Wall_3"],
    u_value_columns: &["U_Actual_Wall_1", "U_Actual_Wall_2", "U_Actual_Wall_3"],
    transmission_adjustment_columns: &["b_Transmission_Wall_1", "b_Transmission_Wall_2", "b_Transmission_Wall_3"],
    configured_area_field: "facade_area_in_m2",
    configured_u_value_field: "facade_u_value_in_watt_per_m2_per_kelvin",
    fixed_adjustment_factor: 1.0,
    keep_u_value_when_reference_area_is_zero: false,
};
/// `BuildingInformation.ROOF_ELEMENT`.
const ROOF_ELEMENT: EnvelopeElement = EnvelopeElement {
    name: "roof",
    area_columns: &["A_Roof_1", "A_Roof_2"],
    u_value_columns: &["U_Actual_Roof_1", "U_Actual_Roof_2"],
    transmission_adjustment_columns: &["b_Transmission_Roof_1", "b_Transmission_Roof_2"],
    configured_area_field: "roof_area_in_m2",
    configured_u_value_field: "roof_u_value_in_watt_per_m2_per_kelvin",
    fixed_adjustment_factor: 1.0,
    keep_u_value_when_reference_area_is_zero: false,
};
/// `BuildingInformation.WINDOW_ELEMENT`.
const WINDOW_ELEMENT: EnvelopeElement = EnvelopeElement {
    name: "window",
    area_columns: &["A_Window_1", "A_Window_2"],
    u_value_columns: &["U_Actual_Window_1", "U_Actual_Window_2"],
    transmission_adjustment_columns: &[],
    configured_area_field: "window_area_in_m2",
    configured_u_value_field: "window_u_value_in_watt_per_m2_per_kelvin",
    fixed_adjustment_factor: 1.0,
    keep_u_value_when_reference_area_is_zero: true,
};
/// `BuildingInformation.DOOR_ELEMENT`.
const DOOR_ELEMENT: EnvelopeElement = EnvelopeElement {
    name: "door",
    area_columns: &["A_Door_1"],
    u_value_columns: &["U_Actual_Door_1"],
    transmission_adjustment_columns: &[],
    configured_area_field: "door_area_in_m2",
    configured_u_value_field: "door_u_value_in_watt_per_m2_per_kelvin",
    fixed_adjustment_factor: 1.0,
    keep_u_value_when_reference_area_is_zero: true,
};

/// What `BuildingInformation` uses for one envelope element, and where its U-value came from.
#[derive(Debug, Clone, PartialEq)]
pub struct ElementValues {
    /// The U-value the conductance multiplies, W/(m² K).
    pub u_value_in_watt_per_m2_per_kelvin: f64,
    /// The transmission adjustment factor the conductance multiplies.
    pub adjustment_factor: f64,
    /// The descriptor's fixed factor, used whenever the U-value is configured.
    pub fixed_adjustment_factor: f64,
    /// Whether the adjustment factor is the row's largest b_Transmission column rather than the fixed factor.
    pub adjustment_factor_from_tabula_row: bool,
    /// `configured`, a TABULA row's columns, or an estimate for a door the row does not state.
    pub u_value_origin: String,
}

/// One row of the shipped TABULA table: its code and the numeric fields the pipeline reads.
#[derive(Debug, Clone)]
pub(crate) struct HousingRow {
    /// `Code_BuildingVariant`, as the file spells it.
    code: Vec<u8>,
    /// `Code_CellarCond`, as the file spells it.
    cellar_code: Vec<u8>,
    /// The row's numeric fields, by TABULA column name.
    values: BTreeMap<&'static str, f64>,
}

impl HousingRow {
    /// `float(self.buildingdata_ref[column].values[0])`: one number of the row.
    fn number(&self, column: &'static str) -> Result<f64, Refusal> {
        self.values
            .get(column)
            .copied()
            .ok_or_else(|| Refusal::new("KeyError", format!("The TABULA row has no numeric column {column:?}.")))
    }
}

/// `BuildingInformation.read_housing_reference_dataframe`: the shipped TABULA table, read once per component.
#[derive(Debug, Clone)]
pub struct HousingTable {
    /// The rows in the file's order, which `national_mean_door_u_values` sums over.
    rows: Vec<HousingRow>,
}

impl HousingTable {
    /// Read the table below the run's `inputs_directory`, as `pandas.read_csv` reads it.
    ///
    /// # Errors
    /// A `FileNotFoundError` refusal if the file is absent, a `KeyError` naming a missing column, or a `ValueError`
    /// naming the line and field of a malformed row or number.
    pub fn read(inputs_directory: &str) -> Result<Self, Refusal> {
        let path = Path::new(inputs_directory).join(HOUSING_RELATIVE_PATH);
        let bytes = std::fs::read(&path).map_err(|error| {
            Refusal::new("FileNotFoundError", format!("The TABULA table {} cannot be read: {error}.", path.display()))
        })?;
        let mut lines = bytes.split(|byte| *byte == b'\n');
        let header_line = strip_line_ending(lines.next().unwrap_or(&[]));
        let header = split_fields(header_line, &path, 1)?;
        let code_position = column_position(&header, CODE_COLUMN, &path)?;
        // Synthetic tables of the physics tests state no cellar code; only a sizing lookup reads that column.
        let cellar_position = column_position(&header, CELLAR_CONDITION_COLUMN, &path).ok();
        let mut positions = Vec::with_capacity(NUMERIC_COLUMNS.len());
        for column in NUMERIC_COLUMNS {
            positions.push((*column, column_position(&header, column, &path)?));
        }
        let mut rows = Vec::new();
        for (offset, raw_line) in lines.enumerate() {
            let line = strip_line_ending(raw_line);
            if line.is_empty() {
                continue;
            }
            let line_number = offset + 2;
            let fields = split_fields(line, &path, line_number)?;
            let code = fields
                .get(code_position)
                .cloned()
                .ok_or_else(|| malformed_row(&path, line_number, "the row has no Code_BuildingVariant field"))?;
            let cellar_code = match cellar_position {
                Some(position) => fields
                    .get(position)
                    .map(|field| trimmed(field).to_vec())
                    .ok_or_else(|| malformed_row(&path, line_number, "the row has no Code_CellarCond field"))?,
                None => Vec::new(),
            };
            let mut values = BTreeMap::new();
            for (column, position) in &positions {
                let field = fields
                    .get(*position)
                    .ok_or_else(|| malformed_row(&path, line_number, &format!("the row has no {column} field")))?;
                values.insert(*column, parse_number(field, column, &path, line_number)?);
            }
            rows.push(HousingRow { code, cellar_code, values });
        }
        Ok(Self { rows })
    }

    /// `get_building_from_tabula`: the first row whose code is the configuration's building code.
    ///
    /// # Errors
    /// An `IndexError` refusal with pandas' message when no row matches, as `.values[0]` of an empty frame raises.
    pub(crate) fn row_for_code(&self, code: &str) -> Result<&HousingRow, Refusal> {
        self.rows.iter().find(|row| row.code == code.as_bytes()).ok_or_else(|| {
            Refusal::new(
                "IndexError",
                format!(
                    "index 0 is out of bounds for axis 0 with size 0: no TABULA row has the building code {code:?}."
                ),
            )
        })
    }

    /// `national_mean_door_u_values`: the mean `U_Actual_Door_1` of national rows that state a door, by country and
    /// refurbishment variant and by country over all variants. Each mean is a left-associated sum over file order.
    fn national_mean_door_u_values(&self) -> Result<BTreeMap<(String, Option<String>), f64>, Refusal> {
        let mut values: BTreeMap<(String, Option<String>), Vec<f64>> = BTreeMap::new();
        for row in &self.rows {
            let text = std::str::from_utf8(&row.code).unwrap_or("");
            let Some((country, national)) = country_code(text) else {
                continue;
            };
            if !national {
                continue;
            }
            let door_area = row.number("A_Door_1")?;
            let door_u_value = row.number("U_Actual_Door_1")?;
            if !(door_area > 0.0 && door_u_value > 0.0) {
                continue;
            }
            let variant = variant_of(text).map(str::to_string);
            values.entry((country.to_string(), None)).or_default().push(door_u_value);
            if let Some(variant) = variant {
                values.entry((country.to_string(), Some(variant))).or_default().push(door_u_value);
            }
        }
        Ok(values
            .into_iter()
            .map(|(key, door_u_values)| {
                let mean = left_associated_float_sum(door_u_values.iter().copied()) / door_u_values.len() as f64;
                (key, mean)
            })
            .collect())
    }
}

/// The envelope areas, scaling factors and per-direction window areas of `get_building_area_parameters`.
#[derive(Debug, Clone)]
struct AreaParameters {
    scaling_factor_according_to_conditioned_living_area: f64,
    scaled_conditioned_floor_area_in_m2: f64,
    floor_area_in_m2: f64,
    facade_area_in_m2: f64,
    roof_area_in_m2: f64,
    window_area_in_m2: f64,
    door_area_in_m2: f64,
    window_scaling_factor: f64,
    scaled_window_areas_in_m2: Vec<f64>,
    building_total_area_in_m2: f64,
}

impl AreaParameters {
    /// `get_building_area_parameters`: the conditioned floor area, every envelope area and the window distribution.
    fn derive(config: &BuildingConfig, row: &HousingRow) -> Result<Self, Refusal> {
        let reference_floor_area = row.number("A_C_Ref")?;
        let (scaling_factor, scaled_floor_area) = scaling_factor(config, reference_floor_area)?;
        let floor_area = scaled_element_area(config, &FLOOR_ELEMENT, row, scaling_factor)?;
        let facade_area = scaled_element_area(config, &WALL_ELEMENT, row, scaling_factor)?;
        let roof_area = scaled_element_area(config, &ROOF_ELEMENT, row, scaling_factor)?;
        let window_area = scaled_element_area(config, &WINDOW_ELEMENT, row, scaling_factor)?;
        let reference_window_area = tabula_reference_area(row, &WINDOW_ELEMENT)?;
        let window_scaling_factor = if reference_window_area == 0.0 {
            refuse_windows_without_a_reference_window_area(config, row, window_area)?;
            0.0
        } else {
            window_area / reference_window_area
        };
        let mut scaled_window_areas = Vec::with_capacity(WINDOW_AREA_COLUMNS.len());
        for column in WINDOW_AREA_COLUMNS {
            scaled_window_areas.push(row.number(column)? * window_scaling_factor);
        }
        let (door_area, _door_area_origin) = door_area_and_origin(config, row, scaling_factor)?;
        let building_total_area = window_area + floor_area + door_area + facade_area + roof_area;
        Ok(Self {
            scaling_factor_according_to_conditioned_living_area: scaling_factor,
            scaled_conditioned_floor_area_in_m2: scaled_floor_area,
            floor_area_in_m2: floor_area,
            facade_area_in_m2: facade_area,
            roof_area_in_m2: roof_area,
            window_area_in_m2: window_area,
            door_area_in_m2: door_area,
            window_scaling_factor,
            scaled_window_areas_in_m2: scaled_window_areas,
            building_total_area_in_m2: building_total_area,
        })
    }
}

/// `get_scaling_factor_according_to_conditioned_living_area`: the factor and the scaled conditioned floor area.
fn scaling_factor(config: &BuildingConfig, reference_floor_area: f64) -> Result<(f64, f64), Refusal> {
    if config.absolute_conditioned_floor_area_in_m2.is_some() && config.total_base_area_in_m2.is_some() {
        return Err(Refusal::value_error("Only one variable can be used, the other one must be None."));
    }
    let target = config.absolute_conditioned_floor_area_in_m2.or(config.total_base_area_in_m2);
    let (factor, scaled_area) = if let Some(target) = target {
        if reference_floor_area == 0.0 {
            (1.0, target)
        } else {
            let factor = target / reference_floor_area;
            (factor, reference_floor_area * factor)
        }
    } else if reference_floor_area == 0.0 {
        (1.0, FALLBACK_CONDITIONED_FLOOR_AREA_IN_M2)
    } else {
        (1.0, reference_floor_area)
    };
    Ok((factor, scaled_area))
}

/// `_scaled_element_area_in_m2`: a configured area wins unchanged; otherwise the row's reference areas are summed
/// left to right and scaled with the conditioned-living-area factor.
fn scaled_element_area(
    config: &BuildingConfig,
    element: &EnvelopeElement,
    row: &HousingRow,
    scaling_factor: f64,
) -> Result<f64, Refusal> {
    if let Some(configured) = config.configured_field(element.configured_area_field)? {
        return Ok(configured);
    }
    Ok(tabula_reference_area(row, element)? * scaling_factor)
}

/// `_tabula_reference_area_in_m2`: the element's sub-areas, summed strictly left to right.
fn tabula_reference_area(row: &HousingRow, element: &EnvelopeElement) -> Result<f64, Refusal> {
    let mut areas = Vec::with_capacity(element.area_columns.len());
    for column in element.area_columns {
        areas.push(row.number(column)?);
    }
    Ok(left_associated_float_sum(areas))
}

/// `_refuse_windows_without_a_reference_window_area`: a row whose reference window areas are both zero cannot have
/// per-direction windows or a configured window area.
fn refuse_windows_without_a_reference_window_area(
    config: &BuildingConfig,
    row: &HousingRow,
    window_area_in_m2: f64,
) -> Result<(), Refusal> {
    let mut per_direction = Vec::with_capacity(WINDOW_AREA_COLUMNS.len());
    for column in WINDOW_AREA_COLUMNS {
        per_direction.push(row.number(column)?);
    }
    let per_direction_sum = left_associated_float_sum(per_direction);
    let columns = WINDOW_ELEMENT.area_columns.join(" and ");
    if per_direction_sum > 0.0 {
        return Err(Refusal::new(
            "ZeroReferenceWindowAreaError",
            format!(
                "building code {}: the TABULA row's reference window areas {columns} are both zero, but its \
                 per-direction window areas add up to {per_direction_sum} m2. TABULA states this row's windows only \
                 per direction, so the row cannot be simulated consistently.",
                config.building_code
            ),
        ));
    }
    if window_area_in_m2 != 0.0 {
        return Err(Refusal::new(
            "ZeroReferenceWindowAreaError",
            format!(
                "building code {}: a window area of {window_area_in_m2} m2 is configured, but the TABULA row's \
                 reference window areas {columns} are both zero, so there is no orientation to distribute it over.",
                config.building_code
            ),
        ));
    }
    Ok(())
}

/// `_door_area_in_m2_and_origin`: a configured area, the row's reference, or TABULA's estimated door area.
fn door_area_and_origin(
    config: &BuildingConfig,
    row: &HousingRow,
    scaling_factor: f64,
) -> Result<(f64, String), Refusal> {
    if config.configured_field(DOOR_ELEMENT.configured_area_field)?.is_some() {
        return Ok((scaled_element_area(config, &DOOR_ELEMENT, row, scaling_factor)?, "configured".to_string()));
    }
    let reference = tabula_reference_area(row, &DOOR_ELEMENT)?;
    if reference == 0.0 {
        let estimated = row.number("A_Estim_Door")?;
        if estimated > 0.0 {
            return Ok((estimated * scaling_factor, "TABULA's estimated door area".to_string()));
        }
    }
    Ok((scaled_element_area(config, &DOOR_ELEMENT, row, scaling_factor)?, "the TABULA row".to_string()))
}

/// The U-values, adjustment factors and conductances of `get_building_heat_transfer_parameters`.
#[derive(Debug, Clone)]
struct HeatTransferParameters {
    element_values: BTreeMap<&'static str, ElementValues>,
    floor_u_value_in_watt_per_m2_per_kelvin: f64,
    floor_adjustment_factor: f64,
    facade_u_value_in_watt_per_m2_per_kelvin: f64,
    roof_u_value_in_watt_per_m2_per_kelvin: f64,
    window_u_value_in_watt_per_m2_per_kelvin: f64,
    door_u_value_in_watt_per_m2_per_kelvin: f64,
    heat_conductance_floor_in_watt_per_kelvin: f64,
    heat_conductance_facade_in_watt_per_kelvin: f64,
    heat_conductance_roof_in_watt_per_kelvin: f64,
    heat_conductance_window_in_watt_per_kelvin: f64,
    heat_conductance_door_in_watt_per_kelvin: f64,
    heat_conductance_thermal_bridging_in_watt_per_kelvin: f64,
    heat_conductance_ventilation_in_watt_per_kelvin: f64,
    total_heat_conductance_transmission: f64,
    total_heat_conductance_ventilation: f64,
}

impl HeatTransferParameters {
    /// `get_building_heat_transfer_parameters`: an element's conductance is `u_value * area * adjustment_factor`,
    /// in that operand order, followed by thermal bridging, ventilation and the two totals.
    fn derive(
        config: &BuildingConfig,
        table: &HousingTable,
        row: &HousingRow,
        areas: &AreaParameters,
    ) -> Result<Self, Refusal> {
        let national_means = table.national_mean_door_u_values()?;
        let mut element_values = BTreeMap::new();
        let (floor_u, floor_b, values) = recorded_element_values(config, row, &FLOOR_ELEMENT)?;
        element_values.insert(FLOOR_ELEMENT.name, values);
        let floor_conductance = floor_u * areas.floor_area_in_m2 * floor_b;
        let (facade_u, facade_b, values) = recorded_element_values(config, row, &WALL_ELEMENT)?;
        element_values.insert(WALL_ELEMENT.name, values);
        let facade_conductance = facade_u * areas.facade_area_in_m2 * facade_b;
        let (roof_u, roof_b, values) = recorded_element_values(config, row, &ROOF_ELEMENT)?;
        element_values.insert(ROOF_ELEMENT.name, values);
        let roof_conductance = roof_u * areas.roof_area_in_m2 * roof_b;
        let (window_u, window_b, values) = recorded_element_values(config, row, &WINDOW_ELEMENT)?;
        element_values.insert(WINDOW_ELEMENT.name, values);
        let window_conductance = window_u * areas.window_area_in_m2 * window_b;
        let (door_u, door_b, values) = door_element_values(config, row, areas, &national_means)?;
        element_values.insert(DOOR_ELEMENT.name, values);
        let door_conductance = door_u * areas.door_area_in_m2 * door_b;
        let bridging = thermal_bridging_conductance(row, areas.building_total_area_in_m2)?;
        let ventilation = ventilation_conductance(row, areas.scaled_conditioned_floor_area_in_m2)?;
        let total_transmission = door_conductance
            + window_conductance
            + facade_conductance
            + floor_conductance
            + roof_conductance
            + bridging;
        Ok(Self {
            element_values,
            floor_u_value_in_watt_per_m2_per_kelvin: floor_u,
            floor_adjustment_factor: floor_b,
            facade_u_value_in_watt_per_m2_per_kelvin: facade_u,
            roof_u_value_in_watt_per_m2_per_kelvin: roof_u,
            window_u_value_in_watt_per_m2_per_kelvin: window_u,
            door_u_value_in_watt_per_m2_per_kelvin: door_u,
            heat_conductance_floor_in_watt_per_kelvin: floor_conductance,
            heat_conductance_facade_in_watt_per_kelvin: facade_conductance,
            heat_conductance_roof_in_watt_per_kelvin: roof_conductance,
            heat_conductance_window_in_watt_per_kelvin: window_conductance,
            heat_conductance_door_in_watt_per_kelvin: door_conductance,
            heat_conductance_thermal_bridging_in_watt_per_kelvin: bridging,
            heat_conductance_ventilation_in_watt_per_kelvin: ventilation,
            total_heat_conductance_transmission: total_transmission,
            total_heat_conductance_ventilation: ventilation,
        })
    }
}

/// `_recorded_element_values`: one element's U-value and factor, recorded for `element_values()`.
fn recorded_element_values(
    config: &BuildingConfig,
    row: &HousingRow,
    element: &EnvelopeElement,
) -> Result<(f64, f64, ElementValues), Refusal> {
    let (u_value, adjustment_factor) = element_u_value_and_adjustment_factor(config, row, element)?;
    let configured = config.configured_field(element.configured_u_value_field)?.is_some();
    let origin = if configured {
        "configured".to_string()
    } else {
        format!("TABULA row, area-weighted {}", element.u_value_columns.join(" / "))
    };
    let values = ElementValues {
        u_value_in_watt_per_m2_per_kelvin: u_value,
        adjustment_factor,
        fixed_adjustment_factor: element.fixed_adjustment_factor,
        adjustment_factor_from_tabula_row: !element.transmission_adjustment_columns.is_empty() && !configured,
        u_value_origin: origin,
    };
    Ok((u_value, adjustment_factor, values))
}

/// `_door_u_value_adjustment_factor_and_origin`: the door's own rules for a row that states no door U-value.
fn door_element_values(
    config: &BuildingConfig,
    row: &HousingRow,
    areas: &AreaParameters,
    national_means: &BTreeMap<(String, Option<String>), f64>,
) -> Result<(f64, f64, ElementValues), Refusal> {
    let (own_u_value, adjustment_factor) = element_u_value_and_adjustment_factor(config, row, &DOOR_ELEMENT)?;
    let configured = config.configured_field(DOOR_ELEMENT.configured_u_value_field)?.is_some();
    let reference_door_area = tabula_reference_area(row, &DOOR_ELEMENT)?;
    let (u_value, origin) = if configured {
        (own_u_value, "configured".to_string())
    } else if reference_door_area != 0.0 {
        (own_u_value, "TABULA row, U_Actual_Door_1".to_string())
    } else if areas.door_area_in_m2 == 0.0 {
        (own_u_value, "TABULA row, U_Actual_Door_1; unused, the door has no area".to_string())
    } else if own_u_value > 0.0 {
        (own_u_value, "TABULA row, U_Actual_Door_1, although the row states no door area".to_string())
    } else {
        let fallback = door_u_value_from_national_means(&config.building_code, national_means);
        (fallback, "a national mean or the default Irish door".to_string())
    };
    let values = ElementValues {
        u_value_in_watt_per_m2_per_kelvin: u_value,
        adjustment_factor,
        fixed_adjustment_factor: DOOR_ELEMENT.fixed_adjustment_factor,
        adjustment_factor_from_tabula_row: false,
        u_value_origin: origin,
    };
    Ok((u_value, adjustment_factor, values))
}

/// `_door_u_value_and_origin_the_row_does_not_state`: the country's variant mean, then all variants, then 3.0.
fn door_u_value_from_national_means(
    building_code: &str,
    national_means: &BTreeMap<(String, Option<String>), f64>,
) -> f64 {
    let Some((country, _)) = country_code(building_code) else {
        return DEFAULT_ESTIMATED_DOOR_U_VALUE_IN_WATT_PER_M2_PER_KELVIN;
    };
    if let Some(variant) = variant_of(building_code) {
        if let Some(mean) = national_means.get(&(country.to_string(), Some(variant.to_string()))) {
            return *mean;
        }
    }
    national_means
        .get(&(country.to_string(), None))
        .copied()
        .unwrap_or(DEFAULT_ESTIMATED_DOOR_U_VALUE_IN_WATT_PER_M2_PER_KELVIN)
}

/// `_element_u_value_and_adjustment_factor`: the area-weighted U-value and the largest b_Transmission factor.
fn element_u_value_and_adjustment_factor(
    config: &BuildingConfig,
    row: &HousingRow,
    element: &EnvelopeElement,
) -> Result<(f64, f64), Refusal> {
    if let Some(configured) = config.configured_field(element.configured_u_value_field)? {
        return Ok((configured, element.fixed_adjustment_factor));
    }
    let mut u_values = Vec::with_capacity(element.u_value_columns.len());
    for column in element.u_value_columns {
        u_values.push(row.number(column)?);
    }
    let mut reference_areas = Vec::with_capacity(element.area_columns.len());
    for column in element.area_columns {
        reference_areas.push(row.number(column)?);
    }
    let total_reference_area = left_associated_float_sum(reference_areas.iter().copied());
    let u_value = if element.keep_u_value_when_reference_area_is_zero && total_reference_area == 0.0 {
        u_values
            .first()
            .copied()
            .ok_or_else(|| Refusal::value_error(format!("The {} element has no U-value column.", element.name)))?
    } else {
        if total_reference_area == 0.0 {
            return Err(Refusal::new("ZeroDivisionError", "float division by zero"));
        }
        let mut weighted = 0.0;
        for (sub_u_value, sub_area) in u_values.iter().zip(reference_areas.iter()) {
            weighted += sub_u_value * sub_area;
        }
        weighted / total_reference_area
    };
    let adjustment_factor = if element.transmission_adjustment_columns.is_empty() {
        element.fixed_adjustment_factor
    } else {
        let mut factors = Vec::with_capacity(element.transmission_adjustment_columns.len());
        for column in element.transmission_adjustment_columns {
            factors.push(row.number(column)?);
        }
        let mut maximum = factors.first().copied().ok_or_else(|| {
            Refusal::value_error(format!("The {} element has no b_Transmission column.", element.name))
        })?;
        for factor in factors.iter().skip(1) {
            maximum = py_max(maximum, *factor);
        }
        maximum
    };
    Ok((u_value, adjustment_factor))
}

/// `_thermal_bridging_conductance_in_watt_per_kelvin`: delta_U times the total envelope area.
fn thermal_bridging_conductance(row: &HousingRow, building_total_area_in_m2: f64) -> Result<f64, Refusal> {
    let from_tabula = row.number("delta_U_ThermalBridging")?;
    let surcharge = if from_tabula == 0.0 {
        THERMAL_BRIDGING_DELTA_U_WHEN_TABULA_IS_ZERO_IN_WATT_PER_M2_PER_KELVIN
    } else {
        from_tabula
    };
    Ok(surcharge * building_total_area_in_m2)
}

/// `_ventilation_conductance_in_watt_per_kelvin`: 0.34 times the air exchange rate, room height and floor area.
fn ventilation_conductance(row: &HousingRow, scaled_floor_area_in_m2: f64) -> Result<f64, Refusal> {
    let air_use = row.number("n_air_use")?;
    let infiltration = row.number("n_air_infiltration")?;
    let room_height = row.number("h_room")?;
    Ok(HEAT_CAPACITY_OF_AIR_PER_VOLUME_IN_WATT_HOUR_PER_M3_PER_KELVIN
        * (air_use + infiltration)
        * room_height
        * scaled_floor_area_in_m2)
}

/// The thermal-mass, surface-area and radiation constants of `get_constants`.
#[derive(Debug, Clone)]
struct Constants {
    thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin: f64,
    thermal_capacity_of_building_thermal_mass_in_watthour_per_m2_per_kelvin: f64,
    effective_mass_area_in_m2: f64,
    total_internal_surface_area_in_m2: f64,
    heat_transfer_coeff_thermal_mass_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin: f64,
    heat_transfer_coeff_indoor_air_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin: f64,
    reduction_factor_for_non_perpedicular_radiation: f64,
    reduction_factor_for_frame_area_fraction_of_window: f64,
    reduction_factor_for_external_vertical_shading: f64,
    total_solar_energy_transmittance_for_perpedicular_radiation: f64,
    number_of_apartments: i64,
}

impl Constants {
    /// `get_constants`: the class's capacity and area constants, its radiation factors and its apartment count.
    fn derive(config: &BuildingConfig, row: &HousingRow, areas: &AreaParameters) -> Result<Self, Refusal> {
        let (f_c, f_a) = heat_capacity_class_constants(&config.building_heat_capacity_class)?;
        let thermal_capacity = f_c * areas.scaled_conditioned_floor_area_in_m2;
        let capacity_divisor = JOULE_PER_WATT_HOUR * areas.scaled_conditioned_floor_area_in_m2;
        if capacity_divisor == 0.0 {
            return Err(Refusal::new("ZeroDivisionError", "float division by zero"));
        }
        let thermal_capacity_per_area = thermal_capacity / capacity_divisor;
        let effective_mass_area = areas.scaled_conditioned_floor_area_in_m2 * f_a;
        let total_internal_surface_area =
            areas.scaled_conditioned_floor_area_in_m2 * RATIO_BETWEEN_INTERNAL_SURFACE_AREA_AND_FLOOR_AREA;
        let number_of_apartments = get_number_of_apartments(config, row, areas)?;
        Ok(Self {
            thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin: thermal_capacity,
            thermal_capacity_of_building_thermal_mass_in_watthour_per_m2_per_kelvin: thermal_capacity_per_area,
            effective_mass_area_in_m2: effective_mass_area,
            total_internal_surface_area_in_m2: total_internal_surface_area,
            heat_transfer_coeff_thermal_mass_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin:
                HEAT_TRANSFER_COEFF_THERMAL_MASS_AND_INTERNAL_SURFACE_IN_WATT_PER_M2_PER_KELVIN,
            heat_transfer_coeff_indoor_air_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin:
                HEAT_TRANSFER_COEFF_INDOOR_AIR_AND_INTERNAL_SURFACE_IN_WATT_PER_M2_PER_KELVIN,
            reduction_factor_for_non_perpedicular_radiation: row.number("F_w")?,
            reduction_factor_for_frame_area_fraction_of_window: row.number("F_f")?,
            reduction_factor_for_external_vertical_shading: row.number("F_sh_vert")?,
            total_solar_energy_transmittance_for_perpedicular_radiation: row.number("g_gl_n")?,
            number_of_apartments,
        })
    }
}

/// `BUILDING_HEAT_CAPACITY_CLASS_F_C` and `_F_A` of one ISO 13790 thermal-mass class.
fn heat_capacity_class_constants(class: &str) -> Result<(f64, f64), Refusal> {
    let (f_c, f_a) = match class {
        "very light" => (8e4, 2.5),
        "light" => (1.1e5, 2.5),
        "medium" => (1.65e5, 2.5),
        "heavy" => (2.6e5, 3.0),
        "very heavy" => (3.7e5, 3.5),
        _ => {
            return Err(Refusal::new(
                "KeyError",
                format!("The building heat capacity class {class:?} names no ISO 13790 table row."),
            ))
        }
    };
    Ok((f_c, f_a))
}

/// `get_number_of_apartments`: a configured count, TABULA's own, or the average German apartment area.
fn get_number_of_apartments(config: &BuildingConfig, row: &HousingRow, areas: &AreaParameters) -> Result<i64, Refusal> {
    let (origin, fallback) = if let Some(configured) = config.number_of_apartments {
        (configured, configured == 0.0)
    } else {
        let from_tabula = row.number("n_Apartment")?;
        (from_tabula, from_tabula == 0.0 || areas.scaling_factor_according_to_conditioned_living_area != 1.0)
    };
    let count = if fallback {
        areas.scaled_conditioned_floor_area_in_m2 / AVERAGE_LIVING_AREA_PER_APARTMENT_IN_2021_IN_M2
    } else if origin > 0.0 {
        origin
    } else {
        return Err(Refusal::value_error("Number of apartments can not be negative."));
    };
    if count.is_nan() {
        return Err(Refusal::value_error("cannot convert float NaN to integer"));
    }
    if count.is_infinite() {
        return Err(Refusal::new("OverflowError", "cannot convert float infinity to integer"));
    }
    Ok(count as i64)
}

/// `get_max_thermal_building_demand`: the configured demand, or the conductances times the design-day difference.
fn max_thermal_building_demand(config: &BuildingConfig, heat_transfer: &HeatTransferParameters) -> f64 {
    if let Some(configured) = config.max_thermal_building_demand_in_watt {
        return configured;
    }
    (heat_transfer.total_heat_conductance_transmission + heat_transfer.total_heat_conductance_ventilation)
        * (config.initial_internal_temperature_in_celsius - config.heating_reference_temperature_in_celsius)
}

/// `BuildingInformation`: every derived quantity the building's `build()` and step read, in the pipeline's order.
#[derive(Debug, Clone, PartialEq)]
pub struct BuildingInformation {
    /// `A_m`, the effective mass area in m².
    pub effective_mass_area_in_m2: f64,
    /// `A_t`, the total internal surface area in m².
    pub total_internal_surface_area_in_m2: f64,
    /// `C_m`, the thermal mass's heat capacity in J/K.
    pub thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin: f64,
    /// The thermal mass's heat capacity per conditioned floor area, in Wh/(m² K).
    pub thermal_capacity_of_building_thermal_mass_in_watthour_per_m2_per_kelvin: f64,
    /// The scaled conditioned floor area in m².
    pub scaled_conditioned_floor_area_in_m2: f64,
    /// The TABULA reference conditioned floor area, in m².
    pub conditioned_floor_area_in_m2_tabula_ref: f64,
    /// The factor that scales every TABULA-sourced area.
    pub scaling_factor_according_to_conditioned_living_area: f64,
    /// The factor that rescales the per-direction window areas to the window area.
    pub window_scaling_factor: f64,
    /// The scaled floor area, in m².
    pub floor_area_in_m2: f64,
    /// The scaled facade area, in m².
    pub facade_area_in_m2: f64,
    /// The scaled roof area, in m².
    pub roof_area_in_m2: f64,
    /// The scaled window area, in m².
    pub window_area_in_m2: f64,
    /// The scaled door area, in m².
    pub door_area_in_m2: f64,
    /// The total envelope area, in m².
    pub building_total_area_in_m2: f64,
    /// The scaled per-direction window areas, in TABULA's direction order, m².
    pub scaled_window_areas_in_m2: Vec<f64>,
    /// The window directions, in the order the areas above are laid out.
    pub windows_directions: [&'static str; 5],
    /// The floor's U-value, W/(m² K).
    pub floor_u_value_in_watt_per_m2_per_kelvin: f64,
    /// The facade's U-value, W/(m² K).
    pub facade_u_value_in_watt_per_m2_per_kelvin: f64,
    /// The roof's U-value, W/(m² K).
    pub roof_u_value_in_watt_per_m2_per_kelvin: f64,
    /// The window's U-value, W/(m² K).
    pub window_u_value_in_watt_per_m2_per_kelvin: f64,
    /// The door's U-value, W/(m² K).
    pub door_u_value_in_watt_per_m2_per_kelvin: f64,
    /// The floor's transmission adjustment factor, dimensionless.
    pub floor_adjustment_factor: f64,
    /// `H_Floor`, in W/K.
    pub heat_conductance_floor_in_watt_per_kelvin: f64,
    /// `H_Facade`, in W/K.
    pub heat_conductance_facade_in_watt_per_kelvin: f64,
    /// `H_Roof`, in W/K.
    pub heat_conductance_roof_in_watt_per_kelvin: f64,
    /// `H_Window`, in W/K.
    pub heat_conductance_window_in_watt_per_kelvin: f64,
    /// `H_Door`, in W/K.
    pub heat_conductance_door_in_watt_per_kelvin: f64,
    /// The thermal-bridging conductance, in W/K.
    pub heat_conductance_thermal_bridging_in_watt_per_kelvin: f64,
    /// `H_ve`, the ventilation conductance, in W/K.
    pub heat_conductance_ventilation_in_watt_per_kelvin: f64,
    /// The total transmission conductance, in W/K.
    pub total_heat_conductance_transmission: f64,
    /// The total ventilation conductance, in W/K.
    pub total_heat_conductance_ventilation: f64,
    /// ISO 13790's fixed h_ms, W/(m² K).
    pub heat_transfer_coeff_thermal_mass_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin: f64,
    /// ISO 13790's fixed h_is, W/(m² K).
    pub heat_transfer_coeff_indoor_air_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin: f64,
    /// TABULA `F_w`.
    pub reduction_factor_for_non_perpedicular_radiation: f64,
    /// TABULA `F_f`.
    pub reduction_factor_for_frame_area_fraction_of_window: f64,
    /// TABULA `F_sh_vert`.
    pub reduction_factor_for_external_vertical_shading: f64,
    /// TABULA `g_gl_n`.
    pub total_solar_energy_transmittance_for_perpedicular_radiation: f64,
    /// The apartment count, as Python's `int()` truncates it.
    pub number_of_apartments: i64,
    /// The maximum thermal building demand, in W.
    pub max_thermal_building_demand_in_watt: f64,
    /// `set_reference_data_from_tabula`'s `q_h_nd`: the TABULA reference energy need for heating,
    /// in kWh/(m² a). Only the KPI report reads it, so it is derived beside the other row values, not in the step.
    pub tabula_ref_energy_need_for_heating_reference_in_kilowatthour_per_m2_per_year: f64,
    /// `element_values()` of the five envelope elements.
    pub element_values: BTreeMap<&'static str, ElementValues>,
}

impl BuildingInformation {
    /// `BuildingInformation.__init__`: derive the row lookup, areas, heat-transfer parameters, constants and demand.
    ///
    /// # Errors
    /// A `ValueError` refusal naming the inputs directory or a malformed table, an `IndexError` for an unknown code,
    /// a `KeyError` for an unknown heat-capacity class, or a `ZeroReferenceWindowAreaError` for a row whose
    /// reference window areas are both zero but whose windows are stated per direction or configured.
    pub fn from_config(config: &BuildingConfig, parameters: &SimulationParameters) -> Result<Self, Refusal> {
        let inputs_directory = parameters.inputs_directory.as_deref().ok_or_else(|| {
            Refusal::value_error("The simulation parameters carry no inputs_directory for the TABULA table.")
        })?;
        let table = HousingTable::read(inputs_directory)?;
        Self::from_config_with_table(config, &table)
    }

    /// `BuildingInformation.__init__` over a table the caller already read, as a sizing contribution needs.
    ///
    /// # Errors
    /// The refusals of the TABULA row lookup, the envelope pipeline and the thermal constants.
    pub fn from_config_with_table(config: &BuildingConfig, table: &HousingTable) -> Result<Self, Refusal> {
        let row = table.row_for_code(&config.building_code)?;
        let areas = AreaParameters::derive(config, row)?;
        let heat_transfer = HeatTransferParameters::derive(config, table, row, &areas)?;
        let constants = Constants::derive(config, row, &areas)?;
        let max_demand = max_thermal_building_demand(config, &heat_transfer);
        Ok(Self {
            effective_mass_area_in_m2: constants.effective_mass_area_in_m2,
            total_internal_surface_area_in_m2: constants.total_internal_surface_area_in_m2,
            thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin: constants
                .thermal_capacity_of_building_thermal_mass_in_joule_per_kelvin,
            thermal_capacity_of_building_thermal_mass_in_watthour_per_m2_per_kelvin: constants
                .thermal_capacity_of_building_thermal_mass_in_watthour_per_m2_per_kelvin,
            scaled_conditioned_floor_area_in_m2: areas.scaled_conditioned_floor_area_in_m2,
            conditioned_floor_area_in_m2_tabula_ref: row.number("A_C_Ref")?,
            scaling_factor_according_to_conditioned_living_area: areas
                .scaling_factor_according_to_conditioned_living_area,
            window_scaling_factor: areas.window_scaling_factor,
            floor_area_in_m2: areas.floor_area_in_m2,
            facade_area_in_m2: areas.facade_area_in_m2,
            roof_area_in_m2: areas.roof_area_in_m2,
            window_area_in_m2: areas.window_area_in_m2,
            door_area_in_m2: areas.door_area_in_m2,
            building_total_area_in_m2: areas.building_total_area_in_m2,
            scaled_window_areas_in_m2: areas.scaled_window_areas_in_m2,
            windows_directions: WINDOWS_DIRECTIONS,
            floor_u_value_in_watt_per_m2_per_kelvin: heat_transfer.floor_u_value_in_watt_per_m2_per_kelvin,
            facade_u_value_in_watt_per_m2_per_kelvin: heat_transfer.facade_u_value_in_watt_per_m2_per_kelvin,
            roof_u_value_in_watt_per_m2_per_kelvin: heat_transfer.roof_u_value_in_watt_per_m2_per_kelvin,
            window_u_value_in_watt_per_m2_per_kelvin: heat_transfer.window_u_value_in_watt_per_m2_per_kelvin,
            door_u_value_in_watt_per_m2_per_kelvin: heat_transfer.door_u_value_in_watt_per_m2_per_kelvin,
            floor_adjustment_factor: heat_transfer.floor_adjustment_factor,
            heat_conductance_floor_in_watt_per_kelvin: heat_transfer.heat_conductance_floor_in_watt_per_kelvin,
            heat_conductance_facade_in_watt_per_kelvin: heat_transfer.heat_conductance_facade_in_watt_per_kelvin,
            heat_conductance_roof_in_watt_per_kelvin: heat_transfer.heat_conductance_roof_in_watt_per_kelvin,
            heat_conductance_window_in_watt_per_kelvin: heat_transfer.heat_conductance_window_in_watt_per_kelvin,
            heat_conductance_door_in_watt_per_kelvin: heat_transfer.heat_conductance_door_in_watt_per_kelvin,
            heat_conductance_thermal_bridging_in_watt_per_kelvin: heat_transfer
                .heat_conductance_thermal_bridging_in_watt_per_kelvin,
            heat_conductance_ventilation_in_watt_per_kelvin: heat_transfer
                .heat_conductance_ventilation_in_watt_per_kelvin,
            total_heat_conductance_transmission: heat_transfer.total_heat_conductance_transmission,
            total_heat_conductance_ventilation: heat_transfer.total_heat_conductance_ventilation,
            heat_transfer_coeff_thermal_mass_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin: constants
                .heat_transfer_coeff_thermal_mass_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin,
            heat_transfer_coeff_indoor_air_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin: constants
                .heat_transfer_coeff_indoor_air_and_internal_surface_fixed_value_in_watt_per_m2_per_kelvin,
            reduction_factor_for_non_perpedicular_radiation: constants.reduction_factor_for_non_perpedicular_radiation,
            reduction_factor_for_frame_area_fraction_of_window: constants
                .reduction_factor_for_frame_area_fraction_of_window,
            reduction_factor_for_external_vertical_shading: constants.reduction_factor_for_external_vertical_shading,
            total_solar_energy_transmittance_for_perpedicular_radiation: constants
                .total_solar_energy_transmittance_for_perpedicular_radiation,
            number_of_apartments: constants.number_of_apartments,
            max_thermal_building_demand_in_watt: max_demand,
            tabula_ref_energy_need_for_heating_reference_in_kilowatthour_per_m2_per_year: row.number("q_h_nd")?,
            element_values: heat_transfer.element_values,
        })
    }

    /// `BuildingInformation.cellar_code_of`: the `Code_CellarCond` of the first row a building code names.
    ///
    /// # Errors
    /// A `ValueError` naming a building code no row of the shipped table carries.
    pub fn cellar_code_of(table: &HousingTable, building_code: &str) -> Result<String, Refusal> {
        let row = table.rows.iter().find(|row| row.code == building_code.as_bytes()).ok_or_else(|| {
            Refusal::value_error(format!(
                "No TABULA row has the building code {}, so it states no cellar code.",
                py_str_repr(building_code)
            ))
        })?;
        Ok(String::from_utf8_lossy(&row.cellar_code).to_string())
    }

    /// `BuildingInformation.technical_room_location_of_cellar_code`: an unheated cellar alone gives an unheated space.
    ///
    /// # Errors
    /// A `ValueError` listing the known cellar codes for a code the table does not know.
    pub fn technical_room_location_of_cellar_code(cellar_code: &str) -> Result<InstallationLocation, Refusal> {
        let location = match cellar_code {
            "N" => InstallationLocation::UnheatedSpace,
            "C" | "P" | "-" | "NI" | "0" => InstallationLocation::HeatedZone,
            _ => {
                let known = KNOWN_CELLAR_CODES.iter().map(|code| py_str_repr(code)).collect::<Vec<_>>().join(", ");
                return Err(Refusal::value_error(format!(
                    "The TABULA cellar code {} is unknown, so the technical room's location cannot be derived from \
                     it. The known codes are {known}; pin the building's technical_room_location instead.",
                    py_str_repr(cellar_code)
                )));
            }
        };
        Ok(location)
    }
}

/// `COUNTRY_CODE_PATTERN` and `NATIONAL_CODE_PATTERN`: the country prefix and whether a code is a national row.
fn country_code(code: &str) -> Option<(&str, bool)> {
    let bytes = code.as_bytes();
    if bytes.len() < 3 || !bytes[0].is_ascii_uppercase() || !bytes[1].is_ascii_uppercase() || bytes[2] != b'.' {
        return None;
    }
    let national = bytes.len() >= 5 && bytes[3] == b'N' && bytes[4] == b'.';
    Some((&code[..2], national))
}

/// `VARIANT_CODE_PATTERN`: the last three digits after a dot, as a TABULA refurbishment variant.
fn variant_of(code: &str) -> Option<&str> {
    let bytes = code.as_bytes();
    if bytes.len() < 4 || bytes[bytes.len() - 4] != b'.' {
        return None;
    }
    let variant = &code[code.len() - 3..];
    variant.bytes().all(|digit| digit.is_ascii_digit()).then_some(variant)
}

/// `_left_associated_float_sum`: a chain of `+` operators, not Python 3.12's compensated `sum`.
fn left_associated_float_sum(values: impl IntoIterator<Item = f64>) -> f64 {
    let mut total = 0.0;
    for value in values {
        total += value;
    }
    total
}

/// The header's position of one TABULA column, or `frame.columns.get_loc`'s `KeyError`.
fn column_position(header: &[Vec<u8>], name: &'static str, path: &Path) -> Result<usize, Refusal> {
    header
        .iter()
        .position(|field| field.as_slice() == name.as_bytes())
        .ok_or_else(|| Refusal::new("KeyError", format!("The TABULA table {} has no column {name:?}.", path.display())))
}

/// `pandas.read_csv`'s field split: a quoted field may hold semicolons and doubled quotes, and an empty field is NaN.
fn split_fields(line: &[u8], path: &Path, line_number: usize) -> Result<Vec<Vec<u8>>, Refusal> {
    let mut fields = Vec::new();
    let mut field: Vec<u8> = Vec::new();
    let mut quoted = false;
    let mut position = 0;
    while position < line.len() {
        let byte = line[position];
        if quoted {
            if byte == b'"' {
                if line.get(position + 1) == Some(&b'"') {
                    field.push(b'"');
                    position += 2;
                } else {
                    quoted = false;
                    position += 1;
                }
            } else {
                field.push(byte);
                position += 1;
            }
        } else if byte == b'"' && field.is_empty() {
            quoted = true;
            position += 1;
        } else if byte == b';' {
            fields.push(std::mem::take(&mut field));
            position += 1;
        } else {
            field.push(byte);
            position += 1;
        }
    }
    if quoted {
        return Err(malformed_row(path, line_number, "an unterminated quoted field"));
    }
    fields.push(field);
    Ok(fields)
}

/// `pandas.read_csv`'s number reader: decimal commas, an empty field as NaN, and correctly rounded floats.
fn parse_number(field: &[u8], column: &str, path: &Path, line_number: usize) -> Result<f64, Refusal> {
    let field = trimmed(field);
    if field.is_empty() {
        return Ok(f64::NAN);
    }
    let ascii: Vec<u8> = field.iter().map(|byte| if *byte == b',' { b'.' } else { *byte }).collect();
    let text =
        String::from_utf8(ascii).map_err(|_| malformed_row(path, line_number, &format!("{column} is not UTF-8")))?;
    text.parse::<f64>()
        .map_err(|_| malformed_row(path, line_number, &format!("{column} holds {text:?}, which is not a number")))
}

/// The field without surrounding ASCII whitespace, as a CSV float reader accepts.
fn trimmed(field: &[u8]) -> &[u8] {
    let start = field.iter().position(|byte| !byte.is_ascii_whitespace()).unwrap_or(field.len());
    let end = field.iter().rposition(|byte| !byte.is_ascii_whitespace()).map_or(start, |last| last + 1);
    &field[start..end]
}

/// A line without its CR of a CRLF ending.
fn strip_line_ending(line: &[u8]) -> &[u8] {
    if line.last() == Some(&b'\r') {
        &line[..line.len() - 1]
    } else {
        line
    }
}

/// A `ValueError` naming the table, line and reason a row could not be read.
fn malformed_row(path: &Path, line_number: usize, reason: &str) -> Refusal {
    Refusal::value_error(format!("The TABULA table {} on line {line_number}: {reason}.", path.display()))
}

/// The absolute path of the shipped TABULA table below a run's inputs directory.
pub fn housing_path(inputs_directory: &str) -> PathBuf {
    Path::new(inputs_directory).join(HOUSING_RELATIVE_PATH)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The cellar-code table gives an unheated space only to an unheated cellar, and refuses a foreign code.
    #[test]
    fn cellar_codes_decide_the_technical_room_location() {
        assert_eq!(
            BuildingInformation::technical_room_location_of_cellar_code("N").expect("an unheated cellar"),
            InstallationLocation::UnheatedSpace
        );
        assert_eq!(
            BuildingInformation::technical_room_location_of_cellar_code("-").expect("no cellar"),
            InstallationLocation::HeatedZone
        );
        let refusal = BuildingInformation::technical_room_location_of_cellar_code("?").expect_err("an unknown code");
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("known codes"), "{}", refusal.message);
    }
}
