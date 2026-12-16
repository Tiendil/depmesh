from __future__ import annotations

from enum import StrEnum


class SkillDocument(StrEnum):
    usage = "usage"
    configuration = "configuration"
    initialization = "initialization"
    migrations = "migrations"
    migration_1_to_2 = "migration-1-to-2"
