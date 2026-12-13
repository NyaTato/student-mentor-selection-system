import pytest
from django.utils import timezone

from apps.assignments.models import AutoAssignmentLog
from apps.common.enums import SystemStateValue, UserRole
from apps.durable_tasks.models import DurableTask, TaskState
from apps.system.models import SystemState


@pytest.mark.django_db
def test_auto_assignment_api_queues_and_is_idempotent(academic_year, admin_user, api_client):
    SystemState.objects.create(
        academic_year=academic_year,
        current_state=SystemStateValue.AUTO_ASSIGN.value,
        state_changed_at=timezone.now(),
    )
    api_client.force_authenticate(user=admin_user)
    url = "/api/v2/assignments/auto-assign/run/"
    payload = {"academic_year": academic_year.pk}

    first = api_client.post(url, payload, format="json")
    second = api_client.post(url, payload, format="json")

    assert first.status_code == 202
    assert first.data["data"]["task_id"]
    assert second.status_code == 409
    assert DurableTask.objects.filter(task_type="auto_assignment", status=TaskState.PENDING).count() == 1
    assert not AutoAssignmentLog.objects.filter(academic_year=academic_year).exists()
    DurableTask.objects.filter(pk=first.data["data"]["task_id"]).update(status=TaskState.SUCCESS)
    duplicate_after_completion = api_client.post(url, payload, format="json")
    assert duplicate_after_completion.status_code == 409
