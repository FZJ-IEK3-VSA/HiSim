"""The checks of the inventory that read an energy-system file: its text, its bindings, its sizing, its wiring and its assemblies."""

from __future__ import annotations

from typing import ClassVar, Tuple

from hisim.setup_rules.rule import RuleStage
from hisim.setup_rules.rule_record import RuleNature, RuleRecord


class DocumentRecords:
    """Every check of an energy-system file, from reading it to its wiring and its assemblies, the first part of ``Inventory.RECORDS``."""

    RECORDS: ClassVar[Tuple[RuleRecord, ...]] = (
        RuleRecord(
            rule_id="reader.ef_00", codes=("EF-00",), nature=RuleNature.PARSE, when="load", enforcement="E", checks="the file suffix is .yaml/.yml",
            lives="hisim/energy_system/document.py:RawDocument._read_text; hisim/energy_system/executor.py:SimulationParametersReader.read",
        ),
        RuleRecord(
            rule_id="reader.ef_01", codes=("EF-01",), nature=RuleNature.PARSE, when="load", enforcement="E",
            checks="schema_version present and 6, in an energy-system file and in an assembly file",
            lives="hisim/energy_system/document.py:RawDocument.check_schema_version",
        ),
        RuleRecord(
            rule_id="reader.ef_02", codes=("EF-02",), nature=RuleNature.PARSE, when="load", enforcement="E", checks="no YAML key written twice",
            lives="hisim/energy_system/document.py:RawDocument._reject_duplicate_keys",
        ),
        RuleRecord(
            rule_id="reader.ef_03", codes=("EF-03",), nature=RuleNature.PARSE, when="load", enforcement="E",
            checks="readable YAML, a mapping, no unknown top-level key, some components",
            lives="hisim/energy_system/document.py:RawDocument._parse; hisim/energy_system/loader.py:EnergySystemReader._build", note="a missing setup_kind joins it",
        ),
        RuleRecord(
            rule_id="reader.ef_07", codes=("EF-07",), nature=RuleNature.PARSE, when="load / build", enforcement="E",
            checks="a block has the YAML type expected; a simulation-parameters file, address table or consuming block is well-formed",
            lives=(
                "hisim/energy_system/document.py:RawDocument.malformed; hisim/energy_system/address_table.py; "
                "hisim/energy_system/executor.py:SimulationParametersReader"
            ),
        ),
        RuleRecord(
            rule_id="document.no_absolute_path", codes=("EF-05",), nature=RuleNature.LAW, target="document", stage=RuleStage.LOAD,
            when="load; in a run on the file after its imports and groups were expanded",
            enforcement="E", checks="no absolute filesystem path in a value",
            lives="hisim/energy_system/rules/document.py:NoAbsolutePath",
        ),
        RuleRecord(
            rule_id="document.reference_syntax", codes=("EF-06",), nature=RuleNature.LAW, when="load", enforcement="E",
            checks="no wildcard or relative reference",
            lives="hisim/energy_system/names.py:NameRules._reference_error",
            note=(
                "stays: the reader decides it while it builds the model, which cannot hold the fault; a rule could only see the file once the reader built it"
                " (D9's reason for a parse fault, decided for PR 7)"
            ),
        ),
        RuleRecord(
            rule_id="document.valid_name", codes=("EF-08",), nature=RuleNature.LAW, target="document", stage=RuleStage.LOAD,
            when="load; in a run on the file after its imports and groups were expanded",
            enforcement="E", checks="a component, group, variant or option name is an identifier",
            lives="hisim/energy_system/rules/document.py:ValidName",
            note=(
                "the rule refuses a hyphenated name the expansion did not produce; the identifier check of every name as it is read, "
                "hisim/energy_system/names.py:NameRules.check_identifier, stays in the reader: the reader decides it while it builds the model, which cannot "
                "hold the fault; a rule could only see the file once the reader built it (D9's reason for a parse fault, decided for PR 7)"
            ),
        ),
        RuleRecord(
            rule_id="document.no_metadata_on_a_plain_run", codes=("EF-09",), nature=RuleNature.LAW, target="document", stage=RuleStage.LOAD,
            when="load, in a run on the expanded file",
            enforcement="E", checks="a file with metadata: (a run record) is only re-run",
            lives="hisim/energy_system/rules/document.py:NoMetadataOnAPlainRun",
            note=(
                "moved from hisim/energy_system/executor.py:EnergySystemExecutor.check_metadata; a LOAD rule, since it reads the document and whether the run"
                " is a re-run (LoadedDocument.rerun), not the built components"
            ),
        ),
        RuleRecord(
            rule_id="document.one_configuration_origin", codes=("EF-11",), nature=RuleNature.LAW, target="document", stage=RuleStage.LOAD,
            when="load; in a run on the file after its imports and groups were expanded",
            enforcement="E", checks="an entry names a preset or a constructor, never both",
            lives="hisim/energy_system/rules/document.py:OneConfigurationOrigin",
            note="split in PR 7 from the record of EF-11 and EF-12, one rule per code",
        ),
        RuleRecord(
            rule_id="document.configuration_stated", codes=("EF-12",), nature=RuleNature.LAW, target="document", stage=RuleStage.LOAD,
            when="load; in a run on the file after its imports and groups were expanded",
            enforcement="E", checks="an entry names at least one of preset, constructor, config",
            lives="hisim/energy_system/rules/document.py:ConfigurationStated",
            note="split in PR 7 from the record of EF-11 and EF-12, one rule per code",
        ),
        RuleRecord(
            rule_id="document.constructor_block", codes=("EF-14",), nature=RuleNature.LAW, when="load", enforcement="E",
            checks="a constructor block names exactly one constructor",
            lives="hisim/energy_system/entries.py:EntryReader._constructor",
            note=(
                "stays: the reader decides it while it builds the model, which cannot hold the fault; a rule could only see the file once the reader built it"
                " (D9's reason for a parse fault, decided for PR 7)"
            ),
        ),
        RuleRecord(
            rule_id="document.known_entry_keys", codes=("EF-18",), nature=RuleNature.LAW, when="load", enforcement="E",
            checks="an entry, group, variant or option uses only its closed key set",
            lives="hisim/energy_system/entries.py:EntryReader.entry; hisim/energy_system/loader.py:EnergySystemReader._check_block_keys",
            note=(
                "stays: the reader decides it while it builds the model, which cannot hold the fault; a rule could only see the file once the reader built it"
                " (D9's reason for a parse fault, decided for PR 7); the entry reader also reads the members of an assembly file"
            ),
        ),
        RuleRecord(
            rule_id="document.input_item_shape", codes=("EF-19",), nature=RuleNature.LAW, when="load", enforcement="E",
            checks="an input item is a defaults, wire or feed item",
            lives="hisim/energy_system/entries.py:EntryReader._check_item_keys",
            note=(
                "stays: the reader decides it while it builds the model, which cannot hold the fault; a rule could only see the file once the reader built it"
                " (D9's reason for a parse fault, decided for PR 7)"
            ),
        ),
        RuleRecord(
            rule_id="document.known_source", codes=("EF-20",), nature=RuleNature.LAW, target="document", stage=RuleStage.LOAD,
            when="load; in a run on the file after its imports and groups were expanded",
            enforcement="E", checks="an input item names a component the file declares",
            lives="hisim/energy_system/rules/document.py:KnownSource",
        ),
        RuleRecord(
            rule_id="document.one_input_spelling", codes=("EF-24",), nature=RuleNature.LAW, target="document", stage=RuleStage.LOAD,
            when="load; in a run on the file after its imports and groups were expanded",
            enforcement="E", checks="one consumer-source pair is spelled as wires or as feeds, not both; no defaults item repeated",
            lives="hisim/energy_system/rules/document.py:OneInputSpelling",
        ),
        RuleRecord(
            rule_id="document.no_duplicate_feed", codes=("EF-2C",), nature=RuleNature.LAW, target="document", stage=RuleStage.LOAD,
            when="load; in a run on the file after its imports and groups were expanded",
            enforcement="E", checks="one source output fed once into an aggregator (file level)",
            lives="hisim/energy_system/rules/document.py:NoDuplicateFeed",
            note=(
                "the validator raised it as EF-25; PR 7 gave it the catalogue code EF-2C, since the wiring rule wiring.feed_unique (EF-25) "
                "checks something else, the participant outputs an aggregator measures after its feeds are resolved"
            ),
        ),
        RuleRecord(
            rule_id="document.no_duplicate_wire", codes=("EF-2D",), nature=RuleNature.LAW, target="document", stage=RuleStage.LOAD,
            when="load; in a run on the file after its imports and groups were expanded",
            enforcement="E", checks="one input wired once (file level)",
            lives="hisim/energy_system/rules/document.py:NoDuplicateWire",
            note=(
                "the validator raised it as EF-26; PR 7 gave it the catalogue code EF-2D, since the wiring rule wiring.no_input_fed_twice (EF-26) "
                "checks something else, every wire the build plans, those a bare defaults item adds included"
            ),
        ),
        RuleRecord(
            rule_id="document.known_sizing_source", codes=("EF-40",), nature=RuleNature.LAW, target="document", stage=RuleStage.LOAD,
            when="load; in a run on the file after its imports and groups were expanded",
            enforcement="E", checks="sizing_sources names an existing component",
            lives="hisim/energy_system/rules/document.py:KnownSizingSource",
            note="split in PR 7 from the record of EF-40 and EF-41, one rule per code",
        ),
        RuleRecord(
            rule_id="document.sizing_source_names_its_fact", codes=("EF-41",), nature=RuleNature.LAW, target="document", stage=RuleStage.LOAD,
            when="load; in a run on the file after its imports and groups were expanded",
            enforcement="E", checks="a sizing_sources reference names the fact it is written under",
            lives="hisim/energy_system/rules/document.py:SizingSourceNamesItsFact",
            note="split in PR 7 from the record of EF-40 and EF-41, one rule per code",
        ),
        RuleRecord(
            rule_id="document.no_nested_group", codes=("EF-50",), nature=RuleNature.LAW, when="load", enforcement="E",
            checks="an entry carries no group keys",
            lives="hisim/energy_system/entries.py:EntryReader.entry",
            note=(
                "stays: the reader decides it while it builds the model, which cannot hold the fault; a rule could only see the file once the reader built it"
                " (D9's reason for a parse fault, decided for PR 7)"
            ),
        ),
        RuleRecord(
            rule_id="document.one_group_per_component", codes=("EF-51",), nature=RuleNature.LAW, target="document", stage=RuleStage.LOAD,
            when="load; in a run on the file after its imports and groups were expanded",
            enforcement="E", checks="a component is in at most one group",
            lives="hisim/energy_system/rules/document.py:OneGroupPerComponent",
        ),
        RuleRecord(
            rule_id="document.no_name_collision", codes=("EF-52",), nature=RuleNature.LAW, target="document", stage=RuleStage.LOAD,
            when="load; in a run on the file after its imports and groups were expanded",
            enforcement="E", checks="component, group, variant and expanded import names do not collide",
            lives="hisim/energy_system/rules/document.py:NoNameCollision",
            note=(
                "named document.unique_name in the design record, renamed in PR 7 since components.unique_name (CB-02) holds the name; "
                "the collision of two expanded import names stays with the expansion, "
                "hisim/energy_system/assemblies/expansion.py:ImportExpander._check_names, which cannot build the expanded file it would hand the rule"
            ),
        ),
        RuleRecord(
            rule_id="document.group_enabled_flag", codes=("EF-53",), nature=RuleNature.LAW, when="load", enforcement="E",
            checks="a group's enabled is a bool",
            lives="hisim/energy_system/loader.py:EnergySystemReader._build_groups",
            note=(
                "stays: the reader decides it while it builds the model, which cannot hold the fault; a rule could only see the file once the reader built it"
                " (D9's reason for a parse fault, decided for PR 7)"
            ),
        ),
        RuleRecord(
            rule_id="document.group_not_empty", codes=("EF-54",), nature=RuleNature.LAW, when="load", enforcement="E",
            checks="a group lists a component",
            lives="hisim/energy_system/loader.py:EnergySystemReader._build_groups",
            note=(
                "stays: the reader decides it while it builds the model, which cannot hold the fault; a rule could only see the file once the reader built it"
                " (D9's reason for a parse fault, decided for PR 7); a run checks the expanded file, which keeps no group, so a rule would see the group only"
                " in the raw document"
            ),
        ),
        RuleRecord(
            rule_id="document.known_variant_option", codes=("EF-55",), nature=RuleNature.LAW, when="load", enforcement="E",
            checks="selected names an option",
            lives="hisim/energy_system/loader.py:EnergySystemReader._build_variants",
            note=(
                "stays: the reader decides it while it builds the model, which cannot hold the fault; a rule could only see the file once the reader built it"
                " (D9's reason for a parse fault, decided for PR 7); the expansion of a run cannot resolve a selection naming no option, so a rule after it "
                "would come too late"
            ),
        ),
        RuleRecord(
            rule_id="document.variant_not_empty", codes=("EF-56",), nature=RuleNature.LAW, when="load", enforcement="E",
            checks="a variant offers an option",
            lives="hisim/energy_system/loader.py:EnergySystemReader._build_options",
            note=(
                "stays: the reader decides it while it builds the model, which cannot hold the fault; a rule could only see the file once the reader built it"
                " (D9's reason for a parse fault, decided for PR 7); the expansion of a run cannot resolve a variant without options, so a rule after it "
                "would come too late"
            ),
        ),
        RuleRecord(
            rule_id="document.one_variant_per_component", codes=("EF-57",), nature=RuleNature.LAW, target="document", stage=RuleStage.LOAD,
            when="load; in a run on the file after its imports and groups were expanded",
            enforcement="E", checks="a component is declared by at most one variant",
            lives="hisim/energy_system/rules/document.py:OneVariantPerComponent",
        ),
        RuleRecord(
            rule_id="document.not_cut_from_v1", codes=("EF-73",), nature=RuleNature.LAW, when="load", enforcement="E",
            checks="a construct cut from v1 is refused by name",
            lives="hisim/energy_system/imports_reader.py:CutConstructs.error",
            note=(
                "stays: the reader decides it while it builds the model, which cannot hold the fault; a rule could only see the file once the reader built it"
                " (D9's reason for a parse fault, decided for PR 7); the imports reader and the assembly reader refuse the same constructs"
            ),
        ),
        RuleRecord(
            rule_id="bindings.class_importable", codes=("EF-10",), nature=RuleNature.LAW, target="bindings", stage=RuleStage.BUILD, when="build", enforcement="E",
            checks="the dotted class path imports a HiSim component with an annotated config",
            lives="hisim/energy_system/rules/bindings.py:ClassImportable",
            note="the refusals are recorded by hisim/energy_system/classes.py:ClassBinder.resolve_classes",
        ),
        RuleRecord(
            rule_id="bindings.known_preset", codes=("EF-13",), nature=RuleNature.LAW, target="bindings", stage=RuleStage.BUILD, when="build", enforcement="E",
            checks="the preset is declared by the config class", lives="hisim/energy_system/rules/bindings.py:KnownPreset",
        ),
        RuleRecord(
            rule_id="bindings.known_constructor", codes=("EF-15",), nature=RuleNature.LAW, target="bindings", stage=RuleStage.BUILD, when="build", enforcement="E",
            checks="the constructor is declared by the config class", lives="hisim/energy_system/rules/bindings.py:KnownConstructor",
        ),
        RuleRecord(
            rule_id="bindings.constructor_arguments", codes=("EF-16",), nature=RuleNature.LAW, target="bindings", stage=RuleStage.BUILD, when="build", enforcement="E",
            checks="no unknown and no missing required argument", lives="hisim/energy_system/rules/bindings.py:ConstructorArguments",
        ),
        RuleRecord(
            rule_id="bindings.known_config_field", codes=("EF-17",), nature=RuleNature.LAW, target="bindings", stage=RuleStage.BUILD, when="build", enforcement="E",
            checks="every config key is a field; component_id is not set in config", lives="hisim/energy_system/rules/bindings.py:KnownConfigField",
        ),
        RuleRecord(
            rule_id="bindings.decodable_value", codes=("EF-1A",), nature=RuleNature.LAW, target="bindings", stage=RuleStage.BUILD, when="build", enforcement="E",
            checks="a value decodes into its field's type",
            lives="hisim/energy_system/rules/bindings.py:DecodableValue",
            note=(
                "the refusals are raised by hisim/energy_system/codec.py:ConfigValueCodec and hisim/energy_system/configure.py:EntryConfigurator and "
                "recorded per entry by hisim/energy_system/configure.py:ConfigurationOutcome.attempt"
            ),
        ),
        RuleRecord(
            rule_id="bindings.auto_only_on_a_sized_field", codes=("EF-1B",), nature=RuleNature.LAW, target="bindings", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="AUTO only on a field with a sizing law", lives="hisim/energy_system/rules/bindings.py:AutoOnlyOnASizedField",
        ),
        RuleRecord(
            rule_id="bindings.sizing_fact_is_read", codes=("EF-43",), nature=RuleNature.LAW, target="bindings", stage=RuleStage.BUILD, when="build", enforcement="E",
            checks="sizing_sources names a fact the class's laws read", lives="hisim/energy_system/rules/bindings.py:SizingFactIsRead",
        ),
        RuleRecord(
            rule_id="bindings.path_variable_known", codes=("EF-04",), nature=RuleNature.LAW, target="bindings", stage=RuleStage.BUILD, when="build", enforcement="E",
            checks="a ${name} names a registered path variable", lives="hisim/energy_system/rules/bindings.py:PathVariableKnown",
            note=(
                "the refusals are raised by hisim/energy_system/path_resolver.py:PathResolver.resolve and recorded per entry by "
                "hisim/energy_system/configure.py:ConfigurationOutcome.attempt; a path resolved outside the configuring of a file still raises there"
            ),
        ),
        RuleRecord(
            rule_id="sizing.fact_provided", codes=("EF-4A",), nature=RuleNature.LAW, target="sizing", stage=RuleStage.BUILD, when="build", enforcement="E",
            checks="a fact a law reads is provided by somebody",
            lives="hisim/energy_system/rules/sizing.py:FactProvided",
            note="the vocabulary is the house's, §4.3; the rule is not",
        ),
        RuleRecord(
            rule_id="sizing.provider_unambiguous", codes=("EF-4B",), nature=RuleNature.LAW, target="sizing", stage=RuleStage.BUILD, when="build", enforcement="E",
            checks="several providers need a source line", lives="hisim/energy_system/rules/sizing.py:ProviderUnambiguous",
            note="the kernel's refusal is raised by hisim/config/engine.py and recorded by hisim/energy_system/sizing_bridge.py:resolve_sizing; the rule classifies it",
        ),
        RuleRecord(
            rule_id="sizing.source_is_a_provider", codes=("EF-4C",), nature=RuleNature.LAW, target="sizing", stage=RuleStage.BUILD, when="build", enforcement="E",
            checks="a source line names a component that declares the fact",
            lives="hisim/energy_system/rules/sizing.py:SourceIsAProvider",
            note="the kernel's refusal is raised by hisim/config/engine.py and recorded by hisim/energy_system/sizing_bridge.py:resolve_sizing; the rule classifies it",
        ),
        RuleRecord(
            rule_id="sizing.fact_not_null", codes=("EF-4D",), nature=RuleNature.LAW, target="sizing", stage=RuleStage.BUILD, when="build", enforcement="E",
            checks="the provider gives a value", lives="hisim/energy_system/rules/sizing.py:FactNotNull",
            note="the kernel's refusal is raised by hisim/config/engine.py and recorded by hisim/energy_system/sizing_bridge.py:resolve_sizing; the rule classifies it",
        ),
        RuleRecord(
            rule_id="sizing.source_shape", codes=("EF-4E",), nature=RuleNature.LAW, target="sizing", stage=RuleStage.BUILD, when="build", enforcement="E",
            checks="the mapping shape fits the law's cardinality",
            lives="hisim/energy_system/rules/sizing.py:SourceShape",
            note="the kernel's refusal is raised by hisim/config/engine.py and recorded by hisim/energy_system/sizing_bridge.py:resolve_sizing; the rule classifies it",
        ),
        RuleRecord(
            rule_id="sizing.no_field_cycle", codes=("EF-4F",), nature=RuleNature.LAW, target="sizing", stage=RuleStage.BUILD, when="build", enforcement="E",
            checks="sibling Self(...) reads form no cycle", lives="hisim/energy_system/rules/sizing.py:NoFieldCycle",
            note="the kernel's refusal is raised by hisim/config/engine.py and recorded by hisim/energy_system/sizing_bridge.py:resolve_sizing; the rule classifies it",
        ),
        RuleRecord(
            rule_id="sizing.one_read_shape", codes=("EF-4G",), nature=RuleNature.LAW, target="sizing", stage=RuleStage.BUILD, when="build", enforcement="E",
            checks="a fact is read many-fold or once, not both; no repeated provider",
            lives="hisim/energy_system/rules/sizing.py:OneReadShape",
            note="the kernel's refusal is raised by hisim/config/engine.py and recorded by hisim/energy_system/sizing_bridge.py:resolve_sizing; the rule classifies it",
        ),
        RuleRecord(
            rule_id="sizing.unique_instance", codes=("EF-4H",), nature=RuleNature.LAW, target="sizing", stage=RuleStage.BUILD, when="build", enforcement="E",
            checks="every config has component_id.name, no two share it", lives="hisim/energy_system/rules/sizing.py:UniqueInstance",
            note=(
                "the kernel's refusal is raised by hisim/config/engine.py:SizingFactEngine.register and recorded by "
                "hisim/energy_system/sizing_bridge.py:resolve_sizing; the rule classifies it"
            ),
        ),
        RuleRecord(
            rule_id="sizing.sized_together", codes=("EF-4J",), nature=RuleNature.LAW, target="sizing", stage=RuleStage.BUILD, when="build", enforcement="E",
            checks="a SizedTogether group is stated whole or not at all", lives="hisim/energy_system/rules/sizing.py:SizedTogetherWhole",
            note=(
                "the kernel's refusal is raised by hisim/config/sizing.py:SizedTogether.check and recorded by "
                "hisim/energy_system/sizing_bridge.py:resolve_sizing; the rule classifies it"
            ),
        ),
        RuleRecord(
            rule_id="sizing.resolved", codes=("EF-4X",), nature=RuleNature.LAW, target="sizing", stage=RuleStage.BUILD, when="build", enforcement="E",
            checks="the kernel made progress and no law raised", lives="hisim/energy_system/rules/sizing.py:Resolved",
            note="the kernel's refusal is raised by hisim/config/engine.py and recorded by hisim/energy_system/sizing_bridge.py:resolve_sizing; the rule classifies it",
        ),
        RuleRecord(
            rule_id="sizing.unconsumed_fact", codes=("EF-4K",), nature=RuleNature.DOMAIN, target="sizing", stage=RuleStage.BUILD, when="build", enforcement="L",
            checks="a provided fact nobody reads", lives="hisim/energy_system/rules/sizing.py:UnconsumedFact",
            note="the run record keeps the lines as warnings (hisim/energy_system/configure.py:ConfigurationOutcome.configured)",
        ),
        RuleRecord(
            rule_id="sizing.sizing_source_enabled", codes=("EF-42",), nature=RuleNature.LAW, when="build", enforcement="E",
            checks="a scalar sizing source is not in a disabled group or unselected option",
            lives="hisim/energy_system/groups.py:GroupExpander._dangling_scalar_error; hisim/energy_system/assemblies/addresses.py:_rewrite_sizing",
            note=(
                "stays: the expansion of groups and imports decides it while it builds the expanded file, which cannot hold a source "
                "naming a removed component; a rule could only see the file once it was expanded (decided for PR 8)"
            ),
        ),
        RuleRecord(
            rule_id="wiring.output_exists", codes=("EF-21",), nature=RuleNature.LAW, target="wiring", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="a wire, feed or consuming output names an existing output; a written wire never names a derived one; default feeds are unambiguous",
            lives="hisim/energy_system/rules/wiring.py:OutputExists",
            note=(
                "the refusals are recorded by hisim/energy_system/feed_resolution.py:DynamicConnectionResolver._resolve_feed and "
                "hisim/energy_system/aggregator_ports.py:AggregatorPortChecker.check_ports_were_created"
            ),
        ),
        RuleRecord(
            rule_id="wiring.input_exists", codes=("EF-22",), nature=RuleNature.LAW, target="wiring", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="the same for inputs", lives="hisim/energy_system/rules/wiring.py:InputExists",
            note="the refusals are recorded by hisim/energy_system/aggregator_ports.py:AggregatorPortChecker.check_ports_were_created",
        ),
        RuleRecord(
            rule_id="wiring.defaults_declared", codes=("EF-23",), nature=RuleNature.LAW, target="wiring", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="a bare defaults item has default connections declared for the source class",
            lives="hisim/energy_system/rules/wiring.py:DefaultsDeclared",
            note="the refusals are recorded by hisim/energy_system/wiring.py:WiringPlanner._expand_default_item",
        ),
        RuleRecord(
            rule_id="wiring.no_input_fed_twice", codes=("EF-26",), nature=RuleNature.LAW, target="wiring", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="after default expansion, one input has one wire", lives="hisim/energy_system/rules/wiring.py:NoInputFedTwice",
        ),
        RuleRecord(
            rule_id="wiring.feed_unique", codes=("EF-25",), nature=RuleNature.LAW, target="wiring", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="one participant output enters an aggregator once", lives="hisim/energy_system/rules/wiring.py:FeedUnique",
            note="the refusals are recorded by hisim/energy_system/aggregator_ports.py:AggregatorPortChecker.check_participant_ports_are_unique",
        ),
        RuleRecord(
            rule_id="wiring.target_is_an_aggregator", codes=("EF-27",), nature=RuleNature.LAW, target="wiring", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="feeds go to a component with dynamic channels", lives="hisim/energy_system/rules/wiring.py:TargetIsAnAggregator",
            note="the refusals are recorded by hisim/energy_system/feed_resolution.py:DynamicConnectionResolver.resolve_target",
        ),
        RuleRecord(
            rule_id="wiring.channel_matches", codes=("EF-28",), nature=RuleNature.LAW, target="wiring", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="a feed's tags match exactly one channel", lives="hisim/energy_system/rules/wiring.py:ChannelMatches",
            note="the refusals are recorded by hisim/energy_system/channel_matching.py:ChannelMatcher.match",
        ),
        RuleRecord(
            rule_id="wiring.dispatch_rule", codes=("EF-29",), nature=RuleNature.LAW, target="wiring", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="a dispatch block where and only where the channel dispatches; no rank on a forbidding channel; allowed dispatch tags",
            lives="hisim/energy_system/rules/wiring.py:DispatchRuleHolds",
            note="the refusals are recorded by hisim/energy_system/channel_matching.py:ChannelMatcher._check_dispatch_rule, _check_dispatch_tags",
        ),
        RuleRecord(
            rule_id="wiring.known_tag", codes=("EF-2A",), nature=RuleNature.LAW, target="wiring", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="a component-type or flow tag is a known enum member", lives="hisim/energy_system/rules/wiring.py:KnownTag",
            note=(
                "the refusals are recorded by hisim/energy_system/channels.py:TagDecoder.component_type, flow_tags; refused as EnergySystemWiringError, where"
                " EnergySystemBindingError was raised before"
            ),
        ),
        RuleRecord(
            rule_id="wiring.dispatch_signal_unique", codes=("EF-2B",), nature=RuleNature.LAW, target="wiring", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="two feeds do not claim one control signal", lives="hisim/energy_system/rules/wiring.py:DispatchSignalUnique",
            note="the refusals are recorded by hisim/energy_system/dispatch_signals.py:DispatchSignalPlanner.check",
        ),
        RuleRecord(
            rule_id="wiring.port_types_agree", codes=("EF-30",), nature=RuleNature.LAW, target="wiring", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="load type and unit agree across a wire or feed (ANY matches)", lives="hisim/energy_system/rules/wiring.py:PortTypesAgree",
            note=(
                "the refusals are recorded by hisim/energy_system/channel_matching.py:ChannelMatcher._check_port_types and, for an aggregator's own refusal, "
                "DynamicConnectionResolver.resolve_target"
            ),
        ),
        RuleRecord(
            rule_id="wiring.mandatory_input_fed", codes=("EF-31",), nature=RuleNature.LAW, target="wiring", stage=RuleStage.BUILD, when="build",
            enforcement="E (L when allowed)", checks="a mandatory input is fed; allow_unconnected_mandatory only logs",
            lives="hisim/energy_system/rules/wiring.py:MandatoryInputFed",
            note="the inputs that make a device need a building are listed in §6.8; an allowed open input is logged by hisim/energy_system/wiring.py:WiredSystem.apply",
        ),
        RuleRecord(
            rule_id="wiring.port_name_free", codes=("EF-32",), nature=RuleNature.LAW, target="wiring", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="feed resolution creates no port name that exists", lives="hisim/energy_system/rules/wiring.py:PortNameFree",
            note="the refusals are recorded by hisim/energy_system/aggregator_ports.py:AggregatorPortChecker.check_port_names_are_free",
        ),
        RuleRecord(
            rule_id="wiring.constructed", codes=("EF-33",), nature=RuleNature.LAW, target="wiring", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="a component constructor did not raise", lives="hisim/energy_system/rules/wiring.py:Constructed",
            note="the refusals are recorded by hisim/energy_system/wiring.py:ComponentBuilder._construct; the refusal is raised from the constructor's exception",
        ),
        RuleRecord(
            rule_id="wiring.consuming_output_carrier", codes=("EF-7M",), nature=RuleNature.LAW, target="wiring", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="a consuming output's energy port carries the need's carrier", lives="hisim/energy_system/rules/wiring.py:ConsumingOutputCarrier",
        ),
        RuleRecord(
            rule_id="wiring.meter_feed_count", codes=("EF-7N",), nature=RuleNature.LAW, target="wiring", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="the meter's class declares exactly one feed per consuming output", lives="hisim/energy_system/rules/wiring.py:MeterFeedCount",
            note="the feed a consuming output lands as is read by hisim/energy_system/feed_resolution.py:DynamicConnectionResolver.declared_feeds_for",
        ),
        RuleRecord(
            rule_id="wiring.no_double_count", codes=("EF-7T",), nature=RuleNature.LAW, target="wiring", stage=RuleStage.BUILD, when="build",
            enforcement="E", checks="an aggregator does not read another aggregator's output while both observe one flow",
            lives="hisim/energy_system/rules/wiring.py:NoDoubleCount",
        ),
        RuleRecord(
            rule_id="wiring.unconsumed_source", codes=("EF-34",), nature=RuleNature.DOMAIN, target="wiring", stage=RuleStage.BUILD, when="build",
            enforcement="L", checks="a component feeds nobody", lives="hisim/energy_system/rules/wiring.py:UnconsumedSource",
            note="the run record keeps the lines as warnings (hisim/energy_system/executor.py:EnergySystemExecutor.construct)",
        ),
        RuleRecord(
            rule_id="wiring.unmetered_output_of_a_need", codes=("EF-35",), nature=RuleNature.DOMAIN, target="wiring", stage=RuleStage.BUILD, when="build",
            enforcement="L", checks="a metered consumer's other outputs of the same carrier are named in the need",
            lives="hisim/energy_system/rules/wiring.py:UnmeteredOutputOfANeed",
        ),
        RuleRecord(
            rule_id="reader.ef_70", codes=("EF-70",), nature=RuleNature.PARSE, when="load / build", enforcement="E",
            checks="an assembly or imports block is well-formed; the assembly's kind is assembly",
            lives="hisim/energy_system/imports_reader.py:ImportsReader.shape_error; hisim/energy_system/assemblies/reader.py:AssemblyReader.build",
        ),
        RuleRecord(
            rule_id="assemblies.found", codes=("EF-71",), nature=RuleNature.LAW, target="assemblies", stage=RuleStage.BUILD,
            when="build", enforcement="E",
            checks="the assembly is in one library directory",
            lives="hisim/energy_system/rules/assemblies.py:AssemblyFound",
            note=(
                "the lookups are recorded by hisim/energy_system/assemblies/resolver.py:AssemblyResolver.find, every import's; the refusal of a library "
                "directory that does not exist stays in AssemblyResolver.__init__, a configuration of the machine refused when the resolver is made, before "
                "any file"
            ),
        ),
        RuleRecord(
            rule_id="assemblies.found_once", codes=("EF-72",), nature=RuleNature.LAW, target="assemblies", stage=RuleStage.BUILD,
            when="build", enforcement="E",
            checks="not in two",
            lives="hisim/energy_system/rules/assemblies.py:AssemblyFoundOnce",
            note="the lookups are recorded by hisim/energy_system/assemblies/resolver.py:AssemblyResolver.find",
        ),
        RuleRecord(
            rule_id="assemblies.library_valid", codes=("EF-75", "EF-78", "EF-79"), nature=RuleNature.LAW, target="assemblies", stage=RuleStage.BUILD,
            when="build; CI tests/assemblies/test_assembly_library.py", enforcement="E",
            checks=(
                "the assembly file passes the library check (the 45 problems LibraryChecker.check lists: name equals path, members load, parameters described"
                " with defaults, units and ranges, constraints consistent, variants cover the selector, ports and placeholders name members, a tests: "
                "contract with bounds, monotone and expect entries); a parameter's unit equals its field's and the "
                "instance index feeds only a whole number without a unit (EF-78), a field fed by a number parameter has a unit (EF-79)"
            ),
            lives="hisim/energy_system/rules/assemblies.py:LibraryValid",
            note=(
                "the checker moved whole into the package (hisim/energy_system/rules/assemblies.py:LibraryChecker); its problems are one rule with 45 messages; the "
                "CI test tests/assemblies/test_assembly_library.py runs the checker on every library file. PR 9 merged the record assemblies.parameter_unit "
                "(EF-78, EF-79): the unit problems are problems of the library check, listed in the fault of EF-75 under their own codes as they always were,"
                " and a rule of their own would take them out of that list"
            ),
        ),
        RuleRecord(
            rule_id="assemblies.parameter_valid", codes=("EF-76",), nature=RuleNature.LAW, target="assemblies", stage=RuleStage.BUILD,
            when="build", enforcement="E",
            checks="an import parameter has the type, value and range its declaration states",
            lives="hisim/energy_system/rules/assemblies.py:ParameterValid",
            note=(
                "the refusals are recorded by hisim/energy_system/assemblies/parameters.py:resolve_selection and, for a member's preset parameter and display"
                " template, by hisim/energy_system/assemblies/addresses.py:member_units"
            ),
        ),
        RuleRecord(
            rule_id="assemblies.constraint_holds", codes=("EF-77",), nature=RuleNature.LAW, target="assemblies", stage=RuleStage.BUILD,
            when="build", enforcement="E",
            checks="exactly_one_of / all_or_none_of hold",
            lives="hisim/energy_system/rules/assemblies.py:ConstraintHolds",
            note="the refusals are recorded by hisim/energy_system/assemblies/parameters.py:resolve_selection",
        ),
        RuleRecord(
            rule_id="assemblies.port_has_a_partner", codes=("EF-7A",), nature=RuleNature.LAW, target="assemblies", stage=RuleStage.BUILD,
            when="build", enforcement="E",
            checks="a required port finds a candidate; a many-fact port a provider",
            lives="hisim/energy_system/rules/assemblies.py:PortHasAPartner",
            note="the refusals are recorded by hisim/energy_system/assemblies/binding.py:PortBinder.decide, _many_fact",
        ),
        RuleRecord(
            rule_id="assemblies.port_unambiguous", codes=("EF-7B",), nature=RuleNature.LAW, target="assemblies", stage=RuleStage.BUILD,
            when="build", enforcement="E",
            checks="several candidates need a verb",
            lives="hisim/energy_system/rules/assemblies.py:PortUnambiguous",
            note="the refusals are recorded by hisim/energy_system/assemblies/binding.py:PortBinder.decide, resolve",
        ),
        RuleRecord(
            rule_id="assemblies.required_port_not_declined", codes=("EF-7C",), nature=RuleNature.LAW, target="assemblies", stage=RuleStage.BUILD,
            when="build", enforcement="E",
            checks="no none: on a required port",
            lives="hisim/energy_system/rules/assemblies.py:RequiredPortNotDeclined",
            note="the refusals are recorded by hisim/energy_system/assemblies/binding.py:PortBinder.decide",
        ),
        RuleRecord(
            rule_id="assemblies.bound_partner_exists", codes=("EF-7D",), nature=RuleNature.LAW, target="assemblies", stage=RuleStage.BUILD,
            when="build", enforcement="E",
            checks="the bind target exists",
            lives="hisim/energy_system/rules/assemblies.py:BoundPartnerExists",
            note="the refusals are recorded by hisim/energy_system/assemblies/binding.py:PortBinder.decide, check_declared, resolve, provided",
        ),
        RuleRecord(
            rule_id="assemblies.optional_port_decided", codes=("EF-7E",), nature=RuleNature.LAW, target="assemblies", stage=RuleStage.BUILD,
            when="build", enforcement="E",
            checks="an optional port with candidates carries a verb",
            lives="hisim/energy_system/rules/assemblies.py:OptionalPortDecided",
            note="the refusals are recorded by hisim/energy_system/assemblies/binding.py:PortBinder.decide",
        ),
        RuleRecord(
            rule_id="assemblies.verb_on_an_active_port", codes=("EF-7F",), nature=RuleNature.LAW, target="assemblies", stage=RuleStage.BUILD,
            when="build", enforcement="E",
            checks="no verb on a switched-off port",
            lives="hisim/energy_system/rules/assemblies.py:VerbOnAnActivePort",
            note="the refusals are recorded by hisim/energy_system/assemblies/binding.py:PortBinder.decide",
        ),
        RuleRecord(
            rule_id="assemblies.known_port", codes=("EF-7G",), nature=RuleNature.LAW, target="assemblies", stage=RuleStage.BUILD,
            when="build", enforcement="E",
            checks="a verb names an existing port of the right kind",
            lives="hisim/energy_system/rules/assemblies.py:KnownPort",
            note="the refusals are recorded by hisim/energy_system/assemblies/binding.py:PortBinder.bind",
        ),
        RuleRecord(
            rule_id="assemblies.bound_output_is_read", codes=("EF-7H",), nature=RuleNature.LAW, target="assemblies", stage=RuleStage.BUILD,
            when="build", enforcement="E",
            checks="a bound provided output is one the port's wires name",
            lives="hisim/energy_system/rules/assemblies.py:BoundOutputIsRead",
            note="the refusals are recorded by hisim/energy_system/assemblies/binding.py:PortBinder.provided",
        ),
        RuleRecord(
            rule_id="assemblies.port_contract", codes=("EF-7J",), nature=RuleNature.LAW, target="assemblies", stage=RuleStage.BUILD,
            when="build", enforcement="E",
            checks="a port fits its members (carrier, fact, circuit lowering, observer, controllables); placeholders have counterparts",
            lives="hisim/energy_system/rules/assemblies.py:PortContract",
            note=(
                "the refusals are recorded by hisim/energy_system/assemblies/binding.py:PortBinder.lower, _carrier, _land_fact, _lower_circuit, _observe, "
                "_plan_controllables and hisim/energy_system/assemblies/expansion.py:ImportExpander.expand, _site_owner"
            ),
        ),
        RuleRecord(
            rule_id="assemblies.circuit_ends_match", codes=("EF-7K",), nature=RuleNature.LAW, target="assemblies", stage=RuleStage.BUILD,
            when="build", enforcement="E",
            checks="both ends of a circuit binding name one circuit, written consistently",
            lives="hisim/energy_system/rules/assemblies.py:CircuitEndsMatch",
            note="the refusals are recorded by hisim/energy_system/assemblies/binding.py:PortBinder._joined, resolve",
        ),
        RuleRecord(
            rule_id="assemblies.one_provider_per_carrier", codes=("EF-7L",), nature=RuleNature.DOMAIN, target="assemblies", stage=RuleStage.BUILD,
            when="build", enforcement="E",
            checks="a carrier has exactly one provider; a provider has a bound consumer; a required need a provider",
            lives="hisim/energy_system/rules/assemblies.py:OneProviderPerCarrier",
            note=(
                "one site with one supply per carrier: a district or a plant with two grid connections is refused; today no setup has two; the refusals are "
                "recorded by hisim/energy_system/assemblies/binding.py:PortBinder.bind, _carrier"
            ),
        ),
        RuleRecord(
            rule_id="assemblies.order_valid", codes=("EF-7P",), nature=RuleNature.LAW, target="assemblies", stage=RuleStage.BUILD,
            when="build", enforcement="E",
            checks="an evaluation order names each number once; recorded members follow the record's sequence",
            lives="hisim/energy_system/rules/assemblies.py:OrderValid",
            note=(
                "the refusals are recorded by hisim/energy_system/assemblies/addresses.py:sequence and "
                "hisim/energy_system/assemblies/expansion.py:recorded_sequence_refusal"
            ),
        ),
        RuleRecord(
            rule_id="assemblies.observer_selection", codes=("EF-7S",), nature=RuleNature.LAW, target="assemblies", stage=RuleStage.BUILD,
            when="build", enforcement="E",
            checks="an observes: selector resolves",
            lives="hisim/energy_system/rules/assemblies.py:ObserverSelection",
            note=(
                "the refusals are recorded by hisim/energy_system/assemblies/selection.py:SelectionPlan._select, which the wiring runs; the rule reads the "
                "built file"
            ),
        ),
        RuleRecord(
            rule_id="assemblies.actuation_selection", codes=("EF-7U",), nature=RuleNature.LAW, target="assemblies", stage=RuleStage.BUILD,
            when="build", enforcement="E",
            checks="a controllable selection resolves",
            lives="hisim/energy_system/rules/assemblies.py:ActuationSelection",
            note=(
                "the refusals are recorded by hisim/energy_system/assemblies/selection.py:SelectionPlan.__call__, which the wiring runs; the rule reads the "
                "built file"
            ),
        ),
        RuleRecord(
            rule_id="assemblies.weight_free", codes=("EF-7V",), nature=RuleNature.LAW, target="assemblies", stage=RuleStage.BUILD,
            when="build", enforcement="E",
            checks="a derived weight reaches no other kind's base weight",
            lives="hisim/energy_system/rules/assemblies.py:WeightFree",
            note=(
                "the refusals are recorded by hisim/energy_system/assemblies/selection.py:SelectionPlan._rank, collision, which the wiring runs; the rule "
                "reads the built file"
            ),
        ),
    )
