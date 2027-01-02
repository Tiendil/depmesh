"""Determine task precedence and default processing order."""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence, Set
from typing import Self

from llm_tool_cli.paths import ProjectPathId

from depmesh.discovery.entities import RelationPair
from depmesh.domain.entities import RelationId
from depmesh.policies.entities import PENDING, PolicyDefinitions, PolicyName, TaskDetails, TaskId

type _Node = TaskId | tuple[PolicyName, PolicyName, ProjectPathId]


class PrecedenceGraph:
    """Fixed precedence edges for one set of visible current tasks."""

    __slots__ = ("_successors",)

    def __init__(self, successors: Mapping[_Node, Sequence[_Node]]) -> None:
        self._successors = successors

    @classmethod
    def from_pairs(
        cls,
        pairs: Mapping[PolicyName, Mapping[TaskId, RelationPair]],
        *,
        policies: PolicyDefinitions,
        reverse_relations: Set[RelationId],
    ) -> Self:
        """Build the fixed precedence edges for all visible current pairs."""
        dependents: defaultdict[PolicyName, list[PolicyName]] = defaultdict(list)
        for name in pairs:
            for prerequisite in policies[name].prerequisites:
                dependents[prerequisite].append(name)

        # Route dependencies through (preceding policy, following policy, shared path).
        # A file with many incoming and outgoing tasks then needs one edge per endpoint.
        successors: defaultdict[_Node, list[_Node]] = defaultdict(list)
        for name, tasks in pairs.items():
            policy = policies[name]
            reverse = policy.relation in reverse_relations
            for task_id, pair in tasks.items():
                start, end = (pair.target, pair.source) if reverse else pair
                successors[name, name, start].append(task_id)
                successors[task_id].append((name, name, end))

                # Across policies either endpoint can establish a prerequisite.
                for path in pair:
                    for prerequisite in policy.prerequisites:
                        successors[prerequisite, name, path].append(task_id)
                    for dependent in dependents[name]:
                        successors[task_id].append((name, dependent, path))

        return cls(successors)

    def frontier_ids(self, matches: Set[TaskId]) -> set[TaskId]:
        """Return the matching tasks with no unresolved predecessors outside their cycle."""
        if len(matches) < 2:
            return set(matches)
        sources = self._source_nodes(matches)
        return {task_id for task_id in matches if task_id in sources}

    def _finish_order(self, roots: Iterable[_Node]) -> list[_Node]:
        """Visit reachable nodes in depth-first postorder without a recursion limit on chains."""
        order: list[_Node] = []
        seen: set[_Node] = set()
        for root in roots:
            if root in seen:
                continue
            seen.add(root)
            stack = [(root, iter(self._successors.get(root, ())))]
            while stack:
                node, children = stack[-1]
                for child in children:
                    if child not in seen:
                        seen.add(child)
                        stack.append((child, iter(self._successors.get(child, ()))))
                        break
                else:
                    stack.pop()
                    order.append(node)
        return order

    def _source_nodes(self, roots: Iterable[_Node]) -> set[_Node]:
        """Find source components in the graph reachable from the matches."""
        # Every incoming edge in this subgraph carries precedence from some match.
        # Paths through nonmatches count, but an unrelated predecessor cannot block a match.
        order = self._finish_order(roots)
        predecessors: defaultdict[_Node, list[_Node]] = defaultdict(list)
        for node in order:
            for child in self._successors.get(node, ()):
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


def order_tasks(tasks: list[TaskDetails], policies: PolicyDefinitions) -> None:
    """Preserve queue order for pending work and within each status rank."""
    if all(task.status == PENDING for task in tasks):
        return

    names = {task.policy for task in tasks}
    ranks = {(name, status): rank for name in names for rank, status in enumerate(policies[name].statuses)}
    tasks.sort(key=lambda task: ranks.get((task.policy, task.status), len(ranks)))
