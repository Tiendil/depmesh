from __future__ import annotations

import pytest
from llm_tool_cli.core.result import UnwrapError

from depmesh.filesets import (
    CommandSelection,
    FilesetCatalog,
    SelectionExpression,
    errors,
    validate_catalog,
    validate_fixed_groups,
    validate_physical_selectors,
    validate_rule_selection,
)
from depmesh.filesets.entities import (
    MISSING,
    BindingName,
    FilesetName,
    PropertyName,
    SelectionLocation,
    SelectionOwner,
    fileset_owner,
)
from depmesh.filesets.tests.make import (
    ambiguous_selection,
    define,
    difference,
    exact,
    glob,
    intersection,
    literal,
    make_catalog,
    make_valid_catalog,
    reference,
    select,
    union,
    variable,
)
from depmesh.filesets.validation import _cycle_errors, _property_naming_errors


class TestMakeValidCatalog:
    def test_rejects_duplicate_physical_selectors(self) -> None:
        with pytest.raises(UnwrapError) as caught:
            make_valid_catalog(first=define(glob("@/src/{*module}.py")), second=define(glob("@/src/*.py")))

        assert caught.value.errors == [
            errors.DuplicatePhysicalSelector(
                locations=("fileset `first` > glob `@/src/{*module}.py`", "fileset `second` > glob `@/src/*.py`")
            )
        ]

    def test_rejects_repeated_fixed_groups(self) -> None:
        with pytest.raises(UnwrapError) as caught:
            make_valid_catalog(
                a=define(exact("@/a.py")),
                b=define(exact("@/b.py")),
                first=define(union(reference("a"), reference("b"))),
                second=define(difference(union(reference("b"), reference("a")), exact("@/excluded.py"))),
            )

        assert caught.value.errors == [
            errors.RepeatedFixedGroup(locations=("fileset `first`", "fileset `second` > difference[0]"))
        ]

    def test_accepts_bare_and_scoped_references_to_a_shared_group(self) -> None:
        definitions = {
            "shared": define(union(glob("@/src/{*module}.py"), exact("@/README.md")), module="{module?}"),
            "bare": define(reference("shared"), kind="code"),
            "scoped": define(select("shared", module=variable("M")), module="{M}"),
        }

        assert make_valid_catalog(**definitions) == make_catalog(**definitions)


