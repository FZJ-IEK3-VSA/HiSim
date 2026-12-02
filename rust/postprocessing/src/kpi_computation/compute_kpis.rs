//! `hisim/postprocessing/kpi_computation/compute_kpis.py`: `KpiGenerator` and its tag-sorted collection.
//!
//! [`KpiGenerator::new`] mirrors `KpiGenerator.__post_init__`: Python's `super().__init__` keys every component's KPI
//! entries by building, then every building's general KPIs and its cost and emission entries are added to that
//! building's collection, the district aggregation is run where the building is a district, and the whole collection
//! is grouped by tag. `return_table_for_report` feeds only the PDF report and is deliberately left out.
//!
//! `create_overall_district_kpi` comes with bead 4fhq.37.11; a district is refused here rather than written without
//! its aggregated KPIs. Building and tag order is the collection's insertion order, as Python's `dict` gives it.

use hisim_component::loadtypes::DistrictNames;
use hisim_component::{py_str_repr, Refusal};

use crate::cost_and_emission_computation::opex_and_capex_cost_calculation::CostTable;
use crate::kpi_computation::kpi_preparation::{KpiEntries, UnsortedKpiCollection};
use crate::{ComponentKpiEntries, KpiEntry, KpiPreparation, Results};

/// One tag's keyed entries of `kpi_collection_dict_sorted[building]`, in collection order.
#[derive(Debug, Clone, PartialEq)]
pub struct TaggedKpiEntries {
    /// The `KpiTagEnumClass` value that is the tag's key in the JSON.
    pub tag: String,
    /// The entries filed under that tag, in the unsorted collection's order.
    pub entries: KpiEntries,
}

/// One building's tag-sorted collection, with its tags in the order of their first entry.
#[derive(Debug, Clone, PartialEq)]
pub struct SortedBuildingKpis {
    /// The building object the collection is keyed under.
    pub building: String,
    /// The building's tags, in the order of their first entry.
    pub tags: Vec<TaggedKpiEntries>,
}

/// `kpi_collection_dict_sorted`: `building -> tag -> key -> entry`, with every level in insertion order.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct SortedKpiCollection {
    /// One building and its tags per key of the Python map.
    pub buildings: Vec<SortedBuildingKpis>,
}

impl SortedKpiCollection {
    /// `{building_objects: {} for building_objects in building_objects_in_district_list}`.
    #[must_use]
    pub fn new(building_objects_in_district_list: &[String]) -> Self {
        let mut collection = Self::default();
        for building in building_objects_in_district_list {
            if collection.building_mut(building).is_none() {
                collection.buildings.push(SortedBuildingKpis { building: building.clone(), tags: Vec::new() });
            }
        }
        collection
    }

    /// `kpi_collection_dict_sorted[building]`, or `None` for a building the collection does not hold.
    fn building_mut(&mut self, building: &str) -> Option<&mut SortedBuildingKpis> {
        self.buildings.iter_mut().find(|entry| entry.building == building)
    }
}

impl SortedBuildingKpis {
    /// `kpi_collection_dict_sorted[building].update({tag: {}})`, adding the tag only at its first occurrence.
    fn tag_mut(&mut self, tag: &str) -> &mut TaggedKpiEntries {
        if let Some(position) = self.tags.iter().position(|tagged| tagged.tag == tag) {
            return &mut self.tags[position];
        }
        self.tags.push(TaggedKpiEntries { tag: tag.to_string(), entries: Vec::new() });
        let position = self.tags.len() - 1;
        &mut self.tags[position]
    }
}

/// What Python's `KpiGenerator` reads of a finished run, already answered by the caller.
#[derive(Debug)]
pub struct KpiGeneratorInputs {
    /// Every component in the simulator's order, with its building label and `component_kpi_entries`' entries.
    pub components: Vec<ComponentKpiEntries>,
    /// `post_processing_data_transfer.results`, the outputs (with their building labels) and their columns.
    pub results: Results,
    /// `building_objects_in_district_list`, in the order the buildings are computed.
    pub building_objects_in_district_list: Vec<String>,
    /// `simulation_parameters.multiple_buildings`, which selects the per-building cost-table rows.
    pub multiple_buildings: bool,
    /// The table `opex_calculation` wrote, or `None` where its CSV file was not written.
    pub opex_table: Option<CostTable>,
    /// The table `capex_calculation` wrote, or `None` where its CSV file was not written.
    pub capex_table: Option<CostTable>,
}

