"""导入管理业务服务

提供：
- ImportTaskService: 任务查询
- ImportLogService: 日志查询
- ExcelImportService: Excel 导入主流程（上传、解析、导入、错误导出）

依据 DATABASE.md 7.9 Excel 导入流程：
1. 创建 import_task (academic_year_id, role, status=PROCESSING, file_name, ...)
2. 解析 Excel 文件（Parser 层）
3. 逐行处理（Importer 层）：校验 → 创建 user+profile → 记录 import_log
4. 更新 import_task SET status=SUCCESS/PARTIAL/FAILED, success_count=?, failed_count=?, finished_at=NOW()

业务规则（PROJECT.md 7.13）：
- 单文件大小限制 5MB
- 单文件行数限制 5000
- 单行失败不阻塞整批
- 已存在账号仅更新有变化的非空资料字段；密码和账号状态保持不变
- 上传后先持久化任务和文件，再由 MySQL Durable Worker 异步处理并立即返回任务 ID
"""
from __future__ import annotations

import time
import uuid
import os
import hashlib
from io import BytesIO

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.db import transaction
from django.utils import timezone

from apps.common.enums import ImportRowStatus, ImportTaskRole, ImportTaskStatus, UserRole, UserStatus
from apps.common.error_codes import ErrorCode
from apps.common.exceptions import BusinessException
from apps.common.logger import get_logger
from apps.common.services import BaseService
from apps.imports.excel.importer import BatchImportResult, ExcelImporter
from apps.imports.excel.parser import ExcelParser
from apps.imports.excel.template import ExcelTemplateGenerator
from apps.imports.excel.validator import RowValidator
from apps.imports.models import ImportLog, ImportTask
from apps.imports.repositories import (
    ImportLogRepository,
    ImportTaskRepository,
)
from apps.monitoring.services import MetricsService

logger = get_logger("imports.services")


class ImportTaskService(BaseService):
    """导入任务业务服务"""

    repository = ImportTaskRepository()

    def list(self, filters: dict | None = None, order_by: list | None = None):
        """查询导入任务列表，默认按 ID 倒序"""
        return self.repository.list(filters=filters, order_by=order_by or ["-id"])

    def get_by_id(self, pk: int) -> ImportTask:
        return self.repository.get_by_id(pk)

    def list_by_academic_year(self, academic_year_id: int):
        """按学年查询导入任务"""
        return self.repository.list_by_academic_year(academic_year_id)

    def list_by_status(self, status: int):
        """按状态查询导入任务"""
        return self.repository.list_by_status(status)

    def list_by_role(self, role: int):
        """按角色查询导入任务"""
        return self.repository.list_by_role(role)


class ImportLogService(BaseService):
    """导入日志业务服务（只读）"""

    repository = ImportLogRepository()

    def list(self, filters: dict | None = None, order_by: list | None = None):
        """查询导入日志列表，默认按 ID 倒序"""
        return self.repository.list(filters=filters, order_by=order_by or ["-id"])

    def get_by_id(self, pk: int) -> ImportLog:
        return self.repository.get_by_id(pk)

    def list_by_task(self, task_id: int):
        """按任务查询导入日志"""
        return self.repository.list_by_task(task_id)

    def list_by_task_and_status(self, task_id: int, status: int):
        """按任务+状态查询导入日志"""
        return self.repository.list_by_task_and_status(task_id, status)

    def list_failures(self, task_id: int):
        """查询任务的失败日志"""
        return self.repository.list_failures(task_id)


