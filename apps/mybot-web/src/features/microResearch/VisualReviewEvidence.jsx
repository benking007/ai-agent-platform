export default function VisualReviewEvidence({ report, mode, copy }) {
  if (!report && mode !== 'off') return null;
  if (report && report.scope !== 'multimodal_screenshot_review') report = { status: 'unverified', errors: ['visual_response_invalid'] };
  const status = mode === 'off' ? 'off' : report?.status || 'unverified';
  return <details className="micro-evidence micro-visual-evidence">
    <summary>{copy.visualReviewTitle} · {copy.visualStatus[status] || copy.visualStatus.unverified}</summary>
    <p className="micro-help">{copy.visualScope}</p>
    {mode && <p className="micro-help">{copy.visualPolicy[mode] || ''}</p>}
    {report?.summary && <p>{report.summary}</p>}
    {report?.issues?.length > 0 && <ul className="micro-visual-issues">{report.issues.map((issue, index) => <li key={index}>
      <span className={`micro-evidence-status is-${issue.severity === 'minor' ? 'unverified' : 'failed'}`}>{copy.visualSeverity[issue.severity] || copy.visualSeverity.minor}</span>
      <strong>{copy.visualViewport[issue.viewport] || copy.visualViewport.both} · {copy.visualCategory[issue.category] || copy.visualCategory.other}</strong>
      <p>{issue.description}</p><p className="micro-help">{copy.visualSuggestion}: {issue.suggestion}</p>
    </li>)}</ul>}
    {report?.suggestions?.length > 0 && <><h4>{copy.visualSuggestions}</h4><ul>{report.suggestions.map((suggestion, index) => <li key={index}>{suggestion}</li>)}</ul></>}
    {report?.limitations?.length > 0 && <><h4>{copy.visualLimitations}</h4><ul>{report.limitations.map((limitation, index) => <li key={index}>{limitation}</li>)}</ul></>}
    {report?.errors?.length > 0 && <p className="micro-help">{copy.visualErrors[report.errors[0]] || copy.visualUnverified}</p>}
    {report?.evidence?.length > 0 && <><h4>{copy.visualEvidence}</h4><ul className="micro-visual-captures">{report.evidence.map((capture, index) => <li key={capture.sha256 || index}>{copy.visualViewport[capture.name] || copy.visualViewport.both} · {capture.viewport?.width} × {capture.viewport?.height}<code>{String(capture.sha256 || '').slice(0, 16)}</code></li>)}</ul><p className="micro-help">{copy.visualPrivacy}</p></>}
  </details>;
}
