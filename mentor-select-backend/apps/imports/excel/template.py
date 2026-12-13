"""Excel 模板生成器

依据各角色列定义生成带表头和示例数据的 Excel 模板，
供管理员下载后填写并上传导入。

特性：
- 表头加粗、背景色填充
- 必填列表头标注星号
- 第二行为示例数据
- 第三行为字段说明
- 冻结首行
"""
from __future__ import annotations

from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from apps.imports.excel.constants import (
    COMBINED_IMPORT_ROLE,
    COMBINED_SHEET_COLUMNS,
    ORIGINAL_COLUMNS_BY_ROLE,
    TEACHER_PROFILE_UPDATE_COLUMNS,
    get_columns,
)


class ExcelTemplateGenerator:
    """Excel 模板生成器"""

    # 样式常量
    HEADER_FONT = Font(name="微软雅黑", size=11, bold=True, color="FFFFFF")
    HEADER_FILL = PatternFill(
        start_color="4472C4", end_color="4472C4", fill_type="solid"
    )
    NOTE_FONT = Font(name="微软雅黑", size=10, italic=True, color="808080")
    EXAMPLE_FONT = Font(name="微软雅黑", size=10, color="000000")
    CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
    LEFT = Alignment(horizontal="left", vertical="center", wrap_text=True)

    @classmethod
    def generate(cls, role: int, mode: str | None = None) -> bytes:
        """生成 Excel 模板文件

        Args:
            role: UserRole 枚举值

        Returns:
            Excel 文件二进制内容
        """
        from apps.common.enums import UserRole
        if role == COMBINED_IMPORT_ROLE or mode == "combined":
            if role != COMBINED_IMPORT_ROLE:
                raise ValueError("综合模板角色无效")
            return cls._generate_combined()
        if mode == "teacher_profile_update":
            if role != UserRole.TEACHER.value:
                raise ValueError("导师资料模板仅支持教师角色")
            columns = TEACHER_PROFILE_UPDATE_COLUMNS
            profile_update = True
        elif mode == "extended":
            if role not in (UserRole.STUDENT.value, UserRole.TEACHER.value):
                raise ValueError("扩展模板仅支持学生或教师")
            columns = get_columns(role)
            profile_update = False
        else:
            columns = ORIGINAL_COLUMNS_BY_ROLE[role]
            profile_update = False
        wb = Workbook()
        ws = wb.active
        ws.title = "导入模板"

        if profile_update:
            ws.cell(row=1, column=1, value="导师资料更新表（按工号匹配；空字段保留现有内容）")
            ws.cell(row=1, column=1).font = Font(name="微软雅黑", size=12, bold=True)
            ws.cell(row=2, column=1, value="序号")
            for idx, (field, header, required, max_length, note) in enumerate(columns, start=1):
                cell = ws.cell(row=2, column=idx, value=f"{header}*" if required else header)
                cell.font = cls.HEADER_FONT
                cell.fill = cls.HEADER_FILL
                cell.alignment = cls.CENTER
            for idx, (field, header, required, max_length, note) in enumerate(columns, start=1):
                cell = ws.cell(row=3, column=idx, value=note)
                cell.font = cls.NOTE_FONT
                cell.alignment = cls.LEFT
            for idx, (field, header, required, max_length, note) in enumerate(columns, start=1):
                max_len = max(len(header), len(note or ""))
                ws.column_dimensions[get_column_letter(idx)].width = min(max(max_len * 2, 12), 40)
            ws.freeze_panes = "A3"
            buffer = BytesIO()
            wb.save(buffer)
            buffer.seek(0)
            return buffer.getvalue()

        # 第 1 行：表头
        for idx, (field, header, required, max_length, note) in enumerate(
            columns, start=1
        ):
            cell = ws.cell(
                row=1, column=idx, value=f"{header}*" if required else header
            )
            cell.font = cls.HEADER_FONT
            cell.fill = cls.HEADER_FILL
            cell.alignment = cls.CENTER

        # 第 2 行：示例数据
        examples = cls._get_examples(role)
        for idx, (field, header, required, max_length, note) in enumerate(
            columns, start=1
        ):
            cell = ws.cell(row=2, column=idx, value=examples.get(field, ""))
            cell.font = cls.EXAMPLE_FONT
            cell.alignment = cls.LEFT

        # 第 3 行：字段说明
        for idx, (field, header, required, max_length, note) in enumerate(
            columns, start=1
        ):
            cell = ws.cell(row=3, column=idx, value=note)
            cell.font = cls.NOTE_FONT
            cell.alignment = cls.LEFT

        # 列宽自适应（基于表头和说明长度）
        for idx, (field, header, required, max_length, note) in enumerate(
            columns, start=1
        ):
            max_len = max(len(header), len(note or ""))
            width = min(max(max_len * 2, 12), 40)
            ws.column_dimensions[get_column_letter(idx)].width = width

        # 冻结首行
        ws.freeze_panes = "A2"

        # 输出为二进制
        buffer = BytesIO()
        wb.save(buffer)
        buffer.seek(0)
        return buffer.getvalue()

    @classmethod
    def _generate_combined(cls) -> bytes:
        """Create one workbook with complete student and teacher worksheets."""
        wb = Workbook()
        first = wb.active
        first.title = "学生"
        sheets = [(first, "学生", COMBINED_SHEET_COLUMNS["学生"]),
                  (wb.create_sheet("教师"), "教师", COMBINED_SHEET_COLUMNS["教师"])]
        examples = {
            "学生": {"username": "20240001", "password": "", "name": "张三",
                     "student_number": "20240001", "major": "软件技术", "class_name": "软件2401",
                     "department": "计算机系", "phone": "", "email": ""},
            "教师": {"username": "T0001", "password": "", "name": "李老师",
                     "teacher_number": "T0001", "college": "计算机学院", "title": "讲师",
                     "research_area": "人工智能", "responsible_majors": "软件技术，人工智能技术应用",
                     "graduation_direction": "智能应用开发", "thesis_topic": "应用系统设计",
                     "max_quota": "5", "student_requirement": "具备编程基础", "profile": "",
                     "phone": "", "email": ""},
        }
        for ws, sheet_name, columns in sheets:
            ws.freeze_panes = "A2"
            for index, (field, header, required, max_length, note) in enumerate(columns, start=1):
                cell = ws.cell(row=1, column=index, value=f"{header}*" if required else header)
                cell.font, cell.fill, cell.alignment = cls.HEADER_FONT, cls.HEADER_FILL, cls.CENTER
                sample = ws.cell(row=2, column=index, value=examples[sheet_name].get(field, ""))
                sample.font, sample.alignment = cls.EXAMPLE_FONT, cls.LEFT
                note_cell = ws.cell(row=3, column=index, value=note)
                note_cell.font, note_cell.alignment = cls.NOTE_FONT, cls.LEFT
                width = min(max(max(len(header), len(note or "")) * 2, 12), 40)
                ws.column_dimensions[get_column_letter(index)].width = width
        buffer = BytesIO()
        wb.save(buffer)
        return buffer.getvalue()

    @classmethod
    def _get_examples(cls, role: int) -> dict:
        """获取各角色的示例数据"""
        from apps.common.enums import UserRole

        if role == UserRole.STUDENT.value:
            return {
                "username": "20240001",
                "password": "",
                "name": "张三",
                "student_number": "20240001",
                "major": "大数据技术",
                "class_name": "计科2401",
            }
        if role == UserRole.TEACHER.value:
            return {
                "username": "T0001",
                "password": "",
                "name": "李教授",
                "teacher_number": "T0001",
                "college": "计算机学院",
                "title": "教授",
                "research_area": "人工智能研究",
                "responsible_majors": "人工智能技术应用",
                "graduation_direction": "人工智能应用开发",
                "thesis_topic": "智能应用系统设计",
                "max_quota": "5",
                "student_requirement": "具备编程基础",
            }
        if role == UserRole.ADMIN.value:
            return {
                "username": "admin001",
                "password": "",
                "name": "王管理员",
            }
        return {}
