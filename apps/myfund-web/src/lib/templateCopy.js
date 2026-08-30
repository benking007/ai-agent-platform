const TEMPLATE_COPY_KEYS = {
  W1: {
    desc: 'template.W1.desc', prompt: 'template.W1.prompt', defaultName: 'template.W1.defaultName',
    defaultDesc: 'template.W1.defaultDesc', scheduleHint: 'template.W1.scheduleHint',
  },
  W2: {
    desc: 'template.W2.desc', prompt: 'template.W2.prompt', defaultName: 'template.W2.defaultName',
    defaultDesc: 'template.W2.defaultDesc', scheduleHint: 'template.W2.scheduleHint',
  },
  W3: {
    desc: 'template.W3.desc', prompt: 'template.W3.prompt', defaultName: 'template.W3.defaultName',
    defaultDesc: 'template.W3.defaultDesc', scheduleHint: 'template.W3.scheduleHint',
  },
  W4: {
    desc: 'template.W4.desc', prompt: 'template.W4.prompt', defaultName: 'template.W4.defaultName',
    defaultDesc: 'template.W4.defaultDesc', scheduleHint: 'template.W4.scheduleHint',
  },
  W5: {
    desc: 'template.W5.desc', prompt: 'template.W5.prompt', defaultName: 'template.W5.defaultName',
    defaultDesc: 'template.W5.defaultDesc', scheduleHint: 'template.W5.scheduleHint',
  },
  W6: {
    desc: 'template.W6.desc', prompt: 'template.W6.prompt', defaultName: 'template.W6.defaultName',
    defaultDesc: 'template.W6.defaultDesc', scheduleHint: 'template.W6.scheduleHint',
  },
};

export function localizeTemplate(template, translateLabel) {
  const raw = template || {};
  const keys = TEMPLATE_COPY_KEYS[String(raw.id || '').toUpperCase()];
  if (!keys || typeof translateLabel !== 'function') return raw;
  const next = { ...raw };
  for (const [field, key] of Object.entries(keys)) next[field] = translateLabel(key);
  if (Array.isArray(raw.conditions)) {
    next.conditions = raw.conditions.map((condition) => {
      const key = `template.${String(raw.id).toUpperCase()}.condition.${condition.key}`;
      return { ...condition, label: translateLabel(key) };
    });
  }
  if (Array.isArray(raw.chips)) {
    next.chips = raw.chips.map((chip) => {
      const map = { 标的: 'home.varSymbol', 目标事件: 'home.varTarget', 投资理由: 'home.varReason', 触发条件: 'home.varCondition', 一周: 'home.varFrequency', 目标产业: 'home.varIndustry', 执行时间: 'home.varExecutionTime', 北京时间: 'home.varTimezone' };
      return map[chip] ? translateLabel(map[chip]) : chip;
    });
  }
  return next;
}

