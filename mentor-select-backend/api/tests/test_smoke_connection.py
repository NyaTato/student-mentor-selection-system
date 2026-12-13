"""数据库健康检查通过 Django connection API 验证连接可用性。"""
from importlib import import_module
from unittest.mock import Mock


def test_smoke_reports_degraded_when_connection_is_unusable(api_client, monkeypatch):
    smoke_module = import_module("api.views.smoke")
    database = Mock()
    database.is_usable.return_value = False
    monkeypatch.setattr(smoke_module, "connections", {"default": database})

    response = api_client.get("/api/v2/smoke")

    assert response.status_code == 200
    assert response.json()["status"] == "degraded"
    assert response.json()["checks"]["db"] == "fail"
    database.ensure_connection.assert_called_once_with()
    database.is_usable.assert_called_once_with()
