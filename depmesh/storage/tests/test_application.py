from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from contextvars import copy_context

import pytest
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.core.result import Result
from llm_tool_cli.file_locks.errors import Timeout
from llm_tool_cli.paths import PathSegment
from llm_tool_cli.runtime import runtime_config

from depmesh.policies.entities import PolicyName
from depmesh.storage import Storage, current_tasks, known_pairs, storage
from depmesh.storage.tests.helpers import database_path

__all__ = ["runtime_settings"]

pytestmark = pytest.mark.usefixtures("runtime_settings", "project_settings")


def _try_writer_lock() -> Result[None]:
    with runtime_config.get().cache.project_lock(name=PathSegment("write"), timeout=0) as acquired:
        return acquired


class TestStorage:
    def test_close__releases_the_writer_lock_held_between_operations(self) -> None:
        state = Storage(writing=True)
        with ThreadPoolExecutor(max_workers=1) as pool:
            with storage.scope(state), closing(state):
                assert not runtime_config.get().cache.root.exists()
                assert current_tasks([PolicyName("review")], paths=None).unwrap() == {}
                assert database_path().is_file()
                assert pool.submit(copy_context().run, _try_writer_lock).result().is_err(Timeout)
                assert known_pairs(PolicyName("review"), paths=None).unwrap() == frozenset()

            assert pool.submit(copy_context().run, _try_writer_lock).result().is_ok()

    def test_close__reader_allows_writes_as_soon_as_initialization_finishes(self) -> None:
        with ThreadPoolExecutor(max_workers=1) as pool, closing(Storage(writing=False)) as state, storage.scope(state):
            assert not database_path().exists()
            assert known_pairs(PolicyName("review"), paths=None).unwrap() == frozenset()
            assert database_path().is_file()
            assert pool.submit(copy_context().run, _try_writer_lock).result().is_ok()
