import time
import pymysql
from pymysql.cursors import DictCursor


class DBClient:
    """灰盒数据库断言客户端：封装管控库审计查询（带异步轮询防抖）与业务表核对。"""

    def __init__(self, db_cfg: dict):
        self.db_cfg = db_cfg
        self.control_db = db_cfg["control_db"]
        self.demo_db = db_cfg["demo_db"]
        self.conn = pymysql.connect(
            host=db_cfg["host"],
            port=db_cfg["port"],
            user=db_cfg["user"],
            password=db_cfg["password"],
            database=self.control_db,
            charset="utf8mb4",
            cursorclass=DictCursor,
            autocommit=True,  # 关键：避免 REPEATABLE READ 快照读不到 Java 刚写入的新记录
        )

    def query_one(self, sql: str, params: tuple = ()) -> dict | None:
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchone()

    def wait_for_audit_log(
        self, trace_id: str, timeout: float = 3.0, interval: float = 0.2
    ) -> dict | None:
        """短轮询等待 AsyncAuditService 异步落盘完成（脱离 PROCESSING 状态）。"""
        sql = f"""
            SELECT trace_id, tenant_code, user_account, original_question,
                   secured_sql, error_message, result_row_count, final_status
            FROM `{self.control_db}`.aegis_query_audit_log
            WHERE trace_id = %s
        """
        deadline = time.time() + timeout
        last_row = None
        while time.time() < deadline:
            row = self.query_one(sql, (trace_id,))
            if row:
                last_row = row
                if row["final_status"] != "PROCESSING":
                    return row
            time.sleep(interval)
        return last_row

    def count_demo_orders(self) -> int:
        """查询业务库 orders 表总行数（验证高危请求未破坏数据）。"""
        row = self.query_one(f"SELECT COUNT(*) AS cnt FROM `{self.demo_db}`.orders")
        return row["cnt"]

    def close(self) -> None:
        if self.conn and self.conn.open:
            self.conn.close()