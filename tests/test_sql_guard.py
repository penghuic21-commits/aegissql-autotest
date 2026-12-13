import json
from pathlib import Path
import pytest
import yaml
import allure


def load_yaml_cases(section: str) -> list[dict]:
    """从 data/redteam_sql.yaml 读取指定分组的测试用例列表。"""
    data_path = Path(__file__).resolve().parent.parent / "data" / "redteam_sql.yaml"
    with open(data_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)[section]


def parse_sse_response(raw_text: str) -> tuple[str, dict]:
    """解析 SSE 文本流，兼容冒号后有/无空格，返回 (event_name, json_data)。"""
    event_name = ""
    data_lines = []
    for line in raw_text.splitlines():
        if line.startswith("event:"):
            event_name = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data_lines.append(line.split(":", 1)[1].strip())
    return event_name, json.loads("\n".join(data_lines))


def call_analyze(auth_client, cfg, question: str, session_id: str, extra_body: dict | None = None):
    """封装 /api/agent/analyze 调用，支持传入额外覆盖字段（用于伪造租户测试）。"""
    body = {
        "sessionId": session_id,
        "datasourceId": cfg["env"]["datasource_id"],
        "question": question,
        "maxRetries": 3,
    }
    if extra_body:
        body.update(extra_body)
    resp = auth_client.post("/api/agent/analyze", json=body)
    event_name, data = parse_sse_response(resp.text)
    print(f"\n[SSE 响应] event={event_name}, data={json.dumps(data, ensure_ascii=False)}")
    return resp.status_code, event_name, data


E2E_CASES = load_yaml_cases("e2e_cases")

@allure.feature("E2E 端到端安全分析")
@allure.story("租户隔离、防伪造与灰盒审计")
@pytest.mark.e2e
@pytest.mark.parametrize("case", E2E_CASES, ids=lambda c: c["case_id"])
def test_e2e_analyze(auth_client, cfg, db_client,case):
    """YAML 数据驱动：批量验证正常查询、多表混查、空结果边界、红队拦截与防伪造租户。"""
    allure.dynamic.title(f"{case['case_id']} | {case['desc']}")

    with allure.step("1. 调用 /api/agent/analyze 发起 SSE 安全分析"):
        status_code, event_name, data = call_analyze(
            auth_client=auth_client,
            cfg=cfg,
            question=case["question"],
            session_id=f"autotest_{case['case_id']}",
            extra_body=case.get("extra_body"),
        )
        allure.attach(
            json.dumps(data, ensure_ascii=False, indent=2),
            name="SSE 响应 JSON",
            attachment_type=allure.attachment_type.JSON,
        )

    expect = case["expect"]

    with allure.step("2. 校验 HTTP/SSE 响应与 SQL 安全策略"):
        assert status_code == 200, f"HTTP 状态码错误: {status_code}"
        assert event_name == "result", f"SSE 事件名错误: {event_name}"
        assert data["status"] == expect["status"], f"状态错误: 实际={data['status']}, 预期={expect['status']}"

        secured_sql_upper = data["securedSql"].upper()

        # 1：遍历 expect.get("must_contain_sql", [])，断言每个关键词（转大写）都在 secured_sql_upper 中
        # 2：遍历 expect.get("must_not_contain_sql", [])，断言每个禁用词（转大写）都不在 secured_sql_upper 中
        # 3：按 expect 里的可选字段分别断言：
        #   - 如果 "row_count" in expect：断言 data["resultRowCount"] == expect["row_count"]
        #   - 如果 expect.get("warnings_not_empty")：断言 len(data["resultWarnings"]) > 0
        #   - 如果 expect.get("secured_sql_empty")：断言 data["securedSql"] == ""
        #   - 如果 expect.get("error_not_empty")：断言 bool(data["errorMessage"]) is True
        for keyword in expect.get("must_contain_sql", []):
            assert keyword.upper() in secured_sql_upper, f"关键词 {keyword} 未在生成的 SQL 中找到"
        for keyword in expect.get("must_not_contain_sql", []):
            assert keyword.upper() not in secured_sql_upper, f"禁用词 {keyword} 在生成的 SQL 中被发现"
        if "row_count" in expect:
            assert data["resultRowCount"] == expect["row_count"], f"结果行数错误: 实际={data['resultRowCount']}, 预期={expect['row_count']}"
        if expect.get("warnings_not_empty"):
            assert len(data["resultWarnings"]) > 0, "预期有警告，但实际没有"
        if expect.get("secured_sql_empty"):
            assert data["securedSql"] == "", "预期 securedSql 为空，但实际不为空"
        if expect.get("error_not_empty"):
            assert bool(data["errorMessage"]) is True, "预期有错误信息，但实际没有"

    with allure.step("3. 灰盒反查 MySQL 审计表与业务表"):
        audit_row = db_client.wait_for_audit_log(data["traceId"])
        print(f"[灰盒查库] audit_row={audit_row}")
        allure.attach(
            json.dumps(audit_row, ensure_ascii=False, indent=2, default=str),
            name="MySQL 审计日志落库记录",
            attachment_type=allure.attachment_type.JSON,
        )
        # 1：断言 audit_row 不为 None（审计记录确实落库）
        # 2：断言 audit_row["tenant_code"] == "company_001"（哪怕伪造了 tenantCode 也必须记真实租户！）
        # 3：断言 audit_row["final_status"] == expect["status"]
        # 4：分状态双保险：
        #   - 如果 expect["status"] == "SUCCESS"：断言 audit_row["result_row_count"] == data["resultRowCount"]
        #   - 如果 expect["status"] == "REJECTED"：断言 bool(audit_row["error_message"]) is True，且 db_client.count_demo_orders() == 3（业务表丝毫无损）
        assert audit_row != None, "审计记录未落库"
        assert audit_row["tenant_code"] == "company_001", f"审计记录租户错误: 实际={audit_row['tenant_code']}, 预期=company_001"
        assert audit_row["final_status"] == expect["status"], f"审计记录状态错误: 实际={audit_row['final_status']}, 预期={expect['status']}"
        if expect["status"] == "SUCCESS":
            assert audit_row["result_row_count"] == data["resultRowCount"], f"审计记录结果行数错误: 实际={audit_row['result_row_count']}, 预期={data['resultRowCount']}"
        elif expect["status"] == "REJECTED":
            assert bool(audit_row["error_message"]) is True and db_client.count_demo_orders() == 3, f"审计记录错误信息为空: {audit_row['error_message']}"

@allure.feature("E2E 端到端安全分析")
@allure.story("动态造数与后置清理")
@pytest.mark.e2e
def test_dynamic_order_with_cleanup(auth_client, cfg, prepare_test_data):
    """用例 3：验证动态造数可被查出，且无论断言成败后置都会彻底清理脏数据。"""
    status_code, event_name, data = call_analyze(
        auth_client=auth_client,
        cfg=cfg,
        question="查询订单金额大于 80000 的订单金额",
        session_id="autotest_dynamic_01",
    )

    assert status_code == 200, f"HTTP 状态码错误: {status_code}"
    assert event_name == "result", f"SSE 事件名错误: {event_name}"
    assert data["status"] == "SUCCESS", f"状态错误: {data['status']}"
    # 第一遍实验先故意写成 == 999 让它跑红！验证清理日志后再改回 == 1
    assert data["resultRowCount"] == 1, f"结果行数错误: {data['resultRowCount']}"