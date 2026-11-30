//! Temporary files for the crate's unit tests, kept in one module so no reader writes outside a test.

/// A unique file in the temporary directory for a unit test's CSV or JSON text.
pub(crate) mod test_files {
    use std::sync::atomic::{AtomicUsize, Ordering};

    /// The number of files this test process has written, so names cannot collide.
    static NEXT: AtomicUsize = AtomicUsize::new(0);

    /// Write `contents` to a unique temporary file and return its path.
    pub fn write(name: &str, contents: &str) -> String {
        let path = std::env::temp_dir().join(format!(
            "hisim-cache-test-{}-{}-{name}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::Relaxed)
        ));
        std::fs::write(&path, contents).expect("the temporary directory is writable");
        path.to_string_lossy().into_owned()
    }

    /// Remove a file a test wrote.
    pub fn remove(path: &str) {
        let _ = std::fs::remove_file(path);
    }
}
