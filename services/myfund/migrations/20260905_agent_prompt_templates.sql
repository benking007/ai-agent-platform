-- Additive, idempotent migration for DB-maintained analytical child prompts.
-- Production execution remains a DBA operation; this file never drops data.
CREATE TABLE IF NOT EXISTS agent_prompt_templates (
    id               BIGINT NOT NULL AUTO_INCREMENT,
    `key`            VARCHAR(64) NOT NULL,
    name             VARCHAR(200) NOT NULL,
    applicable_types TEXT NOT NULL,
    template_body    MEDIUMTEXT NOT NULL,
    enabled          TINYINT(1) NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    version          INT NOT NULL DEFAULT 1,
    updated_by       BIGINT NULL,
    created_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_agent_prompt_templates_key (`key`),
    KEY idx_agent_prompt_templates_enabled (enabled, `key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

INSERT IGNORE INTO agent_prompt_templates
    (`key`, name, applicable_types, template_body, enabled, version)
VALUES
    (
        'general_analysis',
        '通用分析任务',
        '["analysis"]',
        '# 子代理分析任务书

## 1. 任务背景与目标

### 背景

{{background}}

### 目标

{{objective}}

### 非目标

{{non_goals}}

## 2. 数据源与工具

### 数据源清单

| 数据源 | 用途 | 时效或可信要求 |
| --- | --- | --- |
{{data_sources}}

### 工具白名单

{{tool_allowlist}}

### 端点注意事项

{{endpoint_notes}}

## 3. 分析范围与边界

### 允许范围

{{scope}}

### 禁止事项

{{prohibited}}

### 时效要求

{{timeliness}}

### 可信基线

{{trust_baseline}}

## 4. 具体分析步骤与检查点

{{checkpoints}}

## 5. 输出格式

{{report_structure}}

## 6. 完成标准

{{completion_criteria}}

## 7. 异常处理与上报

{{exception_handling}}

## 8. 资源与工具限制

- Token 预算：{{token_budget}}
- 截止时间：{{deadline}}
- 执行优先级：{{priority}}
- API / 工具调用次数：{{api_call_limit}}

## 9. 确认与回执

{{acknowledgement}}',
        1,
        1
    );
