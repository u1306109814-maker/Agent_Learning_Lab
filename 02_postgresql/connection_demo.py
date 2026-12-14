"""用 Psycopg 3 查询本地 PostgreSQL 的连接信息，未设置 PGPASSWORD 时在终端输入密码。"""

import os
from getpass import GetPassWarning, getpass
from warnings import catch_warnings, simplefilter

import psycopg


def read_password() -> str:
    """从环境变量或交互终端读取密码，供一次实验中的多个连接复用。"""
    password = os.getenv("PGPASSWORD")
    if password:
        return password
    with catch_warnings():
        # 阻止 getpass 在终端无法关闭回显时退回普通输入。
        simplefilter("error", GetPassWarning)
        try:
            return getpass("PostgreSQL 密码: ")
        except GetPassWarning:
            raise RuntimeError("当前终端无法隐藏密码输入，请在进程环境中设置 PGPASSWORD") from None


def connect_lab(password: str) -> psycopg.Connection:
    """用传入的密码连接实验库，返回由调用方用 with 管理的连接。"""
    return psycopg.connect(
        host="127.0.0.1",
        port=5432,
        dbname="agent_lab",
        user="agent_user",
        password=password,
        connect_timeout=5,
    )


def connection_info() -> tuple[str, str, str]:
    """连接本机实验库，返回库名、用户名和版本。失败时向调用方传播异常。"""
    # 退出连接上下文时，成功则提交，异常则回滚，两种情况都会关闭连接。
    with connect_lab(read_password()) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database(), current_user, version();")
            return cur.fetchone()


if __name__ == "__main__":
    database, user, version = connection_info()
    print(database, user, version, sep="\n")
