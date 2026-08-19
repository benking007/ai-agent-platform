# 直跑 crawl/*.py 时 sys.path[0] 是 crawl/ 而非仓库根，导致找不到 core/。
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
