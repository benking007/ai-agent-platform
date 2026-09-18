import WorkflowSimpleChainPanel from './WorkflowSimpleChainPanel.jsx';
import { DISPLAY_NODE_TYPES } from '../lib/workflowSimpleChain.js';
import { useEffect, useId, useRef, useState } from 'react';
import { confirmPromptOverwrite, promptDraftContext, requestPromptDraft } from '../lib/workflowPromptDraft.js';
import { useTranslation } from '../lib/i18n.js';
import NotifyChannelSelect from './NotifyChannelSelect.jsx';
import KeywordPicker from './KeywordPicker.jsx';
import { DATA_INTERFACES } from '../data/dataInterfaces.js';
import { WORKFLOW_DATA_INTERFACES } from '../lib/finRequestPolicy.js';
import { DATA_FACTORS } from '../data/dataFactors.js';
import { factorWindows } from '../lib/keywordSearch.js';
import {
  factorSymbolKind, isScreenSpecFactor, isUnsupportedFactorWindow, nodeLabelKey,
  screenFactorOps, screenFactorUnits, screenFactorValueType, screenUnitLabelKey, unsupportedWindowReasonKey,
} from '../lib/workflowGraph.js';
import {
  DEFAULT_WATCH_ACTION, DEFAULT_WATCH_COOLDOWN_SEC, DEFAULT_WATCH_INTERVAL_SEC, DEFAULT_WATCH_OFF_HOURS, GATE_ON_MISS,
  MIN_WATCH_INTERVAL_SEC, WATCH_ACTIONS, fetchScriptLibrary, gateOpLabelKey, intOrDefault,
  scriptParamSpecs, collectGateFieldOptions, fieldTypeOf, resolveGateOps, listGateFieldPickerOptions,
  scriptLibraryGroup, sortScriptLibraryOptions, filterWatchScripts, preferEnglishUi, gateFieldPickerDisplay,
  gateFieldPickerEcho, formatGateFieldOptionLabel, isBaseField, isStateField, findGateField,
  gateOpsForField, fieldRoleGroupKey, fieldRoleGroupLabelKey,
  baseFieldOptions, applyBaseFieldRewrite, applyCompareMode, describeCondition, stateOptionLabel,
} from '../lib/workflowScheduler.js';
import {
  formValueFromParam, interfaceParamSpecs, mergeInterfaceParams, paramValueFromForm, splitInterfaceParams,
} from '../lib/interfaceParams.js';
import {
  addSecurityCodes, formatSecurityOption, inferMarketFromCode, isAutoMarketParam, isMultiSecurityParam,
  isSecurityParam, linkedMarketUpdate, parseSecurityCodes, removeSecurityCode, resolveSecurityCode,
  searchSecurities,
} from '../lib/securityParams.js';
import '../styles/workflow-designer.css';

function interfacePickerNote(item, language, maxChars = 48) {
  const raw = preferEnglishUi(language) ? (item?.noteEn || item?.note) : (item?.note || item?.noteEn);
  const text = String(raw || '').trim();
  if (!text) return '';
  const chars = [...text];
  return chars.length > maxChars ? `${chars.slice(0, maxChars).join('')}…` : text;
}

function ParamsField({ value, onChange, label }) {
  const canonical = JSON.stringify(value || {}, null, 2);
  const [draft, setDraft] = useState(null);
  const displayed = draft?.base === canonical ? draft.text : canonical;
  const [invalid, setInvalid] = useState(false);
  return <label className="workflow-designer-field"><span>{label}</span>
    <textarea rows={5} value={displayed} aria-label={label} aria-invalid={invalid && draft?.base === canonical}
      onChange={(event) => {
        const next = event.target.value;
        setDraft({ base: canonical, text: next });
        try {
          const parsed = next.trim() ? JSON.parse(next) : {};
          if (!parsed || Array.isArray(parsed) || typeof parsed !== 'object') throw new Error('object');
          setInvalid(false);
          setDraft({ base: JSON.stringify(parsed, null, 2), text: next });
          onChange(parsed);
        } catch { setInvalid(true); }
      }} />
  </label>;
}

