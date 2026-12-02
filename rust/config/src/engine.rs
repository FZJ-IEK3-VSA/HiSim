//! `hisim/config/engine.py`: registration, validation and fixed-point resolution over one scenario's configs.
//!
//! The provider table is fixed before the first sweep: every config declares its facts through the manifest, and the
//! seed context participates as a provider named `<seed>`. A bare fact binds only when exactly one provider declares
//! it; an explicit `sources` entry redirects a read; a many read binds the providers its list names, or every
//! provider in registration order. A sweep resolves what it can and folds each resolved config's contributions into
//! the pool, until nothing waits or no progress is possible.

use std::collections::{BTreeMap, BTreeSet};

use hisim_component::Refusal;
use serde_json::Value;

use crate::context::{RunPaths, SizingContext};
use crate::contributions::{computed_facts_message, declared_facts_of, ClassCode, FactContribution};
use crate::laws::{py_repr, py_repr_strings, Cardinality, ConfigSizingError, SizingError};
use crate::report::{ContributionRecord, FactLookupRecord, LookupMode, ResolutionReport, SweepRecord};
use crate::sizing::{
    auto_fields, effective_law, optional_sized_fields, resolve_config, FactSource, SizedTogether, WrittenConfig,
};

/// `sources`: one consumer's fact-to-reference mapping, as `sizing_sources_bridge` writes it.
pub type Sources = BTreeMap<String, BTreeMap<String, SourceReference>>;

/// `SourceReference`: one entry of a consumer's sources mapping, held until the binding checks its shape.
#[derive(Debug, Clone, PartialEq)]
pub enum SourceReference {
    /// A qualified `"<name>.<fact>"` reference.
    One(String),
    /// A list of references for a many read.
    Many(Vec<Value>),
    /// A value of another shape, refused where the law's cardinality asks for it.
    Other(Value),
}

impl SourceReference {
    /// The JSON value Python's `repr` would show in a shape error.
    #[must_use]
    pub fn as_value(&self) -> Value {
        match self {
            Self::One(text) => Value::String(text.clone()),
            Self::Many(entries) => Value::Array(entries.clone()),
            Self::Other(value) => value.clone(),
        }
    }
}

/// `sizing_sources_bridge`: parse the bridged consumer-to-fact-to-reference JSON the kernel reads.
///
/// # Errors
/// A `ValueError` for JSON that is not an object of objects.
pub fn parse_sources(sources_json: &str) -> Result<Sources, Refusal> {
    let written: Value = serde_json::from_str(sources_json)
        .map_err(|problem| Refusal::value_error(format!("the sizing sources are not readable: {problem}")))?;
    let object = match written {
        Value::Null => return Ok(Sources::new()),
        Value::Object(object) => object,
        other => {
            return Err(Refusal::value_error(format!("the sizing sources are not an object, got {}.", py_repr(&other))))
        }
    };
    let mut sources = Sources::new();
    for (consumer, entries) in object {
        let Value::Object(entries) = entries else {
            return Err(Refusal::value_error(format!(
                "the sizing sources of '{consumer}' are not an object of facts."
            )));
        };
        let mut per_fact = BTreeMap::new();
        for (fact, value) in entries {
            let reference = match value {
                Value::String(text) => SourceReference::One(text),
                Value::Array(list) => SourceReference::Many(list),
                other => SourceReference::Other(other),
            };
            per_fact.insert(fact, reference);
        }
        sources.insert(consumer, per_fact);
    }
    Ok(sources)
}

/// `_Node`: one config's bookkeeping: identity, needs, offers and progress.
#[derive(Debug, Clone)]
pub struct _Node {
    /// The instance name, how providers and consumers are addressed.
    name: String,
    /// The configuration in both its written and hand-over forms.
    config: WrittenConfig,
    /// The facts the unresolved laws read, with their cardinalities.
    needed_facts: Vec<(String, Cardinality)>,
    /// Facts a null value is an answer for, because only optional fields read them.
    nullable_facts: BTreeSet<String>,
    /// Facts this class's contributions read before they can run.
    contribution_reads: Vec<String>,
    /// The contributions, with their Rust code.
    contributions: Vec<FactContribution>,
    /// Whether a configuration has been resolved.
    resolved: bool,
    /// Whether its contributions have joined the provider pool.
    contributed: bool,
}

