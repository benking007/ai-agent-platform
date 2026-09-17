export const DEFAULT_AUTO_TIME = '09:30';
export const DEFAULT_AUTO_TIMEZONE = 'Asia/Shanghai';

const DEFAULT_INTERVAL_MINUTES = '30';
const TIME_RE = /^(\d{1,2}):([0-5]\d)$/;
const CRON_WEEKLY_RE = /^(\d{1,2})\s+(\d{1,2})\s+\*\s+\*\s+([0-6](?:,[0-6])*)$/;

function asObject(value) {
  return value && typeof value === 'object' && !Array.isArray(value) ? value : {};
}

function timeFromText(value) {
  const text = String(value || '').trim();
  const clock = text.match(/(\d{1,2})\s*[:：]\s*(\d{1,2})/);
  if (clock) return normalizeTime(`${clock[1]}:${clock[2]}`);
  const chineseClock = text.match(/(\d{1,2})\s*(?:点|时)(?:\s*(\d{1,2})\s*分?)?/);
  if (chineseClock) return normalizeTime(`${chineseClock[1]}:${chineseClock[2] || '00'}`);
  return '';
}

export function normalizeTime(value, fallback = DEFAULT_AUTO_TIME) {
  const match = String(value || '').trim().match(TIME_RE);
  if (!match) return fallback;
  const hour = Number(match[1]);
  if (hour > 23) return fallback;
  return `${String(hour).padStart(2, '0')}:${match[2]}`;
}

function normalizeWeekday(value, fallback = '1') {
  const day = String(value ?? '').trim();
  return /^[0-6]$/.test(day) ? day : fallback;
}

function weekdayExpression(value, fallback = '1') {
  const days = String(value ?? '')
    .split(',')
    .map((day) => normalizeWeekday(day, ''))
    .filter(Boolean);
  return days.length ? [...new Set(days)].join(',') : fallback;
}

function intervalMinutesFrom(value) {
  if (typeof value === 'number' && Number.isFinite(value) && value > 0) {
    return String(Math.max(1, Math.round(value)));
  }
  const text = String(value || '').trim().toLowerCase();
  const minutes = text.match(/^(\d+)\s*(?:m|min|mins|minute|minutes|分钟)$/);
  if (minutes && Number(minutes[1]) > 0) return String(Number(minutes[1]));
  const hours = text.match(/^(\d+)\s*(?:h|hr|hrs|hour|hours|小时)$/);
  if (hours && Number(hours[1]) > 0) return String(Number(hours[1]) * 60);
  return '';
}

function intervalMinutesFromText(value) {
  const text = String(value || '').trim().toLowerCase();
  const match = text.match(/(?:every|每)?\s*(\d+)\s*(?:m|min|mins|minute|minutes|分钟)/);
  if (match && Number(match[1]) > 0) return String(Number(match[1]));
  if (/(?:every\s+hour|每小时|hourly)/.test(text)) return '60';
  return '';
}

function cronForTime(time, weekday = '1') {
  const [hour, minute] = normalizeTime(time).split(':').map(Number);
  return `${minute} ${hour} * * ${weekdayExpression(weekday)}`;
}

function cronForDailyTime(time) {
  const [hour, minute] = normalizeTime(time).split(':').map(Number);
  return `${minute} ${hour} * * *`;
}

function parseWeeklyCron(value) {
  const match = String(value || '').trim().match(CRON_WEEKLY_RE);
  if (!match || Number(match[1]) > 59 || Number(match[2]) > 23) return null;
  return {
    time: `${String(Number(match[2])).padStart(2, '0')}:${String(Number(match[1])).padStart(2, '0')}`,
    weekday: normalizeWeekday(match[3].split(',')[0]),
  };
}

function scheduleSource(schedule) {
  const outer = asObject(schedule);
  const nested = asObject(outer.schedule);
  return { ...nested, ...outer };
}

const SCHEDULE_VALUE_KEYS = [
  'planType', 'plan_type', 'freq', 'frequency', 'time',
  'scheduleHint', 'schedule_hint', 'intervalMinutes', 'interval_minutes',
  'weekday', 'week_day', 'weekdays', 'cron', 'cronExpr',
  'schedule_type', 'scheduleType', 'schedule_value', 'scheduleValue',
];

function hasValue(value) {
  return value !== undefined && value !== null && String(value).trim() !== '';
}

function isManualSchedule(raw) {
  const planType = String(raw.plan_type ?? raw.planType ?? '').trim().toLowerCase();
  const scheduleType = String(raw.schedule_type ?? raw.scheduleType ?? '').trim().toLowerCase();
  return planType === 'manual' || scheduleType === 'none' || scheduleType === 'manual';
}

