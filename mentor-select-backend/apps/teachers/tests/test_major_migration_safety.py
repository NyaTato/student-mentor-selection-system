import importlib
import json

import pytest
from django.apps import apps
from django.db import connection
from django.db.migrations.exceptions import IrreversibleError


def test_major_mapping_migration_refuses_lossy_reverse():
    migration = importlib.import_module(
        "apps.teachers.migrations.0004_major_responsibilities"
    )

    with pytest.raises(IrreversibleError, match="TeacherMajor mappings are authoritative data"):
        migration.reject_data_loss_reverse(None, None)


@pytest.mark.django_db(transaction=True)
def test_major_backfill_uses_explicit_import_values_and_is_idempotent(
    teacher_profile, academic_year, admin_user,
):
    from apps.common.enums import ImportRowStatus, UserRole
    from apps.imports.models import ImportLog, ImportTask
    from apps.teachers.models import Major, TeacherMajor

    migration = importlib.import_module(
        "apps.teachers.migrations.0004_major_responsibilities"
    )
    teacher_profile.research_area = "synthetic research text must not be mapped"
    teacher_profile.save(update_fields=["research_area"])
    task = ImportTask.objects.create(
        academic_year=academic_year, role=UserRole.TEACHER.value, file_name="synthetic.xlsx",
        file_size=1, triggered_by=admin_user,
    )
    ImportLog.objects.create(
        task=task, row_number=1,
        row_data=json.dumps({"name": "Synthetic Teacher", "major": "Synthetic Major A, Synthetic Major B"}),
        status=ImportRowStatus.SUCCESS.value, created_user=teacher_profile.user,
    )

    with connection.schema_editor() as schema_editor:
        migration.backfill_explicit_legacy_major_values(apps, schema_editor)
        migration.backfill_explicit_legacy_major_values(apps, schema_editor)

    linked = set(TeacherMajor.objects.filter(
        teacher=teacher_profile, source="legacy_import",
    ).values_list("major__name", flat=True))
    assert linked == {"Synthetic Major A", "Synthetic Major B"}
    assert TeacherMajor.objects.filter(
        teacher=teacher_profile, source="legacy_import",
    ).count() == 2
    assert not Major.objects.filter(normalized_name="synthetic research text must not be mapped").exists()
