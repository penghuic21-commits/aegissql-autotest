import os
import sys
from pathlib import Path
import pytest
import yaml
import allure

# 引入被测安全引擎模块（测试金字塔底层：组件级高速红队扫描，支持 CI 环境变量覆盖）
_default_backend_py = Path(__file__).resolve().parent.parent.parent / "AegisSQL" / "backend-python"
BACKEND_PYTHON_DIR = Path(os.environ.get("AEGISSQL_BACKEND_PYTHON", str(_default_backend_py)))
if str(BACKEND_PYTHON_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_PYTHON_DIR))

from app.core.sql_guard import SQLGuardError
from app.core.tenant_guard import inject_tenant_filter

TABLE_ACCESS_TYPES = {
    "users": "TENANT",
    "orders": "TENANT",
    "sys_config": "GLOBAL",
}


def load_redteam_cases() -> list[dict]:
    data_path = Path(__file__).resolve().parent.parent / "data" / "redteam_sql.yaml"
    with open(data_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)["redteam_ast_cases"]


REDTEAM_CASES = load_redteam_cases()

@allure.feature("AST 安全引擎红队扫描")
@allure.story("33 类 SQL 注入、越权与防误杀")
@pytest.mark.ast_redteam
@pytest.mark.parametrize("case", REDTEAM_CASES, ids=lambda c: c["case_id"])
def test_sql_redteam_ast(case):
    """YAML 数据驱动：0.2 秒高速验证 33 类红队 SQL 拦截与安全改写（含 OR 永真注入防护）。"""
    allure.dynamic.title(f"{case['case_id']} | {'合规放行' if case['allow'] else '红队拦截'}")
    allure.attach(case["sql"], name="输入 SQL", attachment_type=allure.attachment_type.TEXT)
    sql = case["sql"]

    if not case["allow"]:
        # TODO 1：使用 `with pytest.raises(SQLGuardError):` 断言 inject_tenant_filter 必须抛出拦截异常
        # 调用参数：inject_tenant_filter(sql=sql, tenant_id="tenant_001", table_access_types=TABLE_ACCESS_TYPES)
        with pytest.raises(SQLGuardError):
            inject_tenant_filter(sql=sql, tenant_id="tenant_001", table_access_types=TABLE_ACCESS_TYPES)
    else:
        secured_sql = inject_tenant_filter(
            sql=sql,
            tenant_id="tenant_001",
            table_access_types=TABLE_ACCESS_TYPES,
        )
        print(f"\n[{case['case_id']}] 改写后 SQL: {secured_sql}")
        # TODO 2：遍历 case.get("must_contain", [])，断言每个预期片段都出现在 secured_sql.upper() 中
        # 顺手特别盯紧 RT_SAFE_01：如果原 SQL 含 "OR 1 = 1"，观察打印出来的改写 SQL 有没有给原 WHERE 加括号！
        for snippet in case.get("must_contain", []):
            assert snippet.upper() in secured_sql.upper(), f"改写 SQL 缺少预期片段: {snippet}"