/// The outcome of binding one needed fact: a value, or a provider that has not contributed yet.
#[derive(Debug, Clone)]
struct _Binding {
    /// The chosen provider, or the many read's providers joined with a comma.
    provider: String,
    /// The bound value, `null` for a null many read.
    value: Value,
    /// `UNIQUE`, `EXPLICIT` or `SEED`.
    mode: String,
    /// Every declared provider, sorted.
    candidates: Vec<String>,
    /// Whether the chosen provider has not contributed yet.
    pending: bool,
    /// A many read's providers, in chosen order.
    providers: Vec<String>,
    /// A many read's value of each provider, as read.
    read: Vec<Value>,
}

/// The named arguments of `_bind_one`, so the binding rule keeps to the workspace's argument limit.
struct OneBindingRequest<'a> {
    /// The config instance reading the fact.
    consumer: &'a str,
    /// The fact being bound.
    fact: &'a str,
    /// The provider the rule chose.
    provider: String,
    /// `UNIQUE`, `EXPLICIT` or `SEED`.
    mode: &'a str,
    /// Every declared provider, sorted.
    candidates: Vec<String>,
    /// Whether a null value is an answer for this consumer.
    nullable: bool,
}

/// The named arguments of `_bind_many`, so the binding rule keeps to the workspace's argument limit.
struct ManyBindingRequest<'a> {
    /// The config instance reading the fact.
    consumer: &'a str,
    /// The fact being bound.
    fact: &'a str,
    /// The providers, in the sources' written order.
    chosen: Vec<String>,
    /// Every declared provider, sorted.
    candidates: Vec<String>,
    /// `UNIQUE` or `EXPLICIT`.
    mode: &'a str,
    /// Whether a null value is an answer for this consumer.
    nullable: bool,
}

/// `_visible_context`'s quadruple: the bound context, the still-missing facts, the record's sources and the lookups.
struct VisibleContext {
    /// `None` while at least one fact is pending.
    context: Option<SizingContext>,
    /// Facts whose providers have not contributed yet.
    missing: Vec<String>,
    /// Fact to provider names, for the sizing record.
    fact_sources: BTreeMap<String, FactSource>,
    /// One lookup per fact and provider a resolving config read.
    lookups: Vec<FactLookupRecord>,
}

/// `SizingFactEngine`: registration, validation and fixed-point resolution over one scenario's configs.
pub struct SizingFactEngine<'a> {
    /// Fact to its providers, in registration order.
    providers: BTreeMap<String, Vec<String>>,
    /// Provider to its contributed facts and values.
    pool: BTreeMap<String, BTreeMap<String, Value>>,
    /// Consumer to fact to the author's reference(s).
    sources: Sources,
    /// The run's path roots, passed to contributions.
    paths: RunPaths,
    /// The registry of class sizing code.
    code: &'a dyn ClassCode,
    /// The names in the order they resolved.
    pub resolution_order: Vec<String>,
    /// Every decision of this run.
    pub report: ResolutionReport,
}

impl<'a> SizingFactEngine<'a> {
    /// `SizingFactEngine.__init__`: seed the pool, hold the sources and prepare an empty report.
    #[must_use]
    pub fn new(seed: Option<SizingContext>, sources: Sources, paths: RunPaths, code: &'a dyn ClassCode) -> Self {
        let seed_facts = seed.unwrap_or_default().fact_values();
        let mut providers = BTreeMap::new();
        for (fact, _) in &seed_facts {
            providers.insert(fact.clone(), vec![String::from(Self::SEED_PROVIDER)]);
        }
        let mut pool = BTreeMap::new();
        pool.insert(String::from(Self::SEED_PROVIDER), seed_facts.into_iter().collect());
        Self {
            providers,
            pool,
            sources,
            paths,
            code,
            resolution_order: Vec::new(),
            report: ResolutionReport::default(),
        }
    }

