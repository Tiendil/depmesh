"""Determine which matching records have no unresolved predecessors outside their cycle."""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence, Set

from llm_tool_cli.paths import ProjectPathId

from depmesh.checks.entities import CheckName, RecordId
from depmesh.discovery.entities import RelationPair
from depmesh.workspace import workspace

# Route dependencies through (preceding check, following check, shared path).
# A file with many incoming and outgoing records then needs one edge per endpoint.
type _Node = RecordId | tuple[CheckName, CheckName, ProjectPathId]


def frontier_ids(pairs: Mapping[CheckName, Mapping[RecordId, RelationPair]], matches: Set[RecordId]) -> set[RecordId]:
    """Apply the configured precedence rules to all visible pairs, returning only matches."""
    project = workspace.get()
    dependents: defaultdict[CheckName, list[CheckName]] = defaultdict(list)
    for name in pairs:
        for prerequisite in project.checks[name].prerequisites:
            dependents[prerequisite].append(name)

    successors: defaultdict[_Node, list[_Node]] = defaultdict(list)
    for name, records in pairs.items():
        check = project.checks[name]
        reverse = check.relation == project.get_relation(check.relation).reverse_id
        for record_id, pair in records.items():
            start, end = (pair.target, pair.source) if reverse else pair
            successors[name, name, start].append(record_id)
            successors[record_id].append((name, name, end))

            # Across checks either endpoint can establish a prerequisite.
            for path in pair:
                for prerequisite in check.prerequisites:
                    successors[prerequisite, name, path].append(record_id)
                for dependent in dependents[name]:
                    successors[record_id].append((name, dependent, path))

    sources = _source_nodes(successors, matches)
    return {record_id for record_id in matches if record_id in sources}


def _finish_order(successors: Mapping[_Node, Sequence[_Node]], roots: Iterable[_Node]) -> list[_Node]:
    """Visit reachable nodes in depth-first postorder without a recursion limit on chains."""
    order: list[_Node] = []
    seen: set[_Node] = set()
    for root in roots:
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(successors.get(root, ())))]
        while stack:
            node, children = stack[-1]
            for child in children:
                if child not in seen:
                    seen.add(child)
                    stack.append((child, iter(successors.get(child, ()))))
                    break
            else:
                stack.pop()
                order.append(node)
    return order


def _source_nodes(successors: Mapping[_Node, Sequence[_Node]], roots: Iterable[_Node]) -> set[_Node]:
    """Find source components in the graph reachable from the matches."""
    # Every incoming edge in this subgraph carries precedence from some match.
    # Paths through nonmatches count, but an unrelated predecessor cannot block a match.
    order = _finish_order(successors, roots)
    predecessors: defaultdict[_Node, list[_Node]] = defaultdict(list)
    for node in order:
        for child in successors.get(node, ()):
            predecessors[child].append(node)

    # Kosaraju's second pass visits strongly connected components in topological order.
    # An edge from an already assigned component therefore blocks the whole group.
    remaining = set(order)
    sources: set[_Node] = set()
    for node in reversed(order):
        if node not in remaining:
            continue
        component = {node}
        pending = [node]
        blocked = False
        while pending:
            for parent in predecessors.get(pending.pop(), ()):
                if parent not in remaining:
                    blocked = True
                elif parent not in component:
                    component.add(parent)
                    pending.append(parent)
        remaining.difference_update(component)
        if not blocked:
            sources.update(component)
    return sources
