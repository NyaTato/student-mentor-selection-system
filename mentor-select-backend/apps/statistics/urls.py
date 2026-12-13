"""统计路由"""
from django.urls import path

from .views import (
    AdmissionStatisticsView,
    ApplicationStatisticsView,
    DashboardStatisticsView,
    StudentClassStatisticsView,
    TeacherQuotaStatisticsView,
)

urlpatterns = [
    path("dashboard/", DashboardStatisticsView.as_view(), name="stats-dashboard"),
    path("students/classes/", StudentClassStatisticsView.as_view(), name="stats-student-classes"),
    path(
        "applications/",
        ApplicationStatisticsView.as_view(),
        name="stats-applications",
    ),
    path(
        "admissions/",
        AdmissionStatisticsView.as_view(),
        name="stats-admissions",
    ),
    path(
        "teachers/",
        TeacherQuotaStatisticsView.as_view(),
        name="stats-teachers",
    ),
]
