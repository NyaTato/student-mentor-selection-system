from django.urls import path

from apps.durable_tasks.views import DurableTaskControlView, DurableTaskListView

urlpatterns = [
    path("", DurableTaskListView.as_view(), name="durable-task-list"),
    path("<int:task_id>/<str:action>/", DurableTaskControlView.as_view(), name="durable-task-control"),
]
