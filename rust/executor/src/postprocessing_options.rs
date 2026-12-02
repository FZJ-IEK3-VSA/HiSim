//! `hisim/postprocessingoptions.py`: the post-processing options a pure Rust run mirrors.
//!
//! `PostProcessor.run` reads `ppdt.post_processing_options`: `COMPUTE_OPEX` and `COMPUTE_CAPEX` write the two cost
//! tables, `COMPUTE_KPIS` builds the `KpiGenerator`, and `WRITE_KPIS_TO_JSON` writes the tag-sorted collection.
//! `PLOT_SANKEY` with computed KPIs also implies that file. The options are those `SimulationParametersReader` reads
//! (`hisim_wiring::executor`, every member of the generated `hisim_component::PostProcessingOptions`), so a run asking
//! for an option the Rust path does not mirror still reads the same parameters file.

use hisim_component::{PostProcessingOptions, Refusal, WireEnum};
use hisim_wiring::executor::SimulationParametersReader;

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
    /// The options `SimulationParametersReader.read` decodes from a parameters file, as `PostProcessor.run` asks for
    /// them.
    ///
    /// # Errors
    /// The reader's `EnergySystemFormatError: EF-07` for a file it refuses: an unknown option, `PLOT_SANKEY` without
    /// `COMPUTE_KPIS`, or any other malformed parameter.
    pub fn of_parameters(parameters_text: &str) -> Result<Self, Refusal> {
        let parameters = SimulationParametersReader::read(parameters_text)?;
        let mut options = Self::default();
        for name in &parameters.post_processing_options {
            match PostProcessingOptions::from_wire(name) {
                Some(PostProcessingOptions::ComputeOpex) => options.compute_opex = true,
                Some(PostProcessingOptions::ComputeCapex) => options.compute_capex = true,
                Some(PostProcessingOptions::ComputeKpis) => options.compute_kpis = true,
                Some(PostProcessingOptions::WriteKpisToJson) => options.write_kpis_to_json = true,
                Some(PostProcessingOptions::PlotSankey) => options.plot_sankey = true,
                _ => {}
            }
        }
        Ok(options)
    }

    /// `PostProcessor.writes_all_kpis`: `WRITE_KPIS_TO_JSON`, or `PLOT_SANKEY` with computed KPIs.
    #[must_use]
    pub fn writes_all_kpis(&self) -> bool {
        self.write_kpis_to_json || (self.plot_sankey && self.compute_kpis)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The options of a one-day window whose parameters file also writes `options`, a YAML line or nothing.
    fn of(options: &str) -> Result<RunOptions, Refusal> {
        RunOptions::of_parameters(&format!(
            "start_date: \"2021-01-01T00:00:00\"\nend_date: \"2021-01-02T00:00:00\"\nseconds_per_timestep: 900\n{options}\n"
        ))
    }

    /// The golden run's four options set the four steps in `PostProcessor.run`'s order and ask for the file.
    #[test]
    fn the_four_golden_options_are_read_by_their_member_names() {
        let text =
            "post_processing_options:\n  - COMPUTE_OPEX\n  - COMPUTE_CAPEX\n  - COMPUTE_KPIS\n  - WRITE_KPIS_TO_JSON";
        let options = of(text).expect("the golden options");
        assert!(options.compute_opex && options.compute_capex && options.compute_kpis && options.write_kpis_to_json);
        assert!(options.writes_all_kpis());
    }

    /// An option the Rust path does not mirror is still a member of Python's enum and does not ask for any step.
    #[test]
    fn another_python_option_is_accepted_without_asking_for_a_rust_step() {
        let options = of("post_processing_options: [EXPORT_TO_CSV]").expect("a known option");
        assert_eq!(options, RunOptions::default());
        assert!(!options.writes_all_kpis());
    }

    /// A name outside Python's enum is an `EF-07` refusal, and a Sankey without KPIs is refused by the reader.
    #[test]
    fn an_unknown_option_and_a_sankey_without_kpis_are_refused() {
        let unknown = of("post_processing_options: [NOT_AN_OPTION]").expect_err("an unknown option");
        assert_eq!(unknown.class_name, "EnergySystemFormatError");
        assert!(unknown.message.contains("EF-07"), "{}", unknown.message);
        let sankey = of("post_processing_options: [PLOT_SANKEY]").expect_err("a Sankey without KPIs");
        assert_eq!(sankey.class_name, "EnergySystemFormatError");
        assert!(sankey.message.contains("COMPUTE_KPIS"), "{}", sankey.message);
    }

    /// A Sankey with computed KPIs implies `all_kpis.json`, and a run without any option writes no file.
    #[test]
    fn a_sankey_with_kpis_implies_the_file_and_an_empty_run_does_not() {
        let options = of("post_processing_options: [PLOT_SANKEY, COMPUTE_KPIS]").expect("a Sankey with KPIs");
        assert!(options.writes_all_kpis());
        assert!(!of("").expect("no options").writes_all_kpis());
    }
}