class TestValidateCatalog:
    def test_empty_catalog_is_valid(self) -> None:
        assert validate_catalog(make_catalog()).is_ok()

    def test_accepts_deep_forward_references(self) -> None:
        chain = {f"f{i}": define(reference(f"f{i + 1}")) for i in range(1100)}
        chain["f1100"] = define(exact("@/future.py"))

        assert validate_catalog(make_catalog(**chain)).is_ok()

    def test_reports_deep_cycle_without_the_leading_reference(self) -> None:
        chain = {f"f{i}": define(reference(f"f{i + 1}")) for i in range(1100)}
        chain["f1100"] = define(reference("f1"))
        cycle = tuple(FilesetName(f"f{i}") for i in range(1, 1101)) + (FilesetName("f1"),)

        assert validate_catalog(make_catalog(**chain)).unwrap_err() == [errors.CircularFilesetReference(cycle=cycle)]

    def test_forward_references_include_scoped_property_selections(self) -> None:
        catalog = make_catalog(
            alias=define(reference("derived")),
            derived=define(select("later", module=variable("M")), module="{M}"),
            later=define(glob("@/src/{*module}.py"), module="{module}"),
        )

        assert validate_catalog(catalog).is_ok()

    @pytest.mark.parametrize(
        "selection",
        [reference("absent"), union(exact("@/README.md"), select("absent", identity=variable("P")))],
    )
    def test_unknown_fileset_reference_fails(self, selection: SelectionExpression) -> None:
        assert validate_catalog(make_catalog(subject=define(selection))).unwrap_err() == [
            errors.UnknownFileset(scope=("fileset `subject`",), fileset=FilesetName("absent"))
        ]

    @pytest.mark.parametrize(
        ("catalog", "cycle"),
        [
            (make_catalog(subject=define(reference("subject"))), ("subject", "subject")),
            (make_catalog(subject=define(select("subject", identity=variable("P")))), ("subject", "subject")),
            (
                make_catalog(
                    subject=define(union(exact("@/README.md"), reference("middle"))),
                    middle=define(select("last", identity=variable("P"))),
                    last=define(reference("subject")),
                ),
                ("subject", "middle", "last", "subject"),
            ),
        ],
    )
    def test_circular_references_fail(self, catalog: FilesetCatalog, cycle: tuple[str, ...]) -> None:
        assert validate_catalog(catalog).unwrap_err() == [
            errors.CircularFilesetReference(cycle=tuple(FilesetName(name) for name in cycle))
        ]

    def test_unknown_property_fails_even_for_optional_variable(self) -> None:
        catalog = make_catalog(
            source=define(exact("@/a.py")),
            subject=define(select("source", module=variable("M", optional=True))),
        )

        assert validate_catalog(catalog).unwrap_err() == [
            errors.UnknownProperty(scope=("fileset `subject`",), property_name=PropertyName("module"))
        ]

    def test_property_can_be_declared_in_another_fileset(self) -> None:
        catalog = make_catalog(
            source=define(exact("@/a.py")),
            other=define(exact("@/b.py"), module="other"),
            subject=define(select("source", module=literal(MISSING))),
        )

        assert validate_catalog(catalog).is_ok()

    def test_nested_catalog_wide_selector_is_prohibited_in_fileset(self) -> None:
        catalog = make_catalog(
            subject=define(intersection(exact("@/a.py"), select(None, kind=literal("code"))), kind="code"),
        )

        assert validate_catalog(catalog).is_err(errors.InvalidSelection)

    @pytest.mark.parametrize("template", ["{unknown}", "{unknown?}"])
    def test_unknown_template_binding_fails(self, template: str) -> None:
        catalog = make_catalog(subject=define(glob("@/src/{*module}.py"), module=template))

        (failure,) = validate_catalog(catalog).unwrap_err()
        assert isinstance(failure, errors.InvalidTemplateBinding)
        assert failure.scope == ("fileset `subject`", "property `module`")
        assert failure.binding == "unknown"

    def test_bare_reference_does_not_supply_referenced_capture(self) -> None:
        catalog = make_catalog(
            source=define(glob("@/src/{*module}.py"), module="{module}"),
            subject=define(reference("source"), module="{module?}"),
        )

        assert validate_catalog(catalog).is_err(errors.InvalidTemplateBinding)

    def test_command_source_reports_both_unknown_bindings_and_the_duplicate_copy(self) -> None:
        catalog = make_catalog(
            changes=define(CommandSelection(command=("list-files",)), first="{unknown}", second="{unknown}")
        )

        assert validate_catalog(catalog).unwrap_err() == [
            errors.InvalidTemplateBinding(
                scope=("fileset `changes`", "property `first`"),
                binding=BindingName("unknown"),
                reason="is not supplied by the selection",
            ),
            errors.InvalidTemplateBinding(
                scope=("fileset `changes`", "property `second`"),
                binding=BindingName("unknown"),
                reason="is not supplied by the selection",
            ),
            errors.DuplicatePropertyCopy(
                scope=("fileset `changes`",),
                binding=BindingName("unknown"),
                optional=False,
                properties=(PropertyName("first"), PropertyName("second")),
            ),
        ]

    def test_required_template_binding_must_be_guaranteed(self) -> None:
        catalog = make_catalog(
            subject=define(union(glob("@/src/{*module}.py"), exact("@/README.md")), module="{module}"),
        )

        assert validate_catalog(catalog).is_err(errors.InvalidTemplateBinding)

    def test_optional_template_binding_may_be_supplied_by_some_alternatives(self) -> None:
        catalog = make_catalog(
            subject=define(union(glob("@/src/{*module}.py"), exact("@/README.md")), module="{module?}"),
        )

        assert validate_catalog(catalog).is_ok()

    def test_intersection_can_guarantee_binding_from_one_operand(self) -> None:
        catalog = make_catalog(
            subject=define(
                intersection(union(exact("@/a.py"), glob("@/{*M}.py")), glob("@/{*M}.py")),
                module="{M}",
            )
        )

        assert validate_catalog(catalog).is_ok()

    def test_exclusion_binding_must_be_guaranteed_by_inclusion(self) -> None:
        catalog = make_catalog(
            subject=define(
                difference(union(exact("@/a.py"), glob("@/{*M}.py")), glob("@/{*M}.py")),
            )
        )

        assert validate_catalog(catalog).unwrap_err() == [
            errors.InvalidExclusionBindings(scope=("fileset `subject`",), bindings=(BindingName("M"),))
        ]

    def test_reports_a_property_rename_alongside_an_unavailable_template_binding(self) -> None:
        catalog = make_catalog(
            source=define(exact("@/a.py"), module="example"),
            subject=define(
                select("source", module=variable("M")),
                module_name="{M}",
                module_label="{unknown}",
            ),
        )

        assert {type(problem) for problem in validate_catalog(catalog).unwrap_err()} == {
            errors.InvalidTemplateBinding,
            errors.RenamedPropertyCopy,
        }

    def test_potential_ambiguity_does_not_require_enumeration_during_validation(self) -> None:
        catalog = make_catalog(subject=define(ambiguous_selection(), module="{module}"))

        assert validate_catalog(catalog).is_ok()