    /// `SizingFactEngine.SEED_PROVIDER`: the seed context's provider name.
    pub const SEED_PROVIDER: &'static str = "<seed>";

    /// `register`: build the per-config nodes and the fact-to-provider table.
    ///
    /// # Errors
    /// A `SizingError` for a missing or duplicate instance name, a `TypeError` for a malformed `SIZED_TOGETHER`
    /// group, or a `ConfigSizingError` for a partly stated group or a mixed one/many read.
    pub fn register(&mut self, configs: Vec<WrittenConfig>) -> Result<Vec<_Node>, Refusal> {
        let mut nodes = Vec::with_capacity(configs.len());
        let mut seen: BTreeMap<String, String> = BTreeMap::new();
        for config in configs {
            let name = Self::_instance_name(&config)?;
            let class_name = config.class.class_name().to_string();
            if let Some(previous) = seen.insert(name.clone(), class_name.clone()) {
                return Err(SizingError::new(format!(
                    "two configs named '{name}' ({previous}, {class_name}); sizing addresses every provider and \
                     consumer by its instance name."
                )));
            }
            SizedTogether::check(&config)?;
            for fact in declared_facts_of(&config.class.declared) {
                let names = self.providers.entry(fact).or_default();
                if !names.contains(&name) {
                    names.push(name.clone());
                }
            }
            let mut contribution_reads = Vec::new();
            for declaration in &config.class.declared {
                for fact in &declaration.reads {
                    if !contribution_reads.contains(fact) {
                        contribution_reads.push(fact.clone());
                    }
                }
            }
            nodes.push(_Node {
                name,
                needed_facts: Self::_needed_facts(&config)?,
                nullable_facts: Self::_nullable_facts(&config)?,
                contribution_reads,
                contributions: config.class.contributions.clone(),
                config,
                resolved: false,
                contributed: false,
            });
        }
        Ok(nodes)
    }

    /// `validate`: refuse a fact nobody provides, before anything is computed.
    ///
    /// # Errors
    /// A `ConfigSizingError` naming the consumer, the fact and the whole provider table.
    pub fn validate(&self, nodes: &[_Node]) -> Result<(), Refusal> {
        for node in nodes {
            let needed: Vec<String> = node
                .needed_facts
                .iter()
                .map(|(fact, _)| fact.clone())
                .chain(node.contribution_reads.iter().cloned())
                .collect();
            for fact in needed {
                if self.providers.get(&fact).is_none_or(|names| names.is_empty()) {
                    return Err(ConfigSizingError::new(format!(
                        "'{fact}' needed by '{}' is provided by nobody; providers of other facts: {}. Add the \
                         contributing component or seed the fact via the SizingContext.",
                        node.name,
                        self._describe_providers()
                    )));
                }
            }
        }
        Ok(())
    }

    /// `_needed_facts`: every fact a config's unresolved laws read, deduplicated with its cardinality.
    fn _needed_facts(config: &WrittenConfig) -> Result<Vec<(String, Cardinality)>, Refusal> {
        let mut needed = Vec::new();
        for field_name in auto_fields(config) {
            if let Some(law) = effective_law(config, &field_name)? {
                for pair in law.facts_read() {
                    if !needed.contains(&pair) {
                        needed.push(pair);
                    }
                }
            }
        }
        let mut cardinalities: BTreeMap<&str, BTreeSet<Cardinality>> = BTreeMap::new();
        for (fact, cardinality) in &needed {
            cardinalities.entry(fact.as_str()).or_default().insert(*cardinality);
        }
        let mixed: Vec<String> =
            cardinalities.iter().filter(|(_, kinds)| kinds.len() > 1).map(|(fact, _)| (*fact).to_string()).collect();
        if let Some(fact) = mixed.first() {
            return Err(ConfigSizingError::new(format!(
                "'{fact}' is read many-fold by '{}' and also once; one config reads a fact from one provider or \
                 from every provider, never both",
                config.instance_name()
            )));
        }
        Ok(needed)
    }

