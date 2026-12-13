"""在 SQLite 私有临时库中比较单个联合索引对四种查询的影响。"""

import random
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta
from statistics import median

from database import SCHEMA_PATH, get_connection

SEED = 5484
WARMUPS = 2
REPEATS = 9

# 仅使用代码中固定的 DDL，不接受外部传入的索引字段。
STAGES = [
    ("A", None),
    ("B", "user_id, created_at DESC"),
    ("C", "user_id, created_at DESC, task_id DESC"),
    ("D", "user_id, status"),
    ("E", "status, user_id"),
]


def load_data(conn: sqlite3.Connection) -> None:
    """固定时间起点、随机种子和插入顺序，每两条任务模拟同一批次。"""
    rng = random.Random(SEED)
    users = [f"u{i:04d}" for i in range(1000)]
    start = datetime(2026, 1, 1)
    statuses = ("completed", "failed", "pending", "cancelled", "pending_approval", "running")
    weights = (65, 12, 10, 6, 5, 2)

    def tasks():
        for batch in range(50_000):
            user = rng.choice(users)
            created = start + timedelta(seconds=rng.randrange(90 * 86400))
            for offset in range(2):
                task_id = f"t{2 * batch + offset:06d}"
                status = rng.choices(statuses, weights=weights)[0]
                yield task_id, user, f"dev{rng.randrange(200):03d}", status, str(created)

    with conn:
        conn.executemany(
            "INSERT INTO users (user_id, username, created_at) VALUES (?, ?, ?)",
            ((user, "模拟用户" + user, str(start)) for user in users),
        )
        conn.executemany(
            """INSERT INTO diagnosis_tasks (task_id, user_id, device_id, status, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            tasks(),
        )


def measure(conn: sqlite3.Connection, sql: str, params: tuple) -> tuple[list, float]:
    """完整取回结果，计时不含预热、查询计划输出和结果比较。"""
    for _ in range(WARMUPS):
        conn.execute(sql, params).fetchall()
    samples = []
    for _ in range(REPEATS):
        start = time.perf_counter()
        rows = conn.execute(sql, params).fetchall()
        samples.append((time.perf_counter() - start) * 1000)
    return rows, median(samples)


def compare(conn: sqlite3.Connection, user: str) -> None:
    queries = {
        1: ("SELECT * FROM diagnosis_tasks WHERE task_id = ?", ("t050000",)),
        2: ("""SELECT * FROM diagnosis_tasks WHERE user_id = ?
               ORDER BY created_at DESC, task_id DESC LIMIT ?""", (user, 20)),
        3: ("SELECT * FROM diagnosis_tasks WHERE user_id = ? AND status = ?", (user, "running")),
        4: ("SELECT * FROM diagnosis_tasks WHERE status = ?", ("running",)),
    }
    baseline = {}
    plans = {}
    for stage, columns in STAGES:
        conn.execute("DROP INDEX IF EXISTS idx_demo")
        if columns:
            conn.execute(f"CREATE INDEX idx_demo ON diagnosis_tasks ({columns})")
        print(f"\n阶段 {stage}，额外索引：" + (f"idx_demo ({columns})" if columns else "无"))
        for number, (sql, params) in queries.items():
            plan = conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()
            details = " | ".join(row[3] for row in plan)
            plans[stage, number] = details
            rows, elapsed = measure(conn, sql, params)
            # 仅查询②要求输出顺序。其他查询按完整行排序后比较，保留重复项。
            result = rows if number == 2 else sorted(rows)
            if stage == "A":
                baseline[number] = result
            elif result != baseline[number]:
                raise AssertionError(f"阶段 {stage} 查询 {number} 与基线结果不同")
            print(f"  Q{number}  {len(rows):4d} 行  {elapsed:9.4f} ms  {details}")

    print("\n所有阶段的四组结果与基线一致。")
    print("Q1 主键自带索引，基线计划：", plans["A", 1])
    for stage in ("B", "C"):
        extra = "仍需临时排序" if "TEMP B-TREE" in plans[stage, 2] else "未见临时排序"
        print(f"Q2 阶段 {stage}：{extra}")
    print("Q2 同一时间内还需 task_id 降序，两列索引未指定这一顺序。")
    print("Q3 同时等值匹配两列，可使用两种列序。Q4 只按 status 查，阶段 E 可直接匹配最左列。")
    print("数据分布、统计信息和缓存会影响计划或耗时，结果仅供本次比较。")


def main() -> None:
    # SQLite 的空文件名表示私有临时数据库，关闭连接后自动删除。
    with closing(get_connection("")) as conn:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        load_data(conn)
        users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        counts = dict(conn.execute("SELECT status, COUNT(*) FROM diagnosis_tasks GROUP BY status"))
        # 选取有运行中任务的用户，固定所有阶段的参数。
        user = conn.execute(
            "SELECT MIN(user_id) FROM diagnosis_tasks WHERE status = ?", ("running",)
        ).fetchone()[0]
        print(f"SQLite {sqlite3.sqlite_version}，种子 {SEED}，用户 {users}，任务 {sum(counts.values())}")
        print("任务分布：", counts)
        print(f"Q1 task_id=t050000，Q2/Q3 user_id={user}，Q3/Q4 status=running")
        print(f"未运行 ANALYZE，预热 {WARMUPS} 次，计时 {REPEATS} 次取中位数")
        compare(conn, user)


if __name__ == "__main__":
    main()
