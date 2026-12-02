//! `hisim/energy_system/path_resolver.py`: `PathResolver` and `PathFieldCodec.resolve`.
//!
//! A record writes a path field as `${var}/rest`, and the run is given the directories its variables stand for.
//! Expansion is textual, then `os.path.normpath` collapses the duplicate separator a root plus a slash can make.
//! An unregistered variable is `EF-04`: `PathResolver.resolve` raises a format error, which the binding rules wrap as
//! an `EnergySystemClassBindingError`, so the refusal below already carries the class a caller compares.

use std::collections::BTreeMap;

use hisim_component::Refusal;
use regex::Regex;
use serde_json::Value;

use crate::document::YamlValue;
use crate::energy_system_errors::{CatalogueRefusal, EnergySystemErrorId, ENERGY_SYSTEM_CLASS_BINDING_ERROR};

/// `PathResolver.REFERENCE_PATTERN`: one `${name}` reference, whose name is an identifier-like variable.
const REFERENCE_PATTERN: &str = r"\$\{([A-Za-z0-9_]+)\}";

/// `PathResolver`: the roots, normalized to absolute paths, and the one reference pattern.
#[derive(Debug, Clone)]
pub struct PathResolver {
    /// The registered roots by variable name, sorted so an error's alternatives are deterministic.
    roots: BTreeMap<String, String>,
    /// The compiled `${name}` pattern, owned by the resolver rather than module state.
    references: Regex,
}

impl PathResolver {
    /// `PathResolver(dict(roots))`, from the JSON object of variable name to directory a run is given.
    ///
    /// # Errors
    /// A `ValueError` refusal if the roots are not a JSON object of strings, the process has no working directory
    /// while a relative root needs one, or the compiled-in reference pattern is malformed.
    pub fn parse(roots_json: &str) -> Result<Self, Refusal> {
        let written: BTreeMap<String, String> = serde_json::from_str(roots_json).map_err(|problem| {
            Refusal::value_error(format!("the path roots are not a JSON object of strings: {problem}."))
        })?;
        let mut roots = BTreeMap::new();
        for (name, path) in written {
            roots.insert(name, abspath(&path)?);
        }
        let references = Regex::new(REFERENCE_PATTERN)
            .map_err(|problem| Refusal::value_error(format!("the path reference pattern is malformed: {problem}")))?;
        Ok(Self { roots, references })
    }

    /// `PathResolver.resolve`: substitute every `${var}`, then normalize separators and `.`/`..` segments.
    ///
    /// # Errors
    /// An `EnergySystemClassBindingError: EF-04` refusal when a reference names no registered root.
    pub fn resolve(&self, stored_path: &str) -> Result<String, Refusal> {
        let mut expanded = String::with_capacity(stored_path.len());
        let mut copied = 0;
        for captures in self.references.captures_iter(stored_path) {
            let reference =
                captures.get(0).ok_or_else(|| Refusal::value_error("a path reference match has no whole match."))?;
            let name =
                captures.get(1).ok_or_else(|| Refusal::value_error("a path reference match has no variable name."))?;
            expanded.push_str(&stored_path[copied..reference.start()]);
            let root = self.root(name.as_str(), stored_path)?;
            expanded.push_str(root);
            copied = reference.end();
        }
        expanded.push_str(&stored_path[copied..]);
        Ok(normpath(&expanded))
    }

    /// `PathResolver.symbolize`: turn an absolute path below a registered root into a `${var}` reference.
    ///
    /// A path that already carries a reference or is relative is returned unchanged; the longest matching root wins,
    /// ties are broken by the variable's name. Symbolization is total and never raises, unlike [`Self::resolve`].
    /// An authored file's paths are already portable, so this is the identity for every field it writes.
    pub fn symbolize(&self, path: &str) -> String {
        if self.references.is_match(path) || !path.starts_with('/') {
            return path.to_string();
        }
        let candidate = normpath(path);
        let mut roots: Vec<(&String, &String)> = self.roots.iter().collect();
        roots.sort_by(|left, right| right.1.len().cmp(&left.1.len()).then_with(|| left.0.cmp(right.0)));
        for (name, root) in roots {
            if candidate == *root {
                return format!("${{{name}}}");
            }
            if let Some(relative) = candidate.strip_prefix(&format!("{root}/")) {
                return format!("${{{name}}}/{relative}");
            }
        }
        path.to_string()
    }

    /// One registered root, or the catalogue refusal that lists every variable the run registered.
    fn root<'a>(&'a self, name: &str, stored_path: &str) -> Result<&'a str, Refusal> {
        if let Some(root) = self.roots.get(name) {
            return Ok(root);
        }
        let alternatives: Vec<String> = self.roots.keys().cloned().collect();
        let message = CatalogueRefusal::new(
            EnergySystemErrorId::UNRESOLVABLE_PATH_VARIABLE,
            stored_path,
            format!("the path reference '${{{name}}}' names no registered path variable."),
        )
        .with_alternatives(alternatives.iter().cloned(), "path variables", Some(name))
        .with_remedy("Register the variable on the PathResolver before loading this file.")
        .message();
        Err(Refusal::new(ENERGY_SYSTEM_CLASS_BINDING_ERROR, message))
    }
}

