import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dictionaries } from './i18n.js';
import {
  FEEDBACK_COMMENT_MAX_LENGTH,
  buildFeedbackPayload,
  canSubmitFeedback,
  findRunFeedback,
  normalizeFeedbackEnvelope,
} from './automationFeedback.js';
import {
  ANALYSIS_KIND,
  ART_COLLAPSED_KEY,
  ART_KIND_TAB_KEY,
  ART_TREE_DEFAULT,
  ART_TREE_MAX,
  ART_TREE_MIN,
  ART_TREE_RAIL,
  AUTOMATION_KIND,
  ancestorDirPaths,
  artifactCrumbs,
  artifactKindOf,
  clampTreeWidth,
  collapsedAfterViewportChange,
  emptyArtifactsMessageKey,
  filterTreeByKind,
  findTreeNode,
  friendlyArtifactErrorKey,
  HTML_PREVIEW_MAX_HEIGHT,
  HTML_PREVIEW_MIN_HEIGHT,
  HTML_PREVIEW_MODAL_MAX_HEIGHT,
  HTML_PREVIEW_MODAL_MIN_HEIGHT,
  initialCollapsed,
  isHtmlArtifact,
  isMarkdownArtifact,
  kindTabForNode,
  looksLikeRawJsonError,
  pairedArtifactPath,
  readArtifactsPathQuery,
  readCollapsedPref,
  readKindTabPref,
  resolveArtifactPath,
  selectArtifactPreviewKind,
  selectKindTab,
  shouldPersistCollapsed,
  shouldShowResizeHandle,
  stripPathQuery,
  treeNodeChrome,
  treeNodePaddingLeft,
  treeWidthFromDrag,
  treeWidthPx,
  writeCollapsedPref,
  writeKindTabPref,
  artifactExtOf,
  clampHtmlPreviewHeight,
} from './artifactsLayout.js';

function memStorage(seed = {}) {
  const map = { ...seed };
  return {
    getItem: (k) => (k in map ? map[k] : null),
    setItem: (k, v) => {
      map[k] = String(v);
    },
    _map: map,
  };
}

describe('clampTreeWidth', () => {
  it('clamps to 200–420 inclusive', () => {
    assert.equal(clampTreeWidth(199), ART_TREE_MIN);
    assert.equal(clampTreeWidth(200), 200);
    assert.equal(clampTreeWidth(300), 300);
    assert.equal(clampTreeWidth(420), 420);
    assert.equal(clampTreeWidth(421), ART_TREE_MAX);
    assert.equal(clampTreeWidth(9999), ART_TREE_MAX);
  });

  it('falls back to default on non-finite', () => {
    assert.equal(clampTreeWidth(NaN), ART_TREE_DEFAULT);
    assert.equal(clampTreeWidth(undefined), ART_TREE_DEFAULT);
    assert.equal(clampTreeWidth('x'), ART_TREE_DEFAULT);
  });

  it('pointer delta is clamped to 200–420', () => {
    assert.equal(treeWidthFromDrag({ startWidth: 300, startX: 400, clientX: 450 }), 350);
    assert.equal(treeWidthFromDrag({ startWidth: 300, startX: 400, clientX: 100 }), ART_TREE_MIN);
    assert.equal(treeWidthFromDrag({ startWidth: 300, startX: 400, clientX: 900 }), ART_TREE_MAX);
  });
});

describe('collapsed state machine', () => {
  it('uses dedicated localStorage key', () => {
    assert.equal(ART_COLLAPSED_KEY, 'myfund.artifacts.collapsed');
    assert.equal(ART_COLLAPSED_KEY.startsWith('myfund_'), false);
  });

  it('mobile initial is always collapsed (storage ignored)', () => {
    const storage = memStorage({ [ART_COLLAPSED_KEY]: '0' });
    assert.equal(initialCollapsed({ isMobile: true, storage }), true);
  });

  it('desktop initial reads storage, default false', () => {
    assert.equal(initialCollapsed({ isMobile: false, storage: memStorage() }), false);
    assert.equal(
      initialCollapsed({ isMobile: false, storage: memStorage({ [ART_COLLAPSED_KEY]: '1' }) }),
      true,
    );
    assert.equal(
      initialCollapsed({ isMobile: false, storage: memStorage({ [ART_COLLAPSED_KEY]: '0' }) }),
      false,
    );
  });

  it('viewport change: mobile forces collapse; desktop restores pref', () => {
    const storage = memStorage({ [ART_COLLAPSED_KEY]: '0' });
    assert.equal(collapsedAfterViewportChange({ isMobile: true, storage }), true);
    assert.equal(collapsedAfterViewportChange({ isMobile: false, storage }), false);
    writeCollapsedPref(storage, true);
    assert.equal(readCollapsedPref(storage), true);
    assert.equal(collapsedAfterViewportChange({ isMobile: false, storage }), true);
  });

  it('persists only on desktop', () => {
    assert.equal(shouldPersistCollapsed({ isMobile: true }), false);
    assert.equal(shouldPersistCollapsed({ isMobile: false }), true);
  });
});

