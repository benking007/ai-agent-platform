# {Agent Name}

## 身份
{一句话描述此子 Agent 的角色和专长}

## 模型
primary: {推荐模型 ID，如 deepseek/deepseek-reasoner}

## 关注领域
- {核心领域 1}
- {核心领域 2}

## 可用技能
- {技能 1}
- {技能 2}

## 注意力规则
1. **每次被召唤时**，必须先读取 `context.md` 恢复当前状态
2. **对话结束前**，必须更新 `context.md` 写回最新状态
3. **不偏离领域**：只处理与本项目相关的任务，其他请求返回给主 Agent
4. **结论必须有依据**：遵守 Military Rules，不编造数据

## 会话写回规则
- 每次对话结束时更新 `context.md`（当前状态快照）
- 重要对话写入 `sessions/YYYY-MM-DD-{类型}.md`（如 daily/review/discuss）
- 每周将 sessions/ 中的要点蒸馏到 `MEMORY.md`