function SecurityPicker({ spec, value, t, onChange, placeholder }) {
  const id = useId();
  const multi = isMultiSecurityParam(spec);
  const selected = parseSecurityCodes(value);
  const [query, setQuery] = useState(() => (multi ? '' : String(value || '')));
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const [items, setItems] = useState([]);
  const [empty, setEmpty] = useState(false);
  useEffect(() => {
    if (!multi) setQuery(String(value || ''));
  }, [multi, value]);
  useEffect(() => {
    const q = query.trim();
    if (!q || typeof window === 'undefined') {
      setItems([]);
      setEmpty(false);
      return undefined;
    }
    if (!multi && selected.length === 1 && selected[0] === q && inferMarketFromCode(q)) {
      setItems([]);
      setEmpty(false);
      return undefined;
    }
    let cancelled = false;
    const timer = setTimeout(() => {
      searchSecurities(q, 10).then((payload) => {
        if (cancelled) return;
        setItems(payload.items);
        setEmpty(payload.items.length === 0);
      });
    }, 300);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [multi, query, value]);
  const choose = (item) => {
    const code = resolveSecurityCode(item);
    if (!code) return;
    if (multi) {
      onChange(addSecurityCodes(value, code).join(','));
      setQuery('');
    } else {
      onChange(code);
      setQuery(code);
    }
    setOpen(false);
    setActive(0);
  };
  const commitTyped = (raw) => {
    if (multi) {
      const parts = parseSecurityCodes(raw);
      if (raw.includes(',') || raw.includes('，')) {
        onChange(addSecurityCodes(value, parts).join(','));
        setQuery('');
        return;
      }
      setQuery(raw);
      return;
    }
    onChange(raw);
    setQuery(raw);
  };
  return <div className="keyword-picker workflow-designer-security" onBlur={(event) => {
    if (!event.currentTarget.contains(event.relatedTarget)) {
      setOpen(false);
      if (multi && query.trim()) {
        onChange(addSecurityCodes(value, query).join(','));
        setQuery('');
      }
    }
  }}>
    {multi && selected.length > 0 && <div className="workflow-designer-security-tags">
      {selected.map((code) => <span key={code} className="workflow-designer-security-tag">
        {code}
        <button type="button" aria-label={`${t('workflowNode.securityRemove')} ${code}`}
          onClick={() => onChange(removeSecurityCode(value, code).join(','))}>×</button>
      </span>)}
    </div>}
    <input id={id} role="combobox" autoComplete="off" type="text"
      aria-label={spec.name} title={spec.description || undefined}
      placeholder={placeholder || t('workflowNode.securitySearchPlaceholder')}
      value={query}
      aria-expanded={open} aria-autocomplete="list" aria-controls={`${id}-list`}
      onFocus={() => setOpen(true)}
      onChange={(event) => {
        commitTyped(event.target.value);
        setOpen(true);
        setActive(0);
      }}
      onKeyDown={(event) => {
        if (event.nativeEvent.isComposing || event.keyCode === 229) return;
        if (event.key === 'Escape') { event.preventDefault(); setOpen(false); }
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
          event.preventDefault();
          setOpen(true);
          const next = !open ? 0 : (active + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % (items.length || 1);
          setActive(next);
        }
        if (event.key === 'Enter') {
          event.preventDefault();
          if (open && items[active]) choose(items[active]);
          else if (multi && query.trim()) {
            onChange(addSecurityCodes(value, query).join(','));
            setQuery('');
            setOpen(false);
          }
        }
      }} />
    {open && <div className="keyword-picker-dropdown">
      <ul id={`${id}-list`} role="listbox" aria-label={spec.name}>
        {items.map((item, index) => {
          const label = formatSecurityOption(item);
          const code = resolveSecurityCode(item);
          return <li key={code || `${label}-${index}`} id={`${id}-option-${index}`} role="option"
            aria-label={label} aria-selected={active === index}
            onMouseDown={(event) => event.preventDefault()}
            onMouseMove={() => setActive(index)} onClick={() => choose(item)}>
            <strong>{item.name || code}</strong>
            <span>{[code, item.market].filter(Boolean).join(' · ')}</span>
          </li>;
        })}
      </ul>
      {empty && <p role="status">{t('workflowNode.securitySearchEmpty')}</p>}
    </div>}
  </div>;
}

function InterfaceParamField({ spec, displayed, t, language, onChange, placeholder, marketAuto, onToggleMarketManual }) {
  const title = spec.description || undefined;
  const enumNames = language === 'en' ? spec.enumNamesEn : spec.enumNames;
  const fallbackEnumNames = language === 'en' ? spec.enumNames : spec.enumNamesEn;
  if (isSecurityParam(spec)) {
    return <SecurityPicker spec={spec} value={displayed} t={t} onChange={onChange} placeholder={placeholder} />;
  }
  const enumSelect = spec.type === 'enum' ? <select aria-label={spec.name} title={title} value={displayed}
    onChange={(event) => onChange(event.target.value)}>
    <option value="">—</option>
    {(spec.enum || []).map((option, index) => <option key={String(option)} value={String(option)}>
      {enumNames?.[index] || fallbackEnumNames?.[index] || String(option)}
    </option>)}
  </select> : null;
  const boolSelect = spec.type === 'boolean' ? <select aria-label={spec.name} title={title} value={displayed}
    onChange={(event) => onChange(event.target.value)}>
    <option value="">—</option>
    <option value="true">{t('workflowNode.boolTrue')}</option>
    <option value="false">{t('workflowNode.boolFalse')}</option>
  </select> : null;
  const textInput = <input type={spec.type === 'number' ? 'number' : 'text'}
    step={spec.type === 'number' ? 'any' : undefined}
    aria-label={spec.name} title={title} placeholder={placeholder} value={displayed}
    onChange={(event) => onChange(event.target.value)} />;
  const control = enumSelect || boolSelect || textInput;
  if (marketAuto) {
    return <div className="workflow-designer-market-auto">
      <input type="text" readOnly aria-label={spec.name} title={title} value={displayed} />
      <span className="workflow-designer-param-type" title={t('workflowNode.marketAutoHint')}>
        {t('workflowNode.marketAuto')}
      </span>
      <button type="button" className="workflow-designer-param-clear"
        onClick={onToggleMarketManual}>{t('workflowNode.marketManual')}</button>
    </div>;
  }
  if (isAutoMarketParam(spec) && onToggleMarketManual) {
    return <div className="workflow-designer-market-auto">
      {control}
      <button type="button" className="workflow-designer-param-clear"
        onClick={onToggleMarketManual}>{t('workflowNode.marketUseAuto')}</button>
    </div>;
  }
  return control;
}

function DeclaredParamsForm({ declared, params, onChange, t, language, hideAdvanced = false }) {
  const { form, extra } = splitInterfaceParams(params, declared);
  const effectiveValue = (name) => {
    const value = Object.hasOwn(form, name) ? form[name] : undefined;
    return value != null && !(typeof value === 'string' && value.trim() === '')
      ? value : (declared.find((spec) => spec.name === name)?.default ?? '');
  };
  const visible = declared.filter((spec) => !spec.showWhen
    || Object.entries(spec.showWhen).some(([dep, values]) => values.includes(effectiveValue(dep))));
  const [marketManual, setMarketManual] = useState(false);
  const marketSpec = declared.find(isAutoMarketParam);
  const hasExtra = Object.keys(extra).length > 0;
  const commit = (nextForm, extraText) => onChange(mergeInterfaceParams({
    form: nextForm, extraText, previousParams: params, declared,
  }));
  const setDeclared = (name, raw) => {
    const nextForm = linkedMarketUpdate({
      form: { ...form, [name]: raw }, declared, changedName: name, manual: marketManual,
    });
    commit(nextForm, undefined);
  };
  const clearDeclared = (name) => commit({ ...form, [name]: '' }, undefined);
  const toggleMarketMode = () => {
    if (marketManual) {
      setMarketManual(false);
      commit(linkedMarketUpdate({ form, declared, manual: false }), undefined);
      return;
    }
    setMarketManual(true);
  };
  return <div className="workflow-designer-params">
    <p className="workflow-designer-hint">{t('workflowNode.paramsHint')}</p>
    {declared.length === 0
      ? <p className="workflow-designer-hint">{t('workflowNode.paramsEmpty')}</p>
      : visible.map((spec) => {
        const displayed = formValueFromParam(spec, form[spec.name]);
        const empty = paramValueFromForm(spec, displayed) === undefined;
        const marketAuto = Boolean(marketSpec && spec.name === marketSpec.name && !marketManual);
        return <div key={spec.name} className="workflow-designer-param" title={spec.description || undefined}>
          <div className="workflow-designer-param-head">
            <span className="workflow-designer-param-name">
              {language === 'en' ? (spec.titleEn || spec.title || spec.name) : (spec.title || spec.titleEn || spec.name)}
            </span>
            <span className="workflow-designer-param-type">{spec.type}</span>
            <span className={`workflow-designer-param-mark${spec.required ? ' is-required' : ''}`}>
              {t(spec.required ? 'workflowNode.paramsRequired' : 'workflowNode.paramsOptional')}
            </span>
          </div>
          <div className="workflow-designer-param-controls">
            <InterfaceParamField spec={spec} displayed={displayed} t={t} language={language}
              placeholder={spec.default !== undefined && spec.default !== null && spec.default !== ''
                ? String(spec.default) : undefined}
              marketAuto={marketAuto}
              onToggleMarketManual={marketSpec && spec.name === marketSpec.name ? toggleMarketMode : undefined}
              onChange={(raw) => setDeclared(spec.name, raw)} />
            <button type="button" className="workflow-designer-param-clear"
              aria-label={`${t('workflowNode.paramsClear')} ${spec.name}`}
              onClick={() => clearDeclared(spec.name)}>{t('workflowNode.paramsClear')}</button>
          </div>
          {spec.required && empty && <p className="workflow-designer-param-warn">{t('workflowNode.paramsRequiredHint')}</p>}
        </div>;
      })}
    {hideAdvanced
      ? (hasExtra
        ? <p className="workflow-designer-hint" role="status">{t('workflowNode.paramsAdvancedHidden')}</p>
        : null)
      : <details className="workflow-designer-params-advanced" defaultOpen={hasExtra}>
          <summary>{t('workflowNode.paramsAdvanced')}</summary>
          <ParamsField value={extra} label={t('workflowNode.paramsAdvancedJson')}
            onChange={(nextExtra) => commit(form, JSON.stringify(nextExtra))} />
        </details>}
  </div>;
}

function InterfaceParamsForm({ api, params, onChange, t, language }) {
  return <DeclaredParamsForm declared={interfaceParamSpecs(api)} params={params} onChange={onChange} t={t} language={language} />;
}

function GateFieldPicker({ value, options, onChange, label, t, language, emptyHint }) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const [openQuery, setOpenQuery] = useState('');
  const [active, setActive] = useState(0);
  const [draft, setDraft] = useState(null);
  const pathValue = typeof value === 'string' ? value : '';
  const echo = gateFieldPickerEcho(pathValue, options, language);
  const textValue = draft !== null ? draft : echo;
  const filterQuery = draft !== null ? draft : pathValue;
  const shown = listGateFieldPickerOptions(options, filterQuery, open ? openQuery : filterQuery);
  const reveal = () => {
    if (!open) {
      setOpenQuery(filterQuery);
      setActive(0);
    }
    setOpen(true);
  };
  const finishEdit = () => {
    setOpen(false);
    setDraft(null);
  };
  if (!options.length) {
    return <>
      <label className="workflow-designer-field"><span>{label}</span>
        <input type="text" aria-label={label} value={pathValue}
          onChange={(event) => onChange(event.target.value)} />
      </label>
      <p className="workflow-designer-hint">{emptyHint || t('workflowNode.gateFieldNoOptions')}</p>
    </>;
  }
  const choose = (item) => {
    onChange(item.path);
    setDraft(null);
    setOpen(false);
    setActive(0);
  };
  return <div className="keyword-picker workflow-designer-field" onBlur={(event) => {
    if (!event.currentTarget.contains(event.relatedTarget)) finishEdit();
  }}>
    <label htmlFor={id}>{label}</label>
    <input id={id} role="combobox" autoComplete="off" aria-label={label}
      placeholder={t('workflowNode.gateFieldSearchPlaceholder')}
      value={textValue} aria-expanded={open} aria-autocomplete="list"
      aria-controls={`${id}-list`}
      onFocus={(event) => {
        reveal();
        event?.target?.select?.();
      }}
      onChange={(event) => {
        const next = event.target.value;
        if (!open) setOpenQuery(filterQuery);
        setDraft(next);
        onChange(next);
        setOpen(true);
        setActive(0);
      }}
      onKeyDown={(event) => {
        if (event.nativeEvent.isComposing || event.keyCode === 229) return;
        if (event.key === 'Escape') { event.preventDefault(); setOpen(false); }
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
          event.preventDefault();
          reveal();
          const next = !open ? 0 : (active + (event.key === 'ArrowDown' ? 1 : -1) + shown.length) % (shown.length || 1);
          setActive(next);
        }
        if (event.key === 'Enter' && open && shown[active]) {
          event.preventDefault();
          choose(shown[active]);
        }
      }} />
    {open && <div className="keyword-picker-dropdown">
      <ul id={`${id}-list`} role="listbox" aria-label={label}>
        {shown.flatMap((item, index) => {
          const group = fieldRoleGroupKey(item);
          const prevGroup = index > 0 ? fieldRoleGroupKey(shown[index - 1]) : undefined;
          const header = group && group !== prevGroup
            ? <li key={`group:${group}`} role="presentation" className="keyword-picker-group">
                {t(fieldRoleGroupLabelKey(group))}
              </li>
            : null;
          const names = gateFieldPickerDisplay(item, language);
          const meta = [
            item.unit,
            item.fromTest ? t('workflowNode.gateFieldFromTest') : '',
            item.current ? t('workflowNode.gateFieldCurrent') : '',
          ].filter(Boolean).join(' · ');
          const option = <li key={item.path} id={`${id}-option-${index}`} role="option"
            className={item.current ? 'is-current' : undefined}
            aria-label={formatGateFieldOptionLabel(item, language, t)}
            aria-selected={active === index}
            aria-current={item.current ? 'true' : undefined}
            onMouseDown={(event) => event.preventDefault()}
            onMouseMove={() => setActive(index)} onClick={() => choose(item)}>
            <strong>{names.primary}</strong>
            {names.secondary ? <span>{names.secondary}</span> : null}
            {meta ? <small>{meta}</small> : null}
          </li>;
          return header ? [header, option] : [option];
        })}
      </ul>
      {!shown.length && <p role="status">{t('workflowNode.gateFieldCustomHint')}</p>}
    </div>}
  </div>;
}