/** Return whether a template carries an actual schedule rather than only task metadata. */
export function hasAutoSchedule(schedule = {}) {
  const raw = scheduleSource(schedule);
  if (isManualSchedule(raw)) return false;
  return SCHEDULE_VALUE_KEYS.some((key) => hasValue(raw[key]));
}

function frequencyFromRaw(raw, hint) {
  const value = String(raw || '').trim().toLowerCase();
  if (value === 'weekly' || value === 'week') return 'weekly';
  if (value === 'custom' || value === 'cron') return 'custom';
  if (value === 'hourly' || value === '1h') return 'interval';
  if (value === 'interval' || /^\d+\s*(?:m|min|分钟|h|小时)$/.test(value)) return 'interval';
  if (value === 'daily' || value === 'day') return 'daily';

  const hintText = String(hint || '').toLowerCase();
  if (/(?:weekly|每周)/.test(hintText)) return 'weekly';
  if (/(?:cron|custom|自定义)/.test(hintText)) return 'custom';
  if (/(?:interval|分钟|每小时|hourly|\d+\s*h)/.test(hintText)) return 'interval';
  return 'daily';
}

/**
 * Convert the flat/nested template schedule shape into an editable schedule draft.
 * The result deliberately keeps form values as strings so it can be bound to inputs.
 */
export function getAutoScheduleDefaults(schedule = {}) {
  const source = scheduleSource(schedule);
  // Manual templates have no automatic schedule to prefill. Keep the existing
  // draft shape and global defaults for callers that opt into creating one.
  const raw = isManualSchedule(source) ? {} : source;
  const hint = raw.scheduleHint ?? raw.schedule_hint ?? '';
  const explicitType = String(raw.schedule_type ?? raw.scheduleType ?? '').trim().toLowerCase();
  const explicitValue = String(raw.schedule_value ?? raw.scheduleValue ?? '').trim();
  const hintedTime = timeFromText(hint);
  let time = normalizeTime(raw.time, hintedTime || DEFAULT_AUTO_TIME);
  let frequency = frequencyFromRaw(raw.freq ?? raw.frequency, hint);
  let weekday = weekdayExpression(raw.weekday ?? raw.week_day ?? raw.weekdays);
  let intervalMinutes = intervalMinutesFrom(raw.intervalMinutes ?? raw.interval_minutes)
    || intervalMinutesFromText(hint);
  let cron = String(raw.cronExpr ?? raw.cron ?? '').trim();

  if (explicitType === 'interval') {
    frequency = 'interval';
    intervalMinutes = intervalMinutesFrom(explicitValue) || intervalMinutes || DEFAULT_INTERVAL_MINUTES;
  } else if (explicitType === 'daily') {
    frequency = 'daily';
    time = normalizeTime(explicitValue, time);
  } else if (explicitType === 'cron') {
    const weekly = parseWeeklyCron(explicitValue);
    if (weekly) {
      frequency = 'weekly';
      time = weekly.time;
      weekday = weekly.weekday;
    } else {
      frequency = 'custom';
      cron = explicitValue || cron;
    }
  } else if (frequency === 'interval') {
    const rawFrequency = String(raw.freq ?? raw.frequency ?? '').trim();
    intervalMinutes = intervalMinutesFrom(rawFrequency)
      || intervalMinutesFrom(explicitValue)
      || intervalMinutes
      || (/^(?:hourly|1h)$/i.test(rawFrequency) ? '60' : DEFAULT_INTERVAL_MINUTES);
  } else if (frequency === 'daily' && explicitValue) {
    time = normalizeTime(explicitValue, time);
  } else if (frequency === 'weekly' && explicitValue) {
    const weekly = parseWeeklyCron(explicitValue);
    if (weekly) {
      time = weekly.time;
      weekday = weekly.weekday;
    }
  } else if (frequency === 'custom') {
    cron = explicitValue || cron;
  }

  if (frequency === 'weekly' && !weekday) weekday = '1';
  if (!intervalMinutes) intervalMinutes = DEFAULT_INTERVAL_MINUTES;
  if (!cron) cron = frequency === 'custom' ? cronForDailyTime(time) : cronForTime(time, weekday);

  return {
    frequency,
    time,
    weekday,
    intervalMinutes,
    cron,
  };
}

