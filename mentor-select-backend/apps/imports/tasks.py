"""Excel 导入任务适配层。

生产导入队列由 MySQL Durable Worker 领取，不能从这个旧 Celery 入口
伪造成功状态；真正的执行入口是 ``run_import_task``。
"""
from __future__ import annotations

from celery import shared_task

from apps.common.enums import ImportTaskStatus
from apps.common.logger import get_logger
from apps.imports.repositories import ImportTaskRepository
from apps.monitoring.decorators import track_time

logger = get_logger("imports.tasks")


def run_import_task(payload, *, heartbeat, cancelled):
    """Durable worker entry point; unlike the legacy Celery stub it executes work."""
    from apps.imports.services import ExcelImportService
    return ExcelImportService.process_queued_task(
        payload["import_task_id"], heartbeat=heartbeat, cancelled=cancelled,
    )


@shared_task(bind=True, name="imports.process_excel_import")
@track_time(metric_type="celery")
def process_excel_import(self, task_id: int):
    """兼容旧 Celery 调用者；只报告已完成任务，拒绝假成功。"""
    logger.info("Excel import task started: task_id=%s", task_id)

    task_repo = ImportTaskRepository()

    try:
        task = task_repo.get_by_id_or_none(task_id)
        if task is None:
            logger.error("Import task not found: task_id=%s", task_id)
            return {"task_id": task_id, "status": "not_found"}

        # 如果任务已完成或失败，不再重复处理
        completed_statuses = (
            ImportTaskStatus.SUCCESS.value,
            ImportTaskStatus.PARTIAL.value,
            ImportTaskStatus.FAILED.value,
        )
        if task.status in completed_statuses:
            logger.warning("Import task already completed: task_id=%s, status=%s", task_id, task.status)
            return {"task_id": task_id, "status": "already_completed"}

        logger.error("Legacy Celery import entry point is disabled: task_id=%s", task_id)
        return {"task_id": task_id, "status": "durable_worker_required"}

    except Exception as exc:
        logger.error("Excel import task failed: task_id=%s, error=%s", task_id, exc)
        # 更新任务状态为失败（通过 Repository）
        try:
            task = task_repo.get_by_id_or_none(task_id)
            if task is not None:
                task_repo.update(task, {"status": ImportTaskStatus.FAILED.value})
        except Exception as update_exc:
            logger.error("Failed to update task status: task_id=%s, error=%s", task_id, update_exc)

        raise
