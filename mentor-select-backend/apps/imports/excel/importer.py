"""Excel 数据导入器

逐行处理解析后的 Excel 数据，创建 user + profile，记录 import_log。

依据 DATABASE.md 7.9 Excel 导入流程：
3. 逐行处理（Importer 层）：
   BEGIN
     a. 校验行数据（必填字段、格式）
     b. 校验 username 不重复
     c. 创建 user + profile
     d. 创建 import_log (task_id, row_number, row_data, status=SUCCESS, created_user_id=?)
   COMMIT
   失败 → ROLLBACK，创建 import_log (status=FAILED, error_reason=?)

业务规则（PROJECT.md 7.13）：
- 单行失败不阻塞整批
- 已存在账号只更新有变化且非空的档案字段；密码和账号状态不随重复导入修改
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

from django.db import transaction

from apps.common.enums import ImportRowStatus, UserRole, UserStatus
from apps.common.logger import get_logger
from apps.imports.excel.validator import RowValidator
from apps.imports.models import ImportLog, ImportTask
from apps.imports.repositories import ImportLogRepository
from apps.monitoring.services import MetricsService
from apps.students.models import StudentProfile
from apps.students.repositories import StudentProfileRepository
from apps.teachers.models import TeacherProfile
from apps.teachers.repositories import TeacherProfileRepository
from apps.users.models import AdminProfile, User
from apps.users.repositories import (
    AdminProfileRepository,
    UserRepository,
)

logger = get_logger("imports.excel.importer")


@dataclass
class ImportResult:
    """单行导入结果"""

    row_number: int
    success: bool
    error_reason: str | None = None
    created_user_id: int | None = None
    partial: bool = False


@dataclass
class BatchImportResult:
    """批次导入结果"""

    total_rows: int = 0
    success_count: int = 0
    failed_count: int = 0
    partial_count: int = 0
    results: list[ImportResult] = field(default_factory=list)
    # 累积的校验阶段耗时（秒），供外部记录 validate 阶段 metric
    validate_duration: float = 0.0

    def add(self, result: ImportResult) -> None:
        self.results.append(result)
        if result.success:
            self.success_count += 1
            if result.partial:
                self.partial_count += 1
        else:
            self.failed_count += 1


class ExcelImporter:
    """Excel 数据导入器

    逐行处理 Excel 数据，每行独立事务，单行失败不阻塞整批。
    """

    def __init__(self):
        self.user_repository = UserRepository()
        self.student_repository = StudentProfileRepository()
        self.teacher_repository = TeacherProfileRepository()
        self.admin_repository = AdminProfileRepository()
        self.log_repository = ImportLogRepository()

    def import_rows(
        self,
        task: ImportTask,
        rows: list[dict[str, Any]],
        role: int,
        checkpoint=None,
        already_imported_rows: dict[int, int | None] | None = None,
    ) -> BatchImportResult:
        """导入多行数据

        Args:
            task: 导入任务实例
            rows: 解析后的行数据列表
            role: UserRole 枚举值

        Returns:
            批次导入结果（含累积的 validate_duration）
        """
        batch_result = BatchImportResult(total_rows=len(rows))
        seen_teacher_numbers = set()
        already_imported_rows = already_imported_rows or {}

        # Preflight the complete workbook before the first business write. If
        # any identity repeats, reject every row in that file so a later row
        # can never silently overwrite an earlier row or partially apply peers.
        duplicate_errors = self._duplicate_account_preflight(rows, role)
        if duplicate_errors:
            duplicate_summary = "; ".join(dict.fromkeys(duplicate_errors.values()))
            for row_data in rows:
                row_number = row_data.get("_row_number", 0)
                row_role = row_data.get("_role", role)
                reason = duplicate_errors.get(
                    row_number,
                    f"整份文件预检查失败（{duplicate_summary}）；本文件未导入任何行",
                )
                safe_row = self._safe_row_data_for_log(row_data)
                if row_data.get("_import_mode") == "teacher_profile_update":
                    safe_row["profile"] = self._redact_profile_for_log(row_data.get("profile"))
                row_data_str = json.dumps(safe_row, ensure_ascii=False, default=str)
                self._create_failure_log(task, row_number, row_data_str, reason)
                batch_result.add(ImportResult(
                    row_number=row_number, success=False, error_reason=reason,
                ))
            return batch_result

        for row_data in rows:
            row_number = row_data.pop("_row_number", 0)
            row_role = row_data.pop("_role", role)
            if row_data.get("_import_mode") == "teacher_profile_update":
                if row_number in already_imported_rows:
                    safe_row = {key: value for key, value in row_data.items() if key != "_import_mode"}
                    safe_row["profile"] = self._redact_profile_for_log(row_data.get("profile"))
                    ImportLog.objects.update_or_create(
                        task=task, row_number=row_number,
                        defaults={
                            "row_data": json.dumps(safe_row, ensure_ascii=False, default=str),
                            "status": ImportRowStatus.SUCCESS.value,
                            "error_reason": "同一文件该行已有成功记录，本次跳过",
                            "created_user_id": already_imported_rows[row_number],
                        },
                    )
                    batch_result.add(ImportResult(
                        row_number=row_number, success=True,
                        created_user_id=already_imported_rows[row_number],
                    ))
                    if checkpoint:
                        checkpoint()
                    continue
                teacher_number = str(row_data.get("teacher_number") or "").strip()
                if teacher_number in seen_teacher_numbers:
                    safe_row = {key: value for key, value in row_data.items() if key != "_import_mode"}
                    safe_row["profile"] = self._redact_profile_for_log(row_data.get("profile"))
                    self._create_failure_log(task, row_number,
                        json.dumps(safe_row, ensure_ascii=False, default=str), "文件内工号重复")
                    batch_result.add(ImportResult(row_number=row_number, success=False,
                                                  error_reason="文件内工号重复"))
                    continue
                seen_teacher_numbers.add(teacher_number)
                result, validate_time = self._import_teacher_profile_row(
                    task, row_data, row_number, row_role
                )
                batch_result.add(result)
                batch_result.validate_duration += validate_time
                if checkpoint:
                    checkpoint()
                continue
            result, validate_time = self._import_single_row(
                task, row_data, row_number, row_role
            )
            batch_result.add(result)
            batch_result.validate_duration += validate_time
            if checkpoint:
                checkpoint()

        return batch_result

    @staticmethod
    def _source_location(row_data: dict[str, Any]) -> str:
        sheet = row_data.get("_source_sheet")
        source_row = row_data.get("_source_row")
        if source_row is None:
            # Standard single-sheet templates reserve the first three rows for
            # header, example, and description. Keep the logical row as fallback.
            source_row = int(row_data.get("_row_number") or 0) + 3
        return f"{sheet}!{source_row}" if sheet else str(source_row)

    @classmethod
    def _error_with_source_location(cls, error: Exception, row_data: dict[str, Any]) -> str:
        """Keep a user-visible worksheet coordinate on row-level failures."""
        return f"{cls._source_location(row_data)}：{error}"[:255]

    @staticmethod
    def _format_source_locations(rows: list[dict[str, Any]]) -> str:
        by_sheet: dict[str, set[str]] = {}
        for row in rows:
            sheet = str(row.get("_source_sheet") or "")
            source_row = row.get("_source_row")
            if source_row is None:
                source_row = int(row.get("_row_number") or 0) + 3
            by_sheet.setdefault(sheet, set()).add(str(source_row))
        chunks = []
        for sheet in sorted(by_sheet):
            line_numbers = sorted(
                by_sheet[sheet],
                key=lambda value: (
                    not value.isdigit(),
                    int(value) if value.isdigit() else value,
                ),
            )
            locations = "、".join(line_numbers)
            chunks.append(f"{sheet}!{locations}" if sheet else locations)
        return "；".join(chunks)

    @classmethod
    def _duplicate_account_preflight(
        cls, rows: list[dict[str, Any]], default_role: int,
    ) -> dict[int, str]:
        """Return row errors for all repeated user identities in one workbook."""
        from collections import defaultdict

        groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        identity_fields = {
            UserRole.STUDENT.value: "student_number",
            UserRole.TEACHER.value: "teacher_number",
            UserRole.ADMIN.value: "username",
        }
        for row in rows:
            role = row.get("_role", default_role)
            keys = []
            identity = row.get(identity_fields.get(role, "username"))
            if identity is not None and str(identity).strip():
                keys.append((identity_fields.get(role, "username"), str(identity).strip().casefold()))
            username = row.get("username")
            if username is not None and str(username).strip():
                keys.append(("username", str(username).strip().casefold()))
            for key in set(keys):
                groups[key].append(row)

        conflicts_by_row: dict[int, set[str]] = defaultdict(set)
        for (field, _value), matches in groups.items():
            unique_rows = {int(item.get("_row_number") or 0): item for item in matches}
            if len(unique_rows) < 2:
                continue
            locations = cls._format_source_locations(list(unique_rows.values()))
            label = {
                "student_number": "学号",
                "teacher_number": "工号",
                "username": "登录账号",
            }.get(field, "账号")
            detail = f"重复{label}；冲突 Excel 行：{locations}"
            for logical_row in unique_rows:
                conflicts_by_row[logical_row].add(detail)

        if not conflicts_by_row:
            return {}

        conflict_rows = [
            row for row in rows
            if int(row.get("_row_number") or 0) in conflicts_by_row
        ]
        all_locations = cls._format_source_locations(conflict_rows)
        summary = f"发现重复账号（冲突 Excel 行：{all_locations}）"
        errors = {}
        for row in rows:
            logical_row = int(row.get("_row_number") or 0)
            own = conflicts_by_row.get(logical_row)
            if own:
                errors[logical_row] = "；".join(sorted(own)) + "；整份文件未导入任何行"
            else:
                errors[logical_row] = f"整份文件预检查失败；{summary}；本文件未导入任何行"
        return errors

    @staticmethod
    def _redact_profile_for_log(value: str | None) -> str:
        """Redact contact details from ordinary row logs, without changing the profile."""
        if not value:
            return ""
        chunks = re.split(r"[\r\n。；;]+", str(value))
        safe = []
        contact = re.compile(r"(?:1[3-9]\d{9}|\b\d{3,4}[- ]?\d{7,8}\b|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|(?:https?://)?(?:www\.)?\w[\w.-]*\.(?:com|cn|net|org)(?:/\S*)?)", re.I)
        labeled_contact = re.compile(r"(?:联系方式|联系电话|手机号码|手机|电话|邮箱|電子郵箱|电子邮箱|微信号?|QQ号?)(?:\s*(?:是|为|[:：])\s*)?[^,，;；。\r\n]*", re.I)
        for chunk in chunks:
            chunk = chunk.strip()
            if not chunk:
                continue
            chunk = labeled_contact.sub("", chunk)
            chunk = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "", chunk)
            chunk = re.sub(r"1[3-9]\d{9}|\b\d{3,4}[- ]?\d{7,8}\b", "", chunk)
            chunk = re.sub(r"(?:https?://)?(?:www\.)?\w[\w.-]*\.(?:com|cn|net|org)(?:/\S*)?", "", chunk, flags=re.I)
            chunk = re.sub(r"[，,；;:：\s]+$", "", chunk).strip()
            if chunk and not contact.search(chunk):
                safe.append(chunk)
        return "；".join(safe)[:2048]

    @classmethod
    def _safe_row_data_for_log(cls, row_data: dict[str, Any]) -> dict[str, Any]:
        safe = {key: value for key, value in row_data.items() if not key.startswith("_")}
        if "password" in safe:
            safe["password"] = "[REDACTED]"
        for field in ("profile", "phone", "email"):
            if safe.get(field):
                safe[field] = "[REDACTED]" if field != "profile" else cls._redact_profile_for_log(safe[field])
        sheet = row_data.get("_source_sheet")
        source_row = row_data.get("_source_row")
        if sheet and source_row:
            safe["来源工作表"] = sheet
            safe["来源行号"] = source_row
        return safe

    @staticmethod
    def _teacher_major_names(value: str | None) -> list[str]:
        from apps.teachers.services import TeacherProfileService

        unique = []
        seen = set()
        for part in re.split(r"[,，;；、\n\r]+", value or ""):
            name = part.strip()
            key = TeacherProfileService.normalize_major(name)
            if name and key not in seen:
                seen.add(key)
                unique.append(name)
        return unique

    def _import_teacher_profile_row(self, task, row_data, row_number, role):
        profile_text = str(row_data.get("profile") or "").strip()
        safe_row = {key: value for key, value in row_data.items() if key != "_import_mode"}
        safe_row["profile"] = self._redact_profile_for_log(profile_text)
        row_data_str = json.dumps(safe_row, ensure_ascii=False, default=str)
        existing_log = ImportLog.objects.filter(task=task, row_number=row_number).first()
        if existing_log and existing_log.status in (ImportRowStatus.SUCCESS.value, ImportRowStatus.PARTIAL.value):
            return ImportResult(row_number=row_number, success=True,
                                created_user_id=existing_log.created_user_id,
                                partial=existing_log.status == ImportRowStatus.PARTIAL.value), 0.0
        started = time.perf_counter()
        errors = RowValidator.validate(row_data, role)
        validate_time = time.perf_counter() - started
        try:
            if errors:
                raise ValueError("; ".join(errors))
            partial_reasons = []
            with transaction.atomic():
                profile = TeacherProfile.all_objects.select_for_update().filter(
                    teacher_number=row_data["teacher_number"],
                ).first()
                from apps.users.models import User
                account = User.all_objects.select_for_update().filter(
                    username=row_data["teacher_number"],
                ).first()
                if profile is None:
                    if account is not None and account.role != UserRole.TEACHER.value:
                        raise ValueError("工号对应用户名已被非教师账号使用，需管理员核实")
                    if account is not None and (account.deleted_at is not None or not account.is_active
                                                or account.status != UserStatus.ACTIVE.value):
                        raise ValueError("现有教师账号未启用或已软删除，保留账号状态并转管理员核实")
                    if account is None:
                        # Use the same cryptographically random temporary-password flow as
                        # administrator-created users. The generated value is never logged
                        # or returned by the import task; only its hash is stored.
                        from apps.users.services import UserService
                        account = UserService().create({
                            "username": row_data["teacher_number"],
                            "role": UserRole.TEACHER.value,
                            "status": UserStatus.ACTIVE.value,
                            "is_active": True,
                        })
                        if hasattr(account, "_generated_password"):
                            delattr(account, "_generated_password")
                    profile = TeacherProfile.objects.create(
                        user=account,
                        teacher_number=row_data["teacher_number"],
                        name=str(row_data["name"]).strip(),
                        college="",
                        title="",
                        research_area="",
                    )
                elif account is not None and account.pk != profile.user_id:
                    raise ValueError("教师工号与登录账号关联不一致，需管理员核实")
                if profile.user.role != UserRole.TEACHER.value:
                    raise ValueError("工号对应账号不是教师角色，需管理员核实")
                if profile.deleted_at is not None:
                    # Restore the paired user only when the profile deletion also
                    # soft-deleted an otherwise inactive account. Preserve username
                    # and password hash while invalidating any old JWTs.
                    if (profile.user.deleted_at is not None
                            and profile.user.status == UserStatus.USER_INACTIVE.value):
                        profile.user.deleted_at = None
                        profile.user.status = UserStatus.ACTIVE.value
                        profile.user.is_active = True
                        profile.user.auth_token_version += 1
                        profile.user.version += 1
                        profile.user.save(update_fields=[
                            "deleted_at", "status", "is_active", "auth_token_version",
                            "version", "updated_at",
                        ])
                    profile.deleted_at = None
                    profile.save(update_fields=["deleted_at", "updated_at"])

                updates = {}
                for field, source in (("name", "name"),
                                      ("title", "title"),
                                      ("graduation_direction", "graduation_direction"),
                                      ("thesis_topic", "thesis_topic"),
                                      ("student_requirement", "student_requirement")):
                    value = str(row_data.get(source) or "").strip()
                    if value and value != (getattr(profile, field) or ""):
                        updates[field] = value
                # Older releases mapped the workbook's "研究课题" column into
                # research_area. Clear only an exact copy of the corrected
                # thesis_topic value; preserve any distinct legacy research
                # direction that has no source column in this workbook.
                imported_topic = str(row_data.get("thesis_topic") or "").strip()
                legacy_area = str(profile.research_area or "").strip()
                if imported_topic and legacy_area == imported_topic:
                    updates["research_area"] = ""
                if profile_text and profile_text != (profile.profile or ""):
                    updates["profile"] = profile_text
                if updates:
                    profile = self.teacher_repository.update(profile, updates)

                major_names = self._teacher_major_names(row_data.get("responsible_majors"))
                if major_names:
                    from apps.teachers.models import Major
                    from apps.teachers.services import TeacherProfileService
                    normalized = [TeacherProfileService.normalize_major(name) for name in major_names]
                    if len(normalized) != len(set(normalized)):
                        raise ValueError("负责专业包含重复项")
                    majors = list(Major.objects.filter(normalized_name__in=normalized))
                    if len(majors) != len(normalized):
                        raise ValueError("存在系统未登记的负责专业，请先维护专业字典")
                    by_key = {m.normalized_name: m for m in majors}
                    if set(by_key) != set(normalized):
                        raise ValueError("负责专业名称未精确匹配系统专业字典")
                    existing_keys = set(profile.majors.values_list("normalized_name", flat=True))
                    if existing_keys != set(normalized):
                        profile.majors.set([by_key[key] for key in normalized], through_defaults={"source": "excel_import"})
                        if not updates:
                            profile = self.teacher_repository.update(profile, {})

                quota_text = str(row_data.get("max_quota") or "").strip()
                if quota_text:
                    quota_value = int(quota_text)
                    from apps.teachers.models import TeacherQuota
                    from apps.teachers.services import TeacherQuotaService
                    quota = TeacherQuota.objects.select_for_update().filter(
                        academic_year_id=task.academic_year_id, teacher_id=profile.user_id,
                        deleted_at__isnull=True,
                    ).first()
                    if quota and quota.max_quota != quota_value:
                        try:
                            TeacherQuotaService().update(quota.pk, {"max_quota": quota_value})
                        except Exception as exc:
                            partial_reasons.append(str(getattr(exc, "detail", exc)))
                    elif quota is None:
                        try:
                            TeacherQuotaService().create({"academic_year_id": task.academic_year_id,
                                                          "teacher_id": profile.user_id,
                                                          "max_quota": quota_value})
                        except Exception as exc:
                            partial_reasons.append(str(getattr(exc, "detail", exc)))

                status = ImportRowStatus.PARTIAL.value if partial_reasons else ImportRowStatus.SUCCESS.value
                message = "; ".join(partial_reasons)[:255] or None
                ImportLog.objects.update_or_create(
                    task=task, row_number=row_number,
                    defaults={"row_data": row_data_str, "status": status,
                              "error_reason": message, "created_user_id": profile.user_id},
                )
                return ImportResult(row_number=row_number, success=True,
                                    error_reason=message, created_user_id=profile.user_id,
                                    partial=bool(partial_reasons)), validate_time
        except Exception as exc:
            error_reason = self._error_with_source_location(exc, row_data)
            self._create_failure_log(task, row_number, row_data_str, error_reason)
            return ImportResult(row_number=row_number, success=False,
                                error_reason=error_reason), validate_time

    def _import_single_row(
        self,
        task: ImportTask,
        row_data: dict[str, Any],
        row_number: int,
        role: int,
    ) -> tuple[ImportResult, float]:
        """导入单行数据（独立事务）

        失败时自动 ROLLBACK，并记录 import_log (status=FAILED)。

        Returns:
            (导入结果, 校验阶段耗时秒数)
        """
        # ImportLog 保留行数据用于错误反馈，但绝不持久化明文密码。
        safe_row_data = self._safe_row_data_for_log(row_data)
        row_data_str = json.dumps(safe_row_data, ensure_ascii=False, default=str)
        existing_log = ImportLog.objects.filter(task=task, row_number=row_number).first()
        if existing_log and existing_log.status == ImportRowStatus.SUCCESS.value:
            return ImportResult(row_number=row_number, success=True, created_user_id=existing_log.created_user_id), 0.0
        validate_time = 0.0

        try:
            with transaction.atomic():
                # a. 校验行数据（计时）
                validate_start = time.perf_counter()
                errors = RowValidator.validate(row_data, role)
                validate_time = time.perf_counter() - validate_start
                if errors:
                    raise ValueError("; ".join(errors))

                if role == UserRole.STUDENT.value:
                    from apps.teachers.models import Major
                    from apps.teachers.services import TeacherProfileService

                    normalized_major = TeacherProfileService.normalize_major(row_data["major"])
                    # Validation already requires an exact canonical dictionary
                    # match; persist its canonical label rather than user spacing.
                    row_data["major"] = Major.objects.get(
                        normalized_name=normalized_major,
                    ).name

                # b. Existing account: apply only non-empty profile changes.
                username = row_data.get("username")
                if not username:
                    raise ValueError("用户名不能为空")

                existing_user = User.all_objects.select_for_update().filter(username=username).first()
                if existing_user is not None:
                    if existing_user.role != role:
                        raise ValueError("登录账号已存在但角色不符，未修改任何资料")
                    if existing_user.deleted_at is not None or not existing_user.is_active:
                        raise ValueError("账号已停用或删除，未修改任何资料")
                    warnings = []
                    if role == UserRole.STUDENT.value:
                        profile = StudentProfile.all_objects.select_for_update().filter(user=existing_user).first()
                        if profile is None or profile.deleted_at is not None:
                            raise ValueError("学生档案不存在或已删除，未修改任何资料")
                        if profile.student_number != row_data.get("student_number"):
                            raise ValueError("学号与现有账号档案不一致，未修改任何资料")
                        changes = self._update_non_empty_fields(profile, row_data, (
                            "name", "major", "class_name", "department", "phone", "email",
                        ))
                    elif role == UserRole.TEACHER.value:
                        profile = TeacherProfile.all_objects.select_for_update().filter(user=existing_user).first()
                        if profile is None or profile.deleted_at is not None:
                            raise ValueError("导师档案不存在或已删除，未修改任何资料")
                        if profile.teacher_number != row_data.get("teacher_number"):
                            raise ValueError("工号与现有账号档案不一致，未修改任何资料")
                        changes, warnings = self._update_existing_teacher(profile, row_data, task.academic_year_id)
                    else:
                        profile = AdminProfile.objects.select_for_update().filter(user=existing_user).first()
                        if profile is None:
                            raise ValueError("管理员档案不存在，未修改任何资料")
                        changes = self._update_non_empty_fields(profile, row_data, ("name",))

                    if changes:
                        message = f"已有账号资料已更新：{'、'.join(changes)}"
                    elif warnings:
                        message = "其他资料无变化"
                    else:
                        message = "已有账号资料无变化，未写入"
                    if warnings:
                        message += "；" + "；".join(warnings)
                    message += "；密码和账号状态未修改"
                    row_status = ImportRowStatus.PARTIAL.value if warnings else ImportRowStatus.SUCCESS.value
                    ImportLog.objects.update_or_create(
                        task=task, row_number=row_number,
                        defaults={
                            "row_data": row_data_str,
                            "status": row_status,
                            "created_user": existing_user,
                            "error_reason": message,
                        },
                    )
                    return ImportResult(
                        row_number=row_number, success=True, error_reason=message,
                        created_user_id=existing_user.id, partial=bool(warnings),
                    ), validate_time

                # c. 创建 user + profile
                created_user = self._create_user_with_profile(
                    row_data, role, academic_year_id=task.academic_year_id,
                )

                # d. 创建 import_log (status=SUCCESS)
                if existing_log:
                    existing_log.row_data = row_data_str
                    existing_log.status = ImportRowStatus.SUCCESS.value
                    existing_log.error_reason = None
                    existing_log.created_user = created_user
                    existing_log.save(update_fields=("row_data", "status", "error_reason", "created_user"))
                else:
                    self.log_repository.create(
                        task=task, row_number=row_number, row_data=row_data_str,
                        status=ImportRowStatus.SUCCESS.value, created_user=created_user,
                    )

                logger.info(
                    "Import row success: task=%s, row=%s, user=%s",
                    task.id, row_number, created_user.id,
                )
                return ImportResult(
                    row_number=row_number,
                    success=True,
                    created_user_id=created_user.id,
                ), validate_time

        except Exception as exc:
            # 失败 → 记录 import_log (status=FAILED)
            error_reason = self._error_with_source_location(exc, row_data)
            self._create_failure_log(task, row_number, row_data_str, error_reason)
            logger.warning(
                "Import row failed: task=%s, row=%s, reason=%s",
                task.id, row_number, error_reason,
            )
            return ImportResult(
                row_number=row_number,
                success=False,
                error_reason=error_reason,
            ), validate_time

    @staticmethod
    def _update_non_empty_fields(profile, row_data: dict[str, Any], fields: tuple[str, ...]) -> list[str]:
        """Persist only non-empty values that differ from the current profile."""
        changed = []
        for field in fields:
            raw = row_data.get(field)
            value = str(raw).strip() if raw is not None else ""
            if not value:
                continue
            current = getattr(profile, field)
            if value != (str(current).strip() if current is not None else ""):
                setattr(profile, field, value)
                changed.append(field)
        if changed:
            profile.save(update_fields=[*changed, "updated_at"])
        return changed

    def _update_existing_teacher(
        self, profile, row_data: dict[str, Any], academic_year_id: int | None,
    ) -> tuple[list[str], list[str]]:
        changed = self._update_non_empty_fields(profile, row_data, (
            "name", "college", "title", "research_area", "profile", "phone", "email",
            "graduation_direction", "thesis_topic", "student_requirement",
        ))

        major_value = row_data.get("responsible_majors")
        major_value = major_value or row_data.get("major") or ""
        if major_value:
            from apps.teachers.models import Major
            from apps.teachers.services import TeacherProfileService
            names = self._teacher_major_names(str(major_value))
            keys = [TeacherProfileService.normalize_major(name) for name in names]
            if len(keys) != len(set(keys)):
                raise ValueError("负责专业包含重复项")
            majors = list(Major.objects.filter(normalized_name__in=keys))
            by_key = {item.normalized_name: item for item in majors}
            if len(by_key) != len(keys):
                raise ValueError("负责专业未在系统专业字典中精确匹配")
            existing = set(profile.majors.values_list("normalized_name", flat=True))
            if existing != set(keys):
                profile.majors.set([by_key[key] for key in keys], through_defaults={"source": "excel_import"})
                changed.append("responsible_majors")

        quota_text = str(row_data.get("max_quota") or "").strip()
        warnings = []
        if quota_text and not academic_year_id:
            warnings.append("未指定学年，招生名额保留原值")
        elif quota_text:
            from apps.teachers.models import TeacherQuota
            from apps.teachers.services import TeacherQuotaService
            from apps.assignments.repositories import AdmissionRepository
            quota = TeacherQuota.all_objects.select_for_update().filter(
                academic_year_id=academic_year_id, teacher_id=profile.user_id,
            ).first()
            target = int(quota_text)
            if quota is not None and quota.deleted_at is not None:
                warnings.append("现有名额记录已删除，招生名额保留原值")
                changes.append("max_quota_held")
            elif target < AdmissionRepository().count_by_teacher(profile.user_id, academic_year_id):
                warnings.append("招生名额不能低于已录取人数，名额保留原值")
                changes.append("max_quota_held")
            elif quota is None:
                TeacherQuotaService().create({
                    "academic_year_id": academic_year_id,
                    "teacher_id": profile.user_id,
                    "max_quota": target,
                })
                changed.append("max_quota")
            elif quota.max_quota != target:
                TeacherQuotaService().update(quota.pk, {"max_quota": target})
                changed.append("max_quota")
        return changed, warnings

    def _create_user_with_profile(
        self, row_data: dict[str, Any], role: int, academic_year_id: int | None = None,
    ) -> User:
        """创建 user + 对应 profile"""
        username = row_data.get("username")
        # Preserve the historical role-specific initial-password rule. An
        # explicit password is honored only for a newly-created account; rows
        # that match an existing username are rejected before this method.
        account_number = row_data.get("student_number") if role == UserRole.STUDENT.value else row_data.get("teacher_number")
        password = row_data.get("password") or f"Mentor@{account_number or username}"

        # 创建 User（DATABASE.md 4.2：导入用户初始状态为未激活）
        user = User(
            username=username,
            role=role,
            status=UserStatus.USER_INACTIVE.value,
        )
        user.set_password(password)
        user.save()

        # 创建对应 Profile
        if role == UserRole.STUDENT.value:
            self._create_student_profile(user, row_data)
        elif role == UserRole.TEACHER.value:
            self._create_teacher_profile(user, row_data)
            self._create_teacher_quota(user, row_data, academic_year_id)
        elif role == UserRole.ADMIN.value:
            self._create_admin_profile(user, row_data)

        return user

    def _create_student_profile(self, user: User, row_data: dict[str, Any]) -> None:
        """创建学生档案"""
        StudentProfile.objects.create(
            user=user,
            student_number=row_data.get("student_number"),
            name=row_data.get("name"),
            major=row_data.get("major"),
            class_name=row_data.get("class_name"),
            department=row_data.get("department") or None,
            phone=row_data.get("phone") or None,
            email=row_data.get("email") or None,
        )

    def _create_teacher_profile(self, user: User, row_data: dict[str, Any]) -> None:
        """创建导师档案"""
        profile = TeacherProfile.objects.create(
            user=user,
            teacher_number=row_data.get("teacher_number"),
            name=row_data.get("name"),
            college=row_data.get("college"),
            title=row_data.get("title") or "",
            research_area=row_data.get("research_area") or "",
            profile=row_data.get("profile") or None,
            graduation_direction=row_data.get("graduation_direction") or None,
            thesis_topic=row_data.get("thesis_topic") or None,
            student_requirement=row_data.get("student_requirement") or None,
            phone=row_data.get("phone") or None,
            email=row_data.get("email") or None,
        )
        majors = row_data.get("responsible_majors") or row_data.get("major") or ""
        major_names = self._teacher_major_names(majors) if isinstance(majors, str) else list(majors)
        if major_names:
            from apps.teachers.models import Major
            from apps.teachers.services import TeacherProfileService
            normalized = [TeacherProfileService.normalize_major(name) for name in major_names]
            if len(normalized) != len(set(normalized)):
                raise ValueError("负责专业包含重复项")
            matches = list(Major.objects.filter(normalized_name__in=normalized))
            by_key = {item.normalized_name: item for item in matches}
            if set(by_key) != set(normalized):
                raise ValueError("负责专业未在系统专业字典中精确匹配")
            profile.majors.set([by_key[key] for key in normalized], through_defaults={"source": "excel_import"})

    @staticmethod
    def _create_teacher_quota(user: User, row_data: dict[str, Any], academic_year_id: int | None) -> None:
        raw_quota = str(row_data.get("max_quota") or "").strip()
        if not raw_quota:
            return
        if not academic_year_id:
            raise ValueError("创建导师招生名额需要有效学年")
        from apps.teachers.services import TeacherQuotaService
        TeacherQuotaService().create({
            "academic_year_id": academic_year_id,
            "teacher_id": user.pk,
            "max_quota": int(raw_quota),
        })

    def _create_admin_profile(self, user: User, row_data: dict[str, Any]) -> None:
        """创建管理员档案"""
        AdminProfile.objects.create(
            user=user,
            name=row_data.get("name"),
        )

    def _create_failure_log(
        self,
        task: ImportTask,
        row_number: int,
        row_data_str: str,
        error_reason: str,
    ) -> None:
        """创建失败日志（独立事务，确保即使主事务回滚也能记录）"""
        try:
            with transaction.atomic():
                ImportLog.objects.update_or_create(
                    task=task, row_number=row_number,
                    defaults={"row_data": row_data_str, "status": ImportRowStatus.FAILED.value,
                              "error_reason": error_reason, "created_user": None},
                )
        except Exception as log_exc:
            logger.error(
                "Failed to create failure log: task=%s, row=%s, error=%s",
                task.id, row_number, log_exc,
            )
