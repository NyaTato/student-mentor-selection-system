from importlib import import_module

from apps.durable_tasks.models import DurableTask
from apps.durable_tasks.services import DurableTaskService, TaskCancelled


HANDLERS = {
    "excel_import": "apps.imports.tasks.run_import_task",
    "auto_assignment": "apps.assignments.tasks.run_auto_assignment_task",
    "first_round_auto_admission": "apps.applications.tasks.run_first_round_auto_admission_task",
}


def run_once(worker_id, lease_seconds=60):
    DurableTaskService.recover_expired()
    task = DurableTaskService.claim(worker_id, lease_seconds=lease_seconds)
    if task is None:
        return False
    handler_path = HANDLERS.get(task.task_type)
    if handler_path is None:
        DurableTaskService.finish(task.pk, task.execution_token, error=f"Unknown task type: {task.task_type}")
        return True
    module_name, function_name = handler_path.rsplit(".", 1)
    handler = getattr(import_module(module_name), function_name)
    root_task_id = task.pk
    parent_id = task.retry_of_id
    while parent_id:
        parent = DurableTask.objects.only("id", "retry_of_id").get(pk=parent_id)
        root_task_id = parent.pk
        parent_id = parent.retry_of_id
    payload = dict(task.payload)
    payload.setdefault("durable_task_id", root_task_id)
    payload["execution_task_id"] = task.pk
    try:
        result = handler(
            payload,
            heartbeat=lambda: DurableTaskService.heartbeat(task.pk, task.execution_token, lease_seconds),
            cancelled=lambda: DurableTaskService.cancellation_requested(task.pk, task.execution_token),
        )
        DurableTaskService.finish(task.pk, task.execution_token, result=result)
    except TaskCancelled as exc:
        DurableTaskService.finish(
            task.pk, task.execution_token, result=exc.result,
            error=str(exc) or "Cancelled at a safe execution checkpoint",
            cancelled=True,
        )
    except Exception as exc:
        DurableTaskService.finish(task.pk, task.execution_token, error=exc)
    return True