/// `PathFieldCodec.resolve`: a non-empty string path field is expanded; every other value passes through.
///
/// # Errors
/// An `EnergySystemClassBindingError: EF-04` refusal for an unregistered variable, or an `EnergySystemFormatError`
/// refusal for a float JSON cannot carry.
pub fn resolve_path_field(value: &YamlValue, location: &str, resolver: &PathResolver) -> Result<Value, Refusal> {
    match value {
        YamlValue::String(path) if !path.is_empty() => Ok(Value::String(resolver.resolve(path)?)),
        _ => value.to_json(location),
    }
}

/// `PathFieldCodec.symbolize`: a non-empty string path field as the portable spelling a record writes.
pub fn symbolize_path_field(value: &Value, resolver: &PathResolver) -> Value {
    match value {
        Value::String(path) if !path.is_empty() => Value::String(resolver.symbolize(path)),
        _ => value.clone(),
    }
}

/// `os.path.abspath`: make a relative root absolute against the process's working directory, lexically.
fn abspath(path: &str) -> Result<String, Refusal> {
    if path.starts_with('/') {
        return Ok(normpath(path));
    }
    let cwd = std::env::current_dir().map_err(|problem| {
        Refusal::value_error(format!("the working directory of a path root is unavailable: {problem}"))
    })?;
    Ok(normpath(&format!("{}/{path}", cwd.to_string_lossy())))
}

/// `posixpath.normpath`: collapse empty and `.` segments, resolve `..` lexically, and keep relative paths relative.
fn normpath(path: &str) -> String {
    let absolute = path.starts_with('/');
    let double_slash = path.starts_with("//") && !path.starts_with("///");
    let mut parts: Vec<&str> = Vec::new();
    for part in path.split('/') {
        match part {
            "" | "." => {}
            ".." if parts.last().is_some_and(|previous| *previous != "..") => {
                parts.pop();
            }
            ".." if absolute => {}
            ".." => parts.push(".."),
            _ => parts.push(part),
        }
    }
    let body = parts.join("/");
    if absolute {
        let prefix = if double_slash { "//" } else { "/" };
        format!("{prefix}{body}")
    } else if body.is_empty() {
        String::from(".")
    } else {
        body
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A root replaces its reference, and normalization collapses the segments that follow it.
    #[test]
    fn a_root_and_a_relative_part_make_one_normalized_path() {
        let resolver = PathResolver::parse(r#"{"inputs": "/data/inputs"}"#).expect("roots");
        assert_eq!(
            resolver.resolve("${inputs}/weather//aachen/../aachen"),
            Ok(String::from("/data/inputs/weather/aachen"))
        );
        assert_eq!(resolver.resolve("already/relative.csv"), Ok(String::from("already/relative.csv")));
    }

    /// A variable nobody registered is refused at the stored path with Python's class and identifier.
    #[test]
    fn an_unregistered_variable_is_ef_04() {
        let resolver = PathResolver::parse(r#"{"inputs": "/data/inputs"}"#).expect("roots");
        let error = resolver.resolve("${nowhere}/weather").expect_err("unknown variable");
        assert_eq!(error.class_name, ENERGY_SYSTEM_CLASS_BINDING_ERROR);
        assert!(error.message.starts_with("EF-04 at ${nowhere}/weather:"), "{}", error.message);
        assert!(error.message.contains("Valid path variables: inputs."), "{}", error.message);
        assert!(error.message.contains("Register the variable"), "{}", error.message);
    }

    /// A portable reference is already the record writer's spelling; a concrete path below a root gains one.
    #[test]
    fn symbolize_leaves_references_and_replaces_a_registered_root() {
        let resolver = PathResolver::parse(r#"{"inputs": "/data/inputs"}"#).expect("roots");
        assert_eq!(resolver.symbolize("${inputs}/weather/aachen"), "${inputs}/weather/aachen");
        assert_eq!(resolver.symbolize("/data/inputs/weather/aachen"), "${inputs}/weather/aachen");
        assert_eq!(resolver.symbolize("/elsewhere/aachen"), "/elsewhere/aachen");
        assert_eq!(resolver.symbolize("relative/aachen"), "relative/aachen");
        assert_eq!(
            symbolize_path_field(&Value::String(String::from("/data/inputs")), &resolver),
            Value::String(String::from("${inputs}"))
        );
    }

    /// A path field that is null or a number is not a string to resolve and stays that kind in JSON.
    #[test]
    fn only_nonempty_string_path_fields_are_expanded() {
        let resolver = PathResolver::parse(r#"{"inputs": "/data"}"#).expect("roots");
        assert_eq!(resolve_path_field(&YamlValue::Null, "config.path", &resolver).expect("a null"), Value::Null);
        assert_eq!(
            resolve_path_field(&YamlValue::Integer(20), "config.path", &resolver).expect("an integer"),
            Value::Number(20.into())
        );
    }
}