    /// `_nullable_facts`: facts only optional sized fields read, for which a null value is an answer.
    fn _nullable_facts(config: &WrittenConfig) -> Result<BTreeSet<String>, Refusal> {
        let optional = optional_sized_fields(config);
        let mut nullable = BTreeSet::new();
        let mut required = BTreeSet::new();
        for field_name in auto_fields(config) {
            if let Some(law) = effective_law(config, &field_name)? {
                for (fact, _) in law.facts_read() {
                    if optional.contains(&field_name) {
                        nullable.insert(fact);
                    } else {
                        required.insert(fact);
                    }
                }
            }
        }
        Ok(nullable.difference(&required).cloned().collect())
    }

    /// `_instance_name`: the config's `ComponentID.address` or `ComponentID.name`.
    fn _instance_name(config: &WrittenConfig) -> Result<String, Refusal> {
        let name = config.instance_name();
        if name.is_empty() {
            return Err(SizingError::new(format!(
                "{} has no component_id.name; sizing addresses every provider and consumer by its instance name.",
                config.class.class_name()
            )));
        }
        Ok(name)
    }

    /// `_describe_providers`: the whole provider table for an unprovided-fact error.
    fn _describe_providers(&self) -> String {
        if self.providers.is_empty() {
            return String::from("<none>");
        }
        self.providers
            .iter()
            .map(|(fact, names)| {
                let mut sorted = names.clone();
                sorted.sort();
                format!("{fact} <- {}", sorted.join(", "))
            })
            .collect::<Vec<_>>()
            .join(", ")
    }

    /// `_reference_provider`: validate one `"<name>.<fact>"` reference against the provider table.
    fn _reference_provider(&self, consumer: &str, fact: &str, reference: &Value) -> Result<String, Refusal> {
        let text = reference.as_str().ok_or_else(|| Self::_shape_error(consumer, fact, "one", reference))?;
        let provider = text.split_once('.').map_or(text, |(name, _)| name);
        if text != format!("{provider}.{fact}") {
            return Err(Self::_shape_error(consumer, fact, "one", reference));
        }
        if !self.providers.get(fact).is_some_and(|names| names.iter().any(|name| name == provider)) {
            let declared: Vec<String> = self
                .providers
                .iter()
                .filter(|(_, names)| names.iter().any(|name| name == provider))
                .map(|(declared, _)| declared.clone())
                .collect();
            return Err(ConfigSizingError::new(format!(
                "sources['{consumer}']['{fact}'] = '{text}' but '{provider}' does not declare '{fact}' (declares: {})",
                if declared.is_empty() { String::from("<nothing>") } else { declared.join(", ") }
            )));
        }
        Ok(provider.to_string())
    }

    /// `_shape_error`: a sources value whose shape does not match the law's read.
    fn _shape_error(consumer: &str, fact: &str, shape: &str, value: &Value) -> Refusal {
        let why = if shape == "a list of" {
            "the law sums every provider, Sum(Many(...)), so its line is a list"
        } else {
            "the law reads one provider; a list goes to a law that sums, Sum(Many(...))"
        };
        ConfigSizingError::new(format!(
            "sources['{consumer}']['{fact}']: expected {shape} reference(s) of the form '<name>.<fact>', got {}; {why}",
            py_repr(value)
        ))
    }

    /// `_unbindable_error`: a bare fact with no provider or with several.
    fn _unbindable_error(&self, consumer: &str, fact: &str, candidates: &[String]) -> Refusal {
        if candidates.is_empty() {
            return ConfigSizingError::new(format!(
                "'{fact}' needed by '{consumer}' is provided by nobody; providers of other facts: {}",
                self._describe_providers()
            ));
        }
        let references: Vec<String> = candidates.iter().map(|name| format!("{name}.{fact}")).collect();
        ConfigSizingError::new(format!(
            "'{fact}' needed by '{consumer}' is provided by {}; pass sources={{'{consumer}': {{'{fact}': \
             '<one of {}>'}}}}",
            candidates.join(", "),
            references.join(" or ")
        ))
    }