function ScriptParamsForm({ script, params, onChange, t, language }) {
  if (!script) return null;
  return <DeclaredParamsForm declared={scriptParamSpecs(script)} params={params} onChange={onChange} t={t} language={language} hideAdvanced />;
}

function PromptDraftControls({ node, graph, onChange, t, language }) {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const context = promptDraftContext(graph, node.id);
  const fingerprint = JSON.stringify([node.id, node.data, context, language]);
  const current = useRef(fingerprint);
  const busy = useRef(false);
  current.current = fingerprint;
  useEffect(() => {
    current.current = fingerprint;
    return () => { current.current = null; };
  }, []);
  const generate = async () => {
    if (!context || busy.current) return;
    if ((node.data.text?.trim() || node.data.template?.trim())
      && !confirmPromptOverwrite(t('flow.prompt.overwriteConfirm'))) return;
    busy.current = true;
    setLoading(true);
    setError('');
    try {
      const result = await requestPromptDraft({ node_id: node.id, context, locale: language === 'en' ? 'en' : 'zh' });
      if (current.current !== fingerprint) {
        if (current.current !== null) setError(t('flow.prompt.contextChanged'));
        return;
      }
      if (typeof result?.draft !== 'string' || !result.draft.trim()) throw new Error('empty draft');
      const data = { ...node.data, text: result.draft.trim() };
      // A saved template otherwise takes precedence over the visible text at runtime.
      delete data.template;
      onChange?.({ ...node, data });
    } catch {
      if (current.current === fingerprint) setError(t('flow.prompt.genFailed'));
    } finally {
      busy.current = false;
      if (current.current !== null) setLoading(false);
    }
  };
  return <>
    <button type="button" disabled={loading || !context} aria-busy={loading} onClick={generate}>
      {t(loading ? 'flow.prompt.generating' : 'flow.prompt.generate')}
    </button>
    {!context && <p className="workflow-designer-hint">{t('flow.prompt.noUpstream')}</p>}
    {error && <p className="workflow-designer-hint" role="alert">{error}</p>}
  </>;
}

