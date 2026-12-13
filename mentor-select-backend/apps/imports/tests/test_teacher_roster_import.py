from io import BytesIO

import pytest
from openpyxl import Workbook
from django.utils import timezone
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage

from apps.common.enums import ImportRowStatus, UserRole
from apps.imports.excel.importer import ExcelImporter
from apps.imports.excel.parser import ExcelParser
from apps.imports.excel.template import ExcelTemplateGenerator
from apps.imports.models import ImportLog, ImportTask
from apps.imports.services import ExcelImportService
from apps.durable_tasks.runner import run_once
from apps.assignments.models import Admission
from apps.common.enums import AdmissionSource
from apps.teachers.models import Major, TeacherQuota
from apps.teachers.models import TeacherProfile
from apps.users.models import User


HEADERS = ["序号", "工号", "姓名", "职称", "指导课题", "研究课题", "面向专业",
           "可带学生人数", "招生要求", "联系方式"]


def test_teacher_profile_update_template_matches_parser():
    content = ExcelTemplateGenerator.generate(UserRole.TEACHER.value, mode="teacher_profile_update")
    assert ExcelParser.detect_teacher_profile_update(content)
    assert ExcelParser.parse(content, UserRole.TEACHER.value) == []


def test_roster_parser_includes_data_immediately_after_header():
    wb = Workbook()
    ws = wb.active
    ws.append(["导师课题资料"])
    ws.append(HEADERS)
    ws.append([1, "12345678", "测试导师", "讲师", "指导内容", "研究内容",
               "软件技术", 5, "要求", "简介"])
    output = BytesIO()
    wb.save(output)

    rows = ExcelParser.parse(output.getvalue(), UserRole.TEACHER.value)

    assert len(rows) == 1
    assert rows[0]["teacher_number"] == "12345678"
    assert rows[0]["graduation_direction"] == "指导内容"
    assert rows[0]["thesis_topic"] == "研究内容"
    assert rows[0]["profile"] == "简介"


def test_roster_parser_keeps_legacy_personal_resume_header_compatible():
    wb = Workbook()
    ws = wb.active
    ws.append(["导师课题资料"])
    ws.append([*HEADERS[:-1], "个人简介"])
    ws.append([1, "12345678", "测试导师", "讲师", "指导内容", "研究内容", "软件技术", 5, "要求", "原联系方式"])
    output = BytesIO()
    wb.save(output)
    rows = ExcelParser.parse(output.getvalue(), UserRole.TEACHER.value)
    assert rows[0]["profile"] == "原联系方式"


@pytest.mark.django_db
def test_roster_import_updates_changed_name_by_teacher_number_and_keeps_password(
    teacher_profile, academic_year, admin_user,
):
    old_password_hash = teacher_profile.user.password
    content = roster_excel([["T0001", "更新后导师", "", "", "", "", None, "", ""]])
    result = ExcelImporter().import_rows(
        task_for(academic_year, admin_user),
        ExcelParser.parse(content, UserRole.TEACHER.value),
        UserRole.TEACHER.value,
    )

    teacher_profile.refresh_from_db()
    assert result.success_count == 1 and result.failed_count == 0
    assert teacher_profile.name == "更新后导师"
    assert teacher_profile.user.password == old_password_hash


def roster_excel(rows):
    wb = Workbook()
    ws = wb.active
    ws.append(["导师课题资料"])
    ws.append(HEADERS)
    ws.append(["来源文件数据"])
    for index, values in enumerate(rows, start=1):
        ws.append([index, *values])
    output = BytesIO()
    wb.save(output)
    return output.getvalue()


def task_for(academic_year, admin_user):
    return ImportTask.objects.create(
        academic_year=academic_year, role=UserRole.TEACHER.value, status=0,
        file_name="teacher-roster.xlsx", file_size=100, triggered_by=admin_user,
    )