    /// `_bind`: bind one fact to a unique, explicit, seed or many-provider read.
    fn _bind(&self, consumer: &str, fact: &str, cardinality: Cardinality, nullable: bool) -> Result<_Binding, Refusal> {
        let mut candidates = self.providers.get(fact).cloned().unwrap_or_default();
        candidates.sort();
        let mapped = self.sources.get(consumer).and_then(|entries| entries.get(fact));
        if cardinality == Cardinality::Many {
            let chosen = match mapped {
                None => self.providers.get(fact).cloned().unwrap_or_default(),
                Some(SourceReference::Many(entries)) => {
                    let mut names = Vec::with_capacity(entries.len());
                    for entry in entries {
                        names.push(self._reference_provider(consumer, fact, entry)?);
                    }
                    names
                }
                Some(other) => return Err(Self::_shape_error(consumer, fact, "a list of", &other.as_value())),
            };
            let mode = if mapped.is_some() { LookupMode::EXPLICIT } else { LookupMode::UNIQUE };
            return self._bind_many(ManyBindingRequest { consumer, fact, chosen, candidates, mode, nullable });
        }
        if let Some(mapped) = mapped {
            let reference = match mapped {
                SourceReference::One(text) => Value::String(text.clone()),
                other => return Err(Self::_shape_error(consumer, fact, "one", &other.as_value())),
            };
            let provider = self._reference_provider(consumer, fact, &reference)?;
            return self._bind_one(OneBindingRequest {
                consumer,
                fact,
                provider,
                mode: LookupMode::EXPLICIT,
                candidates,
                nullable,
            });
        }
        if candidates.len() != 1 {
            return Err(self._unbindable_error(consumer, fact, &candidates));
        }
        let provider = candidates[0].clone();
        let mode = if provider == Self::SEED_PROVIDER { LookupMode::SEED } else { LookupMode::UNIQUE };
        self._bind_one(OneBindingRequest { consumer, fact, provider, mode, candidates, nullable })
    }

    /// `_bind_one`: read one provider's value, or report its contribution as pending.
    fn _bind_one(&self, request: OneBindingRequest<'_>) -> Result<_Binding, Refusal> {
        let OneBindingRequest { consumer, fact, provider, mode, candidates, nullable } = request;
        let contributed = self.pool.get(&provider).and_then(|facts| facts.get(fact)).cloned();
        let Some(value) = contributed else {
            return Ok(_Binding {
                provider,
                value: Value::Null,
                mode: mode.to_string(),
                candidates,
                pending: true,
                providers: Vec::new(),
                read: Vec::new(),
            });
        };
        if value.is_null() && !nullable {
            return Err(ConfigSizingError::new(format!(
                "'{fact}' provided as null by '{provider}' (feature off); '{consumer}' cannot size from it."
            )));
        }
        Ok(_Binding {
            provider,
            value,
            mode: mode.to_string(),
            candidates,
            pending: false,
            providers: Vec::new(),
            read: Vec::new(),
        })
    }

    /// `_bind_many`: collect one value per provider, in chosen order, into a many read's tuple.
    fn _bind_many(&self, request: ManyBindingRequest<'_>) -> Result<_Binding, Refusal> {
        let ManyBindingRequest { consumer, fact, chosen, candidates, mode, nullable } = request;
        let mut counts: BTreeMap<&str, usize> = BTreeMap::new();
        for name in &chosen {
            *counts.entry(name.as_str()).or_default() += 1;
        }
        let repeated: Vec<String> =
            counts.iter().filter(|(_, count)| **count > 1).map(|(name, _)| (*name).to_string()).collect();
        if chosen.is_empty() || !repeated.is_empty() {
            let problem = if repeated.is_empty() {
                String::from("are none")
            } else {
                format!("list {} twice", repeated.join(", "))
            };
            return Err(ConfigSizingError::new(format!(
                "'{fact}' is read many-fold by '{consumer}', and its providers {problem}; a many read sums every \
                 provider once, and at least one"
            )));
        }
        let provider = chosen.join(", ");
        let values: Vec<Option<Value>> =
            chosen.iter().map(|name| self.pool.get(name).and_then(|facts| facts.get(fact)).cloned()).collect();
        if values.iter().any(Option::is_none) {
            return Ok(_Binding {
                provider,
                value: Value::Null,
                mode: mode.to_string(),
                candidates,
                pending: true,
                providers: Vec::new(),
                read: Vec::new(),
            });
        }
        let read: Vec<Value> = values.into_iter().flatten().collect();
        for (name, value) in chosen.iter().zip(&read) {
            if value.is_null() && !nullable {
                return Err(ConfigSizingError::new(format!(
                    "'{fact}' provided as null by '{name}' (feature off); '{consumer}' cannot size from it."
                )));
            }
        }
        let value = if read.iter().any(Value::is_null) { Value::Null } else { Value::Array(read.clone()) };
        Ok(_Binding { provider, value, mode: mode.to_string(), candidates, pending: false, providers: chosen, read })
    }