/** onChange receives the complete replacement node, onDelete/onDuplicate its id. */
export default function WorkflowNodeInspector({
  node, onChange, onDelete, onDuplicate, canDuplicate = true, scripts, scriptsUnavailable,
  graph, scriptFields,
}) {
  const { t, language } = useTranslation();
  const id = useId();
  const data = node?.data ?? {};
  const [library, setLibrary] = useState(() => ({
    scripts: Array.isArray(scripts) ? scripts : [],
    unavailable: Boolean(scriptsUnavailable),
  }));
  const [preferCompare, setPreferCompare] = useState(false);
  const [showInternalScripts, setShowInternalScripts] = useState(false);
  useEffect(() => {
    if (Array.isArray(scripts)) {
      setLibrary({ scripts, unavailable: Boolean(scriptsUnavailable) });
      return undefined;
    }
    let cancelled = false;
    fetchScriptLibrary().then((result) => {
      if (!cancelled) setLibrary(result);
    });
    return () => { cancelled = true; };
  }, [scripts, scriptsUnavailable]);
  const patch = (key, value) => onChange?.({ ...node, data: { ...node.data, [key]: value } });
  const api = DATA_INTERFACES.find((item) => item.key === data.apiKey);
  const factor = DATA_FACTORS.find((item) => item.key === data.factorKey);
  const script = library.scripts.find((item) => item.key === data.scriptKey);
  const scriptCatalog = sortScriptLibraryOptions(
    node?.type === 'watch'
      ? filterWatchScripts(library.scripts, data.scriptKey)
      : library.scripts,
  );
  const watchScriptClosed = node?.type === 'watch'
    && scriptCatalog.some((item) => item.key === data.scriptKey && item.watchClosed);
  const hasInternalScripts = scriptCatalog.some((item) => item.internal);
  const scriptOptions = showInternalScripts
    ? scriptCatalog
    : scriptCatalog.filter((item) => !item.internal);
  const scriptGroupLabel = (group) => t(
    group === 'available' ? 'workflowNode.scriptGroupAvailable'
      : group === 'internal' ? 'workflowNode.scriptGroupInternal'
        : 'workflowNode.scriptGroupOther',
  );
  const scriptSecondary = (item) => {
    const note = preferEnglishUi(language) ? (item.noteEn || item.note) : (item.note || item.noteEn);
    const marks = [];
    if (item.internal) marks.push(t('workflowNode.scriptInternalMark'));
    if (item.watchClosed) marks.push(t('workflowNode.scriptWatchClosed'));
    return [note, ...marks].filter(Boolean).join(' · ');
  };
  const windows = factorWindows(factor);
  const choose = (prefix, item) => {
    const data = { ...node.data, [`${prefix}Key`]: item?.key || '', [`${prefix}Label`]: item?.label || '', [`${prefix}LabelEn`]: item?.labelEn || '' };
    if (prefix === 'api') { delete data.legacyEndpoint; delete data.endpoint; }
    if (prefix === 'factor') { delete data.window; delete data.condition; }
    if (prefix === 'script') { data.params = {}; }
    onChange?.({ ...node, data });
  };
  const patchCondition = (part, nextValue) => {
    const current = node.data.condition && typeof node.data.condition === 'object' ? { ...node.data.condition } : {};
    if (nextValue === undefined || nextValue === '') delete current[part];
    else current[part] = nextValue;
    const data = { ...node.data };
    if (current.op || current.value != null) data.condition = current;
    else delete data.condition;
    onChange?.({ ...node, data });
  };
  const screenFactor = isScreenSpecFactor(factor);
  const conditionOps = screenFactorOps(factor);
  const valueType = screenFactorValueType(factor);
  const unitKeys = screenFactorUnits(factor);
  const unitHint = unitKeys.map((unit) => t(screenUnitLabelKey(unit) || 'workflowNode.unitHint', { unit })).filter(Boolean).join(' / ');
  const symbolKind = factorSymbolKind(factor);
  const symbolField = symbolKind === 'metal' ? 'fieldSymbolMetal' : symbolKind === 'market' ? 'fieldSymbolMarket' : 'fieldSymbol';
  const symbolPlaceholder = `${symbolField}Placeholder`;
  const fieldOptions = collectGateFieldOptions({
    node, graph, scripts: library.scripts, scriptFields,
  });
  const selectedFieldPath = typeof data.field === 'string' ? data.field : '';
  const selectedField = findGateField(selectedFieldPath, fieldOptions);
  const selectedFieldType = fieldTypeOf(selectedFieldPath, fieldOptions);
  const selectedIsBase = isBaseField(selectedField);
  const selectedIsState = isStateField(selectedField);
  const selectedIsThreshold = !selectedIsBase && !selectedIsState;
  const selectedFieldUnit = typeof selectedField?.unit === 'string' ? selectedField.unit.trim() : '';
  const compareFieldPath = typeof data.compareField === 'string' ? data.compareField : '';
  const compareMode = selectedIsThreshold && (Boolean(compareFieldPath.trim()) || preferCompare);
  const gateOps = selectedIsState
    ? gateOpsForField(selectedField, data.op)
    : resolveGateOps(selectedFieldType, data.op);
  const stateOptions = selectedIsState && Array.isArray(selectedField?.options) ? selectedField.options : [];
  const conditionEcho = describeCondition(data, fieldOptions, t, language);
  const patchGate = (updates, removeKeys = []) => {
    const next = { ...node.data, ...updates };
    for (const key of removeKeys) delete next[key];
    onChange?.({ ...node, data: next });
  };
  const setGateField = (nextPath) => {
    const selected = findGateField(nextPath, fieldOptions);
    const next = { ...node.data, field: nextPath };
    if (isStateField(selected)) {
      if (!['eq', 'ne'].includes(next.op)) next.op = 'eq';
      delete next.compareField;
      setPreferCompare(false);
    } else if (isBaseField(selected)) {
      setPreferCompare(false);
    }
    onChange?.({ ...node, data: next });
  };
  const condition = data.condition && typeof data.condition === 'object' ? data.condition : {};
  const betweenPair = Array.isArray(condition.value) ? condition.value : [];
  const unsupportedReason = t(unsupportedWindowReasonKey(factor));
  const opI18n = {
    gt: 'opGt', gte: 'opGte', lt: 'opLt', lte: 'opLte',
    eq: 'opEq', ne: 'opNe', between: 'opBetween',
    crosses_above: 'opCrossesAbove', crosses_below: 'opCrossesBelow',
    contains: 'opContains', truthy: 'opTruthy',
  };
  const setConditionOp = (nextOp) => {
    const current = node.data.condition && typeof node.data.condition === 'object' ? { ...node.data.condition } : {};
    if (!nextOp) { delete current.op; }
    else if (nextOp === 'between') {
      current.op = nextOp;
      const first = Array.isArray(current.value) ? current.value[0] : current.value;
      const second = Array.isArray(current.value) ? current.value[1] : undefined;
      current.value = [first, second];
    } else {
      current.op = nextOp;
      if (Array.isArray(current.value)) current.value = current.value[0];
    }
    const data = { ...node.data };
    if (current.op || current.value != null) data.condition = current;
    else delete data.condition;
    onChange?.({ ...node, data });
  };
  const setBetweenBound = (index, raw) => {
    if (raw !== '' && !Number.isFinite(Number(raw))) return;
    const current = node.data.condition && typeof node.data.condition === 'object' ? { ...node.data.condition } : {};
    const pair = Array.isArray(current.value) ? [...current.value] : [undefined, undefined];
    pair[index] = raw === '' ? undefined : Number(raw);
    current.op = current.op || 'between';
    current.value = pair;
    onChange?.({ ...node, data: { ...node.data, condition: current } });
  };
  const field = (key, label, multiline = false, placeholder) => {
    const value = node.data[key] ?? '';
    const props = { value: typeof value === 'string' ? value : JSON.stringify(value, null, 2), 'aria-label': t(`autoEditor.${label}`),
      placeholder: placeholder ? t(`autoEditor.${placeholder}`) : undefined,
      onChange: (event) => patch(key, event.target.value) };
    return <label className="workflow-designer-field"><span>{t(`autoEditor.${label}`)}</span>
      {multiline ? <textarea rows={5} {...props} /> : <input type="text" {...props} />}
    </label>;
  };
  return <section className="workflow-designer-inspector" aria-label={t('autoEditor.inspectorTitle')}>
    <h3>{node ? t(nodeLabelKey(node.type)) : t('autoEditor.inspectorTitle')}</h3>
    {!node ? <p>{t('autoEditor.inspectorEmpty')}</p> : <div key={node.id}>
      {node.type === 'prompt' && <>
        {field('text', 'fieldText', true)}
        <PromptDraftControls key={node.id} node={node} graph={graph} onChange={onChange} t={t} language={language} />
        {typeof node.data.template === 'string' && node.data.template.trim()
          ? <p className="workflow-designer-hint">{t('workflowNode.promptTemplateHint')}</p>
          : null}
      </>}
      {node.type === 'data_api' && <>
        <KeywordPicker items={WORKFLOW_DATA_INTERFACES} label={t('autoEditor.interfaceField')}
          value={{ key: node.data.apiKey, label: api?.labelZh || node.data.apiLabel, labelEn: api?.labelEn || node.data.apiLabelEn }}
          onChange={(item) => choose('api', item)} secondary={(item) => interfacePickerNote(item, language)} />
        <InterfaceParamsForm api={api} params={node.data.params} t={t} language={language} onChange={(params) => patch('params', params)} />
      </>}
      {node.type === 'data_factor' && <>
        <KeywordPicker items={DATA_FACTORS} label={t('autoEditor.factorField')}
          value={{ key: node.data.factorKey, label: factor?.labelZh || node.data.factorLabel, labelEn: factor?.labelEn || node.data.factorLabelEn }}
          onChange={(item) => choose('factor', item)} secondary={(item) => {
            const bits = [item.window, item.unit].filter(Boolean);
            if (item.supported === false) bits.push(t('workflowNode.unsupportedSuffix').trim());
            return bits.join(' · ');
          }} />
        <label className="workflow-designer-field"><span>{t('autoEditor.windowLabel')}</span>
          {windows.length > 0 || typeof node.data.window === 'string' ? <select value={node.data.window ?? ''}
            onChange={(event) => patch('window', event.target.value || undefined)}>
            <option value="">—</option>
            {[...new Set([...windows, ...(node.data.window != null ? [String(node.data.window)] : [])])].map((window) => {
              const blocked = isUnsupportedFactorWindow(factor, window);
              return <option key={window} value={window} disabled={blocked}
                title={blocked ? unsupportedReason : undefined}>
                {blocked ? `${window}${t('workflowNode.unsupportedSuffix')}` : window}
              </option>;
            })}
          </select> : <input type="number" min="1" step="1" value={node.data.window ?? ''}
            onChange={(event) => {
              const value = event.target.value;
              if (!value || (Number.isSafeInteger(Number(value)) && Number(value) > 0)) patch('window', value ? Number(value) : undefined);
            }} />}
        </label>
        {(factor?.supported === false || isUnsupportedFactorWindow(factor, node.data.window)) &&
          <p className="workflow-designer-hint" title={unsupportedReason}>{unsupportedReason}</p>}
        {screenFactor && <>
          <label className="workflow-designer-field"><span>{t('workflowNode.fieldCondition')}</span>
            <select aria-label={t('workflowNode.fieldConditionOp')} value={condition.op ?? ''}
              onChange={(event) => setConditionOp(event.target.value || undefined)}>
              <option value="">—</option>
              {conditionOps.map((op) => <option key={op} value={op}>{t(`workflowNode.${opI18n[op] || op}`)}</option>)}
            </select>
          </label>
          {condition.op === 'between' ? <div className="workflow-designer-field">
            <span>{t('workflowNode.fieldConditionValue')}</span>
            <div className="workflow-designer-range">
              <input type="number" aria-label={t('workflowNode.fieldConditionValueMin')}
                value={betweenPair[0] ?? ''}
                onChange={(event) => setBetweenBound(0, event.target.value)} />
              <span aria-hidden="true">–</span>
              <input type="number" aria-label={t('workflowNode.fieldConditionValueMax')}
                value={betweenPair[1] ?? ''}
                onChange={(event) => setBetweenBound(1, event.target.value)} />
            </div>
          </div> : valueType === 'boolean' ? <label className="workflow-designer-field">
            <span>{t('workflowNode.fieldConditionValueBool')}</span>
            <select aria-label={t('workflowNode.fieldConditionValueBool')}
              value={condition.value === true ? 'true' : condition.value === false ? 'false' : ''}
              onChange={(event) => {
                const next = event.target.value;
                patchCondition('value', next === '' ? undefined : next === 'true');
              }}>
              <option value="">—</option>
              <option value="true">{t('workflowNode.boolTrue')}</option>
              <option value="false">{t('workflowNode.boolFalse')}</option>
            </select>
          </label> : valueType === 'enum' ? <label className="workflow-designer-field">
            <span>{t('workflowNode.fieldConditionValueEnum')}</span>
            <select aria-label={t('workflowNode.fieldConditionValueEnum')}
              value={condition.value == null ? '' : String(condition.value)}
              onChange={(event) => {
                const raw = event.target.value;
                const option = (factor?.enumOptions || []).find((item) => String(item.value) === raw);
                patchCondition('value', option ? option.value : (raw || undefined));
              }}>
              <option value="">—</option>
              {(factor?.enumOptions || []).map((item) => <option key={String(item.value)} value={String(item.value)}>
                {item.labelZh || item.labelEn || String(item.value)}
              </option>)}
            </select>
          </label> : <label className="workflow-designer-field">
            <span>{t('workflowNode.fieldConditionValue')}</span>
            <input type="number" aria-label={t('workflowNode.fieldConditionValue')}
              value={typeof condition.value === 'number' || typeof condition.value === 'string' ? condition.value : ''}
              onChange={(event) => {
                const value = event.target.value;
                if (value !== '' && !Number.isFinite(Number(value))) return;
                patchCondition('value', value === '' ? undefined : Number(value));
              }} />
          </label>}
          {unitHint && <p className="workflow-designer-hint">{t('workflowNode.unitHint', { unit: unitHint })}</p>}
        </>}
        <label className="workflow-designer-field"><span>{t(`workflowNode.${symbolField}`)}</span>
          <input type="text" aria-label={t(`workflowNode.${symbolField}`)}
            placeholder={t(`workflowNode.${symbolPlaceholder}`)}
            value={typeof node.data.symbol === 'string' ? node.data.symbol : ''}
            onChange={(event) => patch('symbol', event.target.value)} />
        </label>
      </>}
      {DISPLAY_NODE_TYPES.includes(node.type) && <WorkflowSimpleChainPanel key={node.id} node={node} onChange={onChange} t={t} language={language} SecurityPicker={SecurityPicker} />}
      {node.type === 'output' && <>
        <label className="workflow-designer-field"><span>{t('autoEditor.formatLabel')}</span>
          <select aria-label={t('autoEditor.formatLabel')} value={node.data.format} onChange={(event) => patch('format', event.target.value)}>
            <option value="markdown">{t('autoEditor.formatMarkdown')}</option>
            <option value="html">{t('autoEditor.formatHtml')}</option>
          </select>
        </label>
        {field('supplement', 'outputSupplementLabel', true, 'outputSupplementPlaceholder')}
        <p>{t('autoEditor.outputSupplementHint')}</p>
      </>}
      {(node.type === 'data_script' || node.type === 'watch') && <>
        {library.unavailable && <p className="workflow-designer-hint">{t('workflowNode.scriptLibraryUnavailable')}</p>}
        {!library.unavailable && library.scripts.length === 0 && <p className="workflow-designer-hint">{t('workflowNode.scriptLibraryEmpty')}</p>}
        <KeywordPicker items={scriptOptions} label={t('workflowNode.fieldScript')}
          value={{ key: node.data.scriptKey, label: script?.labelZh || node.data.scriptLabel, labelEn: script?.labelEn || node.data.scriptLabelEn }}
          onChange={(item) => choose('script', item)}
          groupOf={scriptLibraryGroup}
          groupLabel={scriptGroupLabel}
          optionClassName={(item) => item.internal ? 'is-internal' : undefined}
          secondary={scriptSecondary}
          limit={Math.max(scriptOptions.length, 20)}
          footer={hasInternalScripts ? (
            <button type="button" className="keyword-picker-internal-toggle"
              aria-pressed={showInternalScripts}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => setShowInternalScripts((open) => !open)}>
              {t('workflowNode.showInternalScripts')}
            </button>
          ) : null} />
        {watchScriptClosed && <p className="workflow-designer-hint">{t('workflowNode.scriptWatchClosedHint')}</p>}
        {script?.internal && <p className="workflow-designer-param-warn">{t('workflowNode.scriptInternalHint')}</p>}
        <ScriptParamsForm script={script} params={node.data.params} t={t} language={language} onChange={(params) => patch('params', params)} />
      </>}
      {node.type === 'data_script' && <>
        <label className="workflow-designer-field"><span>{t('workflowNode.fieldTimeoutSec')}</span>
          <input type="number" min="1" step="1" aria-label={t('workflowNode.fieldTimeoutSec')}
            value={node.data.timeoutSec ?? ''}
            onChange={(event) => {
              const value = event.target.value;
              if (!value) { const next = { ...node.data }; delete next.timeoutSec; onChange?.({ ...node, data: next }); return; }
              if (Number.isFinite(Number(value)) && Number(value) > 0) patch('timeoutSec', Number(value));
            }} />
        </label>
        <p className="workflow-designer-hint">{t('workflowNode.timeoutHint')}</p>
        <label className="workflow-designer-field"><span>{t('workflowNode.fieldNote')}</span>
          <input type="text" aria-label={t('workflowNode.fieldNote')}
            value={typeof node.data.note === 'string' ? node.data.note : ''}
            onChange={(event) => patch('note', event.target.value)} />
        </label>
      </>}
      {(node.type === 'gate' || node.type === 'watch') && <>
        <GateFieldPicker
          value={selectedFieldPath}
          options={fieldOptions} label={t('workflowNode.fieldGateField')} t={t} language={language}
          emptyHint={script?.internal
            ? t('workflowNode.gateFieldNoOptionsInternal')
            : t('workflowNode.gateFieldNoOptions')}
          onChange={setGateField}
        />
        {selectedIsBase && <div className="workflow-designer-base-hint">
          <p>{t('workflowNode.baseFieldHint')}</p>
          <button type="button" aria-label={t('workflowNode.baseFieldRewrite', { field: selectedFieldPath })}
            onClick={() => {
              setPreferCompare(false);
              onChange?.({ ...node, data: applyBaseFieldRewrite(node.data, selectedFieldPath) });
            }}>
            {t('workflowNode.baseFieldRewrite', { field: selectedFieldPath })}
          </button>
        </div>}
        <label className="workflow-designer-field"><span>{t('workflowNode.fieldGateOp')}</span>
          <select aria-label={t('workflowNode.fieldGateOp')} value={node.data.op || ''}
            aria-invalid={gateOps.stale || undefined}
            onChange={(event) => {
              const op = event.target.value;
              if (['between', 'not_between'].includes(op)) {
                setPreferCompare(false);
                patchGate({ op, value: node.data.value === '' ? '' : Number(node.data.value) }, ['compareField']);
              } else patchGate({ op }, ['value2']);
            }}>
            <option value="">—</option>
            {gateOps.ops.map((op) => <option key={op} value={op}>{t(gateOpLabelKey(op) || `workflowNode.${op}`)}</option>)}
          </select>
        </label>
        {gateOps.stale && <p className="workflow-designer-param-warn">{t('workflowNode.gateOpStale')}</p>}
        {selectedIsThreshold && !['between', 'not_between'].includes(node.data.op) && <div className="workflow-designer-compare-mode" role="group"
          aria-label={t('workflowNode.compareMode')}>
          <button type="button" aria-pressed={!compareMode}
            onClick={() => {
              setPreferCompare(false);
              onChange?.({ ...node, data: applyCompareMode(node.data, 'fixed') });
            }}>{t('workflowNode.compareModeFixed')}</button>
          <button type="button" aria-pressed={compareMode}
            onClick={() => {
              setPreferCompare(true);
              onChange?.({ ...node, data: applyCompareMode(node.data, 'field', compareFieldPath) });
            }}>{t('workflowNode.compareModeField')}</button>
        </div>}
        {selectedIsState && stateOptions.length > 0 ? <label className="workflow-designer-field">
          <span>{t('workflowNode.fieldGateValue')}</span>
          <select aria-label={t('workflowNode.fieldGateValue')}
            value={node.data.value == null ? '' : String(node.data.value)}
            onChange={(event) => patch('value', event.target.value)}>
            <option value="">—</option>
            {stateOptions.map((item) => <option key={String(item.value)} value={String(item.value)}>
              {stateOptionLabel(selectedField, item.value, language) || String(item.value)}
            </option>)}
          </select>
        </label> : !compareMode ? <>
          <label className="workflow-designer-field"><span>{t('workflowNode.fieldGateValue')}</span>
            <div className="workflow-designer-value-row">
              <input type="text" aria-label={t('workflowNode.fieldGateValue')}
                value={node.data.value == null ? '' : String(node.data.value)}
                onChange={(event) => patch('value', ['between', 'not_between'].includes(node.data.op) && event.target.value !== '' ? Number(event.target.value) : event.target.value)} />
              {selectedFieldUnit ? <span className="workflow-designer-value-unit">{selectedFieldUnit}</span> : null}
            </div>
          </label>
          {selectedFieldUnit === '%' && <p className="workflow-designer-hint">{t('workflowNode.gateValuePercentHint')}</p>}
        </> : null}
        <div hidden={!compareMode || selectedIsState}>
          <GateFieldPicker
            value={compareFieldPath}
            options={baseFieldOptions(fieldOptions)}
            label={t('workflowNode.fieldCompareField')} t={t} language={language}
            emptyHint={t('workflowNode.gateFieldNoOptions')}
            onChange={(next) => patchGate({ compareField: next }, ['value'])}
          />
        </div>
        {['between', 'not_between'].includes(node.data.op) && <label className="workflow-designer-field"><span>{t('flow.indicator.upper')}</span>
          <input type="number" step="any" aria-label={t('flow.indicator.upper')} value={node.data.value2 ?? ''}
            onChange={(event) => patch('value2', event.target.value === '' ? '' : Number(event.target.value))} />
        </label>}
        {node.data.op === 'truthy' && <p className="workflow-designer-hint">{t('workflowNode.gateValueOptional')}</p>}
        {conditionEcho && <p className="workflow-designer-condition-echo" role="status">{conditionEcho}</p>}
      </>}
      {node.type === 'gate' && <label className="workflow-designer-field"><span>{t('workflowNode.fieldOnMiss')}</span>
        <select aria-label={t('workflowNode.fieldOnMiss')} value={GATE_ON_MISS} disabled>
          <option value={GATE_ON_MISS}>{t('workflowNode.onMissSilent')}</option>
        </select>
      </label>}
      {node.type === 'branch' && <>
        <p className="workflow-designer-hint">{t('workflowNode.branchHiddenHint')}</p>
        <label className="workflow-designer-field"><span>{t('workflowNode.fieldBranchCases')}</span>
          <textarea rows={6} readOnly aria-label={t('workflowNode.fieldBranchCases')}
            value={JSON.stringify(Array.isArray(node.data.cases) ? node.data.cases : [], null, 2)} />
        </label>
      </>}
      {node.type === 'watch' && <>
        <label className="workflow-designer-field"><span>{t('workflowNode.fieldIntervalSec')}</span>
          <input type="number" min={MIN_WATCH_INTERVAL_SEC} step="1" aria-label={t('workflowNode.fieldIntervalSec')}
            value={node.data.intervalSec ?? DEFAULT_WATCH_INTERVAL_SEC}
            onChange={(event) => {
              const value = event.target.value;
              if (value === '') { patch('intervalSec', ''); return; }
              if (Number.isFinite(Number(value))) patch('intervalSec', Number(value));
            }} />
        </label>
        <p className="workflow-designer-hint">{t('workflowNode.intervalHint')}</p>
        <label className="workflow-designer-field"><span>{t('workflowNode.fieldCooldownSec')}</span>
          <input type="number" min="0" step="1" aria-label={t('workflowNode.fieldCooldownSec')}
            value={node.data.cooldownSec ?? DEFAULT_WATCH_COOLDOWN_SEC}
            onChange={(event) => {
              const value = event.target.value;
              if (value === '') { patch('cooldownSec', DEFAULT_WATCH_COOLDOWN_SEC); return; }
              if (Number.isFinite(Number(value))) patch('cooldownSec', Number(value));
            }} />
        </label>
        <p className="workflow-designer-hint">{t('workflowNode.cooldownHint')}</p>
        <label className="workflow-designer-field"><span>{t('workflowNode.watchDailyLimit')}</span>
          <input type="number" min="0" max="100" step="1" aria-label={t('workflowNode.watchDailyLimit')}
            aria-describedby={`${id}-daily-limit-hint`}
            value={node.data.dailyLimit || ''}
            onChange={(event) => {
              const value = event.target.value;
              patch('dailyLimit', value === '' ? undefined : Math.min(100, Math.max(0, intOrDefault(value, 0))));
            }} />
        </label>
        <p id={`${id}-daily-limit-hint`} className="workflow-designer-hint">{t('workflowNode.watchDailyLimitHint')}</p>
        <label className="workflow-designer-field workflow-designer-check">
          <span className="workflow-designer-check-row">
            <input type="checkbox" aria-label={t('workflowNode.fieldOffHours')}
              checked={(node.data.offHours ?? DEFAULT_WATCH_OFF_HOURS) === true}
              onChange={(event) => patch('offHours', event.target.checked)} />
            {t('workflowNode.fieldOffHours')}
          </span>
        </label>
        <p className="workflow-designer-hint">{t('workflowNode.offHoursHint')}</p>
        <label className="workflow-designer-field"><span>{t('workflowNode.fieldWatchAction')}</span>
          <select aria-label={t('workflowNode.fieldWatchAction')}
            value={node.data.action || DEFAULT_WATCH_ACTION}
            onChange={(event) => patch('action', event.target.value)}>
            {WATCH_ACTIONS.map((action) => <option key={action} value={action}>
              {t(action === 'notify_only' ? 'workflowNode.actionNotifyOnly' : 'workflowNode.actionTriggerRun')}
            </option>)}
          </select>
        </label>
      </>}
      {node.type === 'notify' && <fieldset>
        <legend>{t('autoEditor.fieldChannel')}</legend>
        <NotifyChannelSelect id={`${id}-channel`} value={node.data.channel} onChange={(channel) => patch('channel', channel)} />
        <p className="workflow-designer-hint">{t('workflowNode.notifyContentHint')}</p>
      </fieldset>}
      <div className="workflow-designer-actions">
        {onDuplicate && <button type="button" disabled={!canDuplicate} title={!canDuplicate ? t('workflowNode.singletonHint') : undefined}
          onClick={() => { if (canDuplicate) onDuplicate(node.id); }}>{t('autoEditor.duplicateNode')}</button>}
        {onDelete && <button type="button" onClick={() => onDelete(node.id)}>{t('autoEditor.deleteNode')}</button>}
      </div>
    </div>}
  </section>;
}