@pytest.mark.django_db
def test_roster_parser_update_is_idempotent_and_preserves_contact_in_profile_only(teacher_profile, academic_year, admin_user):
    Major.objects.get_or_create(name="软件技术", normalized_name="软件技术")
    Major.objects.get_or_create(name="人工智能技术应用", normalized_name="人工智能技术应用")
    password_hash = teacher_profile.user.password
    legacy_research_area = teacher_profile.research_area
    content = roster_excel([["T0001", "测试导师", "副教授", "项目指导", "智能系统",
                             "软件技术, 人工智能技术应用", 5, "主动沟通", "擅长系统研发。手机：13800000000"]])
    rows = ExcelParser.parse(content, UserRole.TEACHER.value)
    assert rows[0]["_import_mode"] == "teacher_profile_update"
    assert rows[0]["_row_number"] == 1
    task = task_for(academic_year, admin_user)

    importer = ExcelImporter()
    first = importer.import_rows(task, rows, UserRole.TEACHER.value)
    teacher_profile.refresh_from_db()
    profile_version = teacher_profile.version
    quota = TeacherQuota.objects.get(academic_year=academic_year, teacher=teacher_profile)
    quota_version = quota.version
    second = importer.import_rows(task_for(academic_year, admin_user),
                                  ExcelParser.parse(content, UserRole.TEACHER.value),
                                  UserRole.TEACHER.value)

    teacher_profile.refresh_from_db()
    assert first.success_count == second.success_count == 1
    assert teacher_profile.title == "副教授"
    assert teacher_profile.graduation_direction == "项目指导"
    assert teacher_profile.thesis_topic == "智能系统"
    assert teacher_profile.research_area == legacy_research_area
    assert teacher_profile.student_requirement == "主动沟通"
    assert teacher_profile.profile == "擅长系统研发。手机：13800000000"
    assert teacher_profile.majors.count() == 2
    assert teacher_profile.user.password == password_hash
    assert teacher_profile.version == profile_version
    assert TeacherQuota.objects.get(pk=quota.pk).version == quota_version
    from apps.teachers.models import TeacherMajor
    assert TeacherMajor.objects.filter(teacher=teacher_profile).count() == 2
    log = ImportLog.objects.get(task=task, row_number=1)
    assert log.status == ImportRowStatus.SUCCESS.value
    assert "13800000000" not in log.row_data


@pytest.mark.django_db
def test_roster_preview_binds_file_and_shows_exact_profile_to_admin(
    teacher_profile, academic_year, admin_user, tmp_path, settings,
):
    Major.objects.get_or_create(name="软件技术", normalized_name="软件技术")
    teacher_profile.research_area = "研究"
    teacher_profile.save(update_fields=["research_area", "updated_at"])
    content = roster_excel([
        ["T0001", "测试导师", "讲师", "课题", "研究", "软件技术", 5, "要求", "方向介绍。邮箱：private@example.invalid"],
        ["T9999", "缺失导师", "讲师", "课题", "研究", "软件技术", 5, "要求", "个人介绍"],
    ])
    settings.MEDIA_ROOT = tmp_path
    stored = default_storage.save("imports/prior-roster.xlsx", ContentFile(content))
    prior_task = task_for(academic_year, admin_user)
    prior_task.file_path = stored
    prior_task.save(update_fields=["file_path"])
    ImportLog.objects.create(
        task=prior_task, row_number=1, row_data="{}", status=ImportRowStatus.SUCCESS.value,
    )

    preview = ExcelImportService.preview_teacher_roster(
        file_content=content, role=UserRole.TEACHER.value, academic_year_id=academic_year.id,
    )
    assert preview["total_rows"] == 2
    assert preview["ready_count"] == 2
    assert preview["rows"][0]["profile_text"] == "方向介绍。邮箱：private@example.invalid"
    assert preview["rows"][0]["graduation_direction"] == "课题"
    assert preview["rows"][0]["thesis_topic"] == "研究"
    assert "graduation_direction" in preview["rows"][0]["changes"]
    assert "thesis_topic" in preview["rows"][0]["changes"]
    assert "legacy_research_area_clear" in preview["rows"][0]["changes"]
    assert preview["rows"][1]["status"] == "ready"
    assert preview["rows"][1]["action"] == "create_account_and_profile"
    ExcelImportService.verify_teacher_preview(content, UserRole.TEACHER.value,
                                               academic_year.id, preview["preview_token"])
    with pytest.raises(Exception, match="文件或学年已变化"):
        ExcelImportService.verify_teacher_preview(content + b"changed", UserRole.TEACHER.value,
                                                   academic_year.id, preview["preview_token"])


@pytest.mark.django_db
def test_roster_keeps_quota_when_below_admitted_and_marks_partial(
    teacher_profile, student_profile, academic_year, admin_user,
):
    TeacherQuota.objects.create(academic_year=academic_year, teacher=teacher_profile, max_quota=1)
    Admission.objects.create(
        academic_year=academic_year, student=student_profile, teacher=teacher_profile,
        source=AdmissionSource.MANUAL.value,
    )
    task = task_for(academic_year, admin_user)
    content = roster_excel([["T0001", "测试导师", "教授", "新课题", "新方向", "", 0, "新要求", "公开简介"]])
    result = ExcelImporter().import_rows(task, ExcelParser.parse(content, UserRole.TEACHER.value),
                                         UserRole.TEACHER.value)
    quota = TeacherQuota.objects.get(academic_year=academic_year, teacher=teacher_profile)
    log = ImportLog.objects.get(task=task, row_number=1)
    teacher_profile.refresh_from_db()
    assert quota.max_quota == 1
    assert teacher_profile.title == "教授"
    assert result.success_count == 1 and result.partial_count == 1
    assert log.status == ImportRowStatus.PARTIAL.value
    assert "不能低于已录取人数" in log.error_reason


