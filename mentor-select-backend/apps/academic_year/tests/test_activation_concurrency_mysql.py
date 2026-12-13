from __future__ import annotations

import threading

import pytest
from django.db import close_old_connections, connection

from apps.academic_year.models import AcademicYear
from apps.academic_year.services import AcademicYearService
from apps.common.enums import AcademicYearStatus

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(
        connection.vendor != "mysql",
        reason="MySQL row locks are required to verify activation serialization",
    ),
]


def test_concurrent_activations_keep_exactly_one_active_year():
    """MySQL lacks conditional unique constraints; the service row lock preserves the invariant."""
    AcademicYear.objects.create(
        name="2025-2026",
        start_year=2025,
        end_year=2026,
        status=AcademicYearStatus.ACTIVE.value,
    )
    first = AcademicYear.objects.create(name="2026-2027", start_year=2026, end_year=2027)
    second = AcademicYear.objects.create(name="2027-2028", start_year=2027, end_year=2028)

    barrier = threading.Barrier(2)
    results: list[tuple[str, str | None]] = [("", None), ("", None)]

    def activate(index: int, academic_year_id: int) -> None:
        close_old_connections()
        try:
            barrier.wait(timeout=15)
            AcademicYearService().activate(academic_year_id)
            results[index] = ("ok", None)
        except Exception as exc:  # database/lock failures must fail the assertion below
            results[index] = ("error", f"{type(exc).__name__}: {exc}")
        finally:
            close_old_connections()

    threads = [
        threading.Thread(target=activate, args=(0, first.id)),
        threading.Thread(target=activate, args=(1, second.id)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert all(not thread.is_alive() for thread in threads), "activation thread timed out"
    assert results == [("ok", None), ("ok", None)], results
    assert AcademicYear.objects.filter(status=AcademicYearStatus.ACTIVE.value).count() == 1