/** Map the schedule draft to the proposal schema understood by the backend. */
export function buildAutoMeta({
  taskType = '',
  frequency = 'daily',
  freq,
  time = DEFAULT_AUTO_TIME,
  weekday = '1',
  intervalMinutes = DEFAULT_INTERVAL_MINUTES,
  cron = '',
  timezone = DEFAULT_AUTO_TIMEZONE,
  source = 'auto',
  planType = 'repeat',
  templateId = '',
  plugin = '',
  params,
  conditions,
  universe,
  requiredDimensions,
  optionalDimensions,
  metrics,
  outputContract,
  dataPlan,
} = {}) {
  const kind = String(frequency ?? freq ?? 'daily').trim().toLowerCase();
  const safeTime = normalizeTime(time);
  let scheduleType = 'daily';
  let scheduleValue = safeTime;

  if (kind === 'weekly') {
    scheduleType = 'cron';
    scheduleValue = cronForTime(safeTime, weekday);
  } else if (kind === 'interval') {
    const minutes = Number.parseInt(intervalMinutes, 10);
    const safeMinutes = Number.isFinite(minutes) && minutes > 0 ? minutes : Number(DEFAULT_INTERVAL_MINUTES);
    scheduleType = 'interval';
    scheduleValue = `${safeMinutes}m`;
  } else if (kind === 'custom') {
    scheduleType = 'cron';
    scheduleValue = String(cron || '').trim() || cronForDailyTime(safeTime);
  }

  const result = {
    task_type: String(taskType || '').trim(),
    schedule_type: scheduleType,
    schedule_value: scheduleValue,
    timezone: String(timezone || '').trim() || DEFAULT_AUTO_TIMEZONE,
    source: String(source || 'auto').trim() || 'auto',
    plan_type: planType === 'once' ? 'once' : 'repeat',
  };
  const templateKey = String(templateId || '').trim();
  const pluginKey = String(plugin || '').trim();
  if (templateKey) result.template_id = templateKey;
  if (pluginKey) result.plugin = pluginKey;
  if (params && typeof params === 'object' && !Array.isArray(params)) result.params = params;
  if (conditions && typeof conditions === 'object') result.conditions = conditions;
  if (universe && typeof universe === 'object' && !Array.isArray(universe)) result.universe = universe;
  if (Array.isArray(requiredDimensions)) result.required_dimensions = requiredDimensions;
  if (Array.isArray(optionalDimensions)) result.optional_dimensions = optionalDimensions;
  if (Array.isArray(metrics)) result.metrics = metrics;
  if (outputContract && typeof outputContract === 'object' && !Array.isArray(outputContract)) {
    result.output_contract = outputContract;
  }
  if (dataPlan && typeof dataPlan === 'object' && !Array.isArray(dataPlan)) result.data_plan = dataPlan;
  return result;
}

/** Build the initial request metadata from a template (or the global defaults). */
export function autoMetaFromSchedule(schedule = {}, options = {}) {
  const raw = scheduleSource(schedule);
  const config = asObject(raw.card_config);
  const draft = getAutoScheduleDefaults(schedule);
  const params = {
    ...asObject(raw.var_defaults),
    ...asObject(config.params),
    ...asObject(raw.params),
  };
  return buildAutoMeta({
    ...draft,
    taskType: options.taskType ?? raw.task_type ?? raw.taskType ?? '',
    timezone: options.timezone ?? raw.timezone ?? DEFAULT_AUTO_TIMEZONE,
    source: 'auto',
    planType: options.planType ?? raw.plan_type ?? raw.planType ?? 'repeat',
    templateId: options.templateId ?? raw.template_id ?? raw.key ?? raw.id ?? '',
    plugin: options.plugin ?? raw.plugin ?? config.plugin ?? '',
    params: options.params ?? (Object.keys(params).length ? params : undefined),
    conditions: options.conditions ?? raw.conditions ?? config.conditions,
    universe: options.universe ?? raw.universe ?? config.universe,
    requiredDimensions: options.requiredDimensions
      ?? raw.required_dimensions ?? config.required_dimensions,
    optionalDimensions: options.optionalDimensions
      ?? raw.optional_dimensions ?? config.optional_dimensions,
    metrics: options.metrics ?? raw.metrics ?? config.metrics,
    outputContract: options.outputContract ?? raw.output_contract ?? config.output_contract,
    dataPlan: options.dataPlan ?? raw.data_plan ?? config.data_plan,
  });
}

export function isAutoMessage(text) {
  return String(text || '').trim().toLowerCase().startsWith('@auto');
}

export function summarizeAutoMessage(text, maxChars = 160) {
  const raw = String(text || '').trim();
  const body = isAutoMessage(raw) ? raw.slice(5).trim() : raw;
  const limit = Math.max(1, Number(maxChars) || 160);
  return body.length > limit ? `${body.slice(0, limit)}…` : body;
}