@pytest.mark.django_db
def test_roster_clears_only_exact_legacy_research_topic_mis_mapping(
    teacher_profile, academic_year, admin_user,
):
    Major.objects.get_or_create(name="软件技术", normalized_name="软件技术")
    teacher_profile.research_area = "旧研究课题值"
    teacher_profile.save(update_fields=["research_area", "updated_at"])
    content = roster_excel([[
        "T0001", "测试导师", "讲师", "正确指导课题", "旧研究课题值",
        "软件技术", 5, "要求", "简介",
    ]])
    result = ExcelImporter().import_rows(
        task_for(academic_year, admin_user),
        ExcelParser.parse(content, UserRole.TEACHER.value),
        UserRole.TEACHER.value,
    )

    teacher_profile.refresh_from_db()
    assert result.success_count == 1 and result.failed_count == 0
    assert teacher_profile.graduation_direction == "正确指导课题"
    assert teacher_profile.thesis_topic == "旧研究课题值"
    assert teacher_profile.research_area == ""


@pytest.mark.django_db
def test_teacher_roster_preview_then_async_upload_api(
    authenticated_client, teacher_profile, academic_year, tmp_path, settings,
):
    Major.objects.get_or_create(name="软件技术", normalized_name="软件技术")
    content = roster_excel([["T0001", "测试导师", "副教授", "页面课题", "页面研究",
                             "软件技术", None, "页面要求", "介绍。电话：13800000000"]])
    settings.MEDIA_ROOT = tmp_path
    from django.core.files.uploadedfile import SimpleUploadedFile

    denied = authenticated_client.post("/api/v2/imports/upload/", {
        "file": SimpleUploadedFile("roster.xlsx", content),
        "role": UserRole.TEACHER.value, "academic_year": academic_year.id,
    }, format="multipart")
    assert denied.status_code == 400
    assert ImportTask.objects.count() == 0

    preview = authenticated_client.post("/api/v2/imports/preview/", {
        "file": SimpleUploadedFile("roster.xlsx", content),
        "role": UserRole.TEACHER.value, "academic_year": academic_year.id,
    }, format="multipart")
    assert preview.status_code == 200
    token = preview.data["data"]["preview_token"]
    assert preview.data["data"]["rows"][0]["status"] == "ready"
    assert "13800000000" in str(preview.data)
    assert ImportTask.objects.count() == 0

    queued = authenticated_client.post("/api/v2/imports/upload/", {
        "file": SimpleUploadedFile("roster.xlsx", content),
        "role": UserRole.TEACHER.value, "academic_year": academic_year.id,
        "preview_token": token,
    }, format="multipart")
    assert queued.status_code == 201
    task_id = queued.data["data"]["id"]
    assert queued.data["data"]["status"] == 0
    assert run_once("teacher-roster-test-worker") is True
    imported = ImportTask.objects.get(pk=task_id)
    assert imported.status == 2 and imported.success_count == 1
    teacher_profile.refresh_from_db()
    assert teacher_profile.graduation_direction == "页面课题"
    assert teacher_profile.thesis_topic == "页面研究"


@pytest.mark.django_db
def test_roster_restores_soft_deleted_profile_without_replacing_identity_or_password(
    teacher_profile, academic_year, admin_user,
):
    Major.objects.get_or_create(name="软件技术", normalized_name="软件技术")
    old_id = teacher_profile.pk
    old_password_hash = teacher_profile.user.password
    old_user_id = teacher_profile.user_id
    old_auth_version = teacher_profile.user.auth_token_version
    teacher_profile.deleted_at = timezone.now()
    teacher_profile.save(update_fields=["deleted_at"])
    teacher_profile.user.deleted_at = timezone.now()
    teacher_profile.user.status = 0
    teacher_profile.user.is_active = False
    teacher_profile.user.save(update_fields=["deleted_at", "status", "is_active"])
    content = roster_excel([["T0001", "测试导师", "副教授", "恢复课题", "恢复研究",
                             "软件技术", 6, "恢复要求", "恢复简介"]])

    preview = ExcelImportService.preview_teacher_roster(
        file_content=content, role=UserRole.TEACHER.value, academic_year_id=academic_year.id,
    )
    row = preview["rows"][0]
    assert row["status"] == "ready"
    assert row["action"] == "restore_profile_and_account"
    assert row["profile_id"] == old_id

    task = task_for(academic_year, admin_user)
    result = ExcelImporter().import_rows(
        task, ExcelParser.parse(content, UserRole.TEACHER.value), UserRole.TEACHER.value,
    )
    restored = TeacherProfile.all_objects.get(teacher_number="T0001")
    restored.refresh_from_db()
    assert result.success_count == 1 and result.failed_count == 0
    assert restored.pk == old_id and restored.user_id == old_user_id
    assert restored.deleted_at is None
    assert restored.graduation_direction == "恢复课题"
    assert restored.thesis_topic == "恢复研究"
    assert list(restored.majors.values_list("normalized_name", flat=True)) == ["软件技术"]
    assert restored.user.password == old_password_hash
    assert restored.user.deleted_at is None
    assert restored.user.status == 1 and restored.user.is_active
    assert restored.user.auth_token_version == old_auth_version + 1
    assert TeacherQuota.objects.get(academic_year=academic_year, teacher=restored).max_quota == 6


