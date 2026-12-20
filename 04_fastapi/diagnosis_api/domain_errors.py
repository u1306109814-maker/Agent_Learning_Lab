"""纯业务异常，由 API 层映射为 HTTP 响应。"""


class TaskNotFound(Exception):
    """任务不存在。"""


class TaskCannotBeCancelled(Exception):
    """当前任务状态不允许取消。"""
