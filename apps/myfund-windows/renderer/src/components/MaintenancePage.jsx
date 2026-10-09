/**
 * 全局系统维护页：全屏居中，强制走深色 token（与 html[data-theme=dark] 一致）。
 * props: { onRetry?: () => void, retrying?: boolean }
 */
export default function MaintenancePage({ onRetry, retrying = false }) {
  return (
    <div className="maintenance-page">
      <div className="maintenance-inner">
        <h1 className="page-title">系统维护中</h1>
        <p className="page-sub">系统正在维护升级，请稍后再访问</p>
        {typeof onRetry === 'function' && (
          <button
            type="button"
            className="btn-primary maintenance-retry"
            onClick={onRetry}
            disabled={retrying}
          >
            {retrying ? '检测中…' : '重试'}
          </button>
        )}
      </div>
    </div>
  );
}
