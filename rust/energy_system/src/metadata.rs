//! `hisim/energy_system/metadata.py`: the reproduction block a generated record carries.
//!
//! The version is given by the caller, so a record does not depend on the package's installed metadata. The commit is
//! read from the checkout the run starts from: git must report a repository whose top level is the working directory,
//! or the field is `null`. The two source paths are written relative to that directory when they lie below it. There is
//! deliberately no timestamp: an unchanged system regenerates an unchanged record.

use std::path::{Component, Path, PathBuf};
use std::process::Command;

use serde_json::{json, Value};

/// `RunMetadata`: the version, the commit and the two input files of a run.
pub struct RunMetadata;

impl RunMetadata {
    /// `DISTRIBUTION_NAME`: the Python distribution whose version the header names.
    pub const DISTRIBUTION_NAME: &'static str = "hisim";
    /// `UNKNOWN_VERSION`: the version a source checkout that was never installed reports.
    pub const UNKNOWN_VERSION: &'static str = "unknown";
    /// `HISIM_VERSION_KEY`: the version of HiSim that wrote the record.
    pub const HISIM_VERSION_KEY: &'static str = "hisim_version";
    /// `GIT_COMMIT_KEY`: the commit of the checkout that wrote it, or `null`.
    pub const GIT_COMMIT_KEY: &'static str = "git_commit";
    /// `SOURCE_ENERGY_SYSTEM_KEY`: the energy-system file the run started from.
    pub const SOURCE_ENERGY_SYSTEM_KEY: &'static str = "source_energy_system";
    /// `SOURCE_SIMULATION_PARAMETERS_KEY`: the parameters file the run used.
    pub const SOURCE_SIMULATION_PARAMETERS_KEY: &'static str = "source_simulation_parameters";
    /// `SOURCE_KEY_PREFIX`: the two keys a re-run legitimately changes.
    pub const SOURCE_KEY_PREFIX: &'static str = "source_";

    /// `RunMetadata.hisim_version`: the version the caller's run names in the header and metadata.
    #[must_use]
    pub fn hisim_version(version: &str) -> String {
        if version.is_empty() {
            String::from(Self::UNKNOWN_VERSION)
        } else {
            version.to_string()
        }
    }

    /// `RunMetadata.git_commit`: the commit of the HiSim checkout the run starts from.
    ///
    /// An unrelated working tree, a missing git executable or a failing query all give `None`, as Python's metadata
    /// refuses to report a commit it cannot attribute to HiSim's own checkout.
    #[must_use]
    pub fn git_commit() -> Option<String> {
        let root = std::env::current_dir().ok()?;
        let toplevel = Self::run_git(&root, &["rev-parse", "--show-toplevel"])?;
        let left = std::fs::canonicalize(&root).ok()?;
        let right = std::fs::canonicalize(toplevel.trim()).ok()?;
        if left != right {
            return None;
        }
        Self::run_git(&root, &["rev-parse", "HEAD"])
    }

    /// `RunMetadata._run_git`: one fixed-argument query, with every failure collapsed to `None`.
    fn run_git(directory: &Path, arguments: &[&str]) -> Option<String> {
        let completed = Command::new("git").args(arguments).current_dir(directory).output().ok()?;
        if !completed.status.success() {
            return None;
        }
        let text = String::from_utf8(completed.stdout).ok()?.trim().to_string();
        (!text.is_empty()).then_some(text)
    }

    /// `RunMetadata.collect`: the metadata block, with its keys in the order a record writes them.
    #[must_use]
    pub fn collect(
        version: &str,
        source_energy_system: &str,
        source_simulation_parameters: &str,
    ) -> Vec<(String, Value)> {
        vec![
            (String::from(Self::HISIM_VERSION_KEY), json!(Self::hisim_version(version))),
            (String::from(Self::GIT_COMMIT_KEY), Self::git_commit().map_or(Value::Null, Value::String)),
            (String::from(Self::SOURCE_ENERGY_SYSTEM_KEY), json!(Self::describe_source(source_energy_system))),
            (
                String::from(Self::SOURCE_SIMULATION_PARAMETERS_KEY),
                json!(Self::describe_source(source_simulation_parameters)),
            ),
        ]
    }

    /// `RunMetadata.without_sources`: drop the two keys naming the run's input files.
    #[must_use]
    pub fn without_sources(metadata: &[(String, Value)]) -> Vec<(String, Value)> {
        metadata.iter().filter(|(key, _)| !key.starts_with(Self::SOURCE_KEY_PREFIX)).cloned().collect()
    }

    /// `RunMetadata.describe_source`: a path below the working directory, or its bare file name.
    #[must_use]
    pub fn describe_source(path: &str) -> String {
        if path.is_empty() {
            return String::new();
        }
        let written = Path::new(path);
        let basename = || written.file_name().map_or_else(String::new, |name| name.to_string_lossy().to_string());
        let Ok(directory) = std::env::current_dir() else { return basename() };
        let absolute = if written.is_absolute() { written.to_path_buf() } else { directory.join(written) };
        match relative_path(&absolute, &directory) {
            Some(relative) if !relative.starts_with("..") => relative,
            _ => basename(),
        }
    }
}

/// `os.path.relpath` for a path below the working directory, spelled with `/` as Python does on this machine.
fn relative_path(path: &Path, directory: &Path) -> Option<String> {
    let parts = |value: &Path| {
        value
            .components()
            .filter_map(|component| match component {
                Component::Normal(name) => Some(name.to_string_lossy().to_string()),
                _ => None,
            })
            .collect::<Vec<_>>()
    };
    let target = parts(path);
    let base = parts(directory);
    let shared = target.iter().zip(&base).take_while(|(left, right)| left == right).count();
    if shared < base.len() {
        return None;
    }
    let mut result = PathBuf::new();
    result.push(vec![".."; base.len().saturating_sub(shared)].join("/"));
    result.push(target[shared..].join("/"));
    Some(result.to_string_lossy().to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The caller's version names the record's version, and an empty one degrades to Python's unknown version.
    #[test]
    fn the_version_is_the_one_the_run_was_given() {
        assert_eq!(RunMetadata::hisim_version("1.2.4"), "1.2.4");
        assert_eq!(RunMetadata::hisim_version(""), RunMetadata::UNKNOWN_VERSION);
    }

    /// A relative path below the working directory stays relative, and an absent path stays empty.
    #[test]
    fn source_paths_are_written_as_a_reader_would_name_them() {
        assert_eq!(RunMetadata::describe_source(""), "");
        assert_eq!(
            RunMetadata::describe_source("energy_systems/example.energy_system.yaml"),
            "energy_systems/example.energy_system.yaml"
        );
    }

    /// Comparing two records for equality drops only the two source keys.
    #[test]
    fn without_sources_drops_the_input_file_names() {
        let block = RunMetadata::collect("test", "a.yaml", "");
        assert_eq!(block.len(), 4);
        let without = RunMetadata::without_sources(&block);
        assert_eq!(without.len(), 2);
        assert_eq!(without[0].0, RunMetadata::HISIM_VERSION_KEY);
        assert_eq!(without[1].0, RunMetadata::GIT_COMMIT_KEY);
    }

    /// A commit, when git can name its own checkout, is a full hash rather than a branch name.
    #[test]
    fn a_commit_is_a_hash_or_no_answer_at_all() {
        if let Some(commit) = RunMetadata::git_commit() {
            assert_eq!(commit.len(), 40);
            assert!(commit.chars().all(|character| character.is_ascii_hexdigit()));
        }
    }
}
