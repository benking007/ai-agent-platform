export const GUIDE_NAMES = ['fund', 'stock', 'gold', 'gold_silver_analysis', 'bond', 'macro'];

export function normalizeItems(payload) {
  if (!Array.isArray(payload?.items)) throw new Error('分析框架列表响应格式无效');
  const byName = new Map(payload.items.map((item) => [item.name, item]));
  return GUIDE_NAMES.map((name) => {
    const item = byName.get(name) || {};
    const file = typeof item.file === 'string' ? item.file.trim() : '';
    return {
      name,
      file,
      bytes: Number(item.bytes) || 0,
    };
  });
}
