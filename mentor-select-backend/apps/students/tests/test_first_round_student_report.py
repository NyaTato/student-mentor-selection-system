from io import BytesIO

import pytest
from openpyxl import load_workbook

from apps.applications.models import Application
from apps.assignments.models import Admission
from apps.common.enums import AdmissionSource, ApplicationRound, ApplicationStatus, UserRole
from apps.students.models import StudentProfile
from apps.users.models import User


def make_student(number, name, class_name="软件2401"):
    user = User.objects.create_user(
        username=f"student_{number}",
        password="TestPass123!",
        role=UserRole.STUDENT.value,
    )
    return StudentProfile.objects.create(
        user=user,
        student_number=number,
        name=name,
        major="软件技术",
        class_name=class_name,
        department="信息工程学院",
        phone="13800000000",
    )


@pytest.mark.django_db
def test_first_round_report_includes_all_profiles_and_uses_admission_rows(
    authenticated_client, academic_year, student_profile, teacher_profile,
):
    no_application = student_profile
    no_application.class_name = "软件2402"
    no_application.save(update_fields=("class_name",))
    admitted = make_student("20240002", "真实录取")
    rejected = make_student("20240003", "已拒绝")
    pending = make_student("20240004", "待审核")
    cancelled = make_student("20240005", "已取消")
    second_round_only = make_student("20240006", "仅第二轮")

    def create_application(student, round_value, status):
        return Application.objects.create(
            academic_year=academic_year,
            student=student,
            teacher=teacher_profile,
            round=round_value,
            status=status,
        )

    old_cancelled = create_application(
        admitted, ApplicationRound.FIRST_ROUND.value, ApplicationStatus.CANCELLED.value,
    )
    approved = create_application(
        admitted, ApplicationRound.FIRST_ROUND.value, ApplicationStatus.APPROVED.value,
    )
    Admission.objects.create(
        academic_year=academic_year,
        student=admitted,
        teacher=teacher_profile,
        source=AdmissionSource.ADMIT_ROUND1.value,
        application=approved,
    )
    create_application(rejected, ApplicationRound.FIRST_ROUND.value, ApplicationStatus.REJECTED.value)
    create_application(pending, ApplicationRound.FIRST_ROUND.value, ApplicationStatus.PENDING.value)
    create_application(cancelled, ApplicationRound.FIRST_ROUND.value, ApplicationStatus.CANCELLED.value)
    second_round_application = create_application(
        second_round_only, ApplicationRound.SECOND_ROUND.value, ApplicationStatus.APPROVED.value,
    )
    Admission.objects.create(
        academic_year=academic_year,
        student=second_round_only,
        teacher=teacher_profile,
        source=AdmissionSource.ADMIT_ROUND2.value,
        application=second_round_application,
    )

    response = authenticated_client.get(
        "/api/v2/students/first-round-report",
        {"academic_year": academic_year.pk},
    )
    assert response.status_code == 200
    rows = response.data["data"]
    by_id = {row["student_id"]: row for row in rows}
    assert len(rows) == StudentProfile.objects.count()
    assert by_id[no_application.user_id]["class_name"] == "软件2402"
    assert by_id[no_application.user_id]["status"] == "NOT_SUBMITTED"
    assert by_id[admitted.user_id]["status"] == "ADMITTED"
    assert by_id[admitted.user_id]["teacher_names"] == [teacher_profile.name]
    assert by_id[rejected.user_id]["status"] == "NOT_SELECTED"
    assert by_id[pending.user_id]["status"] == "PENDING"
    assert by_id[cancelled.user_id]["status"] == "CANCELLED"
    assert by_id[second_round_only.user_id]["status"] == "NOT_SUBMITTED"
    assert Application.objects.get(pk=old_cancelled.pk).status == ApplicationStatus.CANCELLED.value


@pytest.mark.django_db
def test_first_round_report_xlsx_exports_full_roster_without_sensitive_fields(
    authenticated_client, academic_year, student_profile,
):
    make_student("20240007", "导出学生", class_name="人工智能2401")
    response = authenticated_client.get(
        "/api/v2/students/first-round-report/export",
        {"academic_year": academic_year.pk},
    )
    assert response.status_code == 200
    assert response["Content-Type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert "private, no-store" in response["Cache-Control"]
    workbook = load_workbook(BytesIO(response.content), read_only=False)
    sheet = workbook["第一轮录取情况"]
    assert [cell.value for cell in sheet[1]] == [
        "序号", "学号", "姓名", "班级", "专业", "院系", "第一轮录取状态", "已录取导师姓名",
    ]
    assert sheet.freeze_panes == "A2"
    assert sheet.auto_filter.ref == sheet.dimensions
    assert sheet.max_row == StudentProfile.objects.count() + 1
    assert "导出学生" in [sheet.cell(row=row, column=3).value for row in range(2, sheet.max_row + 1)]
    report_response = authenticated_client.get(
        "/api/v2/students/first-round-report",
        {"academic_year": academic_year.pk},
    )
    assert report_response.status_code == 200
    report_rows = report_response.data["data"]
    exported_rows = [
        tuple(sheet.cell(row=row, column=column).value or "" for column in range(2, 9))
        for row in range(2, sheet.max_row + 1)
    ]
    expected_rows = [
        (
            row["student_number"], row["name"], row["class_name"], row["major"],
            row["department"], row["status_label"], "、".join(row["teacher_names"]),
        )
        for row in report_rows
    ]
    assert exported_rows == expected_rows
    exported_text = " ".join(
        str(sheet.cell(row=row, column=column).value or "")
        for row in range(1, sheet.max_row + 1)
        for column in range(1, sheet.max_column + 1)
    )
    assert "13800000000" not in exported_text
    assert "TestPass123" not in exported_text


@pytest.mark.django_db
@pytest.mark.parametrize("client_fixture", ["teacher_client", "student_client"])
def test_non_admin_cannot_read_or_export_complete_student_report(request, client_fixture, academic_year):
    client = request.getfixturevalue(client_fixture)
    params = {"academic_year": academic_year.pk}
    report = client.get("/api/v2/students/first-round-report", params)
    export = client.get("/api/v2/students/first-round-report/export", params)
    assert report.status_code == 403
    assert export.status_code == 403
