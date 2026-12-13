from django.apps import AppConfig


class DurableTasksConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.durable_tasks"
    verbose_name = "持久化后台任务"
