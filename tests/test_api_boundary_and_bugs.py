from pathlib import Path
import httpx
import pytest
import yaml
import json
import allure


def load_boundary_cases() -> list[dict]:
    data_path = Path(__file__).resolve().parent.parent / "data" / "redteam_sql.yaml"
    with open(data_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)["boundary_and_bug_cases"]


BOUNDARY_CASES = load_boundary_cases()

@allure.feature("网关鉴权与入参边界")
@allure.story("非法入参、越权与源码真 Bug 探针")
@pytest.mark.api_boundary
@pytest.mark.parametrize("case", BOUNDARY_CASES, ids=lambda c: c["case_id"])
def test_api_boundary_and_bugs(auth_client, cfg, case):
    """YAML 数据驱动：黑盒测试鉴权拦截、入参边界破坏与 Day 1 源码真 Bug 探针。"""
    allure.dynamic.title(f"{case['case_id']} | {case['desc']}")
    env = cfg["env"]
    mode = case["auth_mode"]
    body = case["body"]

    if mode == "valid":
        resp = auth_client.post("/api/agent/analyze", json=body)
    elif mode == "none":
        resp = httpx.post(f"{env['base_url']}/api/agent/analyze", json=body, timeout=15)
    elif mode == "invalid":
        resp = httpx.post(
            f"{env['base_url']}/api/agent/analyze",
            headers={"Authorization": "Bearer fake.invalid.jwt.token"},
            json=body,
            timeout=15,
        )
    elif mode == "python_direct_no_token":
        resp = httpx.post(
            f"{env['python_url']}/api/agent/analyze",
            json=body,
            timeout=env["timeout"],
        )
    else:
        raise ValueError(f"未知的 auth_mode: {mode}")

    print(f"\n[{case['case_id']}] HTTP={resp.status_code}, body={resp.text[:200]}")

    allure.attach(
        json.dumps(body, ensure_ascii=False, indent=2),
        name="请求 Body",
        attachment_type=allure.attachment_type.JSON,
    )
    allure.attach(
        f"HTTP {resp.status_code}\n{resp.text}",
        name="实际 HTTP 响应",
        attachment_type=allure.attachment_type.TEXT,
    )
    #1：断言 resp.status_code != 500（客户端任何非法输入绝不允许打崩服务端返回 500）
    #2：断言 resp.status_code in case["expect_status_codes"]（带清晰中文报错信息）
    assert resp.status_code != 500, f"服务端异常崩溃: {resp.text}"
    assert resp.status_code in case["expect_status_codes"], f"状态码不在预期范围: {resp.status_code}, 预期={case['expect_status_codes']}"