from __future__ import annotations

from enum import StrEnum


class SkillDocument(StrEnum):
    usage = "usage"
    configuration = "configuration"
    initialization = "initialization"
    migrations = "migrations"
    migration_1_to_2 = "migration-1-to-2"
    migration_2_to_3 = "migration-2-to-3"