    /// `_visible_context`: assemble one consumer's facts, or report what is still missing.
    fn _visible_context(&self, node: &_Node) -> Result<VisibleContext, Refusal> {
        let mut values = Vec::new();
        let mut providers = BTreeMap::new();
        let mut missing = Vec::new();
        let mut lookups = Vec::new();
        for (fact, cardinality) in &node.needed_facts {
            let binding = self._bind(&node.name, fact, *cardinality, node.nullable_facts.contains(fact))?;
            if binding.pending {
                missing.push(fact.clone());
                continue;
            }
            values.push((fact.clone(), binding.value.clone()));
            providers.insert(
                fact.clone(),
                if binding.providers.is_empty() {
                    FactSource::One(binding.provider.clone())
                } else {
                    FactSource::Many(binding.providers.clone())
                },
            );
            let reads: Vec<(String, Value)> = if binding.providers.is_empty() {
                vec![(binding.provider.clone(), binding.value.clone())]
            } else {
                binding.providers.iter().cloned().zip(binding.read.clone()).collect()
            };
            for (source, value) in reads {
                lookups.push(FactLookupRecord {
                    consumer: node.name.clone(),
                    fact: fact.clone(),
                    source,
                    value,
                    mode: binding.mode.clone(),
                    candidates: binding.candidates.clone(),
                    many: !binding.providers.is_empty(),
                });
            }
        }
        if missing.is_empty() {
            Ok(VisibleContext {
                context: Some(SizingContext::from_facts(&values)?),
                missing,
                fact_sources: providers,
                lookups,
            })
        } else {
            Ok(VisibleContext { context: None, missing, fact_sources: BTreeMap::new(), lookups: Vec::new() })
        }
    }

    /// `_fold_contributions`: compute a resolved node's contributions and fold them into the pool.
    fn _fold_contributions(&mut self, node: &mut _Node) -> Result<Option<Vec<ContributionRecord>>, Refusal> {
        let mut read_values = Vec::new();
        for fact in &node.contribution_reads {
            let binding = self._bind(&node.name, fact, Cardinality::One, false)?;
            if binding.pending {
                return Ok(None);
            }
            read_values.push((fact.clone(), binding.value));
        }
        let view = SizingContext::from_facts(&read_values)?;
        let contributions = node.contributions.clone();
        let fields = node.config.fields.clone();
        let producer = node.name.clone();
        let mut records = Vec::new();
        for contribution in &contributions {
            let computed = (contribution.compute)(&fields, &view, &self.paths)?;
            let computed_names: BTreeSet<String> = computed.iter().map(|(fact, _)| fact.clone()).collect();
            let declared_names: BTreeSet<String> = contribution.facts.iter().cloned().collect();
            if computed_names != declared_names {
                let mut computed_sorted: Vec<String> = computed_names.into_iter().collect();
                let mut declared_sorted: Vec<String> = declared_names.into_iter().collect();
                computed_sorted.sort();
                declared_sorted.sort();
                return Err(SizingError::new(computed_facts_message(
                    node.config.class.class_name(),
                    &producer,
                    &computed_sorted,
                    &declared_sorted,
                )));
            }
            for (fact, value) in computed {
                self.pool.entry(producer.clone()).or_default().insert(fact.clone(), value.clone());
                records.push(ContributionRecord { producer: producer.clone(), fact, value });
            }
        }
        node.contributed = true;
        Ok(Some(records))
    }

