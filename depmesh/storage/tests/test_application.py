from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from llm_tool_cli.config.project import project_config
from llm_tool_cli.config.runtime import runtime_config
from llm_tool_cli.config.tests.fixtures import runtime_settings
from llm_tool_cli.tool_cache import ToolCache, errors

from depmesh.checks.entities import CheckContext, CheckName
from depmesh.storage import Storage, current_records, known_pairs, selected_cache, storage
from depmesh.storage.database import record_context
from depmesh.storage.tests.helpers import database_path

__all__ = ["runtime_settings"]

pytestmark = pytest.mark.usefixtures("runtime_settings")


class TestSelectedCache:
    def test_selects_runtime_cache_without_creating_it(self) -> None:
        cache = selected_cache()

        assert cache.root == runtime_config.get().cache_dir
        assert not cache.root.exists()


@pytest.mark.usefixtures("project_settings")
class TestStorage:
    def test_close__releases_the_cache_lock_held_between_operations(self) -> None:
        cache = selected_cache()
        project = project_config.get().project_dir
        other = ToolCache(root=cache.root, timeout=0)
        state = Storage()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with storage.scope(state), record_context.scope(CheckContext("test")), closing(state):
                assert not cache.root.exists()
                assert current_records([CheckName("review")], paths=None).unwrap() == {}
                assert database_path().is_file()
                assert pool.submit(other.clean_project, project).result().is_err(errors.LockTimeout)
                assert known_pairs(CheckName("review"), paths=None).unwrap() == frozenset()

            assert pool.submit(other.clean_project, project).result().unwrap()
        assert not database_path().exists()