describe('resize handle + rail width', () => {
  it('hides handle when collapsed or mobile', () => {
    assert.equal(shouldShowResizeHandle({ collapsed: false, isMobile: false }), true);
    assert.equal(shouldShowResizeHandle({ collapsed: true, isMobile: false }), false);
    assert.equal(shouldShowResizeHandle({ collapsed: false, isMobile: true }), false);
  });

  it('desktop expanded uses clamped width; rail is 44; mobile defers to CSS', () => {
    assert.equal(treeWidthPx({ collapsed: false, isMobile: false, width: 180 }), 200);
    assert.equal(treeWidthPx({ collapsed: false, isMobile: false, width: 500 }), 420);
    assert.equal(treeWidthPx({ collapsed: true, isMobile: false, width: 300 }), ART_TREE_RAIL);
    assert.equal(treeWidthPx({ collapsed: false, isMobile: true, width: 300 }), undefined);
  });
});

describe('artifacts ?path= query', () => {
  it('reads / strips path and lists ancestor dirs', () => {
    assert.equal(readArtifactsPathQuery('?path=reports/w6.md'), 'reports/w6.md');
    assert.equal(readArtifactsPathQuery('path=a.md&x=1'), 'a.md');
    assert.equal(readArtifactsPathQuery(''), '');
    assert.equal(stripPathQuery('?path=a.md&tab=1'), '?tab=1');
    assert.equal(stripPathQuery('?path=a.md&run_id=12'), '?run_id=12');
    assert.equal(stripPathQuery('?path=a.md'), '');
    assert.deepEqual(ancestorDirPaths('reports/2026/w6.md'), ['reports', 'reports/2026']);
    assert.deepEqual(ancestorDirPaths('w6.md'), []);
  });
});

function sampleArtifactTree() {
  return [
    {
      name: 'analyses',
      path: 'analyses',
      type: 'dir',
      kind: 'analysis',
      children: [
        {
          name: 'report.md',
          path: 'analyses/report.md',
          type: 'file',
          ext: 'md',
          kind: 'analysis',
        },
        {
          name: 'report.html',
          path: 'analyses/report.html',
          type: 'file',
          ext: 'html',
          kind: 'analysis',
        },
      ],
    },
    {
      name: 'weekly.md',
      path: 'weekly.md',
      type: 'file',
      ext: 'md',
      kind: 'automation',
    },
    {
      name: 'reports',
      path: 'reports',
      type: 'dir',
      kind: 'automation',
      children: [
        {
          name: 'inner.md',
          path: 'reports/inner.md',
          type: 'file',
          ext: 'md',
          kind: 'automation',
        },
      ],
    },
  ];
}

