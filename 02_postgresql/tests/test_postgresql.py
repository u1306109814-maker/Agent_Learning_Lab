"""显式启用后在 PostgreSQL 17 上验收现有连接与事务演示。"""

import pytest


def test_connection_identity(demos):
    """通过连接演示核对实际登录库、角色与服务端主版本。"""
    connection_demo, _ = demos
    database, user, version = connection_demo.connection_info()
    assert (database, user) == ("agent_lab", "agent_user")
    assert version.startswith("PostgreSQL 17.")


def test_crud_commit_and_rollback(demos, experiment_name, capsys):
    """运行完整演示，检查真实 SQLSTATE 和回滚前后的观测值。"""
    _, crud_demo = demos
    crud_demo.main()
    output = capsys.readouterr().out.splitlines()
    assert f"创建实验表 {experiment_name}" in output
    assert "主键重复 23505" in output
    assert "回滚前查询被拒绝 25P02" in output
    assert "事务内修改 (1, 'failed', 0)" in output
    assert "回滚后原连接查询 (1, 'running', 7)" in output
    rows = [(1, "running", 7), (2, "O'Reilly 100% ; -- 中文", 8)]
    assert output.count(f"新连接读取 {rows}") == 2


def test_cleanup_after_error(demos, experiment_name, monkeypatch, capsys):
    """在建表和提交后注入异常，验证异常传播及 fixture 核对的清理结果。"""
    _, crud_demo = demos

    def interrupt_check(password, table, expected):
        """替代跨连接检查，在已提交实验数据后触发测试异常。"""
        raise RuntimeError("模拟验收中断")

    monkeypatch.setattr(crud_demo, "check_rows", interrupt_check)
    with pytest.raises(RuntimeError, match="模拟验收中断"):
        crud_demo.main()
    assert f"创建实验表 {experiment_name}" in capsys.readouterr().out.splitlines()
