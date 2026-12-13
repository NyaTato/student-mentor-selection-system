from io import BytesIO

import pytest
from openpyxl import load_workbook

from apps.assignments.models import Admission
from apps.common.enums import AdmissionSource, UserRole
from apps.students.models import StudentProfile
from apps.users.models import User


def make_export_student(number, name):
    user = User.objects.create_user(
        username=f"export_{number}", password="TestPass123!", role=UserRole.STUDENT.value,
    )
    return StudentProfile.objects.create(
        user=user,
        student_number=number,
        name=name,
        major="软件技术",
        class_name="软件2401",
        department="信息工程学院",
    )


@pytest.mark.django_db
def test_assignment_results_export_contains_all_year_assignments_and_full_roster(
    authenticated_client, academic_year, student_profile, teacher_profile,
):
    manual = make_export_student("20249991", "管理员分配学生")
    unassigned = make_export_student("20249992", "未分配学生")
    Admission.objects.create(
        academic_year=academic_year,
        student=student_profile,
        teacher=teacher_profile,
        source=AdmissionSource.ADMIT_ROUND1.value,
    )
    Admission.objects.create(
        academic_year=academic_year,
        student=manual,
        teacher=teacher_profile,
        source=AdmissionSource.MANUAL.value,
    )

    response = authenticated_client.get(
        "/api/v2/assignments/admissions/export/",
        {"academic_year": academic_year.pk},
    )

    assert response.status_code == 200
    assert response["Content-Type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert "private, no-store" in response["Cache-Control"]
    workbook_bytes = b"".join(response.streaming_content)
    workbook = load_workbook(BytesIO(workbook_bytes), read_only=False)
    sheet = workbook["导师分配结果"]
    assert [cell.value for cell in sheet[1]] == [
        "序号", "学号", "姓名", "班级", "专业", "院系",
        "第一轮录取结果", "第一轮录取导师", "最终分配导师", "分配来源", "分配时间",
    ]
    assert sheet.freeze_panes == "A2"
    assert sheet.auto_filter.ref == sheet.dimensions
    assert sheet.column_dimensions["G"].width >= 16  # 第一轮录取结果
    assert sheet.column_dimensions["H"].width >= 16  # 第一轮录取导师
    assert sheet.column_dimensions["I"].width >= 14  # 最终分配导师
    assert sheet.max_row == StudentProfile.objects.count() + 1
    rows = {
        sheet.cell(row=index, column=2).value: [
            sheet.cell(row=index, column=column).value for column in range(1, 12)
        ]
        for index in range(2, sheet.max_row + 1)
    }
    assert rows[student_profile.student_number][8:10] == [teacher_profile.name, "第一轮录取"]
    assert rows[manual.student_number][8:10] == [teacher_profile.name, "人工分配"]
    assert rows[unassigned.student_number][8:10] == [None, None]
    assert "TestPass123!" not in str(rows)


@pytest.mark.django_db
@pytest.mark.parametrize("client_fixture", ["teacher_client", "student_client"])
def test_non_admin_cannot_export_full_assignment_results(request, client_fixture, academic_year):
    client = request.getfixturevalue(client_fixture)
    response = client.get(
        "/api/v2/assignments/admissions/export/",
        {"academic_year": academic_year.pk},
    )
    assert response.status_code == 403
