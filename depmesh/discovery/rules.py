from __future__ import annotations

from llm_tool_cli.core.errors import error_scope
from llm_tool_cli.core.result import Err, Ok, Result, unwrap_to_error
from llm_tool_cli.paths import ProjectPathId, ProjectRootPath

from depmesh.discovery import errors
from depmesh.discovery.entities import Rule
from depmesh.domain.entities import RelationId, RelationPair
from depmesh.filesets import FilesetCatalog, discover_selection, match_selection, validate_rule_selection


@unwrap_to_error
def validate_rule(catalog: FilesetCatalog, rule: Rule) -> Result[None]:
    """Validate the source, target, and then shared bindings against a validated catalog."""
    for name, selection in (("source", rule.source), ("target", rule.target)):
        with error_scope(name, environment=True):
            validate_rule_selection(catalog, selection).unwrap()

    source_names = frozenset(rule.source.binding_availability())
    target_names = frozenset(rule.target.binding_availability())
    if source_names != target_names:
        return Err(
            [
                errors.RuleBindingsMismatch(
                    source_only=tuple(sorted(source_names - target_names)),
                    target_only=tuple(sorted(target_names - source_names)),
                )
            ]
        )
    return Ok(None)


@unwrap_to_error
def validate_relation_rules(
    catalog: FilesetCatalog,
    relations: tuple[RelationPair, ...],
    rules: tuple[Rule, ...],
) -> Result[None]:
    """Validate direction IDs, then rules in declaration order against a validated catalog."""
    seen_ids: set[RelationId] = set()
    for relation in relations:
        with error_scope(f"relation `{relation.id}`", environment=True):
            for relation_id in (relation.id, relation.reverse_id):
                if relation_id in seen_ids:
                    return Err([errors.DuplicateRelationId(relation=relation_id)])
                seen_ids.add(relation_id)

    canonical_ids = {relation.id for relation in relations}
    for index, rule in enumerate(rules, start=1):
        with error_scope(f"rule {index} (`{rule.relation}`)", environment=True):
            if rule.relation not in canonical_ids:
                return Err([errors.UnknownRuleRelation(relation=rule.relation)])
            validate_rule(catalog, rule).unwrap()

    return Ok(None)


@unwrap_to_error
def evaluate_rule(
    root: ProjectRootPath,
    catalog: FilesetCatalog,
    rule: Rule,
    identity: ProjectPathId,
    *,
    reverse: bool = False,
) -> Result[tuple[ProjectPathId, ...]]:
    """Discover existing related files using a validated rule in either direction."""
    queried, opposite = (rule.target, rule.source) if reverse else (rule.source, rule.target)
    with error_scope("target" if reverse else "source", environment=True):
        bindings = match_selection(root, catalog, queried, identity).unwrap()
    if bindings is None:
        return Ok(())

    # Match the opposite endpoint independently, so the queried endpoint's bindings cannot hide ambiguities.
    with error_scope("source" if reverse else "target", environment=True):
        matches = discover_selection(root, catalog, opposite).unwrap()
    return Ok(
        tuple(
            sorted(
                filename
                for partition in matches.partitions
                if partition.bindings == bindings
                for filename in partition.filenames
            )
        )
    )
