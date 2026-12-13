"""Focused regression tests for whole-workbook Excel import safety."""

import pytest

from apps.common.enums import ImportTaskStatus, UserRole
from apps.imports.excel.importer import ExcelImporter
from apps.imports.excel.validator import RowValidator
from apps.imports.models import ImportLog, ImportTask
from apps.students.models import StudentProfile
from apps.teachers.models import Major, TeacherMajor, TeacherProfile
from apps.users.models import AdminProfile, User


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role,identity_field,duplicate_value,unique_value,rows",
    [
        (
            UserRole.STUDENT.value, "student_number", "20981111", "20981112",
            [
                {"username": "20981111", "student_number": "20981111", "name": "重复学生甲", "major": "软件技术", "class_name": "测试班", "password": "SecretPass111!"},
                {"username": "20981111", "student_number": "20981111", "name": "重复学生乙", "major": "软件技术", "class_name": "测试班", "password": "SecretPass222!"},
                {"username": "20981112", "student_number": "20981112", "name": "未导入学生", "major": "数字媒体技术", "class_name": "测试班", "password": "SecretPass333!"},
            ],
        ),
        (
            UserRole.TEACHER.value, "teacher_number", "T98111", "T98112",
            [
                {"username": "T98111", "teacher_number": "T98111", "name": "重复导师甲", "college": "测试院系", "responsible_majors": "软件技术", "password": "SecretPass111!"},
                {"username": "T98111", "teacher_number": "T98111", "name": "重复导师乙", "college": "测试院系", "responsible_majors": "软件技术", "password": "SecretPass222!"},
                {"username": "T98112", "teacher_number": "T98112", "name": "未导入导师", "college": "测试院系", "responsible_majors": "数字媒体技术", "password": "SecretPass333!"},
            ],
        ),
        (
            UserRole.ADMIN.value, "username", "simdupadmin", "simuniqueadmin",
            [
                {"username": "simdupadmin", "name": "重复管理员甲", "password": "SecretPass111!"},
                {"username": "simdupadmin", "name": "重复管理员乙", "password": "SecretPass222!"},
                {"username": "simuniqueadmin", "name": "未导入管理员", "password": "SecretPass333!"},
            ],
        ),
    ],
)
def test_duplicate_account_preflight_rejects_whole_workbook_without_writes(
    academic_year, admin_user, role, identity_field, duplicate_value, unique_value, rows,
):
    task = ImportTask.objects.create(
        academic_year=academic_year,
        role=role,
        status=ImportTaskStatus.PROCESSING.value,
        file_name="duplicate-preflight.xlsx",
        file_size=100,
        triggered_by=admin_user,
    )
    parsed = []
    for logical_row, data in enumerate(rows, start=1):
        parsed.append({
            **data,
            "_row_number": logical_row,
            "_source_row": logical_row + 3,
            "_source_sheet": "导入模板",
        })

    result = ExcelImporter().import_rows(task, parsed, role)

    assert (result.success_count, result.failed_count) == (0, 3)
    logs = list(ImportLog.objects.filter(task=task).order_by("row_number"))
    assert len(logs) == 3
    assert all(log.status == 2 for log in logs)
    assert "导入模板!4、5" in logs[0].error_reason
    assert "导入模板!4、5" in logs[1].error_reason
    assert "本文件未导入任何行" in logs[2].error_reason
    assert identity_field and duplicate_value and unique_value  # documents role-specific cases
    assert not User.objects.filter(username__in=[duplicate_value, unique_value]).exists()
    assert not any(secret in " ".join(log.row_data for log in logs) for secret in (
        "SecretPass111!", "SecretPass222!", "SecretPass333!",
    ))
    assert not StudentProfile.objects.filter(student_number__in=[duplicate_value, unique_value]).exists()
    assert not TeacherProfile.objects.filter(teacher_number__in=[duplicate_value, unique_value]).exists()
    assert not AdminProfile.objects.filter(user__username__in=[duplicate_value, unique_value]).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("role", [UserRole.STUDENT.value, UserRole.TEACHER.value])
def test_phone_validation_accepts_blank_and_rejects_invalid(role):
    if role == UserRole.STUDENT.value:
        row = {"username": "20982221", "student_number": "20982221", "name": "测试学生", "major": "数字媒体技术", "class_name": "测试班"}
    else:
        row = {"username": "T98221", "teacher_number": "T98221", "name": "测试导师", "college": "测试院系", "responsible_majors": "软件技术"}
    assert not RowValidator.validate({**row, "phone": ""}, role)
    assert not RowValidator.validate({**row, "phone": "13912345678"}, role)
    assert any("手机号格式无效" in error for error in RowValidator.validate({**row, "phone": "12345"}, role))


@pytest.mark.django_db
def test_student_major_must_match_canonical_catalogue():
    valid = {"username": "20983331", "student_number": "20983331", "name": "测试学生", "major": "数字媒体技术", "class_name": "测试班"}
    invalid = {**valid, "major": "数字媒体技术（错误）"}
    assert not RowValidator.validate(valid, UserRole.STUDENT.value)
    assert any("专业未登记" in error for error in RowValidator.validate(invalid, UserRole.STUDENT.value))


def test_repeated_teacher_major_names_are_deduplicated():
    assert ExcelImporter._teacher_major_names("软件技术, 软件技术；数字媒体技术、软件技术") == [
        "软件技术", "数字媒体技术",
    ]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "role,row,error_fragment",
    [
        (
            UserRole.STUDENT.value,
            {"username": "20984441", "student_number": "20984441", "name": "测试学生", "major": "数字媒体技术", "class_name": "测试班", "phone": "12345"},
            "手机号格式无效",
        ),
        (
            UserRole.TEACHER.value,
            {"username": "T98441", "teacher_number": "T98441", "name": "测试导师", "college": "测试院系", "responsible_majors": "未登记专业"},
            "负责专业",
        ),
    ],
)
def test_row_validation_failures_include_physical_excel_location(
    academic_year, admin_user, role, row, error_fragment,
):
    task = ImportTask.objects.create(
        academic_year=academic_year,
        role=role,
        status=ImportTaskStatus.PROCESSING.value,
        file_name="row-location.xlsx",
        file_size=100,
        triggered_by=admin_user,
    )
    result = ExcelImporter().import_rows(
        task,
        [{**row, "_row_number": 3, "_source_row": 9, "_source_sheet": "导入模板"}],
        role,
    )
    assert result.failed_count == 1
    log = ImportLog.objects.get(task=task, row_number=3)
    assert "导入模板!9：" in log.error_reason
    assert error_fragment in log.error_reason