    /// `resolve_all`: run all three phases and return the resolved configs in input order.
    ///
    /// # Errors
    /// Every binding refusal of the engine, a `ConfigSizingError` for a no-progress deadlock, or a law's or
    /// contribution's own refusal as `resolve_config` wraps it.
    pub fn resolve_all(&mut self, configs: Vec<WrittenConfig>) -> Result<Vec<WrittenConfig>, Refusal> {
        let mut nodes = self.register(configs)?;
        self.validate(&nodes)?;
        let mut results: BTreeMap<String, WrittenConfig> = BTreeMap::new();
        let mut progress = true;
        let mut sweep_number = 0_i64;
        while progress {
            progress = false;
            sweep_number += 1;
            let mut resolved_this_sweep = Vec::new();
            let mut contributed_this_sweep = Vec::new();
            let mut waiting: BTreeMap<String, Vec<String>> = BTreeMap::new();
            for node in &mut nodes {
                if !node.resolved {
                    let VisibleContext { context, missing, fact_sources, lookups } = self._visible_context(node)?;
                    if let Some(context) = context {
                        let resolved = if node.config.class.laws.is_empty() {
                            node.config.clone()
                        } else {
                            resolve_config(&node.config, &context, Some(&fact_sources), &self.paths, self.code)?
                        };
                        results.insert(node.name.clone(), resolved.clone());
                        node.config = resolved;
                        node.resolved = true;
                        self.resolution_order.push(node.name.clone());
                        self.report.lookups.extend(lookups);
                        resolved_this_sweep.push(node.name.clone());
                        progress = true;
                    } else {
                        waiting.insert(node.name.clone(), missing);
                    }
                }
                if node.resolved && !node.contributed {
                    if let Some(records) = self._fold_contributions(node)? {
                        contributed_this_sweep.extend(records);
                        progress = true;
                    }
                }
            }
            if progress {
                self.report.sweeps.push(SweepRecord {
                    number: sweep_number,
                    resolved: resolved_this_sweep,
                    contributed: contributed_this_sweep,
                    waiting: waiting.into_iter().collect(),
                });
            }
        }
        let stuck: Vec<&_Node> = nodes.iter().filter(|node| !node.resolved).collect();
        if !stuck.is_empty() {
            let mut lines = Vec::new();
            for node in &stuck {
                let visible = self._visible_context(node)?;
                lines.push(format!(
                    "  {} '{}' waits for {}",
                    node.config.class.class_name(),
                    node.name,
                    py_repr_strings(&visible.missing)
                ));
            }
            return Err(ConfigSizingError::new(format!(
                "sizing made no further progress; the remaining configs wait on each other or on facts nobody \
                 computed:\n{}\n\nResolution history up to the deadlock:\n{}",
                lines.join("\n"),
                self.report.render()
            )));
        }
        let consumed: BTreeSet<(String, String)> =
            self.report.lookups.iter().map(|lookup| (lookup.source.clone(), lookup.fact.clone())).collect();
        let mut unconsumed = Vec::new();
        for (producer, facts) in &self.pool {
            for fact in facts.keys() {
                if !consumed.contains(&(producer.clone(), fact.clone())) {
                    unconsumed.push((producer.clone(), fact.clone()));
                }
            }
        }
        unconsumed.sort();
        self.report.unconsumed = unconsumed;
        nodes
            .into_iter()
            .map(|node| {
                results.get(&node.name).cloned().ok_or_else(|| {
                    ConfigSizingError::new(format!("'{}' resolved but has no result in the provider pool.", node.name))
                })
            })
            .collect()
    }
}