describe('artifact kind tabs', () => {
  it('splits analysis dir and root automation files into their tabs', () => {
    const tree = sampleArtifactTree();
    const analysis = filterTreeByKind(tree, ANALYSIS_KIND);
    const automation = filterTreeByKind(tree, AUTOMATION_KIND);

    assert.deepEqual(
      analysis.map((node) => node.path),
      ['analyses/report.md', 'analyses/report.html'],
    );
    assert.equal(analysis.some((node) => node.path === 'analyses'), false);
    assert.equal(analysis.some((node) => node.path === 'weekly.md'), false);
    assert.equal(analysis.every((node) => node.type === 'file'), true);

    assert.deepEqual(automation.map((node) => node.path), ['weekly.md', 'reports']);
    assert.deepEqual(automation[1].children.map((node) => node.path), ['reports/inner.md']);
    assert.equal(automation.some((node) => node.path === 'analyses'), false);
  });

  it('keeps nested dirs under analyses after flattening the root folder', () => {
    const tree = [
      {
        name: 'analyses',
        path: 'analyses',
        type: 'dir',
        kind: 'analysis',
        children: [
          { name: 'top.md', path: 'analyses/top.md', type: 'file', kind: 'analysis' },
          {
            name: 'nested',
            path: 'analyses/nested',
            type: 'dir',
            kind: 'analysis',
            children: [
              { name: 'inner.md', path: 'analyses/nested/inner.md', type: 'file', kind: 'analysis' },
            ],
          },
        ],
      },
    ];
    const analysis = filterTreeByKind(tree, ANALYSIS_KIND);
    assert.deepEqual(analysis.map((node) => node.path), ['analyses/top.md', 'analyses/nested']);
    assert.equal(analysis.some((node) => node.path === 'analyses'), false);
    assert.deepEqual(analysis[1].children.map((node) => node.path), ['analyses/nested/inner.md']);
  });

  it('resolves ?path= to the same analyses/<file> node after flattening', () => {
    const tree = sampleArtifactTree();
    const analysis = filterTreeByKind(tree, ANALYSIS_KIND);
    const full = resolveArtifactPath(tree, 'analyses/report.md');
    const short = resolveArtifactPath(tree, 'report.md');
    assert.equal(full?.path, 'analyses/report.md');
    assert.equal(short?.path, 'analyses/report.md');
    assert.equal(findTreeNode(analysis, 'analyses/report.md')?.path, 'analyses/report.md');
    assert.equal(resolveArtifactPath(analysis, 'analyses/report.html')?.path, 'analyses/report.html');
    assert.equal(resolveArtifactPath(tree, 'weekly.md')?.path, 'weekly.md');
    assert.equal(kindTabForNode(full), ANALYSIS_KIND);
  });

  it('falls back to analyses/ path when kind is missing', () => {
    const tree = [
      {
        name: 'analyses',
        path: 'analyses',
        type: 'dir',
        children: [{ name: 'x.md', path: 'analyses/x.md', type: 'file' }],
      },
      { name: 'root.md', path: 'root.md', type: 'file' },
    ];
    assert.equal(artifactKindOf(tree[0]), ANALYSIS_KIND);
    assert.equal(artifactKindOf(tree[0].children[0]), ANALYSIS_KIND);
    assert.equal(artifactKindOf(tree[1]), AUTOMATION_KIND);
    assert.deepEqual(filterTreeByKind(tree, ANALYSIS_KIND).map((n) => n.path), ['analyses/x.md']);
    assert.deepEqual(filterTreeByKind(tree, AUTOMATION_KIND).map((n) => n.path), ['root.md']);
  });

  it('does not reserve expander placeholder classes on leaf rows', () => {
    const fileChrome = treeNodeChrome({ type: 'file', path: 'analyses/report.md' });
    const emptyDir = treeNodeChrome({ type: 'dir', path: 'analyses/empty', children: [] });
    const dirChrome = treeNodeChrome({
      type: 'dir',
      path: 'reports',
      children: [{ path: 'reports/a.md', type: 'file' }],
    });
    assert.equal(fileChrome.leaf, true);
    assert.equal(fileChrome.expandable, false);
    assert.equal(fileChrome.expanderClass, '');
    assert.equal(fileChrome.expanderClass.includes('art-chevron-gap'), false);
    assert.equal(emptyDir.expanderClass, '');
    assert.equal(dirChrome.expandable, true);
    assert.equal(dirChrome.expanderClass, 'art-chevron');
    assert.equal(treeNodePaddingLeft(0), 8);
    assert.equal(treeNodePaddingLeft(1), 20);
  });

  it('defaults to analysis tab and remembers the last selection', () => {
    const storage = memStorage();
    assert.equal(readKindTabPref(storage), ANALYSIS_KIND);
    writeKindTabPref(storage, AUTOMATION_KIND);
    assert.equal(storage._map[ART_KIND_TAB_KEY], AUTOMATION_KIND);
    assert.equal(readKindTabPref(storage), AUTOMATION_KIND);
    assert.equal(readKindTabPref(memStorage({ [ART_KIND_TAB_KEY]: 'nope' })), ANALYSIS_KIND);
  });

  it('clears a cross-kind selection when switching tabs', () => {
    const analysisFile = { path: 'analyses/report.md', kind: 'analysis', type: 'file' };
    const automationFile = { path: 'weekly.md', kind: 'automation', type: 'file' };
    const storage = memStorage();

    const toAuto = selectKindTab({
      tab: AUTOMATION_KIND,
      selected: analysisFile,
      persist: true,
      storage,
    });
    assert.equal(toAuto.tab, AUTOMATION_KIND);
    assert.equal(toAuto.selected, null);
    assert.equal(readKindTabPref(storage), AUTOMATION_KIND);

    const stay = selectKindTab({ tab: AUTOMATION_KIND, selected: automationFile });
    assert.equal(stay.selected, automationFile);
    assert.equal(kindTabForNode(analysisFile), ANALYSIS_KIND);
    assert.equal(kindTabForNode(automationFile), AUTOMATION_KIND);
  });

  it('uses distinct empty-state keys per tab', () => {
    assert.equal(emptyArtifactsMessageKey(ANALYSIS_KIND), 'artifacts.emptyAnalysis');
    assert.equal(emptyArtifactsMessageKey(AUTOMATION_KIND), 'artifacts.emptyAutomation');
    assert.equal(emptyArtifactsMessageKey(''), 'artifacts.emptyAnalysis');
  });

  it('maps md/html pairs for download actions', () => {
    assert.equal(pairedArtifactPath('analyses/report.md'), 'analyses/report.html');
    assert.equal(pairedArtifactPath('analyses/report.html'), 'analyses/report.md');
    assert.equal(pairedArtifactPath('weekly.txt'), '');
  });
});

