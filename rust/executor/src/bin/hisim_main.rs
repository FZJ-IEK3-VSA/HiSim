//! `hisim/hisim_main.py` for the run without Python (spec §4.10, bead 4fhq.38): an authored energy-system file and its
//! simulation parameters configured, sized, planned, run and post-processed in Rust, ending in `all_kpis.json`.
//!
//! ```text
//! hisim_main <energy_system.yaml> <simulation.yaml> [result directory]
//! ```
//!
//! The `${var}` roots are this installation's, found as `PathResolver.get_default_roots` finds them
//! ([`RunPaths::discover`]). The cache directories are those `SimulationParameters.cache_locations` resolves for a
//! parameters file that names none: `HISIM_CACHE_DIRECTORIES` (separated by the platform's path separator), else
//! the default cache below the inputs directory. The run reads the prepared data Python filed there (bead 4fhq.53); a
//! cold cache is refused by the component that misses its entry. The result directory defaults to `results` below the
//! working directory. Each stage's wall time is written to standard error.

use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Instant;

use hisim_component::Refusal;
use hisim_config::RunPaths;
use hisim_executor::{all_kpis_of_planned, planned_authored_of, Machine};
use hisim_postprocessing::ALL_KPIS_FILE_NAME;

/// `SettingsVariables.DIRECTORIES`: the ordered cache directories of this machine.
const CACHE_DIRECTORIES_VARIABLE: &str = "HISIM_CACHE_DIRECTORIES";

/// The command line: the two files a user writes and the directory the run writes into.
struct Arguments {
    /// The authored energy-system file.
    energy_system: PathBuf,
    /// The simulation-parameters file.
    simulation: PathBuf,
    /// The directory `all_kpis.json` is written to.
    result_directory: PathBuf,
}

impl Arguments {
    /// The arguments after the program's name, or the usage line.
    fn parse(arguments: &[String]) -> Result<Self, String> {
        match arguments {
            [energy_system, simulation] => Ok(Self {
                energy_system: energy_system.into(),
                simulation: simulation.into(),
                result_directory: PathBuf::from("results"),
            }),
            [energy_system, simulation, result_directory] => Ok(Self {
                energy_system: energy_system.into(),
                simulation: simulation.into(),
                result_directory: result_directory.into(),
            }),
            _ => Err(String::from("usage: hisim_main <energy_system.yaml> <simulation.yaml> [result directory]")),
        }
    }
}

/// `CacheSettings.resolve_directories` for parameters that name no directory: the variable's list, else the default.
fn cache_directories(paths: &RunPaths) -> Vec<String> {
    let listed: Vec<String> = std::env::var_os(CACHE_DIRECTORIES_VARIABLE)
        .map(|value| std::env::split_paths(&value).filter(|path| !path.as_os_str().is_empty()).collect::<Vec<_>>())
        .unwrap_or_default()
        .into_iter()
        .map(|path| path.to_string_lossy().into_owned())
        .collect();
    if listed.is_empty() {
        vec![paths.cache_directory().to_owned()]
    } else {
        listed
    }
}

/// Read one input file, refused as Python's `open` refuses it.
fn read(path: &PathBuf) -> Result<String, Refusal> {
    std::fs::read_to_string(path)
        .map_err(|problem| Refusal::new("FileNotFoundError", format!("{}: {problem}", path.display())))
}

/// The run: read, plan, run and post-process, write the file; every stage's wall time on standard error.
fn run(arguments: &Arguments) -> Result<(), Refusal> {
    let started = Instant::now();
    let file_text = read(&arguments.energy_system)?;
    let parameters_text = read(&arguments.simulation)?;
    let paths = RunPaths::discover()?;
    let machine =
        Machine { cache_directories: cache_directories(&paths), inputs_directory: paths.inputs_directory().to_owned() };
    let planned = planned_authored_of(&file_text, &parameters_text, &paths.roots_json()?, &machine)?;
    let planned_at = started.elapsed();
    let text = all_kpis_of_planned(planned)?;
    let finished_at = started.elapsed();
    std::fs::create_dir_all(&arguments.result_directory)
        .map_err(|problem| Refusal::new("OSError", format!("{}: {problem}", arguments.result_directory.display())))?;
    let target = arguments.result_directory.join(ALL_KPIS_FILE_NAME);
    if !text.is_empty() {
        std::fs::write(&target, &text)
            .map_err(|problem| Refusal::new("OSError", format!("{}: {problem}", target.display())))?;
    }
    let written_at = started.elapsed();
    eprintln!(
        "configured, sized and planned in {:.2} s; run and post-processed in {:.2} s; {} in {:.2} s",
        planned_at.as_secs_f64(),
        (finished_at - planned_at).as_secs_f64(),
        if text.is_empty() { String::from("no all_kpis.json asked for") } else { target.display().to_string() },
        written_at.as_secs_f64(),
    );
    Ok(())
}

fn main() -> ExitCode {
    let given: Vec<String> = std::env::args().skip(1).collect();
    let arguments = match Arguments::parse(&given) {
        Ok(arguments) => arguments,
        Err(usage) => {
            eprintln!("{usage}");
            return ExitCode::from(2);
        }
    };
    match run(&arguments) {
        Ok(()) => ExitCode::SUCCESS,
        Err(refusal) => {
            eprintln!("{}: {}", refusal.class_name, refusal.message);
            ExitCode::FAILURE
        }
    }
}