class TestCycleErrors:
    def test_visits_roots_in_declaration_order_and_references_in_name_order(self) -> None:
        root, left, right, other = map(FilesetName, ("root", "left", "right", "other"))
        graph = {
            root: frozenset({right, left}),
            right: frozenset({root}),
            left: frozenset({root}),
            other: frozenset({other}),
        }

        assert _cycle_errors(graph) == [
            errors.CircularFilesetReference(cycle=(root, left, root)),
            errors.CircularFilesetReference(cycle=(root, right, root)),
            errors.CircularFilesetReference(cycle=(other, other)),
        ]


class TestPropertyNamingErrors:
    @pytest.mark.parametrize(("template", "optional"), [("{M}", False), ("{M?}", True)])
    def test_rejects_multiple_copies_of_one_reference_form(self, template: str, optional: bool) -> None:
        definition = define(glob("@/src/{*M}.py"), module=template, module_name=template)

        assert _property_naming_errors(definition) == [
            errors.DuplicatePropertyCopy(
                binding=BindingName("M"),
                optional=optional,
                properties=(PropertyName("module"), PropertyName("module_name")),
            )
        ]

    def test_allows_one_copy_of_each_reference_form(self) -> None:
        definition = define(glob("@/src/{*M}.py"), module="{M}", module_name="{M?}")

        assert _property_naming_errors(definition) == []

    @pytest.mark.parametrize("template", ["{M}", "{M?}"])
    def test_rejects_renaming_a_property_shared_by_scoped_sources(self, template: str) -> None:
        selection = union(
            select("source", module=variable("M")),
            select("other", module=variable("M", optional=True)),
        )
        definition = define(selection, module_name=template)

        assert _property_naming_errors(definition) == [
            errors.RenamedPropertyCopy(
                property_name=PropertyName("module_name"), source_property=PropertyName("module")
            )
        ]

    def test_requires_source_property_name_when_an_alternative_is_unbound(self) -> None:
        selection = union(select("source", module=variable("M")), reference("other"))
        definition = define(selection, module_name="{M?}")

        assert _property_naming_errors(definition) == [
            errors.RenamedPropertyCopy(
                property_name=PropertyName("module_name"), source_property=PropertyName("module")
            )
        ]

    def test_allows_derived_templates_under_other_names(self) -> None:
        definition = define(
            select("source", module=variable("M")),
            module="{M}",
            module_name="{M} ",
            module_label="Module {M}",
        )

        assert _property_naming_errors(definition) == []

    @pytest.mark.parametrize(
        "selection",
        [
            select("source", module=variable("M"), module_name=variable("M")),
            intersection(glob("@/src/{*M}.py"), select("source", module=variable("M"))),
            select("source", identity=variable("M")),
        ],
        ids=["mixed_properties", "mixed_capture_and_property", "identity"],
    )
    def test_allows_a_copy_without_a_unique_resolved_property_source(self, selection: SelectionExpression) -> None:
        assert _property_naming_errors(define(selection, module_label="{M}")) == []


