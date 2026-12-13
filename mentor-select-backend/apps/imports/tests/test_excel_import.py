"""Excel 导入测试

覆盖：
- ExcelTemplateGenerator: 模板生成
- ExcelParser: Excel 解析
- RowValidator: 行校验
- ExcelImporter: 导入器
- ExcelImportService: 完整导入流程
- API 端点: 上传、下载模板、下载错误报告
"""
from io import BytesIO

import pytest
from openpyxl import Workbook, load_workbook

from apps.common.enums import (
    ImportRowStatus,
    ImportTaskRole,
    ImportTaskStatus,
    UserRole,
    UserStatus,
)
from apps.imports.excel.importer import BatchImportResult, ExcelImporter
from apps.imports.excel.parser import ExcelParser
from apps.imports.excel.template import ExcelTemplateGenerator
from apps.imports.excel.validator import RowValidator
from apps.imports.excel.constants import STUDENT_COLUMNS, TEACHER_COLUMNS
from apps.imports.models import ImportLog, ImportTask
from apps.imports.services import ExcelImportService
from apps.students.models import StudentProfile
from apps.teachers.models import Major, TeacherProfile, TeacherQuota
from apps.teachers.services import TeacherProfileService
from apps.users.models import AdminProfile, User


# ===== 辅助函数 =====


