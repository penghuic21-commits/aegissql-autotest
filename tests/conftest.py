from pathlib import Path
import httpx
import pytest
import yaml
import pymysql

from utils.db_client import DBClient


@pytest.fixture(scope="session")
def cfg() -> dict:
    """读取全局配置文件 config/config.yaml，整个测试会话只读一次。"""
    config_path = Path(__file__).resolve().parent.parent / "config" / "config.yaml"
    with open(config_path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


@pytest.fixture(scope="session")
def auth_client(cfg: dict):
    """会话级鉴权客户端：全局只签发 1 次 JWT，所有用例复用同一个 httpx.Client 连接池。"""
    env = cfg["env"]
    resp = httpx.post(f"{env['base_url']}/dev/auth/token", timeout=10)
    assert resp.status_code == 200, f"获取 JWT 失败: {resp.text}"
    token = resp.json()["accessToken"]

    print("\n[Fixture-Session] 已获取 JWT，创建全局复用 auth_client")
    client = httpx.Client(
        base_url=env["base_url"],
        headers={"Authorization": f"Bearer {token}"},
        timeout=env["timeout"],
    )
    try:
        yield client
    finally:
        client.close()
        print("\n[Fixture-Session] 已关闭全局 auth_client")

@pytest.fixture(scope="function")
def prepare_test_data(cfg: dict):
    """函数级造数/清数夹具：用例前插入专属测试订单，用例结束后（无论成败）强制清理。"""
    db_cfg = cfg["mysql"]
    test_order_id = 990001
    test_amount = 88888.88

    conn = pymysql.connect(
        host=db_cfg["host"],
        port=db_cfg["port"],
        user=db_cfg["user"],
        password=db_cfg["password"],
        database=db_cfg["demo_db"],
        charset="utf8mb4",
        autocommit=True,
    )
    try:
        with conn.cursor() as cur:
            # 前置幂等清理：防止上次进程异常强杀残留主键冲突
            cur.execute("DELETE FROM orders WHERE id = %s", (test_order_id,))
            cur.execute(
                """
                INSERT INTO orders (id, tenant_id, user_id, config_id, order_amount)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (test_order_id, "tenant_001", 1, 1, test_amount),
            )
        print(f"\n[Fixture-Function] 前置造数完成：orders.id={test_order_id}, amount={test_amount}")

        # 把测试数据交给测试用例
        yield {"order_id": test_order_id, "amount": test_amount}
    finally:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM orders WHERE id = %s", (test_order_id,))
            cur.execute("SELECT COUNT(*) FROM orders WHERE id = %s", (test_order_id,))
            remain = cur.fetchone()[0]
        conn.close()
        print(f"\n[Fixture-Function] 后置清数完成：orders.id={test_order_id}，库中残留行数={remain}")

@pytest.fixture(scope="session")
def db_client(cfg: dict):
    """会话级灰盒数据库客户端。"""
    client = DBClient(cfg["mysql"])
    try:
        yield client
    finally:
        client.close()