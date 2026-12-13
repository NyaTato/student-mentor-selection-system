def run_auto_assignment_task(payload, *, heartbeat, cancelled):
    from apps.durable_tasks.services import TaskCancelled
    from apps.assignments.services import AutoAssignmentService
    from apps.common.enums import AutoAssignmentStatus
    from apps.common.exceptions import BusinessException
    from apps.assignments.models import AutoAssignmentLog

    year_id = int(payload["academic_year_id"])
    running_logs = AutoAssignmentLog.objects.filter(
        academic_year_id=year_id, status=AutoAssignmentStatus.RUNNING.value,
    )
    durable_task_id = payload.get("durable_task_id")
    if durable_task_id is not None:
        running_logs = running_logs.exclude(durable_task_id=durable_task_id)
    if running_logs.exists():
        raise BusinessException("该学年已有自动分配批次正在执行")
    result = AutoAssignmentService.run(
        academic_year_id=year_id,
        triggered_by=payload.get("triggered_by"),
        heartbeat=heartbeat,
        cancelled=cancelled,
        durable_task_id=payload.get("durable_task_id"),
        execution_task_id=payload.get("execution_task_id"),
    )
    summary = {
        "log_id": result.log_id, "academic_year_id": year_id,
        "total_unassigned": result.total_unassigned,
        "assigned_count": result.assigned_count, "failed_count": result.failed_count,
        "is_all_assigned": result.is_all_assigned,
    }
    # AutoAssignmentService commits each student atomically. A cancellation
    # observed between students stops future writes but preserves committed
    # admissions; return the committed counts with the CANCELLED task outcome.
    if result.cancelled:
        raise TaskCancelled(result=summary)
    return summary
