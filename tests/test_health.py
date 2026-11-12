from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)

def test_health():
    """测试 /api/health 接口返回正确"""
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert "version" in response.json()