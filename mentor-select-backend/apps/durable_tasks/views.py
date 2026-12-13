from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView
from django.db import transaction

from apps.common.permissions import IsAdmin
from apps.common.response import ApiResponse
from apps.durable_tasks.models import DurableTask
from apps.durable_tasks.serializers import DurableTaskSerializer
from apps.durable_tasks.services import DurableTaskService


class DurableTaskListView(APIView):
    permission_classes = [IsAuthenticated, IsAdmin]

    def get(self, request):
        queryset = DurableTask.objects.select_related("requested_by").prefetch_related("attempts").all()
        task_type = request.query_params.get("task_type")
        status = request.query_params.get("status")
        import_task_id = request.query_params.get("import_task_id")
        if task_type:
            queryset = queryset.filter(task_type=task_type)
        if status:
            queryset = queryset.filter(status=status)
        if import_task_id:
            try:
                import_task_id = int(import_task_id)
            except (TypeError, ValueError):
                return ApiResponse.error(message="导入任务 ID 无效")
            if import_task_id <= 0:
                return ApiResponse.error(message="导入任务 ID 无效")
            queryset = queryset.filter(payload__import_task_id=import_task_id)
        queryset = queryset.order_by("-created_at", "-id")
        return ApiResponse.success(data=DurableTaskSerializer(queryset[:200], many=True).data)


class DurableTaskControlView(APIView):
    permission_classes = [IsAuthenticated, IsAdmin]

    def post(self, request, task_id, action):
        try:
            if action == "cancel":
                with transaction.atomic():
                    task = DurableTaskService.cancel(task_id)
                    if task.task_type == "excel_import" and task.status == "CANCELLED":
                        from apps.common.enums import ImportTaskStatus
                        from apps.imports.models import ImportTask
                        ImportTask.objects.filter(
                            pk=task.payload.get("import_task_id"),
                            status=ImportTaskStatus.PENDING.value,
                        ).update(status=ImportTaskStatus.CANCELLED.value, finished_at=task.finished_at)
            elif action == "retry":
                task = DurableTaskService.retry(task_id, requested_by=request.user)
            else:
                return ApiResponse.error(message="不支持的任务操作")
        except DurableTask.DoesNotExist:
            return ApiResponse.error(message="任务不存在", http_status_code=404)
        except ValueError as exc:
            return ApiResponse.error(message=str(exc), http_status_code=409)
        return ApiResponse.success(data=DurableTaskSerializer(task).data, message="任务操作已记录")
