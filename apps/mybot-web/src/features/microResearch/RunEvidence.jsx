import { microCanResume, microFailedIntro, microFailureAction, microFailureDraft, microIsGenerating, microPassed, microRunIsContinue, microStageDurations } from '../../lib/microAppsApi.js';
import { microErrorMessage } from './copy.js';
import { microSourceWasRead } from '../../lib/microResearchEvidence.js';
import { formatUserTime } from '../../lib/shareTime.js';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import VisualReviewEvidence from './VisualReviewEvidence.jsx';

export function RequirementEvidence({ run, copy }) {
  const head = run?.progress?.[0] || {};
  const requirements = run?.self_test?.requirements || head.requirements;
  const report = run?.self_test?.business_acceptance || head.business_acceptance;
  const visual = run?.self_test?.visual_review || head.visual_review;
  return <>
    {requirements && <details className="micro-evidence">
      <summary>{copy.requirementsTitle}</summary>
      <p>{requirements.goal || requirements.original_request}</p>
      {requirements.functions?.length > 0 && <ul>{requirements.functions.map((item, index) => <li key={item.id || index}>{item.description}</li>)}</ul>}
      {requirements.data_needs?.length > 0 && <><h4>{copy.dataCapabilities}</h4><ul className="micro-capabilities">{requirements.data_needs.map((item, index) => {
        const sourceRead = microSourceWasRead(item, report);
        return <li key={item.id || index}>
        <strong>{item.description || copy.dataKinds[item.kind] || copy.dataKinds.unknown}</strong>
        <span className={`micro-evidence-status is-${sourceRead ? 'supported' : item.status}`}>{sourceRead ? copy.sourceRead : copy.capabilityStatus[item.status] || copy.capabilityStatus.unverified}</span>
        <small>{sourceRead ? copy.sourceReadHint : item.status === 'unsupported' ? copy.unsupportedCapability : item.status === 'unverified' ? copy.unverifiedCapability : copy.availableCapability}</small>
      </li>; })}</ul></>}
      {requirements.acceptance?.length > 0 && <><h4>{copy.acceptanceCriteria}</h4><ul>{requirements.acceptance.map((item, index) => <li key={item.id || index}>{typeof item === 'string' ? item : item.description}</li>)}</ul></>}
    </details>}
    {report && <details className="micro-evidence">
      <summary>{copy.acceptanceResults} · {copy.acceptanceStatus[report.status] || copy.acceptanceStatus.unverified}</summary>
      <p className="micro-help">{copy.acceptanceScope}</p>
      <ul className="micro-acceptance-results">{(report.results || []).map((result, index) => <li key={`${result.id || index}:${result.scenario || index}`}>
        <span className={`micro-evidence-status is-${result.status}`}>{copy.acceptanceStatus[result.status] || copy.acceptanceStatus.unverified}</span>
        <span>{copy.scenarios[result.scenario] || result.scenario} · {result.description}</span>
      </li>)}</ul>
      {report.unverified?.length > 0 && <p className="micro-help">{copy.acceptanceUnverified}: {report.unverified.map((item) => requirements?.acceptance?.find((criterion) => criterion.id === item.id)?.description || item.id).join('、')}</p>}
    </details>}
    <VisualReviewEvidence report={visual} mode={head.quality?.vision_mode} copy={copy} />
  </>;
}