def make_student_excel(rows: list[dict]) -> bytes:
    """生成学生导入 Excel

    Args:
        rows: 行数据列表，每行为 {字段名: 值}
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "导入模板"

    # 表头（与 constants.STUDENT_COLUMNS 一致）
    headers = [
        "用户名(学号)*",
        "初始密码",
        "姓名*",
        "学号*",
        "专业*",
        "班级*",
    ]
    for col, h in enumerate(headers, start=1):
        ws.cell(row=1, column=col, value=h)

    # 示例行（第 2 行）
    ws.cell(row=2, column=1, value="20240001")
    ws.cell(row=2, column=3, value="示例")
    ws.cell(row=2, column=4, value="20240001")
    ws.cell(row=2, column=5, value="示例专业")
    ws.cell(row=2, column=6, value="示例班级")

    # 说明行（第 3 行）
    for col in range(1, 7):
        ws.cell(row=3, column=col, value="说明")

    # 数据行（第 4 行开始）
    for row_idx, row_data in enumerate(rows, start=4):
        ws.cell(row=row_idx, column=1, value=row_data.get("username"))
        ws.cell(row=row_idx, column=2, value=row_data.get("password", "ImportPass123!"))
        ws.cell(row=row_idx, column=3, value=row_data.get("name"))
        ws.cell(row=row_idx, column=4, value=row_data.get("student_number"))
        ws.cell(row=row_idx, column=5, value=row_data.get("major"))
        ws.cell(row=row_idx, column=6, value=row_data.get("class_name"))

    buffer = BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return buffer.getvalue()


def make_teacher_excel(rows: list[dict]) -> bytes:
    """生成导师导入 Excel"""
    wb = Workbook()
    ws = wb.active
    ws.title = "导入模板"

    headers = [
        "用户名(工号)*",
        "初始密码",
        "姓名*",
        "工号*",
        "学院*",
        "职称",
        "研究方向",
    ]
    for col, h in enumerate(headers, start=1):
        ws.cell(row=1, column=col, value=h)

    for col in range(1, 8):
        ws.cell(row=2, column=col, value="示例")
        ws.cell(row=3, column=col, value="说明")

    for row_idx, row_data in enumerate(rows, start=4):
        ws.cell(row=row_idx, column=1, value=row_data.get("username"))
        ws.cell(row=row_idx, column=2, value=row_data.get("password", "ImportPass123!"))
        ws.cell(row=row_idx, column=3, value=row_data.get("name"))
        ws.cell(row=row_idx, column=4, value=row_data.get("teacher_number"))
        ws.cell(row=row_idx, column=5, value=row_data.get("college"))
        ws.cell(row=row_idx, column=6, value=row_data.get("title", ""))
        ws.cell(row=row_idx, column=7, value=row_data.get("research_area", ""))

    buffer = BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return buffer.getvalue()


# ===== ExcelTemplateGenerator 测试 =====


@pytest.mark.django_db
class TestExcelTemplateGenerator:
    """模板生成器测试"""

    def test_generate_student_template(self):
        """生成学生模板"""
        content = ExcelTemplateGenerator.generate(UserRole.STUDENT.value)
        assert content is not None
        assert len(content) > 0

        # 验证可加载
        wb = load_workbook(BytesIO(content))
        ws = wb.active
        assert ws.title == "导入模板"

        # 验证表头
        headers = [cell.value for cell in ws[1]]
        assert wb.sheetnames == ["导入模板"]
        assert headers == [f"{header}{'*' if required else ''}"
                           for _field, header, required, _length, _note in STUDENT_COLUMNS]
        assert headers == ["用户名(学号)*", "初始密码", "姓名*", "学号*", "专业*", "班级*", "院系", "手机号", "邮箱"]
        assert ws.freeze_panes == "A2"

    def test_generate_teacher_template(self):
        """生成导师模板"""
        content = ExcelTemplateGenerator.generate(UserRole.TEACHER.value)
        wb = load_workbook(BytesIO(content))
        ws = wb.active
        headers = [cell.value for cell in ws[1]]
        assert wb.sheetnames == ["导入模板"]
        assert headers == [f"{header}{'*' if required else ''}"
                           for _field, header, required, _length, _note in TEACHER_COLUMNS]
        assert headers[4] == "院系*"
        assert "负责专业" in headers and "研究方向" in headers
        assert headers.index("负责专业") != headers.index("研究方向")
        assert {"联系方式/个人简介", "指导课题", "研究课题", "招生要求", "招生名额"}.issubset(headers)
        assert ws.freeze_panes == "A2"

    def test_generate_admin_template(self):
        """生成管理员模板"""
        content = ExcelTemplateGenerator.generate(UserRole.ADMIN.value)
        wb = load_workbook(BytesIO(content))
        ws = wb.active
        headers = [cell.value for cell in ws[1]]
        assert "用户名*" in headers
        assert "姓名*" in headers


# ===== ExcelParser 测试 =====


@pytest.mark.django_db
class TestExcelParser:
    """Excel 解析器测试"""

    def test_parse_student_excel(self):
        """解析学生 Excel"""
        rows_data = [
            {
                "username": "20240001",
                "name": "张三",
                "student_number": "20240001",
                "major": "计算机网络技术",
                "class_name": "计科2401",
            },
            {
                "username": "20240002",
                "name": "李四",
                "student_number": "20240002",
                "major": "软件技术",
                "class_name": "软件2401",
            },
        ]
        content = make_student_excel(rows_data)
        rows = ExcelParser.parse(content, UserRole.STUDENT.value)

        assert len(rows) == 2
        assert rows[0]["username"] == "20240001"
        assert rows[0]["name"] == "张三"
        assert rows[0]["student_number"] == "20240001"
        assert rows[0]["major"] == "计算机网络技术"
        assert rows[0]["class_name"] == "计科2401"
        assert rows[0]["_row_number"] == 1

    def test_parse_skips_empty_rows(self):
        """跳过空行"""
        rows_data = [
            {"username": "20240001", "name": "张三", "student_number": "20240001",
             "major": "计算机网络技术", "class_name": "计科2401"},
        ]
        content = make_student_excel(rows_data)
        # 追加空行
        wb = load_workbook(BytesIO(content))
        ws = wb.active
        ws.cell(row=5, column=1, value=None)
        buffer = BytesIO()
        wb.save(buffer)
        buffer.seek(0)

        rows = ExcelParser.parse(buffer.getvalue(), UserRole.STUDENT.value)
        assert len(rows) == 1

    def test_parse_rejects_mismatched_headers(self):
        """拒绝错误角色或列顺序的工作簿，避免静默错列导入。"""
        content = make_student_excel(
            [{
                "username": "20240001",
                "name": "张三",
                "student_number": "20240001",
                "major": "计算机网络技术",
                "class_name": "计科2401",
            }]
        )
        wb = load_workbook(BytesIO(content))
        ws = wb.active
        ws["A1"] = "用户名(工号)*"
        buffer = BytesIO()
        wb.save(buffer)

        from apps.common.exceptions import BusinessException

        with pytest.raises(BusinessException, match="表头与所选角色模板不匹配"):
            ExcelParser.parse(buffer.getvalue(), UserRole.STUDENT.value)

    def test_parse_rejects_missing_header(self):
        """缺失表头时不得把后续列按位置导入为账号数据。"""
        content = make_student_excel(
            [{
                "username": "20240001",
                "name": "张三",
                "student_number": "20240001",
                "major": "计算机网络技术",
                "class_name": "计科2401",
            }]
        )
        wb = load_workbook(BytesIO(content))
        wb.active["A1"] = None
        buffer = BytesIO()
        wb.save(buffer)

        from apps.common.exceptions import BusinessException

        with pytest.raises(BusinessException, match="表头与所选角色模板不匹配"):
            ExcelParser.parse(buffer.getvalue(), UserRole.STUDENT.value)

    def test_parse_rejects_oversized_file(self):
        """拒绝超大文件"""
        # 构造超过 5MB 的内容
        content = b"0" * (5 * 1024 * 1024 + 1)
        from apps.common.exceptions import BusinessException

        with pytest.raises(BusinessException) as exc_info:
            ExcelParser.parse(content, UserRole.STUDENT.value)
        assert "超过限制" in str(exc_info.value.detail)


# ===== RowValidator 测试 =====


@pytest.mark.django_db
class TestRowValidator:
    """行校验器测试"""

    def test_validate_valid_student_row(self):
        """校验合法学生行"""
        row_data = {
            "username": "20240001",
            "password": "ImportPass123!",
            "name": "张三",
            "student_number": "20240001",
            "major": "软件技术",
            "class_name": "计科2401",
        }
        errors = RowValidator.validate(row_data, UserRole.STUDENT.value)
        assert errors == []

    def test_validate_missing_required_field(self):
        """校验必填字段缺失"""
        row_data = {
            "username": "20240001",
            "password": "ImportPass123!",
            "name": "",
            "student_number": "20240001",
            "major": "计算机",
            "class_name": "计科2401",
        }
        errors = RowValidator.validate(row_data, UserRole.STUDENT.value)
        assert any("姓名" in e for e in errors)

    def test_validate_missing_initial_password(self):
        row_data = {
            "username": "20240001",
            "password": "",
            "name": "张三",
            "student_number": "20240001",
            "major": "软件技术",
            "class_name": "计科2401",
        }
        errors = RowValidator.validate(row_data, UserRole.STUDENT.value)
        assert errors == []

    def test_validate_invalid_student_number(self):
        """校验学号格式"""
        row_data = {
            "username": "abc123",
            "password": "ImportPass123!",
            "name": "张三",
            "student_number": "abc123",
            "major": "计算机",
            "class_name": "计科2401",
        }
        errors = RowValidator.validate(row_data, UserRole.STUDENT.value)
        assert any("数字" in e for e in errors)

    def test_validate_student_number_mismatch(self):
        """学号与用户名不一致"""
        row_data = {
            "username": "20240001",
            "password": "ImportPass123!",
            "name": "张三",
            "student_number": "20240002",
            "major": "计算机",
            "class_name": "计科2401",
        }
        errors = RowValidator.validate(row_data, UserRole.STUDENT.value)
        assert any("一致" in e for e in errors)

    def test_validate_valid_teacher_row(self):
        """校验合法导师行"""
        row_data = {
            "username": "T0001",
            "password": "ImportPass123!",
            "name": "李教授",
            "teacher_number": "T0001",
            "college": "计算机学院",
            "title": "教授",
            "research_area": "AI",
            "responsible_majors": "人工智能技术应用",
        }
        errors = RowValidator.validate(row_data, UserRole.TEACHER.value)
        assert errors == []

    def test_combined_template_and_import_restores_fields_and_password_fallback(self, academic_year, admin_user):
        """One durable workbook imports full student/teacher profiles without logging secrets."""
        content = ExcelTemplateGenerator.generate(ImportTaskRole.COMBINED.value, mode="combined")
        wb = load_workbook(BytesIO(content))
        student_sheet, teacher_sheet = wb["学生"], wb["教师"]
        from apps.imports.excel.constants import STUDENT_COLUMNS, TEACHER_COLUMNS

        student = {
            "username": "20259001", "password": "", "name": "合成学生",
            "student_number": "20259001", "major": "软件技术", "class_name": "软件2501",
            "department": "计算机系", "phone": "13800000001", "email": "student@example.test",
        }
        teacher = {
            "username": "T9001", "password": "", "name": "合成导师",
            "teacher_number": "T9001", "college": "计算机学院", "title": "讲师",
            "research_area": "人工智能研究", "responsible_majors": "软件技术，人工智能技术应用",
            "graduation_direction": "应用开发", "thesis_topic": "系统设计",
            "max_quota": "5", "student_requirement": "具备编程基础",
            "profile": "导师联系方式文本", "phone": "13900000001", "email": "teacher@example.test",
        }
        for sheet, columns, values in (
            (student_sheet, STUDENT_COLUMNS, student),
            (teacher_sheet, TEACHER_COLUMNS, teacher),
        ):
            for column, (field, *_rest) in enumerate(columns, start=1):
                sheet.cell(row=4, column=column, value=values.get(field, ""))
        stream = BytesIO()
        wb.save(stream)
        content = stream.getvalue()

        parsed = ExcelParser.parse(content, ImportTaskRole.COMBINED.value)
        assert [(row["_role"], row["_source_sheet"], row["_source_row"]) for row in parsed] == [
            (UserRole.STUDENT.value, "学生", 4), (UserRole.TEACHER.value, "教师", 4),
        ]
        task = ImportTask.objects.create(
            academic_year=academic_year, role=ImportTaskRole.COMBINED.value,
            status=ImportTaskStatus.PROCESSING.value, file_name="combined.xlsx", file_size=len(content),
            triggered_by=admin_user,
        )
        normalized = TeacherProfileService.normalize_major("软件技术")
        Major.objects.get_or_create(name="软件技术", defaults={"normalized_name": normalized})
        normalized = TeacherProfileService.normalize_major("人工智能技术应用")
        Major.objects.get_or_create(name="人工智能技术应用", defaults={"normalized_name": normalized})

        result = ExcelImporter().import_rows(task, parsed, ImportTaskRole.COMBINED.value)
        assert (result.success_count, result.failed_count) == (2, 0)
        student_user = User.objects.get(username="20259001")
        teacher_user = User.objects.get(username="T9001")
        assert student_user.check_password("Mentor@20259001")
        assert teacher_user.check_password("Mentor@T9001")
        assert student_user.password != "Mentor@20259001"
        assert teacher_user.password != "Mentor@T9001"
        student_profile = StudentProfile.objects.get(user=student_user)
        assert (student_profile.department, student_profile.phone, student_profile.email) == (
            "计算机系", "13800000001", "student@example.test",
        )
        teacher_profile = TeacherProfile.objects.get(user=teacher_user)
        assert teacher_profile.majors.count() == 2
        assert (teacher_profile.college, teacher_profile.research_area, teacher_profile.graduation_direction,
                teacher_profile.thesis_topic, teacher_profile.student_requirement) == (
            "计算机学院", "人工智能研究", "应用开发", "系统设计", "具备编程基础",
        )
        assert (teacher_profile.profile, teacher_profile.phone, teacher_profile.email) == (
            "导师联系方式文本", "13900000001", "teacher@example.test",
        )
        assert TeacherQuota.objects.get(academic_year=academic_year, teacher=teacher_profile).max_quota == 5
        saved_rows = " ".join(ImportLog.objects.filter(task=task).values_list("row_data", flat=True))
        for secret in ("Mentor@20259001", "Mentor@T9001", "student@example.test", "teacher@example.test",
                       "13800000001", "13900000001"):
            assert secret not in saved_rows

    def test_legacy_student_and_teacher_headers_remain_accepted(self):
        student = make_student_excel([{"username": "20259002", "password": "", "name": "旧表学生",
                                       "student_number": "20259002", "major": "软件技术", "class_name": "软件2501"}])
        parsed_students = ExcelParser.parse(student, UserRole.STUDENT.value)
        assert parsed_students[0]["_legacy_schema"] is True
        assert RowValidator.validate(parsed_students[0], UserRole.STUDENT.value) == []

        teacher_book = Workbook()
        sheet = teacher_book.active
        for index, header in enumerate(("用户名(工号)*", "初始密码", "姓名*", "工号*", "学院*", "职称", "研究方向"), 1):
            sheet.cell(1, index, header)
        for index, value in enumerate(("T9002", "", "旧表导师", "T9002", "计算机学院", "讲师", "软件技术，人工智能技术应用"), 1):
            sheet.cell(4, index, value)
        stream = BytesIO()
        teacher_book.save(stream)
        parsed_teachers = ExcelParser.parse(stream.getvalue(), UserRole.TEACHER.value)
        assert parsed_teachers[0]["_legacy_schema"] is True
        assert parsed_teachers[0]["college"] == "计算机学院"
        assert parsed_teachers[0]["responsible_majors"] == "软件技术，人工智能技术应用"
        assert parsed_teachers[0]["research_area"] is None
        assert RowValidator.validate(parsed_teachers[0], UserRole.TEACHER.value) == []

    def test_original_single_sheet_templates_import_and_keep_password_hash_and_major_links(
        self, academic_year, admin_user,
    ):
        """Complete single-sheet imports persist fields, majors and safe reimports."""
        for name in ("软件技术", "人工智能技术应用", "数字媒体技术"):
            Major.objects.get_or_create(name=name, defaults={"normalized_name": TeacherProfileService.normalize_major(name)})

        student_book = load_workbook(BytesIO(ExcelTemplateGenerator.generate(UserRole.STUDENT.value)))
        student_values = ("20990001", "Student!2099", "旧表学生", "20990001", "软件技术", "软件2501", "计算机学院", "13800000001", "student@example.test")
        for column, value in enumerate(student_values, start=1):
            student_book.active.cell(row=4, column=column, value=value)
        student_stream = BytesIO()
        student_book.save(student_stream)
        student_bytes = student_stream.getvalue()
        parsed_student = ExcelParser.parse(student_bytes, UserRole.STUDENT.value)
        student_task = ImportTask.objects.create(
            academic_year=academic_year, role=UserRole.STUDENT.value,
            status=ImportTaskStatus.PROCESSING.value, file_name="legacy_student.xlsx",
            file_size=len(student_bytes), triggered_by=admin_user,
        )
        student_result = ExcelImporter().import_rows(student_task, parsed_student, UserRole.STUDENT.value)
        assert (student_result.success_count, student_result.failed_count) == (1, 0)
        student_user = User.objects.get(username="20990001")
        assert student_user.check_password("Student!2099")
        student_profile = StudentProfile.objects.get(user=student_user)
        assert (student_profile.class_name, student_profile.department, student_profile.phone, student_profile.email) == (
            "软件2501", "计算机学院", "13800000001", "student@example.test",
        )
        student_user.set_password("Existing!Student")
        student_user.save(update_fields=["password"])
        student_profile.class_name = "保留班级"
        student_profile.phone = "13900000000"
        student_profile.save(update_fields=["class_name", "phone"])
        for column in (7, 8, 9):
            student_book.active.cell(row=4, column=column, value="")
        blank_student_stream = BytesIO()
        student_book.save(blank_student_stream)
        student_duplicate_task = ImportTask.objects.create(
            academic_year=academic_year, role=UserRole.STUDENT.value,
            status=ImportTaskStatus.PROCESSING.value, file_name="legacy_student_repeat.xlsx",
            file_size=len(student_bytes), triggered_by=admin_user,
        )
        student_duplicate = ExcelImporter().import_rows(
            student_duplicate_task, ExcelParser.parse(blank_student_stream.getvalue(), UserRole.STUDENT.value),
            UserRole.STUDENT.value,
        )
        assert (student_duplicate.success_count, student_duplicate.failed_count) == (1, 0)
        student_user.refresh_from_db()
        student_profile.refresh_from_db()
        assert student_user.check_password("Existing!Student")
        assert (student_profile.class_name, student_profile.phone) == ("软件2501", "13900000000")

        teacher_book = load_workbook(BytesIO(ExcelTemplateGenerator.generate(UserRole.TEACHER.value)))
        teacher_values = (
            "T20990001", "Teacher!2099", "旧表导师", "T20990001", "计算机学院", "讲师",
            "人工智能研究", "软件技术，人工智能技术应用，数字媒体技术", "指导课题示例", "研究课题示例",
            "5", "具备编程基础", "导师联系方式文本", "13900000001", "teacher@example.test",
        )
        for column, value in enumerate(teacher_values, start=1):
            teacher_book.active.cell(row=4, column=column, value=value)
        teacher_stream = BytesIO()
        teacher_book.save(teacher_stream)
        teacher_bytes = teacher_stream.getvalue()
        parsed_teacher = ExcelParser.parse(teacher_bytes, UserRole.TEACHER.value)
        assert parsed_teacher[0]["research_area"] == "人工智能研究"
        assert parsed_teacher[0]["responsible_majors"] == "软件技术，人工智能技术应用，数字媒体技术"
        teacher_task = ImportTask.objects.create(
            academic_year=academic_year, role=UserRole.TEACHER.value,
            status=ImportTaskStatus.PROCESSING.value, file_name="legacy_teacher.xlsx",
            file_size=len(teacher_bytes), triggered_by=admin_user,
        )
        teacher_result = ExcelImporter().import_rows(teacher_task, parsed_teacher, UserRole.TEACHER.value)
        assert (teacher_result.success_count, teacher_result.failed_count) == (1, 0)
        teacher_user = User.objects.get(username="T20990001")
        assert teacher_user.check_password("Teacher!2099")
        assert teacher_user.password != "Teacher!2099"
        teacher_profile = TeacherProfile.objects.get(user=teacher_user)
        assert teacher_profile.research_area == "人工智能研究"
        assert set(teacher_profile.majors.values_list("name", flat=True)) == {
            "软件技术", "人工智能技术应用", "数字媒体技术",
        }
        assert (teacher_profile.graduation_direction, teacher_profile.thesis_topic,
                teacher_profile.student_requirement) == ("指导课题示例", "研究课题示例", "具备编程基础")
        assert (teacher_profile.profile, teacher_profile.phone, teacher_profile.email) == (
            "导师联系方式文本", "13900000001", "teacher@example.test",
        )
        teacher_user.set_password("Existing!Teacher")
        teacher_user.save(update_fields=["password"])
        extra_major, _ = Major.objects.get_or_create(
            name="动漫制作技术", defaults={"normalized_name": TeacherProfileService.normalize_major("动漫制作技术")},
        )
        teacher_profile.majors.add(extra_major, through_defaults={"source": "admin"})
        teacher_profile.title = "副教授"
        teacher_profile.graduation_direction = "保留的原指导课题"
        teacher_profile.profile = "保留联系方式"
        teacher_profile.phone = "13700000000"
        teacher_profile.email = "preserved@example.test"
        teacher_profile.save(update_fields=["title", "graduation_direction", "profile", "phone", "email"])
        for column in (13, 14, 15):
            teacher_book.active.cell(row=4, column=column, value="")
        blank_teacher_stream = BytesIO()
        teacher_book.save(blank_teacher_stream)

        # Reimporting updates changed non-empty profile values while preserving
        # empty fields, the existing password, and unrelated business data.
        duplicate_task = ImportTask.objects.create(
            academic_year=academic_year, role=UserRole.TEACHER.value,
            status=ImportTaskStatus.PROCESSING.value, file_name="legacy_teacher_duplicate.xlsx",
            file_size=len(teacher_bytes), triggered_by=admin_user,
        )
        duplicate_result = ExcelImporter().import_rows(
            duplicate_task, ExcelParser.parse(blank_teacher_stream.getvalue(), UserRole.TEACHER.value), UserRole.TEACHER.value,
        )
        assert (duplicate_result.success_count, duplicate_result.failed_count) == (1, 0)
        teacher_user.refresh_from_db()
        teacher_profile.refresh_from_db()
        assert teacher_user.check_password("Existing!Teacher")
        assert TeacherProfile.objects.filter(teacher_number="T20990001").count() == 1
        assert (teacher_profile.title, teacher_profile.graduation_direction) == ("讲师", "指导课题示例")
        assert (teacher_profile.profile, teacher_profile.phone, teacher_profile.email) == (
            "保留联系方式", "13700000000", "preserved@example.test",
        )
        assert set(teacher_profile.majors.values_list("name", flat=True)) == {
            "软件技术", "人工智能技术应用", "数字媒体技术",
        }


@pytest.mark.django_db(transaction=True)
def test_original_student_and_teacher_templates_run_through_mysql_worker(academic_year, admin_user, tmp_path):
    """Queue unmodified historical one-sheet layouts and process them in a separate Worker."""
    import os
    import subprocess
    import sys
    import time
    from pathlib import Path

    from django.core.files.storage import default_storage
    from django.db import connection
    from apps.durable_tasks.models import DurableTask

    if connection.vendor != "mysql":
        pytest.skip("Requires a dedicated isolated MySQL server configured with test_mysql settings")

    student_book = load_workbook(BytesIO(ExcelTemplateGenerator.generate(UserRole.STUDENT.value)))
    for column, value in enumerate(
        ("20990011", "LegacyStudent!2099", "异步旧表学生", "20990011", "软件技术", "软件2501", "计算机学院", "", ""), 1,
    ):
        student_book.active.cell(row=4, column=column, value=value)
    student_stream = BytesIO()
    student_book.save(student_stream)

    teacher_book = load_workbook(BytesIO(ExcelTemplateGenerator.generate(UserRole.TEACHER.value)))
    for column, value in enumerate(
        ("T20990011", "LegacyTeacher!2099", "异步旧表导师", "T20990011", "计算机学院", "讲师",
         "人工智能研究", "软件技术，人工智能技术应用，数字媒体技术", "指导课题示例", "研究课题示例",
         "5", "具备编程基础", "", "", ""), 1,
    ):
        teacher_book.active.cell(row=4, column=column, value=value)
    teacher_stream = BytesIO()
    teacher_book.save(teacher_stream)

    for name in ("软件技术", "人工智能技术应用", "数字媒体技术"):
        Major.objects.get_or_create(name=name, defaults={"normalized_name": TeacherProfileService.normalize_major(name)})
    queued = [
        ExcelImportService.queue_upload(
            file_content=stream.getvalue(), file_name=filename, file_size=len(stream.getvalue()),
            role=role, academic_year_id=academic_year.pk, triggered_by=admin_user,
        )
        for stream, filename, role in (
            (student_stream, "legacy_student_async.xlsx", UserRole.STUDENT.value),
            (teacher_stream, "legacy_teacher_async.xlsx", UserRole.TEACHER.value),
        )
    ]
    for task in queued:
        assert task.status == ImportTaskStatus.PENDING.value
        assert task.file_path and default_storage.exists(task.file_path)
        assert DurableTask.objects.get(idempotency_key=f"excel-import:{task.pk}").status == "PENDING"

    backend = Path(__file__).resolve().parents[3]
    env = os.environ.copy()
    env["DJANGO_SETTINGS_MODULE"] = "config.settings.test_mysql"
    worker_log_dir = Path(env.get("SMSP_TEST_LOG_DIR", tmp_path))
    worker_log_dir.mkdir(parents=True, exist_ok=True)
    def execute_with_two_workers(tasks, run_name):
        workers = []
        logs = []
        try:
            for suffix in ("a", "b"):
                log = (worker_log_dir / f"{run_name}_{suffix}.log").open("wb")
                logs.append(log)
                workers.append(subprocess.Popen(
                    [sys.executable, "manage.py", "run_durable_worker", "--poll-interval=0.1",
                     "--lease-seconds=30", f"--worker-id={run_name}-{suffix}",
                     "--settings=config.settings.test_mysql"],
                    cwd=backend, env=env, stdout=log, stderr=subprocess.STDOUT,
                ))
            deadline = time.monotonic() + 90
            terminal = {
                ImportTaskStatus.SUCCESS.value, ImportTaskStatus.PARTIAL.value,
                ImportTaskStatus.FAILED.value, ImportTaskStatus.CANCELLED.value,
            }
            while time.monotonic() < deadline:
                for task in tasks:
                    task.refresh_from_db()
                if all(task.status in terminal for task in tasks):
                    break
                if any(worker.poll() is not None for worker in workers):
                    pytest.fail(f"Isolated Workers exited early; logs={run_name}_*.log")
                time.sleep(0.2)
            for task in tasks:
                task.refresh_from_db()
                assert task.status in terminal, f"task={task.pk} status={task.status} {task.error_message}"
        finally:
            for worker in workers:
                if worker.poll() is None:
                    worker.terminate()
                    try:
                        worker.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        worker.kill()
                        worker.wait(timeout=5)
            for log in logs:
                log.close()

    execute_with_two_workers(queued, "legacy-template-first-import")
    for task in queued:
        assert task.status == ImportTaskStatus.SUCCESS.value, task.error_message
        assert (task.success_count, task.failed_count) == (1, 0)

    student_user = User.objects.get(username="20990011")
    teacher_user = User.objects.get(username="T20990011")
    assert student_user.check_password("LegacyStudent!2099")
    assert teacher_user.check_password("LegacyTeacher!2099")
    teacher_profile = TeacherProfile.objects.get(user=teacher_user)
    assert teacher_profile.research_area == "人工智能研究"
    assert set(teacher_profile.majors.values_list("name", flat=True)) == {
        "软件技术", "人工智能技术应用", "数字媒体技术",
    }
    assert all(DurableTask.objects.get(idempotency_key=f"excel-import:{task.pk}").attempts.count() == 1
               for task in queued)

    # Simulate valuable existing data that differs from this old workbook and
    # prove that a second upload remains non-destructive and create-only.
    student_user.set_password("Protected!Student")
    student_user.save(update_fields=["password"])
    student_profile = StudentProfile.objects.get(user=student_user)
    student_profile.class_name = "保留班级"
    student_profile.phone = "13900000000"
    student_profile.email = "preserved@student.example.test"
    student_profile.save(update_fields=["class_name", "phone", "email"])
    teacher_user.set_password("Protected!Teacher")
    teacher_user.save(update_fields=["password"])
    preserved_major, _ = Major.objects.get_or_create(
        name="动漫制作技术", defaults={"normalized_name": TeacherProfileService.normalize_major("动漫制作技术")},
    )
    teacher_profile.majors.add(preserved_major, through_defaults={"source": "admin"})
    teacher_profile.title = "副教授"
    teacher_profile.graduation_direction = "保留的指导课题"
    teacher_profile.profile = "保留联系方式"
    teacher_profile.phone = "13700000000"
    teacher_profile.email = "preserved@teacher.example.test"
    teacher_profile.save(update_fields=["title", "graduation_direction", "profile", "phone", "email"])

    duplicate_queued = [
        ExcelImportService.queue_upload(
            file_content=stream.getvalue(), file_name=filename.replace(".xlsx", "_repeat.xlsx"), file_size=len(stream.getvalue()),
            role=role, academic_year_id=academic_year.pk, triggered_by=admin_user,
        )
        for stream, filename, role in (
            (student_stream, "legacy_student_async.xlsx", UserRole.STUDENT.value),
            (teacher_stream, "legacy_teacher_async.xlsx", UserRole.TEACHER.value),
        )
    ]
    execute_with_two_workers(duplicate_queued, "legacy-template-repeat")
    for task in duplicate_queued:
        assert task.status == ImportTaskStatus.SUCCESS.value
        assert (task.success_count, task.failed_count) == (1, 0)
        assert DurableTask.objects.get(idempotency_key=f"excel-import:{task.pk}").attempts.count() == 1
    student_user.refresh_from_db()
    teacher_user.refresh_from_db()
    student_profile.refresh_from_db()
    teacher_profile.refresh_from_db()
    assert student_user.check_password("Protected!Student")
    assert teacher_user.check_password("Protected!Teacher")
    assert (student_profile.class_name, student_profile.phone, student_profile.email) == (
        "软件2501", "13900000000", "preserved@student.example.test",
    )
    assert (teacher_profile.title, teacher_profile.graduation_direction) == ("讲师", "指导课题示例")
    assert (teacher_profile.profile, teacher_profile.phone, teacher_profile.email) == (
        "保留联系方式", "13700000000", "preserved@teacher.example.test",
    )
    assert set(teacher_profile.majors.values_list("name", flat=True)) == {
        "软件技术", "人工智能技术应用", "数字媒体技术",
    }
    for task in duplicate_queued:
        logged = " ".join(ImportLog.objects.filter(task=task).values_list("row_data", flat=True))
        assert "LegacyStudent!2099" not in logged
        assert "LegacyTeacher!2099" not in logged


@pytest.mark.django_db(transaction=True)
def test_combined_upload_is_persisted_and_imported_by_independent_mysql_worker(
    academic_year, admin_user, tmp_path,
):
    """Exercise the combined workbook through MySQL task storage and a real worker process."""
    import os
    import subprocess
    import sys
    import time
    from pathlib import Path

    from django.core.files.storage import default_storage
    from django.db import connection

    from apps.durable_tasks.models import DurableTask
    from apps.imports.excel.constants import COMBINED_SHEET_COLUMNS
    from apps.imports.models import ImportTask
    from apps.students.models import StudentProfile
    from apps.teachers.models import Major, TeacherProfile, TeacherQuota

    if connection.vendor != "mysql":
        pytest.skip("Requires a dedicated isolated MySQL server configured with test_mysql settings")

    workbook = load_workbook(BytesIO(ExcelTemplateGenerator.generate(
        ImportTaskRole.COMBINED.value, mode="combined",
    )))
    student = {
        "username": "20991234", "password": "", "name": "异步合成学生",
        "student_number": "20991234", "major": "异步合成专业", "class_name": "异步合成班",
        "department": "合成系", "phone": "13800000001", "email": "student@example.test",
    }
    teacher = {
        "username": "T20991234", "password": "Synthetic!2099", "name": "异步合成导师",
        "teacher_number": "T20991234", "college": "合成学院", "title": "讲师",
        "research_area": "旧版研究方向", "responsible_majors": "异步合成专业，第二合成专业",
        "graduation_direction": "指导课题样例", "thesis_topic": "研究课题样例",
        "max_quota": "5", "student_requirement": "合成要求", "profile": "合成联系方式",
        "phone": "13900000001", "email": "teacher@example.test",
    }
    for sheet_name, values in (("学生", student), ("教师", teacher)):
        sheet = workbook[sheet_name]
        for column, (field, *_rest) in enumerate(COMBINED_SHEET_COLUMNS[sheet_name], start=1):
            sheet.cell(row=4, column=column, value=values.get(field, ""))
    stream = BytesIO()
    workbook.save(stream)
    content = stream.getvalue()

    major_names = ("异步合成专业", "第二合成专业")
    for name in major_names:
        Major.objects.get_or_create(name=name, defaults={"normalized_name": TeacherProfileService.normalize_major(name)})

    task = ExcelImportService.queue_upload(
        file_content=content, file_name="combined_async_synthetic.xlsx", file_size=len(content),
        role=ImportTaskRole.COMBINED.value, academic_year_id=academic_year.pk,
        triggered_by=admin_user,
    )
    task_id = task.pk
    assert task.status == ImportTaskStatus.PENDING.value
    assert task.file_path and default_storage.exists(task.file_path)
    durable = DurableTask.objects.get(idempotency_key=f"excel-import:{task_id}")
    assert durable.status == "PENDING"

    backend = Path(__file__).resolve().parents[3]
    env = os.environ.copy()
    env["DJANGO_SETTINGS_MODULE"] = "config.settings.test_mysql"
    worker = subprocess.Popen(
        [sys.executable, "manage.py", "run_durable_worker", "--poll-interval=0.1",
         "--lease-seconds=30", "--worker-id=combined-excel-isolated-worker",
         "--settings=config.settings.test_mysql"],
        cwd=backend, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 60
        final_statuses = {
            ImportTaskStatus.SUCCESS.value, ImportTaskStatus.PARTIAL.value,
            ImportTaskStatus.FAILED.value, ImportTaskStatus.CANCELLED.value,
        }
        while time.monotonic() < deadline:
            task.refresh_from_db()
            if task.status in final_statuses:
                break
            if worker.poll() is not None:
                pytest.fail(f"Isolated Worker exited early with code {worker.returncode}")
            time.sleep(0.2)
        task.refresh_from_db()
        assert task.status == ImportTaskStatus.SUCCESS.value, task.error_message
    finally:
        if worker.poll() is None:
            worker.terminate()
            try:
                worker.wait(timeout=15)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)

    assert task.total_rows == 2
    assert (task.success_count, task.failed_count) == (2, 0)
    assert ImportLog.objects.filter(task=task, status=ImportRowStatus.SUCCESS.value).count() == 2
    durable.refresh_from_db()
    assert durable.status == "SUCCESS"
    assert durable.attempts.count() == 1
    assert User.objects.get(username="20991234").check_password("Mentor@20991234")
    imported_teacher = User.objects.get(username="T20991234")
    assert imported_teacher.check_password("Synthetic!2099")
    assert imported_teacher.password != "Synthetic!2099"
    student_profile = StudentProfile.objects.get(user__username="20991234")
    assert (student_profile.department, student_profile.phone, student_profile.email) == (
        "合成系", "13800000001", "student@example.test",
    )
    teacher_profile = TeacherProfile.objects.get(user=imported_teacher)
    assert set(teacher_profile.majors.values_list("name", flat=True)) == set(major_names)
    assert (teacher_profile.graduation_direction, teacher_profile.thesis_topic,
            teacher_profile.student_requirement, teacher_profile.profile,
            teacher_profile.phone, teacher_profile.email) == (
        "指导课题样例", "研究课题样例", "合成要求", "合成联系方式",
        "13900000001", "teacher@example.test",
    )
    assert TeacherQuota.objects.get(academic_year=academic_year, teacher=teacher_profile).max_quota == 5
    serialized_logs = " ".join(ImportLog.objects.filter(task=task).values_list("row_data", flat=True))
    for sensitive_value in ("Synthetic!2099", "Mentor@20991234", "teacher@example.test",
                            "student@example.test", "13900000001", "13800000001"):
        assert sensitive_value not in serialized_logs
    assert default_storage.exists(task.file_path)
    # Delete only the exact synthetic workbook created by this test.
    default_storage.delete(task.file_path)


# ===== ExcelImporter 测试 =====


@pytest.mark.django_db
class TestExcelImporter:
    """导入器测试"""

    def test_import_student_rows(self, academic_year, admin_user):
        """导入学生行"""
        task = ImportTask.objects.create(
            academic_year=academic_year,
            role=UserRole.STUDENT.value,
            status=ImportTaskStatus.PROCESSING.value,
            file_name="test.xlsx",
            file_size=1024,
            started_at=__import__("django").utils.timezone.now(),
            triggered_by=admin_user,
        )

        rows = [
            {
                "username": "20240001",
                "password": "ImportPass123!",
                "name": "张三",
                "student_number": "20240001",
                "major": "软件技术",
                "class_name": "计科2401",
                "_row_number": 1,
            },
            {
                "username": "20240002",
                "password": "ImportPass123!",
                "name": "李四",
                "student_number": "20240002",
                "major": "大数据技术",
                "class_name": "软件2401",
                "_row_number": 2,
            },
        ]

        importer = ExcelImporter()
        result = importer.import_rows(task, rows, UserRole.STUDENT.value)

        assert result.success_count == 2
        assert result.failed_count == 0

        # 验证 user 和 profile 创建
        assert User.objects.filter(username="20240001").exists()
        imported_user = User.objects.get(username="20240001")
        assert imported_user.check_password("ImportPass123!")
        assert StudentProfile.objects.filter(student_number="20240001").exists()

        # 验证 import_log
        assert ImportLog.objects.filter(task=task).count() == 2
        assert ImportLog.objects.filter(
            task=task, status=ImportRowStatus.SUCCESS.value
        ).count() == 2
        assert "ImportPass123!" not in " ".join(
            ImportLog.objects.filter(task=task).values_list("row_data", flat=True)
        )

    def test_import_existing_username_updates_only_changed_non_empty_profile_fields(self, academic_year, admin_user):
        """Existing accounts update changed profile fields without touching password or blank fields."""
        user = User.objects.create_user(
            username="20240001",
            password="TestPass123!",
            role=UserRole.STUDENT.value,
        )
        profile = StudentProfile.objects.create(
            user=user, student_number="20240001", name="旧姓名", major="旧专业",
            class_name="旧班级", phone="13900000000", department="旧院系",
        )

        task = ImportTask.objects.create(
            academic_year=academic_year,
            role=UserRole.STUDENT.value,
            status=ImportTaskStatus.PROCESSING.value,
            file_name="test.xlsx",
            file_size=1024,
            started_at=__import__("django").utils.timezone.now(),
            triggered_by=admin_user,
        )

        rows = [
            {
            "username": "20240001",  # 已存在：更新非空且变化的资料
                "password": "ImportPass123!",
                "name": "张三",
                "student_number": "20240001",
                "major": "软件技术",
                "class_name": "计科2401",
                "_row_number": 1,
            },
            {
                "username": "20240002",  # 新用户
                "password": "ImportPass123!",
                "name": "李四",
                "student_number": "20240002",
                "major": "大数据技术",
                "class_name": "软件2401",
                "_row_number": 2,
            },
        ]

        importer = ExcelImporter()
        result = importer.import_rows(task, rows, UserRole.STUDENT.value)

        # Existing and new rows both succeed; existing password and blank data remain untouched.
        assert result.success_count == 2
        assert result.failed_count == 0
        user.refresh_from_db()
        profile.refresh_from_db()
        assert user.check_password("TestPass123!")
        assert (profile.name, profile.major, profile.class_name) == ("张三", "软件技术", "计科2401")
        assert (profile.phone, profile.department) == ("13900000000", "旧院系")
        assert User.objects.filter(username="20240002").exists()
        updated_log = ImportLog.objects.get(task=task, row_number=1)
        assert updated_log.status == ImportRowStatus.SUCCESS.value
        assert "密码和账号状态未修改" in updated_log.error_reason

    def test_import_invalid_row_does_not_block_batch(self, academic_year, admin_user):
        """单行失败不阻塞整批"""
        task = ImportTask.objects.create(
            academic_year=academic_year,
            role=UserRole.STUDENT.value,
            status=ImportTaskStatus.PROCESSING.value,
            file_name="test.xlsx",
            file_size=1024,
            started_at=__import__("django").utils.timezone.now(),
            triggered_by=admin_user,
        )

        rows = [
            {
                "username": "20240001",
                "password": "ImportPass123!",
                "name": "张三",
                "student_number": "20240001",
                "major": "软件技术",
                "class_name": "计科2401",
                "_row_number": 1,
            },
            {
                "username": "abc",  # 学号格式错误
                "password": "ImportPass123!",
                "name": "李四",
                "student_number": "abc",
                "major": "软件技术",
                "class_name": "软件2401",
                "_row_number": 2,
            },
            {
                "username": "20240003",
                "password": "ImportPass123!",
                "name": "王五",
                "student_number": "20240003",
                "major": "数学",
                "class_name": "数学2401",
                "_row_number": 3,
            },
        ]

        importer = ExcelImporter()
        result = importer.import_rows(task, rows, UserRole.STUDENT.value)

        assert result.success_count == 1
        assert result.failed_count == 2
        assert ImportLog.objects.filter(task=task, row_number=3, status=ImportRowStatus.FAILED.value,
                                        error_reason__contains="专业未登记").exists()

    def test_import_teacher_rows(self, academic_year, admin_user):
        """导入导师行"""
        task = ImportTask.objects.create(
            academic_year=academic_year,
            role=UserRole.TEACHER.value,
            status=ImportTaskStatus.PROCESSING.value,
            file_name="test.xlsx",
            file_size=1024,
            started_at=__import__("django").utils.timezone.now(),
            triggered_by=admin_user,
        )

        rows = [
            {
                "username": "T0001",
                "password": "ImportPass123!",
                "name": "李教授",
                "teacher_number": "T0001",
                "college": "计算机学院",
                "title": "教授",
                "research_area": "AI",
                "_row_number": 1,
            },
        ]

        importer = ExcelImporter()
        result = importer.import_rows(task, rows, UserRole.TEACHER.value)

        assert result.success_count == 1
        assert TeacherProfile.objects.filter(teacher_number="T0001").exists()


# ===== ExcelImportService 测试 =====


@pytest.mark.django_db
class TestExcelImportService:
    """Excel 导入服务测试"""

    def test_upload_and_import_students(self, academic_year, admin_user):
        """完整学生导入流程"""
        rows_data = [
            {
                "username": "20240001",
                "name": "张三",
                "student_number": "20240001",
                "major": "软件技术",
                "class_name": "计科2401",
            },
            {
                "username": "20240002",
                "name": "李四",
                "student_number": "20240002",
                "major": "软件技术",
                "class_name": "软件2401",
            },
        ]
        content = make_student_excel(rows_data)

        task = ExcelImportService.upload_and_import(
            file_content=content,
            file_name="students.xlsx",
            file_size=len(content),
            role=UserRole.STUDENT.value,
            academic_year_id=academic_year.id,
            triggered_by=admin_user,
        )

        assert task.status == ImportTaskStatus.SUCCESS.value
        assert task.total_rows == 2
        assert task.success_count == 2
        assert task.failed_count == 0
        assert task.finished_at is not None

    def test_upload_and_import_with_failures(self, academic_year, admin_user):
        """导入含失败行"""
        rows_data = [
            {
                "username": "20240001",
                "name": "张三",
                "student_number": "20240001",
                "major": "计算机网络技术",
                "class_name": "计科2401",
            },
            {
                "username": "abc",  # 格式错误
                "name": "李四",
                "student_number": "abc",
                "major": "软件技术",
                "class_name": "软件2401",
            },
        ]
        content = make_student_excel(rows_data)

        task = ExcelImportService.upload_and_import(
            file_content=content,
            file_name="students.xlsx",
            file_size=len(content),
            role=UserRole.STUDENT.value,
            academic_year_id=academic_year.id,
            triggered_by=admin_user,
        )

        assert task.status == ImportTaskStatus.PARTIAL.value
        assert task.success_count == 1
        assert task.failed_count == 1

    def test_generate_template(self):
        """生成模板"""
        content = ExcelImportService.generate_template(UserRole.STUDENT.value)
        assert len(content) > 0

    def test_generate_error_report(self, academic_year, admin_user):
        """生成错误报告"""
        rows_data = [
            {
                "username": "abc",
                "name": "李四",
                "student_number": "abc",
                "major": "软件",
                "class_name": "软件2401",
            },
        ]
        content = make_student_excel(rows_data)

        task = ExcelImportService.upload_and_import(
            file_content=content,
            file_name="students.xlsx",
            file_size=len(content),
            role=UserRole.STUDENT.value,
            academic_year_id=academic_year.id,
            triggered_by=admin_user,
        )

        report = ExcelImportService.generate_error_report(task.id)
        assert len(report) > 0

        # 验证错误报告内容
        wb = load_workbook(BytesIO(report))
        ws = wb.active
        assert ws.cell(row=1, column=1).value == "行号"
        assert ws.cell(row=1, column=3).value == "失败原因"


# ===== API 端点测试 =====


@pytest.mark.django_db
class TestImportAPI:
    """导入 API 端点测试"""

    @pytest.mark.parametrize("api_prefix", ["/api/v1", "/api/v2"])
    def test_upload_excel_api(self, authenticated_client, academic_year, api_prefix, tmp_path, settings):
        """上传 Excel API"""
        rows_data = [
            {
                "username": "20240001",
                "name": "张三",
                "student_number": "20240001",
                "major": "计算机网络技术",
                "class_name": "计科2401",
            },
        ]
        content = make_student_excel(rows_data)

        from django.core.files.uploadedfile import SimpleUploadedFile

        upload = SimpleUploadedFile(
            "students.xlsx",
            content,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        settings.MEDIA_ROOT = tmp_path

        response = authenticated_client.post(
            f"{api_prefix}/imports/upload/",
            {
                "file": upload,
                "role": UserRole.STUDENT.value,
                "academic_year": academic_year.id,
            },
            format="multipart",
        )

        assert response.status_code == 201
        assert response.data["code"] == 0
        assert response.data["data"]["success_count"] == 0
        assert response.data["data"]["status"] == ImportTaskStatus.PENDING.value
        from apps.durable_tasks.runner import run_once
        assert run_once("test-import-worker") is True
        task = ImportTask.objects.get(pk=response.data["data"]["id"])
        assert task.success_count == 1
        assert task.status == ImportTaskStatus.SUCCESS.value

    @pytest.mark.parametrize("api_prefix", ["/api/v1", "/api/v2"])
    def test_upload_rejects_missing_header_without_creating_user(
        self, authenticated_client, academic_year, api_prefix, tmp_path, settings
    ):
        """两版 API 都应拒绝缺表头文件，且不能创建账号。"""
        rows_data = [{
            "username": "20240999",
            "name": "隔离导入学生",
            "student_number": "20240999",
            "major": "测试专业",
            "class_name": "测试班级",
        }]
        content = make_student_excel(rows_data)
        workbook = load_workbook(BytesIO(content))
        workbook.active["A1"] = None
        buffer = BytesIO()
        workbook.save(buffer)

        from django.core.files.uploadedfile import SimpleUploadedFile

        upload = SimpleUploadedFile(
            "invalid-students.xlsx",
            buffer.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        settings.MEDIA_ROOT = tmp_path
        response = authenticated_client.post(
            f"{api_prefix}/imports/upload/",
            {
                "file": upload,
                "role": UserRole.STUDENT.value,
                "academic_year": academic_year.id,
            },
            format="multipart",
        )

        assert response.status_code == 201
        from apps.durable_tasks.runner import run_once
        assert run_once("test-invalid-import-worker") is True
        task = ImportTask.objects.get(pk=response.data["data"]["id"])
        assert task.status == ImportTaskStatus.FAILED.value
        assert "表头" in task.error_message
        assert not User.objects.filter(username="20240999").exists()

    @pytest.mark.parametrize("api_prefix", ["/api/v1", "/api/v2"])
    @pytest.mark.parametrize("role,filename,expected_headers", [
        (UserRole.STUDENT.value, "学生导入模板", ["用户名(学号)*", "初始密码", "姓名*", "学号*", "专业*", "班级*", "院系", "手机号", "邮箱"]),
        (UserRole.TEACHER.value, "导师导入模板", ["用户名(工号)*", "初始密码", "姓名*", "工号*", "院系*", "职称", "研究方向", "负责专业", "指导课题", "研究课题", "招生名额", "招生要求", "联系方式/个人简介", "手机号", "邮箱"]),
        (UserRole.ADMIN.value, "管理员导入模板", ["用户名*", "初始密码", "姓名*"]),
    ])
    def test_download_template_api(self, authenticated_client, api_prefix, role, filename, expected_headers):
        """Each role's actual download is a complete single-sheet workbook."""
        response = authenticated_client.get(
            f"{api_prefix}/imports/template/",
            {"role": role},
        )

        assert response.status_code == 200
        # RFC 5987 编码的 Content-Disposition
        from urllib.parse import quote
        assert "attachment" in response["Content-Disposition"]
        assert quote(filename) in response["Content-Disposition"]
        workbook = load_workbook(BytesIO(response.content), read_only=True)
        assert workbook.sheetnames == ["导入模板"]
        headers = [cell.value for cell in next(workbook.active.iter_rows(min_row=1, max_row=1))]
        assert headers == expected_headers

        fields_response = authenticated_client.get(
            f"{api_prefix}/imports/template-fields/",
            {"role": role},
        )
        assert fields_response.status_code == 200
        assert [field["header"] for field in fields_response.data["data"]] == headers
        assert all(field["field"] and field["description"] for field in fields_response.data["data"])

    @pytest.mark.parametrize("api_prefix", ["/api/v1", "/api/v2"])
    @pytest.mark.parametrize("mode,role", [
        ("extended", UserRole.TEACHER.value),
        ("combined", 4),
        ("teacher_profile_update", UserRole.TEACHER.value),
    ])
    def test_non_original_template_downloads_are_disabled(self, authenticated_client, api_prefix, mode, role):
        response = authenticated_client.get(
            f"{api_prefix}/imports/template/",
            {"role": role, "mode": mode},
        )
        assert response.status_code == 400

    def test_download_error_report_api(self, authenticated_client, academic_year, admin_user):
        """下载错误报告 API"""
        rows_data = [
            {
                "username": "abc",
                "name": "李四",
                "student_number": "abc",
                "major": "软件",
                "class_name": "软件2401",
            },
        ]
        content = make_student_excel(rows_data)

        task = ExcelImportService.upload_and_import(
            file_content=content,
            file_name="students.xlsx",
            file_size=len(content),
            role=UserRole.STUDENT.value,
            academic_year_id=academic_year.id,
            triggered_by=admin_user,
        )

        response = authenticated_client.get(
            f"/api/v1/imports/tasks/{task.id}/error-report/"
        )

        assert response.status_code == 200
        assert "attachment" in response["Content-Disposition"]

    def test_list_tasks_api(self, authenticated_client, academic_year, admin_user):
        """查询任务列表 API"""
        ImportTask.objects.create(
            academic_year=academic_year,
            role=UserRole.STUDENT.value,
            status=ImportTaskStatus.SUCCESS.value,
            file_name="test.xlsx",
            file_size=1024,
            total_rows=1,
            success_count=1,
            triggered_by=admin_user,
        )

        response = authenticated_client.get("/api/v1/imports/tasks/")

        assert response.status_code == 200
        assert response.data["code"] == 0
        assert len(response.data["data"]["list"]) >= 1

    def test_student_cannot_access_imports(self, student_client):
        """学生不能访问导入"""
        response = student_client.get("/api/v1/imports/tasks/")
        assert response.status_code == 403
