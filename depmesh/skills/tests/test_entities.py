from __future__ import annotations

from depmesh.skills.entities import SkillDocument


class TestSkillDocument:
    def test_values(self) -> None:
        assert SkillDocument.usage.value == "usage"
        assert SkillDocument.configuration.value == "configuration"
        assert SkillDocument.initialization.value == "initialization"
        assert SkillDocument.migrations.value == "migrations"
        assert SkillDocument.migration_1_to_2.value == "migration-1-to-2"
        assert SkillDocument.migration_2_to_3.value == "migration-2-to-3"
