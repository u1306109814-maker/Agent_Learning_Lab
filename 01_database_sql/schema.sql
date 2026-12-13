CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY NOT NULL,
    username TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS diagnosis_tasks (
    task_id TEXT PRIMARY KEY NOT NULL,
    user_id TEXT NOT NULL REFERENCES users(user_id),
    device_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN (
            'pending', 'running', 'completed', 'failed', 'cancelled', 'pending_approval'
        )),
    -- SQLite 的 INTEGER 列仍可能存入小数或文本，因此同时检查存储类型。
    remaining_budget INTEGER NOT NULL DEFAULT 8
        CHECK (typeof(remaining_budget) = 'integer' AND remaining_budget >= 0),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS tool_calls (
    id TEXT PRIMARY KEY NOT NULL,
    task_id TEXT NOT NULL REFERENCES diagnosis_tasks(task_id),
    tool_call_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'reserved'
        CHECK (status IN ('reserved', 'executing', 'success', 'failed', 'unknown', 'cancelled')),
    result TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (task_id, tool_call_id)
);

CREATE TABLE IF NOT EXISTS approval_records (
    approval_id TEXT PRIMARY KEY NOT NULL,
    task_id TEXT NOT NULL REFERENCES diagnosis_tasks(task_id),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN (
            'pending', 'approved', 'rejected', 'executing', 'completed', 'failed', 'unknown'
        )),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