/// `KpiGenerator`: the unsorted and tag-sorted KPI collections of every building of a run.
#[derive(Debug, Clone)]
pub struct KpiGenerator {
    /// `building_objects_in_district_list`, in the order the buildings were computed.
    pub building_objects_in_district_list: Vec<String>,
    /// `kpi_collection_dict_unsorted`, one ordered keyed collection per building.
    pub kpi_collection_dict_unsorted: UnsortedKpiCollection,
    /// `kpi_collection_dict_sorted`, what `all_kpis.json` writes.
    pub kpi_collection_dict_sorted: SortedKpiCollection,
}

impl KpiGenerator {
    /// `KpiGenerator.__post_init__`: compute every building's KPIs, refuse a district, then sort by tag.
    ///
    /// `KpiPreparation.get_all_component_kpis` is Python's `super().__init__`; each building then runs the general
    /// part and the cost part on its own `KpiPreparation`, in Python's order. The report table is not built.
    ///
    /// # Errors
    /// A component entry's keying refusal, a refusal of the general or cost part, or `NotImplementedError` for a
    /// district, whose `create_overall_district_kpi` bead 4fhq.37.11 ports later.
    pub fn new(inputs: KpiGeneratorInputs) -> Result<Self, Refusal> {
        let KpiGeneratorInputs {
            components,
            results,
            building_objects_in_district_list,
            multiple_buildings,
            opex_table,
            capex_table,
        } = inputs;
        let mut kpi_collection_dict_unsorted =
            KpiPreparation::get_all_component_kpis(&components, &building_objects_in_district_list)?;
        for building in &mut kpi_collection_dict_unsorted.buildings {
            let building_name = building.building.clone();
            let prior = std::mem::take(&mut building.entries);
            let mut preparation = KpiPreparation::new(prior, results.seconds_per_timestep());
            preparation.create_kpi_collection(&results, &building_name)?;
            preparation.read_opex_and_capex_costs_from_results(
                &building_name,
                multiple_buildings,
                opex_table.as_ref(),
                capex_table.as_ref(),
            )?;
            building.entries = preparation.into_collection();
        }
        for building in &building_objects_in_district_list {
            if DistrictNames::is_district(Some(building)) {
                return Err(Refusal::new(
                    "NotImplementedError",
                    format!(
                        "KpiGenerator.create_overall_district_kpi for the district '{building}' is ported in bead \
                         4fhq.37.11."
                    ),
                ));
            }
        }
        let kpi_collection_dict_sorted =
            sort_by_tags(&building_objects_in_district_list, &kpi_collection_dict_unsorted)?;
        Ok(Self { building_objects_in_district_list, kpi_collection_dict_unsorted, kpi_collection_dict_sorted })
    }

    /// `KpiGenerator.sort_kpi_collection_according_to_kpi_tags`: group each building's entries under their tag.
    ///
    /// The tags keep the order of their first entry, and entries keep the unsorted collection's order within a tag.
    ///
    /// # Errors
    /// Python's `KeyError` for a building the unsorted collection does not hold, and a `ValueError` naming an
    /// untagged entry, which Python would file under the tag `None`.
    pub fn sort_kpi_collection_according_to_kpi_tags(
        &self,
        kpi_collection_dict_unsorted: &UnsortedKpiCollection,
    ) -> Result<SortedKpiCollection, Refusal> {
        sort_by_tags(&self.building_objects_in_district_list, kpi_collection_dict_unsorted)
    }
}

/// `tag` of one entry, as its `KpiTagEnumClass` value; an untagged entry cannot be filed.
fn tag_value(entry: &KpiEntry) -> Result<&'static str, Refusal> {
    entry.tag.map(|tag| tag.value()).ok_or_else(|| {
        Refusal::value_error(format!(
            "The KPI collection: the KPI entry '{}' carries no tag. Every KPI entry is filed under a \
             KpiTagEnumClass tag; an untagged one would be filed under the tag 'None'.",
            entry.name
        ))
    })
}

