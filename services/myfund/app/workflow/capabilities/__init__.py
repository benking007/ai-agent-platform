"""工作流能力注册表（Phase 2）：脚本 / 因子 / 数据接口统一为 ``Capability``。

Provider 只读适配现有文件（脚本元数据、因子目录、fin-data 清单与请求策略），
不引入插件签名。``GET /api/automations/workflow/capability-catalog`` 与 run 快照
``capability@version#hash`` 都从这里取。
"""

from .models import Capability, capability_stamp
from .registry import get_capability, list_capabilities, resolve_node_capability

__all__ = [
    "Capability",
    "capability_stamp",
    "get_capability",
    "list_capabilities",
    "resolve_node_capability",
]