class ExcelImportService:
    """Excel 导入业务服务

    主流程：
    1. 创建 import_task (status=PROCESSING)
    2. 解析 Excel（Parser）
    3. 逐行导入（Importer）
    4. 更新 import_task 统计和状态
    5. 返回任务实例

    上传入口只持久化任务；独立 MySQL Durable Worker 通过 process_queued_task 执行导入。
    """

    task_repository = ImportTaskRepository()
    log_repository = ImportLogRepository()
    parser = ExcelParser()
    importer = ExcelImporter()

    @classmethod
    def _prior_successful_teacher_rows(cls, file_content, academic_year_id, *, exclude_task_id=None):
        """Find rows already applied from byte-identical persisted teacher workbooks.

        Failed rows remain eligible for correction/retry. A different workbook hash is
        treated as a new source version and is never skipped.
        """
        digest = hashlib.sha256(file_content).hexdigest()
        tasks = ImportTask.objects.filter(
            role=UserRole.TEACHER.value,
            academic_year_id=academic_year_id,
        ).exclude(file_path="").order_by("-id")
        if exclude_task_id is not None:
            tasks = tasks.exclude(pk=exclude_task_id)
        for previous in tasks[:100]:
            try:
                with default_storage.open(previous.file_path, "rb") as stream:
                    previous_content = stream.read()
            except (OSError, ValueError):
                continue
            if hashlib.sha256(previous_content).hexdigest() != digest:
                continue
            return dict(ImportLog.objects.filter(
                task=previous,
                status__in=(ImportRowStatus.SUCCESS.value, ImportRowStatus.PARTIAL.value),
            ).values_list("row_number", "created_user_id"))
        return {}

    @classmethod
    def preview_teacher_roster(cls, *, file_content, role, academic_year_id):
        if role != UserRole.TEACHER.value:
            raise BusinessException("资料预览仅支持导师 Excel", code=ErrorCode.PARAM_INVALID)
        rows = cls.parser.parse(file_content, role)
        if not cls.parser.detect_teacher_profile_update(file_content):
            from apps.users.models import User
            from apps.teachers.models import Major, TeacherProfile, TeacherQuota
            from apps.teachers.services import TeacherProfileService
            from apps.assignments.repositories import AdmissionRepository
            results = []
            for row in rows:
                number = str(row.get("teacher_number") or "").strip()
                account = User.all_objects.filter(username=number).first()
                profile = TeacherProfile.all_objects.filter(teacher_number=number).first()
                errors = RowValidator.validate(row, role)
                status, reason, changes = "ready", "", []
                if errors:
                    status, reason = "invalid", "; ".join(errors)
                elif account and account.role != UserRole.TEACHER.value:
                    status, reason = "account_role_mismatch", "工号对应账号不是导师账号"
                elif account and (account.deleted_at is not None or not account.is_active):
                    status, reason = "account_inactive", "账号已停用或删除，不自动恢复"
                elif account and (profile is None or profile.deleted_at is not None):
                    status, reason = "profile_missing", "导师档案不存在或已删除"
                elif profile and (account is None or profile.user_id != account.pk):
                    status, reason = "account_role_mismatch", "工号与登录账号关联不一致"
                elif account is None:
                    changes.append("teacher_account")
                    changes.append("teacher_profile")
                elif profile is None:
                    changes.append("teacher_profile")
                else:
                    reason = "已有账号仅更新有变化的非空资料；密码和账号状态保持不变"
                    for field, source in (("name", "name"), ("college", "college"), ("title", "title"),
                                          ("research_area", "research_area"), ("graduation_direction", "graduation_direction"),
                                          ("thesis_topic", "thesis_topic"), ("student_requirement", "student_requirement"),
                                          ("profile", "profile"), ("phone", "phone"), ("email", "email")):
                        value = str(row.get(source) or "").strip()
                        if value and value != str(getattr(profile, field) or "").strip():
                            changes.append(field)
                    majors_text = row.get("responsible_majors") or row.get("research_area") or ""
                    major_names = cls.importer._teacher_major_names(majors_text)
                    if major_names:
                        keys = [TeacherProfileService.normalize_major(item) for item in major_names]
                        if len(set(keys)) != len(keys) or Major.objects.filter(normalized_name__in=keys).count() != len(keys):
                            status, reason = "major_invalid", "负责专业有重复项或未匹配专业字典"
                        elif set(profile.majors.values_list("normalized_name", flat=True)) != set(keys):
                            changes.append("responsible_majors")
                    quota_text = str(row.get("max_quota") or "").strip()
                    if quota_text:
                        quota = TeacherQuota.objects.filter(
                            academic_year_id=academic_year_id, teacher_id=profile.user_id,
                            deleted_at__isnull=True,
                        ).first()
                        target = int(quota_text)
                        if quota is None or quota.max_quota != target:
                            if target < AdmissionRepository().count_by_teacher(profile.user_id, academic_year_id):
                                reason += "；名额低于当前录取数，本次保留原值"
                            else:
                                changes.append("max_quota")
                results.append({"row_number": row.get("_row_number"), "teacher_number": number,
                    "name": row.get("name"), "status": status, "reason": reason,
                    "action": "update_profile" if profile else "create_account_and_profile",
                    "changes": changes,
                    "title": row.get("title"),
                    "graduation_direction": row.get("graduation_direction"),
                    "thesis_topic": row.get("thesis_topic"),
                    "responsible_majors": cls.importer._teacher_major_names(
                        row.get("responsible_majors") or row.get("research_area")
                    ),
                    "max_quota": row.get("max_quota"),
                    "student_requirement": row.get("student_requirement"),
                    "profile_text": row.get("profile")})
            digest = hashlib.sha256(file_content).hexdigest()
            from django.core import signing
            token = signing.dumps({"sha256": digest, "role": role,
                "academic_year_id": int(academic_year_id)}, salt="teacher-roster-import-preview")
            return {"preview_token": token, "total_rows": len(rows),
                    "ready_count": sum(row["status"] == "ready" for row in results),
                    "exception_count": sum(row["status"] != "ready" for row in results), "rows": results}
        from apps.teachers.models import Major, TeacherProfile, TeacherQuota
        from apps.teachers.services import TeacherProfileService
        from apps.assignments.repositories import AdmissionRepository
        from apps.users.models import User

        seen = set()
        # A roster update is safe to apply more than once: rows are matched by
        # staff number and update the existing profile transactionally. Do not
        # suppress a re-import by workbook hash/row number; that would hide
        # corrections when the parser or field mapping has since been fixed.
        already_imported = {}
        results = []
        for row in rows:
            number = str(row.get("teacher_number") or "").strip()
            errors = RowValidator.validate(row, role)
            status, reason, changes = "ready", "", []
            if errors:
                status, reason = "invalid", "; ".join(errors)
            elif number in seen:
                status, reason = "duplicate", "文件内工号重复"
            seen.add(number)
            if status == "ready" and row.get("_row_number") in already_imported:
                status, reason = "already_imported", "同一文件该行已有成功记录，本次将跳过"
            profile = TeacherProfile.all_objects.filter(teacher_number=number).select_related("user").first()
            account = User.all_objects.filter(username=number).first() if profile is None else profile.user
            action = "update_profile"
            if status == "ready" and profile is None:
                if account is not None and account.role != UserRole.TEACHER.value:
                    status, reason = "account_role_mismatch", "工号对应用户名已被非教师账号使用，需管理员核实"
                elif account is not None and (account.deleted_at is not None or not account.is_active
                                              or account.status != UserStatus.ACTIVE.value):
                    status, reason = "account_inactive", "现有教师账号未启用或已软删除，保留账号状态并转管理员核实"
                else:
                    action = "create_profile" if account is not None else "create_account_and_profile"
                    changes.extend(["teacher_account" if account is None else "existing_account_profile",
                                    "teacher_profile"])
            if status == "ready" and profile is not None and profile.user.role != UserRole.TEACHER.value:
                status, reason = "account_role_mismatch", "工号对应账号不是教师角色，需管理员核实"
            if status == "ready" and profile is not None and profile.deleted_at is not None:
                action = "restore_profile_and_account" if (
                    profile.user.deleted_at is not None
                    and profile.user.status == UserStatus.USER_INACTIVE.value
                ) else "restore_profile"
                changes.append("restore_profile")
                if action == "restore_profile_and_account":
                    changes.append("restore_teacher_account")
            profile_text = str(row.get("profile") or "").strip()
            if status == "ready" and profile is not None:
                for field, source in (("name", "name"), ("title", "title"),
                                      ("graduation_direction", "graduation_direction"),
                                      ("thesis_topic", "thesis_topic"),
                                      ("student_requirement", "student_requirement"),
                                      ("profile", "profile")):
                    value = profile_text if source == "profile" else str(row.get(source) or "").strip()
                    if value and value != (getattr(profile, field) or ""):
                        changes.append(field)
                imported_topic = str(row.get("thesis_topic") or "").strip()
                if imported_topic and str(profile.research_area or "").strip() == imported_topic:
                    changes.append("legacy_research_area_clear")
                majors = cls.importer._teacher_major_names(row.get("responsible_majors"))
                if majors:
                    keys = [TeacherProfileService.normalize_major(name) for name in majors]
                    if len(set(keys)) != len(keys) or Major.objects.filter(normalized_name__in=keys).count() != len(keys):
                        status, reason = "major_invalid", "负责专业有重复项或未匹配专业字典"
                    elif set(profile.majors.values_list("normalized_name", flat=True)) != set(keys):
                        changes.append("responsible_majors")
                quota_text = str(row.get("max_quota") or "").strip()
                if quota_text:
                    current = TeacherQuota.objects.filter(academic_year_id=academic_year_id,
                        teacher_id=profile.user_id, deleted_at__isnull=True).first()
                    target = int(quota_text)
                    if current is None or current.max_quota != target:
                        admitted = AdmissionRepository().count_by_teacher(profile.user_id, academic_year_id)
                        if target < admitted:
                            reason = f"名额将保持原值：低于已录取人数 {admitted}"
                            changes.append("max_quota_held")
                        else:
                            changes.append("max_quota")
            elif status == "ready":
                changes.extend(field for field, source in (
                    ("name", "name"), ("title", "title"), ("graduation_direction", "graduation_direction"),
                    ("thesis_topic", "thesis_topic"),
                    ("student_requirement", "student_requirement"), ("profile", "profile"),
                ) if str(row.get(source) or "").strip())
                majors = cls.importer._teacher_major_names(row.get("responsible_majors"))
                if majors:
                    keys = [TeacherProfileService.normalize_major(name) for name in majors]
                    if len(set(keys)) != len(keys) or Major.objects.filter(normalized_name__in=keys).count() != len(keys):
                        status, reason = "major_invalid", "负责专业有重复项或未匹配专业字典"
                    else:
                        changes.append("responsible_majors")
                quota_text = str(row.get("max_quota") or "").strip()
                if quota_text:
                    changes.append("max_quota")
            if status in ("ready", "already_imported"):
                results.append({"row_number": row.get("_row_number"), "teacher_number": number,
                    "name": row.get("name"), "status": status, "reason": reason,
                    "action": action, "profile_id": profile.pk if profile is not None else None,
                    "changes": changes, "profile_text": profile_text,
                    "title": row.get("title"),
                    "graduation_direction": row.get("graduation_direction"),
                    "thesis_topic": row.get("thesis_topic"),
                    "responsible_majors": cls.importer._teacher_major_names(row.get("responsible_majors")),
                    "max_quota": row.get("max_quota"),
                    "student_requirement": row.get("student_requirement")})
            else:
                results.append({"row_number": row.get("_row_number"), "teacher_number": number,
                    "name": row.get("name"), "status": status, "reason": reason, "changes": []})
        digest = hashlib.sha256(file_content).hexdigest()
        from django.core import signing
        preview_token = signing.dumps({"sha256": digest, "role": role,
            "academic_year_id": int(academic_year_id)}, salt="teacher-roster-import-preview")
        return {"preview_token": preview_token, "total_rows": len(rows),
                "ready_count": sum(item["status"] == "ready" for item in results),
                "already_imported_count": sum(item["status"] == "already_imported" for item in results),
                "exception_count": sum(item["status"] not in ("ready", "already_imported") for item in results),
                "rows": results}

    @staticmethod
    def verify_teacher_preview(file_content, role, academic_year_id, token):
        from django.core import signing
        try:
            data = signing.loads(token, salt="teacher-roster-import-preview", max_age=3600)
        except signing.BadSignature as exc:
            raise BusinessException("预览已失效，请重新预览文件", code=ErrorCode.PARAM_INVALID) from exc
        expected = {"sha256": hashlib.sha256(file_content).hexdigest(), "role": role,
                    "academic_year_id": int(academic_year_id)}
        if data != expected:
            raise BusinessException("文件或学年已变化，请重新预览", code=ErrorCode.PARAM_INVALID)

    @classmethod
    def queue_upload(cls, *, file_content, file_name, file_size, role, academic_year_id, triggered_by, preview_token=None):
        """Persist the upload, domain task row, and durable worker envelope."""
        if role not in tuple(item.value for item in ImportTaskRole):
            raise BusinessException(f"不支持的导入类型: {role}", code=ErrorCode.PARAM_INVALID)
        if role == UserRole.TEACHER.value and cls.parser.detect_teacher_profile_update(file_content):
            if not preview_token:
                raise BusinessException("请先在页面完成资料预览，再确认导入", code=ErrorCode.PARAM_INVALID)
            cls.verify_teacher_preview(file_content, role, academic_year_id, preview_token)
        safe_name = os.path.basename(file_name).replace("\\", "_").replace("/", "_")
        stored = default_storage.save(
            f"imports/{uuid.uuid4().hex}_{safe_name}", ContentFile(file_content),
        )
        try:
            with transaction.atomic():
                task = cls.task_repository.create(
                    academic_year_id=academic_year_id, role=role,
                    status=ImportTaskStatus.PENDING.value, file_name=safe_name,
                    file_size=file_size, total_rows=0, success_count=0, failed_count=0,
                    started_at=None, triggered_by=triggered_by, file_path=stored,
                )
                from apps.durable_tasks.services import DurableTaskService
                DurableTaskService.enqueue(
                    "excel_import", {"import_task_id": task.pk},
                    f"excel-import:{task.pk}", requested_by=triggered_by,
                )
            return task
        except Exception:
            default_storage.delete(stored)
            raise

    @classmethod
    def process_queued_task(cls, import_task_id, *, heartbeat, cancelled):
        task = cls.task_repository.get_by_id(import_task_id)
        if task.status in (ImportTaskStatus.SUCCESS.value, ImportTaskStatus.PARTIAL.value):
            return {"import_task_id": task.pk, "status": task.status, "idempotent_replay": True}
        if task.status == ImportTaskStatus.CANCELLED.value:
            from apps.durable_tasks.services import TaskCancelled
            raise TaskCancelled()
        if not task.file_path:
            raise ValueError("导入文件丢失，无法恢复任务")
        with default_storage.open(task.file_path, "rb") as stream:
            file_content = stream.read()
        task = cls.task_repository.update(task, {
            "status": ImportTaskStatus.PROCESSING.value,
            "started_at": task.started_at or timezone.now(),
        })

        from apps.durable_tasks.services import TaskCancelled

        def checkpoint():
            if not heartbeat() or cancelled():
                raise TaskCancelled()

        try:
            rows = cls.parser.parse(file_content, task.role)
            cls.task_repository.update(task, {"total_rows": len(rows)})
            # Profile-roster rows are idempotent upserts keyed by teacher number.
            # A separate earlier task with identical bytes must not suppress this
            # task: the parser or field mapping may have since been corrected.
            # Retries of this same task remain idempotent through its row log,
            # which is committed atomically with each profile update.
            already_imported_rows = {}
            result = cls.importer.import_rows(
                task, rows, task.role, checkpoint=checkpoint,
                already_imported_rows=already_imported_rows,
            )
            final_status = cls._compute_final_status(result)
            task = cls.task_repository.update(task, {
                "status": final_status, "success_count": result.success_count,
                "failed_count": result.failed_count, "finished_at": timezone.now(),
            })
            return {"import_task_id": task.pk, "status": task.status,
                    "total_rows": task.total_rows, "success_count": task.success_count,
                    "failed_count": task.failed_count}
        except TaskCancelled:
            task = cls.task_repository.get_by_id(task.pk)
            task = cls.task_repository.update(task, {
                "status": ImportTaskStatus.CANCELLED.value,
                "finished_at": timezone.now(),
            })
            raise TaskCancelled(result={
                "import_task_id": task.pk,
                "status": task.status,
                "total_rows": task.total_rows,
                "success_count": task.success_count,
                "failed_count": task.failed_count,
            })
        except BusinessException as exc:
            task = cls.task_repository.get_by_id(task.pk)
            task = cls.task_repository.update(task, {
                "status": ImportTaskStatus.FAILED.value,
                "error_message": str(exc.detail)[:512], "finished_at": timezone.now(),
            })
            return {"import_task_id": task.pk, "status": task.status,
                    "error_message": task.error_message}
        except Exception as exc:
            task = cls.task_repository.get_by_id(task.pk)
            cls.task_repository.update(task, {
                "status": ImportTaskStatus.FAILED.value,
                "error_message": str(exc)[:512], "finished_at": timezone.now(),
            })
            raise

    @classmethod
    def upload_and_import(
        cls,
        file_content: bytes,
        file_name: str,
        file_size: int,
        role: int,
        academic_year_id: int,
        triggered_by,
    ) -> ImportTask:
        """上传 Excel 并执行导入

        Args:
            file_content: Excel 文件二进制内容
            file_name: 原始文件名
            file_size: 文件大小（字节）
            role: UserRole 枚举值
            academic_year_id: 学年 ID
            triggered_by: 触发管理员 User 实例

        Returns:
            ImportTask 实例（含最终状态和统计）
        """
        total_start = time.perf_counter()
        try:
            # 1. 校验角色
            if role not in (
                UserRole.STUDENT.value,
                UserRole.TEACHER.value,
                UserRole.ADMIN.value,
                ImportTaskRole.COMBINED.value,
            ):
                raise BusinessException(
                    f"不支持的角色: {role}",
                    code=ErrorCode.PARAM_INVALID,
                )

            # 2. 创建 import_task (status=PROCESSING) — upload 阶段
            upload_start = time.perf_counter()
            task = cls.task_repository.create(
                academic_year_id=academic_year_id,
                role=role,
                status=ImportTaskStatus.PROCESSING.value,
                file_name=file_name,
                file_size=file_size,
                total_rows=0,
                success_count=0,
                failed_count=0,
                started_at=timezone.now(),
                triggered_by=triggered_by,
            )
            MetricsService.record_excel_import(
                "upload", time.perf_counter() - upload_start
            )
            logger.info(
                "Import task created: id=%s, role=%s, file=%s",
                task.id, role, file_name,
            )

            try:
                # 3. 解析 Excel — parse 阶段
                parse_start = time.perf_counter()
                rows = cls.parser.parse(file_content, role)
                MetricsService.record_excel_import(
                    "parse", time.perf_counter() - parse_start
                )
                cls.task_repository.update(task, {"total_rows": len(rows)})

                # 4. 逐行导入 — write 阶段（含逐行校验，importer 内部记录 validate 耗时）
                write_start = time.perf_counter()
                batch_result: BatchImportResult = cls.importer.import_rows(
                    task, rows, role
                )
                MetricsService.record_excel_import(
                    "write", time.perf_counter() - write_start
                )
                # importer 内部累积的 validate 阶段耗时
                if batch_result.validate_duration > 0:
                    MetricsService.record_excel_import(
                        "validate", batch_result.validate_duration
                    )

                # 5. 更新任务状态和统计
                final_status = cls._compute_final_status(batch_result)
                cls.task_repository.update(
                    task,
                    {
                        "status": final_status,
                        "success_count": batch_result.success_count,
                        "failed_count": batch_result.failed_count,
                        "finished_at": timezone.now(),
                    },
                )

                logger.info(
                    "Import task finished: id=%s, status=%s, success=%s, failed=%s",
                    task.id, final_status,
                    batch_result.success_count, batch_result.failed_count,
                )

                # 重新获取任务（含最新状态）
                return cls.task_repository.get_by_id(task.id)

            except BusinessException as exc:
                # 解析失败等业务异常
                cls.task_repository.update(
                    task,
                    {
                        "status": ImportTaskStatus.FAILED.value,
                        "error_message": str(exc.detail)[:512],
                        "finished_at": timezone.now(),
                    },
                )
                logger.error(
                    "Import task failed: id=%s, error=%s", task.id, exc.detail
                )
                raise

            except Exception as exc:
                # 未预期异常
                cls.task_repository.update(
                    task,
                    {
                        "status": ImportTaskStatus.FAILED.value,
                        "error_message": str(exc)[:512],
                        "finished_at": timezone.now(),
                    },
                )
                logger.exception(
                    "Import task unexpected error: id=%s", task.id
                )
                raise BusinessException(
                    f"导入处理失败: {exc}",
                    code=ErrorCode.IMPORT_FILE_INVALID,
                ) from exc
        finally:
            MetricsService.record_excel_import(
                "total", time.perf_counter() - total_start
            )

    @classmethod
    def _compute_final_status(cls, batch_result: BatchImportResult) -> int:
        """根据批次结果计算最终任务状态"""
        if batch_result.success_count == 0:
            return ImportTaskStatus.FAILED.value
        if batch_result.failed_count > 0 or batch_result.partial_count > 0:
            return ImportTaskStatus.PARTIAL.value
        return ImportTaskStatus.SUCCESS.value

    @classmethod
    def generate_template(cls, role: int, mode: str | None = None) -> bytes:
        """生成 Excel 导入模板

        Args:
            role: UserRole 枚举值

        Returns:
            Excel 文件二进制内容
        """
        return ExcelTemplateGenerator.generate(role, mode=mode)

    @classmethod
    def generate_error_report(cls, task_id: int) -> bytes:
        """生成错误导出 Excel

        将任务的失败日志导出为 Excel，供管理员修正后重新导入。

        Args:
            task_id: 导入任务 ID

        Returns:
            Excel 文件二进制内容
        """
        task = cls.task_repository.get_by_id(task_id)
        failures = cls.log_repository.list_failures(task_id)

        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.title = "失败记录"

        # 表头
        ws.cell(row=1, column=1, value="行号")
        ws.cell(row=1, column=2, value="原始数据")
        ws.cell(row=1, column=3, value="失败原因")

        # 数据行
        for idx, log in enumerate(failures, start=2):
            ws.cell(row=idx, column=1, value=log.row_number)
            ws.cell(row=idx, column=2, value=log.row_data)
            ws.cell(row=idx, column=3, value=log.error_reason or "")

        # 列宽
        ws.column_dimensions["A"].width = 8
        ws.column_dimensions["B"].width = 60
        ws.column_dimensions["C"].width = 40

        buffer = BytesIO()
        wb.save(buffer)
        buffer.seek(0)
        return buffer.getvalue()