/// Python's two loops of `sort_kpi_collection_according_to_kpi_tags`: first the tag keys, then every entry.
fn sort_by_tags(
    building_objects_in_district_list: &[String],
    kpi_collection_dict_unsorted: &UnsortedKpiCollection,
) -> Result<SortedKpiCollection, Refusal> {
    let mut sorted = SortedKpiCollection::new(building_objects_in_district_list);
    let buildings: Vec<String> = sorted.buildings.iter().map(|building| building.building.clone()).collect();
    for building in &buildings {
        let entries = &kpi_collection_dict_unsorted
            .find(building)
            .ok_or_else(|| Refusal::new("KeyError", py_str_repr(building)))?
            .entries;
        for (_, entry) in entries {
            let tag = tag_value(entry)?;
            if let Some(sorted_building) = sorted.building_mut(building) {
                sorted_building.tag_mut(tag);
            }
        }
        for (key, entry) in entries {
            let tag = tag_value(entry)?;
            if let Some(sorted_building) = sorted.building_mut(building) {
                for tagged in &mut sorted_building.tags {
                    if tagged.tag == tag {
                        tagged.entries.push((key.clone(), entry.clone()));
                    }
                }
            }
        }
    }
    Ok(sorted)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{KpiTagEnumClass, KpiValue};

    /// One derived KPI, with the tag and name the sort reads.
    fn entry(name: &str, tag: KpiTagEnumClass) -> KpiEntry {
        KpiEntry::derived(name, "kWh", Some(KpiValue::Number(1.0)), tag)
    }

    /// One building's unsorted collection, as Python's ordered dict holds it.
    fn unsorted(entries: Vec<(&str, KpiEntry)>) -> UnsortedKpiCollection {
        UnsortedKpiCollection {
            buildings: vec![crate::kpi_computation::kpi_preparation::BuildingKpiEntries {
                building: "BUI1".to_string(),
                entries: entries.into_iter().map(|(key, value)| (key.to_string(), value)).collect(),
            }],
        }
    }

    /// Tags keep the order of their first entry; entries of one tag keep their collection order and no other tag's.
    #[test]
    fn tags_keep_the_order_of_their_first_entry() {
        let collection = unsorted(vec![
            ("first", entry("First", KpiTagEnumClass::Costs)),
            ("second", entry("Second", KpiTagEnumClass::General)),
            ("third", entry("Third", KpiTagEnumClass::Costs)),
        ]);
        let generator = KpiGenerator {
            building_objects_in_district_list: vec!["BUI1".to_string()],
            kpi_collection_dict_unsorted: UnsortedKpiCollection::default(),
            kpi_collection_dict_sorted: SortedKpiCollection::default(),
        };
        let sorted = generator.sort_kpi_collection_according_to_kpi_tags(&collection).unwrap();
        let tags: Vec<&str> = sorted.buildings[0].tags.iter().map(|tagged| tagged.tag.as_str()).collect();
        assert_eq!(tags, [KpiTagEnumClass::Costs.value(), KpiTagEnumClass::General.value()]);
        let costs: Vec<&str> = sorted.buildings[0].tags[0].entries.iter().map(|(key, _)| key.as_str()).collect();
        assert_eq!(costs, ["first", "third"]);
        let general: Vec<&str> = sorted.buildings[0].tags[1].entries.iter().map(|(key, _)| key.as_str()).collect();
        assert_eq!(general, ["second"]);
    }

    /// An entry with no tag would be filed under `None`; sorting refuses it with Python's class.
    #[test]
    fn an_untagged_entry_is_refused_when_sorting() {
        let mut untagged = entry("Untagged", KpiTagEnumClass::General);
        untagged.tag = None;
        let collection = unsorted(vec![("untagged", untagged)]);
        let generator = KpiGenerator {
            building_objects_in_district_list: vec!["BUI1".to_string()],
            kpi_collection_dict_unsorted: UnsortedKpiCollection::default(),
            kpi_collection_dict_sorted: SortedKpiCollection::default(),
        };
        let refusal = generator.sort_kpi_collection_according_to_kpi_tags(&collection).unwrap_err();
        assert_eq!(refusal.class_name, "ValueError");
        assert!(refusal.message.contains("carries no tag"), "{}", refusal.message);
    }

    /// A district's aggregated KPIs are not ported yet, so construction refuses it naming the later bead.
    #[test]
    fn a_district_is_refused_naming_its_later_bead() {
        let inputs = KpiGeneratorInputs {
            components: Vec::new(),
            results: Results::new(Vec::new(), Vec::new(), 900).unwrap(),
            building_objects_in_district_list: vec!["District".to_string()],
            multiple_buildings: false,
            opex_table: None,
            capex_table: None,
        };
        let refusal = KpiGenerator::new(inputs).unwrap_err();
        assert_eq!(refusal.class_name, "NotImplementedError");
        assert!(refusal.message.contains("4fhq.37.11"), "{}", refusal.message);
    }
}
