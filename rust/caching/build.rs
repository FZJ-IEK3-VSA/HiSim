//! `hisim/rust_engine/producer_manifest.py`'s output, copied into the crate at build time.
//!
//! The run without Python cannot hash the producers' Python sources or name the installed libraries, so the
//! build embeds the JSON that `python -m hisim.rust_engine.producer_manifest` printed in its own environment.
//! `HISIM_PRODUCER_MANIFEST` names that file. Without it the crate still builds; the key functions refuse.

use std::env;
use std::fs;
use std::path::Path;

/// `HISIM_PRODUCER_MANIFEST`: the environment variable naming the build's producer manifest.
const MANIFEST_VARIABLE: &str = "HISIM_PRODUCER_MANIFEST";
/// The copy of the manifest `producer_manifest.rs` includes with `include_str!`.
const EMBEDDED_MANIFEST: &str = "producer_manifest.json";
/// Whether a manifest was embedded: the missing file alone cannot distinguish an empty one from no build variable.
const EMBEDDED_MARKER: &str = "has_producer_manifest";

/// Stop the build with a message naming `HISIM_PRODUCER_MANIFEST`, as the key functions do at run time.
fn fail(reason: String) -> ! {
    eprintln!("Cannot embed {MANIFEST_VARIABLE}: {reason}");
    std::process::exit(1);
}

/// `python -m hisim.rust_engine.producer_manifest`: copy its output to `OUT_DIR`, or write an empty placeholder.
fn main() {
    println!("cargo:rerun-if-env-changed={MANIFEST_VARIABLE}");
    let Ok(out_dir) = env::var("OUT_DIR") else {
        fail("Cargo gave no OUT_DIR to copy the producer manifest into.".to_string());
    };
    let directory = Path::new(&out_dir);
    let manifest_path = directory.join(EMBEDDED_MANIFEST);
    let marker_path = directory.join(EMBEDDED_MARKER);
    match env::var(MANIFEST_VARIABLE) {
        Ok(path) if !path.is_empty() => {
            println!("cargo:rerun-if-changed={path}");
            if let Err(error) = fs::copy(&path, &manifest_path) {
                fail(format!("the manifest {path:?} cannot be copied: {error}."));
            }
            if let Err(error) = fs::write(&marker_path, "true") {
                fail(format!("the embedded-manifest marker cannot be written: {error}."));
            }
        }
        _ => {
            if let Err(error) = fs::write(&manifest_path, "") {
                fail(format!("the empty embedded manifest cannot be written: {error}."));
            }
            if let Err(error) = fs::write(&marker_path, "false") {
                fail(format!("the embedded-manifest marker cannot be written: {error}."));
            }
        }
    }
}