class TestValidatePhysicalSelectors:
    def test_empty_catalog_is_valid(self) -> None:
        assert validate_physical_selectors(make_catalog()).is_ok()

    def test_reports_all_occurrences_of_a_path_declared_in_multiple_filesets(self) -> None:
        readme = exact("@/README.md")
        catalog = make_catalog(
            readme=define(readme),
            docs=define(union(readme, intersection(reference("readme"), difference(exact("@/guide.md"), readme)))),
        )

        (failure,) = validate_physical_selectors(catalog).unwrap_err()

        assert isinstance(failure, errors.DuplicatePhysicalSelector)
        assert failure.locations == (
            "fileset `readme` > exact path `@/README.md`",
            "fileset `docs` > union[0] > exact path `@/README.md`",
            "fileset `docs` > union[1] > intersection[1] > difference[1] > exact path `@/README.md`",
        )

    @pytest.mark.parametrize(
        ("first", "second"),
        [
            ("@/src/{**package}/{*module}.py", "src/**/./*.py"),
            ("@/src/{*left}{*right}.py", "@/src/{*prefix}{*suffix}.py"),
        ],
        ids=["captured_and_uncaptured", "different_capture_names"],
    )
    def test_rejects_globs_with_the_same_capture_free_matcher(self, first: str, second: str) -> None:
        first_glob = glob(first)
        second_glob = glob(second)
        catalog = make_catalog(first=define(first_glob), second=define(union(second_glob)))

        (failure,) = validate_physical_selectors(catalog).unwrap_err()

        assert isinstance(failure, errors.DuplicatePhysicalSelector)
        assert failure.locations == (
            f"fileset `first` > glob `{first_glob.pattern}`",
            f"fileset `second` > union[0] > glob `{second_glob.pattern}`",
        )

    @pytest.mark.parametrize(
        ("first", "second"),
        [
            (glob("@/src/{*left}{*right}.py"), glob("@/src/**.py")),
            (glob("@/src/[ab].py"), glob("@/src/?.py")),
            (glob("@/src/**/a.py"), glob("@/src/**a.py")),
            (exact("@/src/a.py"), glob("@/src/a.py")),
        ],
        ids=["wildcard_boundaries", "character_class", "recursive_separator", "exact_path_and_glob"],
    )
    def test_accepts_distinct_selectors_with_overlapping_matches(
        self, first: SelectionExpression, second: SelectionExpression
    ) -> None:
        catalog = make_catalog(first=define(first), second=define(second))

        assert validate_physical_selectors(catalog).is_ok()

    def test_allows_repeated_selectors_within_one_fileset(self) -> None:
        path = exact("@/a.py")
        pattern = glob("@/src/*.py")
        catalog = make_catalog(subject=define(intersection(path, pattern, path, pattern)))

        assert validate_physical_selectors(catalog).is_ok()

    def test_allows_fileset_reuse_by_bare_reference_and_scoped_selector(self) -> None:
        catalog = make_catalog(
            source=define(exact("@/README.md"), ref="@/README.md"),
            bare=define(reference("source")),
            scoped=define(select("source", ref=literal("@/README.md"))),
        )

        assert validate_physical_selectors(catalog).is_ok()


