"""两个真实 Python 进程共享 PostgresStore，使用独立数据库连接。"""

import multiprocessing as mp
import os
from time import monotonic, sleep

if __package__:
    from .postgres_store_demo import connect_db, initialize_schema, open_store, remove_schema
    from .store_demo import device_namespace, preference_namespace
else:
    from postgres_store_demo import connect_db, initialize_schema, open_store, remove_schema
    from store_demo import device_namespace, preference_namespace


def shared_worker(schema, index, written, barrier, sender):
    with sender:
        with open_store(schema) as store:
            namespace = preference_namespace("user001")
            device = device_namespace("user001", "SIM-001")
            if index == 0:
                store.put(namespace, "report_language", {"language": "中文"})
                store.put(device, "temperature_anomaly", {"event": "温度异常"})
                written.set()
            elif not written.wait(10):
                raise TimeoutError("写入进程未就绪")
            assert store.get(namespace, "report_language").value == {"language": "中文"}
            assert store.get(device, "temperature_anomaly").value == {"event": "温度异常"}
            assert store.search(("users", "user002")) == []
            assert store.search(device_namespace("user001", "SIM-002")) == []
            barrier.wait(timeout=10)
            store.put(device, f"worker-{index}", {"writer": index})
            backend = store.conn.info.backend_pid
        sender.send((os.getpid(), backend, store.conn.closed))


def crash_worker(schema):
    with open_store(schema) as store:
        store.put(preference_namespace("user001"), "crash_committed", {"value": 1})
        os._exit(7)  # 模拟进程崩溃，跳过 Python 上下文清理。


def run_processes(schema, *, crash=False):
    context = mp.get_context("spawn")
    processes, readers = [], []
    try:
        if crash:
            process = context.Process(target=crash_worker, args=(schema,))
            process.start()
            processes.append(process)
        else:
            written, barrier = context.Event(), context.Barrier(2)
            for index in range(2):
                reader, sender = context.Pipe(duplex=False)
                readers.append(reader)
                with sender:
                    process = context.Process(target=shared_worker, args=(schema, index, written, barrier, sender))
                    process.start()
                processes.append(process)
        deadline = monotonic() + 25
        reports = []
        for reader in readers:
            if not reader.poll(max(0, deadline - monotonic())):
                raise TimeoutError("进程未返回结果")
            reports.append(reader.recv())
        for process in processes:
            process.join(max(0, deadline - monotonic()))
            if process.is_alive():
                raise TimeoutError("进程未按时退出")
        codes = [process.exitcode for process in processes]
        assert codes == ([7] if crash else [0, 0])
        return reports, codes
    finally:
        for reader in readers:
            reader.close()
        for process in processes:
            if process.is_alive():
                process.terminate()
            process.join(3)
            if process.is_alive():
                process.kill()
                process.join(3)
            if not process.is_alive():
                process.close()


def wait_connections_closed(schema):
    deadline = monotonic() + 5
    with connect_db(autocommit=True) as observer:
        while observer.execute(
            "SELECT count(*) AS n FROM pg_stat_activity WHERE application_name=%s", (schema,)
        ).fetchone()["n"]:
            if monotonic() >= deadline:
                raise AssertionError("实验进程连接尚未释放")
            sleep(0.025)


def main():
    schema = initialize_schema()
    try:
        reports, codes = run_processes(schema)
        wait_connections_closed(schema)
        print("PID / DB PID / closed:", reports, codes)
        run_processes(schema, crash=True)
        wait_connections_closed(schema)
        with open_store(schema) as store:
            print("设备经验:", [(item.key, item.value) for item in store.search(device_namespace("user001", "SIM-001"))])
            print("异常退出后:", store.get(preference_namespace("user001"), "crash_committed").value)
        wait_connections_closed(schema)
    finally:
        remove_schema(schema)


if __name__ == "__main__":
    mp.freeze_support()
    main()
