//! `hisim/postprocessingoptions.py`: the post-processing options a pure Rust run mirrors.
//!
//! `PostProcessor.run` reads `ppdt.post_processing_options`: `COMPUTE_OPEX` and `COMPUTE_CAPEX` write the two cost
//! tables, `COMPUTE_KPIS` builds the `KpiGenerator`, and `WRITE_KPIS_TO_JSON` writes the tag-sorted collection.
//! `PLOT_SANKEY` with computed KPIs also implies that file. The reader accepts every member name Python's enum
//! declares (`hisim_component::PostProcessingOptions`, generated from it), so a run asking for an option the Rust path
//! does not mirror still reads the same parameters file.

use hisim_component::{PostProcessingOptions, Refusal, WireEnum};
use hisim_wiring::document::{self, ScalarVocabulary, YamlValue};
use hisim_wiring::energy_system_errors::{
    format_refusal_with_alternatives, refusal, EnergySystemErrorId, ENERGY_SYSTEM_FORMAT_ERROR,
};

/// The name of the parameters file in a refusal's location, as `SimulationParametersReader.read` writes it.
const PARAMETERS_ORIGIN: &str = "realized.simulation.yaml";
/// The key of the post-processing options in a parameters file.
const OPTIONS_KEY: &str = "post_processing_options";

/// The post-processing options of one run that a pure Rust post-processing mirrors or implies.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub struct RunOptions {
    /// `COMPUTE_OPEX`: write the operational cost table before the KPI generator reads it.
    pub compute_opex: bool,
    /// `COMPUTE_CAPEX`: write the capital cost table before the KPI generator reads it.
    pub compute_capex: bool,
    /// `COMPUTE_KPIS`: gather every component's entries and run the general and cost KPIs.
    pub compute_kpis: bool,
    /// `WRITE_KPIS_TO_JSON`: write the tag-sorted KPI collection as `all_kpis.json`.
    pub write_kpis_to_json: bool,
    /// `PLOT_SANKEY`: implies the file when KPIs were computed, as its caption reads the collection.
    pub plot_sankey: bool,
}

impl RunOptions {
    /// `SimulationParametersReader.build`'s reading of the options from their member names.
    ///
    /// # Errors
    /// An `EnergySystemFormatError: EF-07` refusal for a file that is no mapping, an option block that is no list,
    /// a name that belongs to no option, or `PLOT_SANKEY` without `COMPUTE_KPIS`.
    pub fn of_parameters(parameters_text: &str) -> Result<Self, Refusal> {
        let parsed = document::parse_text(parameters_text, PARAMETERS_ORIGIN, ScalarVocabulary::Safe)?;
        let values = parsed.as_mapping().ok_or_else(|| malformed("the document is not a mapping."))?;
        let written = match document::get(values, OPTIONS_KEY) {
            None | Some(YamlValue::Null) => &[][..],
            Some(YamlValue::Sequence(entries)) => entries.as_slice(),
            Some(other) => return Err(malformed(&format!("{OPTIONS_KEY} must be a list, not {}.", other.type_name()))),
        };
        let mut options = Self::default();
        for entry in written {
            let written = match entry {
                YamlValue::String(name) => name.clone(),
                other => other.python_repr(),
            };
            let Some(option) = PostProcessingOptions::from_wire(&written) else {
                let alternatives: Vec<String> =
                    PostProcessingOptions::MEMBERS.iter().map(|member| member.name().to_owned()).collect();
                return Err(format_refusal_with_alternatives(
                    EnergySystemErrorId::MALFORMED_BLOCK,
                    PARAMETERS_ORIGIN,
                    format!("'{written}' is not a post-processing option."),
                    &alternatives,
                    "options",
                    Some(&written),
                ));
            };
            match option {
                PostProcessingOptions::ComputeOpex => options.compute_opex = true,
                PostProcessingOptions::ComputeCapex => options.compute_capex = true,
                PostProcessingOptions::ComputeKpis => options.compute_kpis = true,
                PostProcessingOptions::WriteKpisToJson => options.write_kpis_to_json = true,
                PostProcessingOptions::PlotSankey => options.plot_sankey = true,
                _ => {}
            }
        }
        if options.plot_sankey && !options.compute_kpis {
            return Err(malformed(
                "PLOT_SANKEY draws the Sankey figure from the run's KPIs, so it requires COMPUTE_KPIS; add \
                 COMPUTE_KPIS or drop PLOT_SANKEY.",
            ));
        }
        Ok(options)
    }

    /// `PostProcessor.writes_all_kpis`: `WRITE_KPIS_TO_JSON`, or `PLOT_SANKEY` with computed KPIs.
    #[must_use]
    pub fn writes_all_kpis(&self) -> bool {
        self.write_kpis_to_json || (self.plot_sankey && self.compute_kpis)
    }
}

/// One malformed parameter block, as Python's `EF-07` reports it.
fn malformed(problem: &str) -> Refusal {
    refusal(ENERGY_SYSTEM_FORMAT_ERROR, EnergySystemErrorId::MALFORMED_BLOCK, PARAMETERS_ORIGIN, problem)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The golden run's four options set the four steps in `PostProcessor.run`'s order and ask for the file.
    #[test]
    fn the_four_golden_options_are_read_by_their_member_names() {
        let text =
            "post_processing_options:\n  - COMPUTE_OPEX\n  - COMPUTE_CAPEX\n  - COMPUTE_KPIS\n  - WRITE_KPIS_TO_JSON\n";
        let options = RunOptions::of_parameters(text).expect("the golden options");
        assert!(options.compute_opex && options.compute_capex && options.compute_kpis && options.write_kpis_to_json);
        assert!(options.writes_all_kpis());
    }

    /// An option the Rust path does not mirror is still a member of Python's enum and does not ask for any step.
    #[test]
    fn another_python_option_is_accepted_without_asking_for_a_rust_step() {
        let options = RunOptions::of_parameters("post_processing_options: [EXPORT_TO_CSV]").expect("a known option");
        assert_eq!(options, RunOptions::default());
        assert!(!options.writes_all_kpis());
    }

    /// A name outside Python's enum is an `EF-07` refusal, and a Sankey without KPIs is refused by the reader.
    #[test]
    fn an_unknown_option_and_a_sankey_without_kpis_are_refused() {
        let unknown =
            RunOptions::of_parameters("post_processing_options: [NOT_AN_OPTION]").expect_err("an unknown option");
        assert_eq!(unknown.class_name, "EnergySystemFormatError");
        assert!(unknown.message.contains("EF-07"), "{}", unknown.message);
        let sankey =
            RunOptions::of_parameters("post_processing_options: [PLOT_SANKEY]").expect_err("a Sankey without KPIs");
        assert_eq!(sankey.class_name, "EnergySystemFormatError");
        assert!(sankey.message.contains("COMPUTE_KPIS"), "{}", sankey.message);
    }

    /// A Sankey with computed KPIs implies `all_kpis.json`, and a run without any option writes no file.
    #[test]
    fn a_sankey_with_kpis_implies_the_file_and_an_empty_run_does_not() {
        let options = RunOptions::of_parameters("post_processing_options: [PLOT_SANKEY, COMPUTE_KPIS]")
            .expect("a Sankey with KPIs");
        assert!(options.writes_all_kpis());
        assert!(!RunOptions::of_parameters("{}").expect("no options").writes_all_kpis());
    }
}