class TestValidateFixedGroups:
    def test_empty_configuration_is_valid(self) -> None:
        assert validate_fixed_groups(()).is_ok()

    def test_collects_all_occurrences_of_a_reordered_group(self) -> None:
        docs = reference("docs")
        guides = reference("guides")
        roots: list[tuple[SelectionExpression, SelectionLocation]] = [
            (union(docs, guides), SelectionLocation(fileset_owner(FilesetName("search")), steps=())),
            (
                difference(union(guides, docs), reference("drafts")),
                SelectionLocation(fileset_owner(FilesetName("published")), steps=()),
            ),
            (union(docs, guides), SelectionLocation(SelectionOwner("external > target"), steps=())),
        ]

        assert validate_fixed_groups(roots).unwrap_err() == [
            errors.RepeatedFixedGroup(
                locations=("fileset `search`", "fileset `published` > difference[0]", "external > target")
            )
        ]

    def test_checks_fixed_children_after_a_property_selector(self) -> None:
        group = difference(reference("docs"), reference("drafts"))
        selection = intersection(select("docs", kind=literal("guide")), union(reference("other"), group))

        (failure,) = validate_fixed_groups(
            [
                (group, SelectionLocation(fileset_owner(FilesetName("published")), steps=())),
                (selection, SelectionLocation(fileset_owner(FilesetName("guides")), steps=())),
            ]
        ).unwrap_err()

        assert isinstance(failure, errors.RepeatedFixedGroup)
        assert failure.locations == ("fileset `published`", "fileset `guides` > intersection[1] > union[1]")

    def test_reports_repeated_parent_and_child_in_one_fileset(self) -> None:
        first = difference(intersection(exact("@/src/a.py"), glob("src/./{*module}.py")), union())
        second = difference(intersection(glob("@/src/{*module}.py"), exact("@/src/a.py")), union())
        selection = intersection(first, second)

        location = SelectionLocation(fileset_owner(FilesetName("code")), steps=())
        failures = validate_fixed_groups([(selection, location)]).unwrap_err()

        assert len(failures) == 2
        assert {failure.locations for failure in failures if isinstance(failure, errors.RepeatedFixedGroup)} == {
            ("fileset `code` > intersection[0]", "fileset `code` > intersection[1]"),
            ("fileset `code` > intersection[0] > difference[0]", "fileset `code` > intersection[1] > difference[0]"),
        }

    @pytest.mark.parametrize("group", [union(reference("a")), intersection(reference("a")), union(union())])
    def test_checks_single_operand_groups_across_external_owners(self, group: SelectionExpression) -> None:
        roots = [
            (group, SelectionLocation(SelectionOwner("first"), steps=())),
            (group, SelectionLocation(SelectionOwner("second"), steps=())),
        ]

        assert validate_fixed_groups(roots).is_err(errors.RepeatedFixedGroup)

    @pytest.mark.parametrize(
        "selector",
        [select("docs", kind=literal("guide")), select(None, module=variable("M"))],
        ids=["scoped_literal", "catalog_variable"],
    )
    def test_property_selector_excludes_all_enclosing_groups(self, selector: SelectionExpression) -> None:
        group = difference(intersection(reference("docs"), selector), reference("drafts"))
        roots = [(group, SelectionLocation(SelectionOwner(label), steps=())) for label in ("first", "second")]

        assert validate_fixed_groups(roots).is_ok()

    @pytest.mark.parametrize(
        ("first", "second"),
        [
            (union(), union()),
            (union(reference("a"), reference("b")), union(reference("a"), reference("b"), reference("c"))),
            (union(reference("a"), reference("b")), union(reference("a"), union(reference("b")))),
            (difference(reference("a"), reference("b")), difference(reference("b"), reference("a"))),
            (intersection(reference("a")), intersection(reference("a"), reference("a"))),
            (union(glob("@/{*a}.py")), union(glob("@/{*b}.py"))),
        ],
        ids=["empty_unions", "subset", "nesting", "reversed_difference", "multiplicity", "capture_names"],
    )
    def test_allows_distinct_or_empty_groups(self, first: SelectionExpression, second: SelectionExpression) -> None:
        selection = intersection(first, second)

        assert validate_fixed_groups(
            [(selection, SelectionLocation(fileset_owner(FilesetName("docs")), steps=()))]
        ).is_ok()


