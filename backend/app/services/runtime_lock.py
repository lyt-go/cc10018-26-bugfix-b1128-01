"""领域写操作的互斥锁：分析快照、范围更正和复查受理必须串行判定。

内存仓库被单进程多线程访问，范围更正和受理交错到达时，只有持锁完成
"读范围版本 → 校验受理资格 → 落状态" 才能保证同一个事件只产生一个有效受理。
"""
from __future__ import annotations

import threading

DOMAIN_LOCK = threading.RLock()