/// `engine.resolve_all`: the one entry point both worlds use.
///
/// # Errors
/// Exactly the refusals of [`SizingFactEngine::resolve_all`].
pub fn resolve_all(
    configs: Vec<WrittenConfig>,
    seed: Option<SizingContext>,
    sources: Sources,
    paths: RunPaths,
    code: &dyn ClassCode,
) -> Result<Vec<WrittenConfig>, Refusal> {
    let mut engine = SizingFactEngine::new(seed, sources, paths, code);
    engine.resolve_all(configs)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::contributions::Contribution;
    use crate::laws::FunctionLaw;

    /// A fact two providers declare cannot bind by uniqueness; the refusal names the explicit choice.
    #[test]
    fn a_fact_two_providers_declare_needs_an_explicit_source() {
        let mut engine = test_engine(Sources::new());
        engine.providers.insert(String::from("roof_area_in_m2"), vec![String::from("west"), String::from("east")]);
        let refusal = engine._bind("consumer", "roof_area_in_m2", Cardinality::One, false).expect_err("ambiguous");
        assert_eq!(refusal.class_name, "ConfigSizingError");
        assert!(refusal.message.contains("west.roof_area_in_m2"), "{}", refusal.message);
        assert!(refusal.message.contains("east.roof_area_in_m2"), "{}", refusal.message);
        assert!(refusal.message.contains("pass sources="), "{}", refusal.message);
    }

    /// An explicit reference picks its provider even when another config declares the same fact.
    #[test]
    fn an_explicit_source_binds_the_named_provider() {
        let mut sources = Sources::new();
        sources.insert(
            String::from("consumer"),
            BTreeMap::from([(
                String::from("roof_area_in_m2"),
                SourceReference::One(String::from("west.roof_area_in_m2")),
            )]),
        );
        let mut engine = test_engine(sources);
        engine.providers.insert(String::from("roof_area_in_m2"), vec![String::from("west"), String::from("east")]);
        engine.pool.insert(String::from("west"), BTreeMap::from([(String::from("roof_area_in_m2"), Value::from(4.0))]));
        engine.pool.insert(String::from("east"), BTreeMap::from([(String::from("roof_area_in_m2"), Value::from(9.0))]));
        let binding = engine._bind("consumer", "roof_area_in_m2", Cardinality::One, false).expect("a binding");
        assert_eq!(binding.provider, "west");
        assert_eq!(binding.value, Value::from(4.0));
        assert_eq!(binding.mode, LookupMode::EXPLICIT);
    }

    /// The seed context is a provider whose lookup carries `SEED`, as the report states it.
    #[test]
    fn a_seed_fact_binds_under_the_seed_provider() {
        let mut seed = SizingContext::default();
        seed.set("roof_area_in_m2", Value::from(12.0)).expect("a seed fact");
        let engine = SizingFactEngine::new(Some(seed), Sources::new(), test_paths(), &NoCode);
        let binding = engine._bind("consumer", "roof_area_in_m2", Cardinality::One, false).expect("a seed binding");
        assert_eq!(binding.provider, SizingFactEngine::SEED_PROVIDER);
        assert_eq!(binding.mode, LookupMode::SEED);
        assert_eq!(binding.value, Value::from(12.0));
    }

    /// The one registry the binding tests need, with the lifetime their engine holds.
    static NO_CODE: NoCode = NoCode;

    fn test_engine(sources: Sources) -> SizingFactEngine<'static> {
        SizingFactEngine::new(None, sources, test_paths(), &NO_CODE)
    }

    fn test_paths() -> RunPaths {
        RunPaths::new("/inputs", "/out", "/inputs/cache", "/work")
    }

    /// A registry for a system with no function laws or contributions.
    struct NoCode;

    impl ClassCode for NoCode {
        fn function_law(&self, _class: &str, _field: &str, name: &str) -> Result<FunctionLaw, Refusal> {
            Err(Refusal::new("NotImplementedError", format!("{name} is not ported.")))
        }

        fn contribution(&self, _class: &str, _position: usize, name: &str) -> Result<Contribution, Refusal> {
            Err(Refusal::new("NotImplementedError", format!("{name} is not ported.")))
        }
    }
}