class TestValidateRuleSelection:
    @pytest.mark.parametrize(
        "selection",
        [
            reference("source"),
            select(None, module=variable("M", optional=True), identity=variable("P")),
            select("source", module=variable("M", optional=True)),
        ],
    )
    def test_semantic_selections_are_allowed(self, selection: SelectionExpression) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py"), module=""))

        assert validate_rule_selection(catalog, selection).is_ok()

    @pytest.mark.parametrize(
        "selection",
        [
            union(reference("source"), exact("@/a.py")),
            intersection(reference("source"), exact("@/a.py")),
            difference(reference("source"), exact("@/a.py")),
        ],
        ids=["union", "intersection", "difference"],
    )
    def test_nested_exact_path_is_prohibited(self, selection: SelectionExpression) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py")))

        assert validate_rule_selection(catalog, selection).is_err(errors.InvalidSelection)

    def test_nested_glob_is_prohibited(self) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py")))
        selection = intersection(reference("source"), glob("@/*.py"))

        assert validate_rule_selection(catalog, selection).is_err(errors.InvalidSelection)

    def test_literal_path_constraint_is_prohibited(self) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py"), target="@/test.py"))
        selection = union(reference("source"), select(None, target=literal("other", "@/test.py")))

        assert validate_rule_selection(catalog, selection).is_err(errors.InvalidSelection)

    @pytest.mark.parametrize(
        ("selection", "failure_type"),
        [
            (reference("absent"), errors.UnknownFileset),
            (select("absent", identity=variable("P")), errors.UnknownFileset),
            (select(None, unknown=literal(MISSING)), errors.UnknownProperty),
        ],
    )
    def test_unknown_reference_or_property_fails(
        self, selection: SelectionExpression, failure_type: type[errors.EnvironmentError]
    ) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py")))

        assert validate_rule_selection(catalog, selection).is_err(failure_type)

    def test_validation_error_uses_rule_selection_scope(self) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py"), kind="code"))
        selection = select(None, unknown=literal("zeta", MISSING, "alpha"), kind=literal("code"))

        (failure,) = validate_rule_selection(catalog, selection).unwrap_err()

        assert isinstance(failure, errors.UnknownProperty)
        assert failure.scope == ("rule selection",)

    def test_each_variable_must_be_guaranteed_by_endpoint(self) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py"), module="code"))
        selection = union(reference("source"), select("source", module=variable("M", optional=True)))

        (failure,) = validate_rule_selection(catalog, selection).unwrap_err()
        assert isinstance(failure, errors.UnguaranteedSelectionBindings)
        assert failure.bindings == ("M",)

    def test_reports_unknown_fileset_before_unguaranteed_binding(self) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py"), module="code"))
        selection = union(reference("source"), select("absent", module=variable("M")))

        assert validate_rule_selection(catalog, selection).unwrap_err() == [
            errors.UnknownFileset(scope=("rule selection",), fileset=FilesetName("absent")),
        ]

    def test_intersection_can_guarantee_variable_not_supplied_by_every_union_branch(self) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py"), module="code"))
        binding = select("source", module=variable("M", optional=True))
        selection = intersection(union(reference("source"), binding), binding)

        assert validate_rule_selection(catalog, selection).is_ok()

    def test_exclusion_variable_must_be_guaranteed_by_inclusion(self) -> None:
        catalog = make_valid_catalog(source=define(exact("@/a.py"), module="code"))
        selection = difference(reference("source"), select("source", module=variable("M")))

        assert validate_rule_selection(catalog, selection).is_err(errors.InvalidExclusionBindings)
