"""迁移兼容此前已存在、但未登记迁移状态的可空字段。"""
from importlib import import_module

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor


@pytest.mark.django_db(transaction=True)
def test_department_migration_skips_existing_column():
    migration = import_module(
        "apps.students.migrations.0004_studentprofile_department"
    )
    executor = MigrationExecutor(connection)
    state_before_migration = executor.loader.project_state(
        [("students", "0003_studentprofile_phone")]
    )

    with connection.schema_editor() as schema_editor:
        migration.add_department_column_if_missing(
            state_before_migration.apps,
            schema_editor,
        )

    with connection.cursor() as cursor:
        columns = [
            column.name
            for column in connection.introspection.get_table_description(
                cursor, "student_profile"
            )
        ]

    assert "department" in columns
    assert columns.count("department") == 1