@pytest.mark.django_db
def test_roster_creates_missing_teacher_account_securely_and_exact_file_rerun_is_idempotent(
    academic_year, admin_user, tmp_path, settings,
):
    Major.objects.get_or_create(name="软件技术", normalized_name="软件技术")
    Major.objects.get_or_create(name="人工智能技术应用", normalized_name="人工智能技术应用")
    settings.MEDIA_ROOT = tmp_path
    content = roster_excel([["T9999", "新导师", "讲师", "课题", "研究",
                             "软件技术, 人工智能技术应用", 5, "要求", "简介"]])
    preview = ExcelImportService.preview_teacher_roster(
        file_content=content, role=UserRole.TEACHER.value, academic_year_id=academic_year.id,
    )
    row = preview["rows"][0]
    assert row["status"] == "ready"
    assert row["action"] == "create_account_and_profile"
    assert "teacher_account" in row["changes"]

    stored = default_storage.save("imports/test-teacher-roster.xlsx", ContentFile(content))
    first_task = task_for(academic_year, admin_user)
    first_task.file_path = stored
    first_task.save(update_fields=["file_path"])
    first_result = ExcelImporter().import_rows(
        first_task, ExcelParser.parse(content, UserRole.TEACHER.value), UserRole.TEACHER.value,
    )
    teacher = User.all_objects.get(username="T9999")
    profile = TeacherProfile.all_objects.get(teacher_number="T9999")
    password_hash = teacher.password
    assert first_result.success_count == 1 and first_result.failed_count == 0
    assert teacher.username == "T9999"
    assert teacher.role == UserRole.TEACHER.value
    assert teacher.status == 1 and teacher.is_active
    assert password_hash != "T9999" and "$" in password_hash and "T9999" not in password_hash
    assert profile.user_id == teacher.pk and profile.college == ""
    assert profile.graduation_direction == "课题"
    assert profile.thesis_topic == "研究"
    assert set(profile.majors.values_list("normalized_name", flat=True)) == {
        "软件技术", "人工智能技术应用",
    }
    assert TeacherQuota.objects.get(academic_year=academic_year, teacher=profile).max_quota == 5

    prior_rows = ExcelImportService._prior_successful_teacher_rows(content, academic_year.id)
    assert prior_rows == {1: teacher.pk}
    rerun_preview = ExcelImportService.preview_teacher_roster(
        file_content=content, role=UserRole.TEACHER.value, academic_year_id=academic_year.id,
    )
    assert rerun_preview["ready_count"] == 1
    assert rerun_preview["already_imported_count"] == 0
    assert rerun_preview["rows"][0]["status"] == "ready"

    # Simulate a legacy import that stored the two source topics in the wrong
    # model fields. Re-applying the exact same file in a distinct task must
    # repair those fields instead of trusting the previous task's success log.
    profile.graduation_direction = ""
    profile.thesis_topic = "课题"
    profile.research_area = "研究"
    profile.save(update_fields=["graduation_direction", "thesis_topic", "research_area", "updated_at"])

    second_task = task_for(academic_year, admin_user)
    second_task.file_path = stored
    second_task.save(update_fields=["file_path"])
    second_result = ExcelImportService.process_queued_task(
        second_task.pk, heartbeat=lambda: True, cancelled=lambda: False,
    )
    teacher.refresh_from_db()
    second_task.refresh_from_db()
    profile.refresh_from_db()
    assert second_result["status"] == 2
    assert second_task.success_count == 1 and second_task.failed_count == 0
    assert profile.graduation_direction == "课题"
    assert profile.thesis_topic == "研究"
    assert profile.research_area == ""
    assert User.all_objects.filter(username="T9999").count() == 1
    assert TeacherProfile.all_objects.filter(teacher_number="T9999").count() == 1
    assert teacher.password == password_hash
