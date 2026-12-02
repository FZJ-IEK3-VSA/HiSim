//! `hisim/postprocessing/kpi_computation/kpi_address.py`: the stable address and file name of a run's KPIs.
//!
//! A component KPI's collection key is its name qualified with its source component's runtime name; a derived KPI's
//! key is its bare name. [`KpiAddress::key_for`] is the one place that key is built, so nothing splits it to find a
//! source. [`ALL_KPIS_FILE_NAME`] is the one spelling of the JSON file the post-processor writes.

use crate::KpiSource;

/// The file `WRITE_KPIS_TO_JSON` writes the tag-sorted KPI collection to, in a result directory;
/// the one spelling every writer and reader of `all_kpis.json` uses.
pub const ALL_KPIS_FILE_NAME: &str = "all_kpis.json";

/// `KpiAddress`: one KPI entry's address, a function of the KPI itself and never of its neighbours.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct KpiAddress {
    /// The building object (or district) the entry belongs to.
    pub building: String,
    /// The KPI tag as written in the JSON (the `KpiTagEnumClass` value).
    pub tag: String,
    /// The entry's own name, never qualified.
    pub name: String,
    /// The component the KPI is reported for; `None` for a derived KPI.
    pub source: Option<KpiSource>,
}

impl KpiAddress {
    /// `KpiAddress.key_for`: the collection key of an entry, `"<name> (<source.name>)"` or the bare name.
    #[must_use]
    pub fn key_for(name: &str, source: Option<&KpiSource>) -> String {
        match source {
            Some(source) => format!("{name} ({})", source.name),
            None => name.to_string(),
        }
    }

    /// `KpiAddress.key`: the collection key of this address.
    #[must_use]
    pub fn key(&self) -> String {
        Self::key_for(&self.name, self.source.as_ref())
    }

    /// `KpiAddress.dotted`: `"<building>.<tag>.<key>"`, the golden references' flat form.
    #[must_use]
    pub fn dotted(&self) -> String {
        format!("{}.{}.{}", self.building, self.tag, self.key())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A source's runtime name qualifies a component KPI's key; a derived KPI keeps its bare name.
    #[test]
    fn a_key_names_its_source_only_for_a_component_kpi() {
        let source = KpiSource::for_component("Car1", "Car", Vec::new(), None, None, None);
        assert_eq!(KpiAddress::key_for("Distance driven", Some(&source)), "Distance driven (Car1)");
        assert_eq!(KpiAddress::key_for("Distance driven", None), "Distance driven");
    }

    /// A dotted address names its building and tag before the key, without changing the key.
    #[test]
    fn a_dotted_address_ends_in_the_collection_key() {
        let address = KpiAddress {
            building: "BUI1".to_string(),
            tag: "General".to_string(),
            name: "Total electricity consumption".to_string(),
            source: None,
        };
        assert_eq!(address.dotted(), "BUI1.General.Total electricity consumption");
        assert_eq!(address.key(), "Total electricity consumption");
    }
}