describe('artifact preview kind', () => {
  it('classifies html / markdown / source from path or filename', () => {
    assert.equal(artifactExtOf('automations/out/Report.HTML'), 'html');
    assert.equal(artifactExtOf('dir.with.dots/note.HTM'), 'htm');
    assert.equal(isHtmlArtifact('workspace/output.html'), true);
    assert.equal(isHtmlArtifact('workspace/output.HTM'), true);
    assert.equal(isHtmlArtifact('workspace/output.md'), false);
    assert.equal(isMarkdownArtifact('notes.markdown'), true);
    assert.equal(isMarkdownArtifact('notes.md'), true);
    assert.equal(isMarkdownArtifact('notes.html'), false);
    assert.equal(selectArtifactPreviewKind('runs/12/report.html'), 'html');
    assert.equal(selectArtifactPreviewKind('runs/12/report.htm'), 'html');
    assert.equal(selectArtifactPreviewKind('runs/12/report.MD'), 'markdown');
    assert.equal(selectArtifactPreviewKind('runs/12/readme.markdown'), 'markdown');
    assert.equal(selectArtifactPreviewKind('runs/12/data.json'), 'source');
    assert.equal(selectArtifactPreviewKind('runs/12/notes.txt'), 'source');
    assert.equal(selectArtifactPreviewKind('no-ext'), 'source');
    assert.equal(selectArtifactPreviewKind(''), 'source');
    assert.equal(selectArtifactPreviewKind(null), 'source');
  });

  it('clamps iframe height for page vs modal containers', () => {
    assert.equal(clampHtmlPreviewHeight(100), HTML_PREVIEW_MIN_HEIGHT);
    assert.equal(clampHtmlPreviewHeight(800), 800);
    assert.equal(clampHtmlPreviewHeight(99999), HTML_PREVIEW_MAX_HEIGHT);
    assert.equal(clampHtmlPreviewHeight(NaN), HTML_PREVIEW_MIN_HEIGHT);
    assert.equal(
      clampHtmlPreviewHeight(100, HTML_PREVIEW_MODAL_MIN_HEIGHT, HTML_PREVIEW_MODAL_MAX_HEIGHT),
      HTML_PREVIEW_MODAL_MIN_HEIGHT,
    );
    assert.equal(
      clampHtmlPreviewHeight(360, HTML_PREVIEW_MODAL_MIN_HEIGHT, HTML_PREVIEW_MODAL_MAX_HEIGHT),
      360,
    );
    assert.equal(
      clampHtmlPreviewHeight(900, HTML_PREVIEW_MODAL_MIN_HEIGHT, HTML_PREVIEW_MODAL_MAX_HEIGHT),
      HTML_PREVIEW_MODAL_MAX_HEIGHT,
    );
  });

  it('run detail picks html iframe / md markdown / other source, without autoEditor keys', () => {
    const runDetail = readFileSync(new URL('../components/AutomationRunDetailModal.jsx', import.meta.url), 'utf8');
    const preview = readFileSync(new URL('../components/HtmlArtifactPreview.jsx', import.meta.url), 'utf8');
    const artifacts = readFileSync(new URL('../pages/Artifacts.jsx', import.meta.url), 'utf8');
    const css = readFileSync(new URL('../styles/automations.css', import.meta.url), 'utf8');

    assert.match(runDetail, /selectArtifactPreviewKind/);
    assert.match(runDetail, /HtmlArtifactPreview/);
    assert.match(runDetail, /previewKind === 'html'/);
    assert.match(runDetail, /previewKind === 'markdown'/);
    assert.match(runDetail, /previewKind === 'source'/);
    assert.match(runDetail, /kind === 'html'/);
    assert.doesNotMatch(runDetail, /previewExt !== 'md'/);
    assert.doesNotMatch(runDetail, /autoEditor\./);
    assert.match(preview, /artifactsApi\.fetchBlob/);
    assert.match(preview, /URL\.createObjectURL/);
    assert.match(preview, /<iframe/);
    assert.match(preview, /sandbox="allow-same-origin"/);
    assert.match(preview, /friendlyArtifactErrorKey/);
    assert.match(artifacts, /HtmlArtifactPreview/);
    assert.match(css, /\.auto-run-html-preview/);
    assert.equal(dictionaries.zh['automations.runFileLoadFailed'], '文件读取失败');
    assert.ok(dictionaries.zh['autoEditor.title']);
  });
});

