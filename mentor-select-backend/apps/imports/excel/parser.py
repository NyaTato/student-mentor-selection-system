"""Excel 文件解析器

将上传的 Excel 文件解析为行数据列表。

特性：
- 支持 .xlsx 格式
- 自动跳过表头行和说明行（前 3 行）
- 跳过空行
- 按列定义映射字段
- 支持文件大小和行数限制校验
"""
from __future__ import annotations

from io import BytesIO
from typing import Any

from openpyxl import load_workbook

from apps.common.error_codes import ErrorCode
from apps.common.enums import UserRole
from apps.common.exceptions import BusinessException
from apps.imports.excel.constants import (
    COMBINED_IMPORT_ROLE,
    COMBINED_SHEET_COLUMNS,
    LEGACY_STUDENT_COLUMNS,
    LEGACY_TEACHER_COLUMNS,
    MAX_FILE_SIZE,
    MAX_ROW_COUNT,
    TEACHER_PROFILE_UPDATE_COLUMNS,
    TEACHER_PROFILE_UPDATE_HEADERS,
    get_columns,
    get_headers,
)


class ExcelParser:
    """Excel 文件解析器"""

    # 数据起始行（跳过表头 + 示例 + 说明）
    DATA_START_ROW = 4

    @staticmethod
    def _normalize_teacher_roster_headers(row):
        values = [str(value).strip().rstrip("*") for value in row if value is not None]
        # Existing school workbooks used “个人简介”; its data is the same
        # contact field and remains readable without rewriting source files.
        if values and values[-1] == "个人简介":
            values[-1] = "联系方式"
        return values

    @staticmethod
    def _normalize_headers(row, role):
        headers = [str(value).strip().rstrip("*") for value in row if value is not None]
        aliases = {
            "密码": "初始密码", "登录账号": "用户名(学号)" if role == UserRole.STUDENT.value else "用户名(工号)",
        }
        if role == UserRole.STUDENT.value:
            aliases.update({"用户名": "用户名(学号)", "手机": "手机号", "院系名称": "院系"})
        elif role == UserRole.TEACHER.value:
            aliases.update({"用户名": "用户名(工号)", "学院": "院系", "面向专业": "负责专业",
                            "个人简介": "联系方式/个人简介", "联系方式": "联系方式/个人简介",
                            "个人简介/联系方式": "联系方式/个人简介"})
        return [aliases.get(header, header) for header in headers]

    @classmethod
    def _parse_combined(cls, file_content: bytes) -> list[dict[str, Any]]:
        try:
            wb = load_workbook(BytesIO(file_content), read_only=True, data_only=True)
        except Exception as exc:
            raise BusinessException("Excel 文件解析失败", code=ErrorCode.IMPORT_FILE_INVALID) from exc
        required_sheets = set(COMBINED_SHEET_COLUMNS)
        if not required_sheets.issubset(set(wb.sheetnames)):
            wb.close()
            raise BusinessException("综合模板必须同时包含“学生”和“教师”工作表", code=ErrorCode.IMPORT_FILE_INVALID)

        rows: list[dict[str, Any]] = []
        for sheet_name, role, schemas in (
            ("学生", UserRole.STUDENT.value, (COMBINED_SHEET_COLUMNS["学生"], LEGACY_STUDENT_COLUMNS)),
            ("教师", UserRole.TEACHER.value, (COMBINED_SHEET_COLUMNS["教师"], LEGACY_TEACHER_COLUMNS)),
        ):
            ws = wb[sheet_name]
            raw_header = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
            actual = cls._normalize_headers(raw_header, role)
            columns = next((schema for schema in schemas
                            if actual == cls._normalize_headers([item[1] for item in schema], role)), None)
            if columns is None:
                wb.close()
                raise BusinessException(f"{sheet_name}工作表表头不匹配，请使用综合模板", code=ErrorCode.IMPORT_FILE_INVALID)
            for source_row, row in enumerate(ws.iter_rows(min_row=4, values_only=True), start=4):
                if all(value is None or str(value).strip() == "" for value in row):
                    continue
                data = {}
                for index, (field, *_rest) in enumerate(columns):
                    value = row[index] if index < len(row) else None
                    data[field] = str(value).strip() if value is not None else None
                if role == UserRole.TEACHER.value and len(columns) == len(LEGACY_TEACHER_COLUMNS):
                    # In the original template this column was called “研究方向”.
                    # The school's approved current meaning is “负责专业”; do
                    # not store these values as research topics.
                    data["responsible_majors"] = data.get("research_area")
                    data["research_area"] = None
                if not data.get("username"):
                    data["username"] = data.get("student_number") or data.get("teacher_number")
                data["_role"] = role
                data["_source_sheet"] = sheet_name
                data["_source_row"] = source_row
                data["_legacy_schema"] = len(columns) == 6 if role == UserRole.STUDENT.value else len(columns) == 7
                data["_full_schema"] = role == UserRole.TEACHER.value and len(columns) == len(COMBINED_SHEET_COLUMNS["教师"])
                data["_row_number"] = len(rows) + 1
                rows.append(data)
                if len(rows) > MAX_ROW_COUNT:
                    wb.close()
                    raise BusinessException(f"数据行数超过限制 {MAX_ROW_COUNT}", code=ErrorCode.IMPORT_FILE_INVALID)
        wb.close()
        return rows

    @classmethod
    def detect_teacher_profile_update(cls, file_content: bytes) -> bool:
        wb = None
        try:
            wb = load_workbook(BytesIO(file_content), read_only=True, data_only=True)
            ws = wb.active
            if ws is None:
                return False
            for row_idx in range(1, 5):
                row = next(ws.iter_rows(min_row=row_idx, max_row=row_idx, values_only=True), ())
                actual = cls._normalize_teacher_roster_headers(row)
                if actual == TEACHER_PROFILE_UPDATE_HEADERS:
                    return True
            return False
        except Exception:
            return False
        finally:
            if wb is not None:
                wb.close()

    @classmethod
    def parse(cls, file_content: bytes, role: int) -> list[dict[str, Any]]:
        """解析 Excel 文件内容

        Args:
            file_content: Excel 文件二进制内容
            role: UserRole 枚举值

        Returns:
            行数据列表，每行为 {字段名: 值} 的字典

        Raises:
            BusinessException: 文件格式错误、大小超限、行数超限
        """
        # 1. 校验文件大小
        file_size = len(file_content)
        if file_size > MAX_FILE_SIZE:
            raise BusinessException(
                f"文件大小 {file_size / 1024 / 1024:.2f}MB 超过限制 {MAX_FILE_SIZE / 1024 / 1024:.0f}MB",
                code=ErrorCode.IMPORT_FILE_INVALID,
            )

        if role == COMBINED_IMPORT_ROLE:
            return cls._parse_combined(file_content)

        # 2. 加载工作簿
        try:
            wb = load_workbook(BytesIO(file_content), read_only=True, data_only=True)
        except Exception as exc:
            raise BusinessException(
                f"Excel 文件解析失败: {exc}",
                code=ErrorCode.IMPORT_FILE_INVALID,
            ) from exc

        ws = wb.active
        if ws is None:
            raise BusinessException(
                "Excel 文件无有效工作表",
                code=ErrorCode.IMPORT_FILE_INVALID,
            )

        # 3. 校验表头
        teacher_profile_update = role == UserRole.TEACHER.value and cls.detect_teacher_profile_update(file_content)
        if teacher_profile_update:
            header_schemas = ((TEACHER_PROFILE_UPDATE_HEADERS, TEACHER_PROFILE_UPDATE_COLUMNS),)
        elif role == UserRole.STUDENT.value:
            header_schemas = ((cls._normalize_headers(get_headers(role), role), get_columns(role)),
                              (cls._normalize_headers([item[1] for item in LEGACY_STUDENT_COLUMNS], role), LEGACY_STUDENT_COLUMNS))
        elif role == UserRole.TEACHER.value:
            header_schemas = ((cls._normalize_headers(get_headers(role), role), get_columns(role)),
                              (cls._normalize_headers([item[1] for item in LEGACY_TEACHER_COLUMNS], role), LEGACY_TEACHER_COLUMNS))
        else:
            header_schemas = ((cls._normalize_headers(get_headers(role), role), get_columns(role)),)
        headers = None
        columns = None

        # Refuse workbooks that merely happen to have data in the expected
        # column positions. Otherwise a wrong-role or malformed template can
        # silently map unrelated columns into account/profile fields.
        header_row = 1
        actual_headers = ()
        for candidate_row in range(1, 5):
            candidate = next(ws.iter_rows(min_row=candidate_row, max_row=candidate_row, values_only=True), ())
            normalized_candidate = cls._normalize_teacher_roster_headers(candidate) if teacher_profile_update else cls._normalize_headers(candidate, role)
            matched = next((schema for schema in header_schemas if normalized_candidate == schema[0]), None)
            if matched:
                header_row, actual_headers = candidate_row, normalized_candidate
                headers, columns = matched
                break
        normalized_headers = []
        for cell in actual_headers:
            if cell is None:
                break
            normalized_headers.append(str(cell).strip().rstrip("*"))
        if headers is None or normalized_headers != headers:
            wb.close()
            raise BusinessException(
                "Excel 表头与所选角色模板不匹配",
                code=ErrorCode.IMPORT_FILE_INVALID,
            )
        field_names = [col[0] for col in columns]

        # 4. 读取数据行
        rows: list[dict[str, Any]] = []
        if teacher_profile_update:
            # School roster files can put real tutor data immediately after the
            # header (including a title row above the header). The generated
            # template may instead contain a sample row. Detect the former by
            # its sequence number and populated staff number; otherwise retain
            # the existing sample-row behavior.
            first_data_row = next(
                ws.iter_rows(min_row=header_row + 1, max_row=header_row + 1, values_only=True),
                (),
            )
            sequence = first_data_row[0] if first_data_row else None
            staff_number_index = next(
                index for index, (field, *_rest) in enumerate(columns)
                if field == "teacher_number"
            )
            staff_number = (
                first_data_row[staff_number_index]
                if staff_number_index < len(first_data_row) else None
            )
            is_real_first_row = (
                isinstance(sequence, (int, float))
                and float(sequence).is_integer()
                and staff_number is not None
                and str(staff_number).strip().isdigit()
            )
            data_start = header_row + 1 if is_real_first_row else max(cls.DATA_START_ROW, header_row + 2)
        else:
            data_start = cls.DATA_START_ROW
        for row_idx, row in enumerate(
            ws.iter_rows(min_row=data_start, values_only=True), start=data_start
        ):
            # 跳过完全空白的行
            if all(cell is None or str(cell).strip() == "" for cell in row):
                continue

            # 按列顺序映射字段
            row_data: dict[str, Any] = {}
            for col_idx, field_name in enumerate(field_names):
                value = row[col_idx] if col_idx < len(row) else None
                # 统一转为字符串并去除首尾空白
                if value is not None:
                    value = str(value).strip()
                row_data[field_name] = value
            if not row_data.get("username"):
                row_data["username"] = row_data.get("student_number") or row_data.get("teacher_number")
            row_data["_legacy_schema"] = (
                role == UserRole.STUDENT.value and len(columns) == len(LEGACY_STUDENT_COLUMNS)
                or role == UserRole.TEACHER.value and len(columns) == len(LEGACY_TEACHER_COLUMNS)
            )
            row_data["_full_schema"] = role == UserRole.TEACHER.value and len(columns) == len(get_columns(role))
            if role == UserRole.TEACHER.value and row_data["_legacy_schema"]:
                # Keep the historical seven-column file unchanged while
                # applying the current school definition of its last column.
                row_data["responsible_majors"] = row_data.get("research_area")
                row_data["research_area"] = None
            row_data["_row_number"] = row_idx - data_start + 1
            # Keep logical ImportLog row numbering stable while also retaining
            # the visible worksheet coordinates for whole-file preflight errors.
            row_data["_source_row"] = row_idx
            row_data["_source_sheet"] = ws.title
            if teacher_profile_update:
                row_data["_import_mode"] = "teacher_profile_update"
            rows.append(row_data)

        # 5. 校验行数
        if len(rows) > MAX_ROW_COUNT:
            raise BusinessException(
                f"数据行数 {len(rows)} 超过限制 {MAX_ROW_COUNT}",
                code=ErrorCode.IMPORT_FILE_INVALID,
            )

        wb.close()
        return rows

    @classmethod
    def validate_headers(cls, file_content: bytes, role: int) -> bool:
        """校验 Excel 表头是否匹配角色模板

        Args:
            file_content: Excel 文件二进制内容
            role: UserRole 枚举值

        Returns:
            True 如果表头匹配
        """
        try:
            cls.parse(file_content, role)
            return True
        except BusinessException:
            return False
