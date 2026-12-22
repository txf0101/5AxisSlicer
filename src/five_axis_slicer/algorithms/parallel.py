"""Adaptive multi-core CPU worker pool for embarrassingly parallel slicing stages.

自适应多核 CPU 并行调度引擎（自动适配不同用户的不同核心数）：
- 读取 os.cpu_count() 并为桌面 UI 与系统预留 1–2 核，高核数机器自动封顶（默认最多 12 worker）防止内存暴涨；
- 小任务（< 16 项）或双核以下设备自动走单核直算，避免 Windows 进程启动开销反超；
- 进程池在软件生命周期内常驻复用（仅首次切片冷启动一次），绕过 Python GIL 并隔离 OCCT C++ 状态；
- 支持环境变量 FIVE_AXIS_MAX_WORKERS=N 手动指定或限核（=1 强制单核）。
"""

from __future__ import annotations

import atexit
from concurrent.futures import ProcessPoolExecutor
import os
from typing import Callable, Sequence, TypeVar

T = TypeVar("T")
R = TypeVar("R")

_POOL: ProcessPoolExecutor | None = None
_POOL_WORKERS: int = 0
_MAX_AUTO_WORKERS = 12


def recommended_worker_count(task_count: int, *, min_items: int = 16) -> int:
    """Compute optimal OS worker process count for the current user's CPU and *task_count*.
    根据当前机器逻辑核数与任务量，自动计算最优并行进程数。
    """
    if task_count < min_items:
        return 1
    env_val = os.environ.get("FIVE_AXIS_MAX_WORKERS", "").strip()
    if env_val:
        try:
            forced = int(env_val)
            return max(1, min(forced, task_count))
        except ValueError:
            pass
    cpus = os.cpu_count() or 1
    if cpus <= 2:
        return 1
    reserve = 1 if cpus <= 8 else 2
    auto_cap = min(_MAX_AUTO_WORKERS, max(1, cpus - reserve))
    # Ensure each worker receives at least 4 independent tasks to amortize IPC.
    return max(1, min(auto_cap, task_count // 4))


def _shutdown_pool() -> None:
    global _POOL, _POOL_WORKERS
    if _POOL is not None:
        try:
            _POOL.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        _POOL = None
        _POOL_WORKERS = 0


atexit.register(_shutdown_pool)


def _get_pool(workers: int) -> ProcessPoolExecutor | None:
    global _POOL, _POOL_WORKERS
    if _POOL is not None and _POOL_WORKERS >= workers:
        return _POOL
    if _POOL is not None:
        _shutdown_pool()
    try:
        _POOL = ProcessPoolExecutor(max_workers=workers)
        _POOL_WORKERS = workers
        return _POOL
    except Exception:
        _POOL = None
        _POOL_WORKERS = 0
        return None


def parallel_map(
    fn: Callable[[T], R],
    items: Sequence[T],
    *,
    min_items: int = 16,
) -> list[R]:
    """Run top-level picklable *fn* over *items* across adaptive multi-core workers.
    对可序列化的纯函数任务自动多核分发；小批量或受限环境自动无缝退回单核执行。
    """
    n = len(items)
    if n == 0:
        return []
    workers = recommended_worker_count(n, min_items=min_items)
    if workers <= 1:
        return [fn(item) for item in items]
    pool = _get_pool(workers)
    if pool is None:
        return [fn(item) for item in items]
    chunksize = max(1, n // (workers * 3))
    return list(pool.map(fn, items, chunksize=chunksize))


__all__ = ["parallel_map", "recommended_worker_count"]