export default function RunStatus({ run, copy }) {
  const { language } = useTranslation();
  const generating = microIsGenerating(run);
  const passed = microPassed(run) || ['saved', 'published'].includes(run?.status);
  const stopped = run?.status === 'stopped';
  const failed = run?.status === 'failed';
  const continuing = microRunIsContinue(run);
  const resumable = microCanResume(run);
  const recovery = run?.recovery;
  const checkpointAt = recovery?.checkpoint_at ? formatUserTime(recovery.checkpoint_at, { language }) : '';
  const entries = Array.isArray(run?.progress) ? run.progress : [];
  const editPlan = continuing ? entries[0]?.edit_plan : null;
  const checks = Array.isArray(run?.self_test?.checks) ? run.self_test.checks : [
    ...(run?.self_test?.test ? [{ name: copy.stepTest, status: run.self_test.test.status, passed: run.self_test.test.passed ?? run.self_test.test.ok }] : []),
    ...(run?.self_test?.visual_qa ? [{ name: copy.stepVisual, status: run.self_test.visual_qa.status, passed: run.self_test.visual_qa.passed ?? run.self_test.visual_qa.ok }] : []),
  ];
  const billing = run?.billing || {};
  const refunded = billing.refunded === true || ['refunded', 'refund_complete'].includes(billing.status) || Number(billing.refunded_points) > 0;
  const nothingCharged = billing.status === 'not_charged' || Number(billing.points ?? billing.charged_points ?? -1) === 0;
  const draft = failed ? microFailureDraft(run) : null;
  const draftGaps = Array.isArray(draft?.gaps) ? draft.gaps : [];
  const stages = [...(continuing ? [['inspect', copy.stepInspect], ['edit', copy.stepEdit]] : [['prepare', copy.stepPrepare], ['generat', copy.stepBuild]]), ['test', copy.stepTest], ['visual_qa', copy.stepVisual]];
  const latest = String(entries.at(-1)?.stage || '');
  const current = ['business_acceptance', 'vision_review'].includes(latest) ? stages.length - 1 : stages.findIndex(([step]) => latest.includes(step) || (step === 'edit' && latest.includes('generat')));
  const stageLabels = { refining: copy.refining, vision_review: copy.visualReviewPending, resuming: copy.resumingTask, compacting: copy.compacting, testing: copy.stepTest, business_acceptance: copy.acceptanceResults, edit_plan: copy.editPlan, edit_summary: copy.passedTitle, generating: copy.stepBuild, inspecting: copy.stepInspect, editing: copy.stepEdit, prepare: continuing ? copy.stepInspect : copy.stepPrepare };
  const pendingTitle = resumable ? copy.resumeAvailable : stageLabels[latest] || (continuing ? copy.editPending : copy.pending);
  const head = entries[0] || {};
  const requirements = run?.self_test?.requirements || head.requirements;
  const goal = requirements?.goal || requirements?.original_request || '';
  const shown = entries.slice(-30);
  const durations = microStageDurations(shown);
  return <>
    <section className={`micro-run-state${passed ? ' is-passed' : failed ? ' is-failed' : ''}`} aria-live="polite" aria-busy={generating && !resumable}>
      <div className="micro-run-heading"><span className={generating && !resumable ? 'micro-spinner' : 'micro-result-icon'} aria-hidden="true">{generating && !resumable ? '' : passed ? '✓' : '!'}</span><div><h3>{generating ? pendingTitle : passed ? copy.passedTitle : stopped ? copy.stoppedTitle : copy.failedTitle}</h3><p>{generating ? resumable ? copy.resumeTaskHint : copy.pendingBody : passed ? copy.passedBody : stopped ? copy.stoppedBody : microFailedIntro(run, copy)}</p></div></div>
      {generating && recovery && (resumable || Number(recovery.checkpoint_revision) > 0) && <div className="micro-recovery-evidence"><p className="micro-help">{resumable ? copy.resumeBudgetHint : copy.checkpointSaved}</p>{checkpointAt && <p className="micro-help">{copy.checkpointTime} <time dateTime={recovery.checkpoint_at}>{checkpointAt}</time></p>}{Number(recovery.remaining_seconds) > 0 && <p className="micro-help">{copy.recoveryTime.replace('{minutes}', String(Math.ceil(recovery.remaining_seconds / 60)))}</p>}</div>}
      <ol className="micro-stages" aria-label={continuing ? copy.editSteps : copy.steps}>{stages.map(([step, label], index) => <li key={step} className={index <= (passed ? stages.length : Math.max(0, current)) ? 'active' : ''}><span />{label}</li>)}</ol>
      {goal ? <p className="micro-process-goal"><span>{copy.processGoal}</span>{goal}</p> : null}
      {shown.length > 0 && <ol className="micro-process" aria-label={copy.processTitle}>{shown.map((entry, index) => {
        const duration = durations[index];
        const currentStep = index === shown.length - 1 && generating && !resumable;
        const title = entry.message || stageLabels[entry.stage] || entry.step || copy.processTitle;
        const meta = [
          entry.step && entry.max_steps ? copy.processStep.replace('{step}', String(entry.step)).replace('{total}', String(entry.max_steps)) : '',
          duration != null ? copy.stageSeconds.replace('{seconds}', String(Math.max(1, Math.round(duration / 1000)))) : '',
          entry.attempt ? copy.processAttempt.replace('{attempt}', String(entry.attempt)) : '',
        ].filter(Boolean);
        return <li key={`${entry.stage || 'step'}-${index}`} className={currentStep ? 'is-current' : 'is-done'}>
          <span className="micro-process-rail" aria-hidden="true"><span className="micro-process-dot" /></span>
          <div className="micro-process-body"><strong>{title}</strong>{meta.length ? <p className="micro-process-meta">{meta.join(' · ')}</p> : null}</div>
        </li>;
      })}</ol>}
      {(failed || stopped) && <>{failed && <><p className="micro-failure-summary">{microErrorMessage(run.error, copy)}</p><p className="micro-help micro-failure-action">{copy.failureActions[microFailureAction(run)]}</p></>}{draftGaps.length > 0 && <div className="micro-failure-draft"><p className="micro-help">{copy.failureDraftGaps}</p><ul>{draftGaps.map((gap) => <li key={`${gap.id}:${gap.reason}`}>{gap.id}{gap.reason ? ` · ${gap.reason}` : ''}{gap.description ? ` · ${gap.description}` : ''}</li>)}</ul></div>}<p className="micro-refund">{nothingCharged ? copy.refundNone : refunded ? copy.refundDone : copy.refundPending}</p></>}
      {editPlan?.diagnosis && Array.isArray(editPlan.steps) && <div className="micro-log micro-edit-plan"><h4>{copy.editPlan}</h4><p>{editPlan.diagnosis}</p><ol>{editPlan.steps.map((step, index) => <li key={index}>{step}</li>)}</ol></div>}
      {Number(entries[0]?.compaction_count) > 0 && <p className="micro-help">{copy.compactionCount.replace('{count}', String(entries[0].compaction_count))}</p>}
      {entries[0]?.coding_resources?.length > 0 && <div className="micro-log"><h4>{copy.codingResources}</h4><ul>{entries[0].coding_resources.map((resource, index) => <li key={resource.id || index}>{resource.id} · {resource.version}<code>{String(resource.sha256 || '').slice(0, 12)}</code></li>)}</ul></div>}
      {checks.length > 0 && <details className="micro-log"><summary>{copy.checks}</summary><ul>{checks.map((check, index) => <li key={index}>{['passed', 'pass', 'green'].includes(check.status) || check.passed === true ? '✓' : '–'} {check.name || check.title || check.message}</li>)}</ul></details>}
    </section>
    <RequirementEvidence run={run} copy={copy} />
  </>;
}
