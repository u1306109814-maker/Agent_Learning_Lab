"""直接运行本脚本，用 Psycopg 3 在 agent_lab 中演示参数绑定、提交和回滚。"""

from uuid import uuid4

from psycopg import errors, sql

from connection_demo import connect_lab, read_password


def check_rows(password: str, table: sql.Identifier, expected: list[tuple]) -> None:
    """用新连接读取指定实验表，全部记录与预期不符时抛出异常。"""
    with connect_lab(password) as conn, conn.cursor() as cur:
        cur.execute(sql.SQL("SELECT task_id, status, budget FROM {} ORDER BY task_id").format(table))
        rows = cur.fetchall()
        print("新连接读取", rows)
        if rows != expected:
            raise AssertionError(f"预期 {expected!r}，实际 {rows!r}")


def main() -> None:
    """在本机实验库运行一次 CRUD 和事务验证，结束时清理本次创建的表。"""
    password = read_password()
    name = "crud_demo_" + uuid4().hex
    table = sql.Identifier("public", name)
    # 表名用 Identifier 引用，数据值始终由 execute 的第二个参数传入。
    insert = sql.SQL("INSERT INTO {} (task_id, status, budget) VALUES (%s, %s, %s)").format(table)
    select_one = sql.SQL("SELECT task_id, status, budget FROM {} WHERE task_id = %s").format(table)
    update = sql.SQL("UPDATE {} SET status = %s, budget = %s WHERE task_id = %s").format(table)
    special = (2, "O'Reilly 100% ; -- 中文", 8)
    expected = [(1, "running", 7), special]

    # 建表成功并提交后才进入清理范围，不接管任何已有表。
    with connect_lab(password) as conn:
        conn.execute(sql.SQL(
            "CREATE TABLE {} (task_id integer PRIMARY KEY, status text, budget integer)"
        ).format(table))

    try:
        print("创建实验表", name)
        with connect_lab(password) as conn, conn.cursor() as cur:
            cur.execute(insert, (1, "pending", 10))
            cur.execute(insert, special)
            cur.execute(insert, (3, "pending", 5))
            cur.execute(select_one, (2,))
            row = cur.fetchone()
            print("单条查询", row)
            if row != special:
                raise AssertionError("特殊字符未原样读回")

            cur.execute(update, ("running", 7, 1))
            print("UPDATE rowcount", cur.rowcount)
            if cur.rowcount != 1:
                raise AssertionError("应更新一条记录")
            cur.execute(sql.SQL("DELETE FROM {} WHERE task_id = %s").format(table), (3,))
            print("DELETE rowcount", cur.rowcount)
            if cur.rowcount != 1:
                raise AssertionError("应删除一条记录")
            conn.commit()
        print("提交后")
        check_rows(password, table, expected)

        with connect_lab(password) as conn, conn.cursor() as cur:
            # 先做一笔有效修改，再触发主键冲突，观察整笔事务的回滚。
            cur.execute(update, ("failed", 0, 1))
            cur.execute(select_one, (1,))
            before = cur.fetchone()
            print("事务内修改", before)
            if before != (1, "failed", 0):
                raise AssertionError("未观察到回滚前的修改")
            try:
                cur.execute(insert, (1, "duplicate", 9))
            except errors.UniqueViolation as exc:
                print("主键重复", exc.sqlstate)
            else:
                raise AssertionError("未触发唯一约束")

            try:
                cur.execute(select_one, (1,))
            except errors.InFailedSqlTransaction as exc:
                print("回滚前查询被拒绝", exc.sqlstate)
                conn.rollback()
            else:
                raise AssertionError("失败事务仍可查询")

            cur.execute(select_one, (1,))
            restored = cur.fetchone()
            print("回滚后原连接查询", restored)
            if restored != expected[0]:
                raise AssertionError("原连接未读到回滚后的记录")
        print("回滚后")
        check_rows(password, table, expected)
    finally:
        with connect_lab(password) as conn:
            conn.execute(sql.SQL("DROP TABLE {}").format(table))
        print("已删除实验表", name)


if __name__ == "__main__":
    main()
