"""Excel 导入列定义

依据 PROJECT.md 2.1-2.3 用户角色字段 + DATABASE.md user/student_profile/teacher_profile/admin_profile 表。

Excel 模板列顺序固定，表头为中文。每行一个用户记录。
"""
from __future__ import annotations

from apps.common.enums import ImportTaskRole, UserRole

# 文件级限制（PROJECT.md 7.13）
MAX_FILE_SIZE = 5 * 1024 * 1024  # 5MB
MAX_ROW_COUNT = 5000

# 默认初始密码长度
DEFAULT_PASSWORD_LENGTH = 8


# 各角色 Excel 列定义（顺序即列顺序）
# (字段名, 表头, 是否必填, 最大长度, 说明)
STUDENT_COLUMNS = [
    ("username", "用户名(学号)", True, 64, "登录用户名，6-12 位数字"),
    ("password", "初始密码", False, 128, "可填写初始密码；留空按历史规则使用 Mentor@学号"),
    ("name", "姓名", True, 64, "2-64 位中英文"),
    ("student_number", "学号", True, 32, "6-12 位数字，需与用户名一致"),
    ("major", "专业", True, 128, "所属专业"),
    ("class_name", "班级", True, 64, "所属班级"),
    ("department", "院系", False, 128, "学生所属院系"),
    ("phone", "手机号", False, 20, "可选联系方式"),
    ("email", "邮箱", False, 254, "可选邮箱"),
]

TEACHER_COLUMNS = [
    ("username", "用户名(工号)", True, 64, "登录用户名，必须与工号一致"),
    ("password", "初始密码", False, 128, "可填写初始密码；留空按历史规则使用 Mentor@工号"),
    ("name", "姓名", True, 64, "2-64 位中英文"),
    ("teacher_number", "工号", True, 32, "4-10 位数字，需与用户名一致"),
    ("college", "院系", True, 128, "所属院系，不等同于负责专业"),
    ("title", "职称", False, 64, "如：教授/副教授/讲师"),
    ("research_area", "研究方向", False, 512, "研究方向，与负责专业分别保存"),
    ("responsible_majors", "负责专业", False, 512, "多个专业用逗号、顿号或分号分隔，按专业字典精确匹配"),
    ("graduation_direction", "指导课题", False, 512, "指导或毕业设计课题"),
    ("thesis_topic", "研究课题", False, 512, "研究课题，不映射为负责专业"),
    ("max_quota", "招生名额", False, 8, "当前学年招生名额，0-99"),
    ("student_requirement", "招生要求", False, 512, "对学生的要求"),
    ("profile", "联系方式/个人简介", False, 2048, "按原文保存到导师联系方式/简介字段"),
    ("phone", "手机号", False, 20, "独立电话字段"),
    ("email", "邮箱", False, 254, "独立邮箱字段"),
]

# Pre-VNext account templates remain accepted as-is.
LEGACY_STUDENT_COLUMNS = STUDENT_COLUMNS[:6]
LEGACY_TEACHER_COLUMNS = [
    ("username", "用户名(工号)", True, 64, "登录用户名，4-10 位数字"),
    ("password", "初始密码", False, 128, "留空按历史规则使用 Mentor@工号"),
    ("name", "姓名", True, 64, "2-64 位中英文"),
    ("teacher_number", "工号", True, 32, "4-10 位数字，需与用户名一致"),
    ("college", "学院", True, 128, "所属学院"),
    ("title", "职称", False, 64, "如：教授/副教授/讲师"),
    ("research_area", "研究方向", False, 512, "按当前业务定义填写负责专业；多个专业可用逗号、顿号或分号分隔"),
]

COMBINED_IMPORT_ROLE = ImportTaskRole.COMBINED.value
COMBINED_SHEET_COLUMNS = {
    "学生": STUDENT_COLUMNS,
    "教师": TEACHER_COLUMNS,
}

# Existing teacher roster format supplied by the school. This layout updates
# profiles by teacher_number and never carries or changes account passwords.
TEACHER_PROFILE_UPDATE_HEADERS = [
    "序号", "工号", "姓名", "职称", "指导课题", "研究课题", "面向专业",
    "可带学生人数", "招生要求", "联系方式",
]
TEACHER_PROFILE_UPDATE_COLUMNS = [
    (None, "序号", False, 16, "来源行号"),
    ("teacher_number", "工号", True, 32, "按教师工号精确匹配"),
    ("name", "姓名", True, 64, "姓名须与现有账号档案一致"),
    ("title", "职称", False, 64, "空值保留现有内容"),
    ("graduation_direction", "指导课题", False, 512, "空值保留现有内容"),
    ("thesis_topic", "研究课题", False, 512, "空值保留现有内容"),
    ("responsible_majors", "面向专业", False, 512, "多个专业按精确名称关联"),
    ("max_quota", "可带学生人数", False, 8, "空值保留；不得低于已录取人数"),
    ("student_requirement", "招生要求", False, 512, "空值保留现有内容"),
    ("profile", "联系方式", False, 2048, "原文按联系方式保存并在导师详情展示"),
]

ADMIN_COLUMNS = [
    ("username", "用户名", True, 64, "登录用户名"),
    ("password", "初始密码", False, 128, "可填写初始密码；留空按历史规则使用用户名"),
    ("name", "姓名", True, 64, "2-64 位中英文"),
]

# Each role has one complete, single-sheet template.  The old schema constants
# remain parser-only aliases for workbooks already held by administrators.
ORIGINAL_COLUMNS_BY_ROLE = {
    UserRole.STUDENT.value: STUDENT_COLUMNS,
    UserRole.TEACHER.value: TEACHER_COLUMNS,
    UserRole.ADMIN.value: ADMIN_COLUMNS,
}


# 角色 -> 列定义映射
COLUMNS_BY_ROLE = {
    UserRole.STUDENT.value: STUDENT_COLUMNS,
    UserRole.TEACHER.value: TEACHER_COLUMNS,
    UserRole.ADMIN.value: ADMIN_COLUMNS,
    COMBINED_IMPORT_ROLE: [],
}


def get_columns(role: int):
    """获取角色对应的列定义"""
    if role not in COLUMNS_BY_ROLE:
        raise ValueError(f"不支持的角色: {role}")
    return COLUMNS_BY_ROLE[role]


def get_headers(role: int) -> list[str]:
    """获取角色对应的表头列表"""
    return [col[1] for col in get_columns(role)]


def get_required_fields(role: int) -> list[str]:
    """获取角色对应的必填字段名"""
    return [col[0] for col in get_columns(role) if col[2]]