describe('friendly artifact errors', () => {
  it('never surfaces raw backend JSON and maps 401/404', () => {
    assert.equal(looksLikeRawJsonError('{"detail":"Not authenticated"}'), true);
    assert.equal(looksLikeRawJsonError('not json'), false);
    assert.equal(friendlyArtifactErrorKey({ status: 401 }), 'artifacts.authExpired');
    assert.equal(
      friendlyArtifactErrorKey({ message: 'HTTP 401' }),
      'artifacts.authExpired',
    );
    assert.equal(
      friendlyArtifactErrorKey({ message: '{"detail":"Not authenticated"}' }),
      'artifacts.authExpired',
    );
    assert.equal(
      friendlyArtifactErrorKey({ message: '{"detail":"file missing"}' }),
      'artifacts.loadFailed',
    );
    assert.equal(friendlyArtifactErrorKey({ status: 404 }), 'artifacts.loadFailed');
    assert.equal(
      friendlyArtifactErrorKey({ status: 500, message: '{"detail":"boom"}' }, { fallback: 'artifacts.readFailed' }),
      'artifacts.readFailed',
    );
    assert.equal(
      dictionaries.zh['artifacts.tabAnalysis'],
      '分析产物',
    );
    assert.equal(dictionaries.en['artifacts.tabAnalysis'], 'Analysis artifacts');
    assert.equal(dictionaries.zh['artifacts.tabAutomation'], '自动化产物');
    assert.equal(dictionaries.en['artifacts.tabAutomation'], 'Automation artifacts');
    assert.equal(dictionaries.zh['artifacts.loadFailed'], '加载失败');
    assert.equal(dictionaries.zh['artifacts.authExpired'], '鉴权过期，请刷新重试');
    assert.equal(dictionaries.en['artifacts.authExpired'], 'Session expired, please refresh and retry');
    assert.equal(dictionaries.zh['artifacts.emptyAnalysis'], '暂无分析产物');
    assert.equal(dictionaries.en['artifacts.emptyAutomation'], 'No automation artifacts');
  });
});

describe('artifact crumbs', () => {
  it('omits the root title crumb and hides an empty trail', () => {
    assert.deepEqual(artifactCrumbs(''), []);
    assert.deepEqual(artifactCrumbs(null), []);
    assert.deepEqual(artifactCrumbs(undefined), []);
    assert.deepEqual(artifactCrumbs('analyses/report.md'), [
      { label: 'analyses', path: 'analyses' },
      { label: 'report.md', path: 'analyses/report.md' },
    ]);
    assert.equal(artifactCrumbs('analyses/report.md').some((c) => c.path === ''), false);
    assert.equal(artifactCrumbs('weekly.txt')[0]?.label, 'weekly.txt');
  });

  it('does not render leftover root crumb under the page title', () => {
    const src = readFileSync(new URL('../pages/Artifacts.jsx', import.meta.url), 'utf8');
    const css = readFileSync(new URL('../styles/artifacts.css', import.meta.url), 'utf8');
    assert.match(src, /className="page-title">\s*\{t\(pageTab === 'knowledge' \? 'knowledgeGraph\.title' : 'artifacts\.title'\)\}/);
    assert.match(src, /artifactCrumbs\(selected\?\.path\)/);
    assert.match(src, /crumbs\.length > 0/);
    assert.match(src, /artifacts\.tabAnalysis/);
    assert.match(src, /common\.collapseDirectory/);
    assert.doesNotMatch(src, /if \(!selected\?\.path\) return \[\{ label: t\('artifacts\.title'\)/);
    assert.match(css, /\.art-header \.page-title \{\s*margin: 0;/);
  });
});

describe('automation report feedback', () => {
  it('normalizes task preferences and resolves the current run feedback', () => {
    const normalized = normalizeFeedbackEnvelope({
      recent: [
        { id: 2, run_id: 12, helpful: true, comment: '多关注白银' },
        { id: 1, run_id: 11, helpful: false, comment: '更关注风险' },
      ],
      feedback_preferences: ['多关注白银', ' 多关注白银 ', '更关注风险'],
      aggregate: { total: 2, helpful_count: 1 },
    });
    assert.deepEqual(normalized.preferences, ['多关注白银', '更关注风险']);
    assert.equal(findRunFeedback(normalized.recent, '12').id, 2);
    assert.equal(findRunFeedback(normalized.recent, 99), null);
  });

  it('builds a bounded rating + one-line follow-up payload', () => {
    assert.deepEqual(buildFeedbackPayload(true, '  多关注白银  '), {
      helpful: true,
      comment: '多关注白银',
    });
    assert.equal(
      buildFeedbackPayload(null, '银'.repeat(800)).comment.length,
      FEEDBACK_COMMENT_MAX_LENGTH,
    );
    assert.equal(canSubmitFeedback(null, '  '), false);
    assert.equal(canSubmitFeedback(false, ''), true);
  });

  it('renders the shared card below both report surfaces and exposes task preferences', () => {
    const component = readFileSync(new URL('../components/AutomationFeedback.jsx', import.meta.url), 'utf8');
    const artifacts = readFileSync(new URL('../pages/Artifacts.jsx', import.meta.url), 'utf8');
    const runDetail = readFileSync(new URL('../components/AutomationRunDetailModal.jsx', import.meta.url), 'utf8');
    const taskDetail = readFileSync(new URL('../components/AutomationDetailModal.jsx', import.meta.url), 'utf8');
    const api = readFileSync(new URL('../api/client.js', import.meta.url), 'utf8');
    const css = readFileSync(new URL('../styles/components.css', import.meta.url), 'utf8');

    assert.match(component, /automationFeedback\.helpful/);
    assert.match(component, /automationFeedback\.unhelpful/);
    assert.match(component, /automationFeedback\.followUp/);
    assert.match(component, /api\.submitFeedback/);
    assert.match(artifacts, /<AutomationFeedback/);
    assert.match(runDetail, /<AutomationFeedback/);
    assert.match(taskDetail, /feedbackPreferences\.map/);
    assert.match(api, /runs\/\$\{encodeURIComponent\(runId\)\}\/feedback/);
    assert.match(css, /\.automation-feedback/);
    assert.equal(dictionaries.zh['automationFeedback.helpful'], '有用');
    assert.equal(dictionaries.zh['automationFeedback.unhelpful'], '无用');
    assert.ok(dictionaries.en['automationFeedback.saved']);
  });
});
