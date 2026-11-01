import { Component, lazy, Suspense, useMemo, useState } from 'react';
import FeatureDialog from '../features/automations/components/FeatureDialog.jsx';
import ErrorNotice from './ErrorNotice.jsx';
import { useTranslation } from './PreferencesProvider.jsx';

class DialogBoundary extends Component {
  state = { error: null };
  static getDerivedStateFromError(error) { return { error }; }
  render() { return this.state.error ? this.props.fallback(this.state.error) : this.props.children; }
}

/** Keep the page usable when a deferred editor chunk cannot be downloaded. */
export default function LazyDialog({ load, title, onClose, themeStyle, wide = true, Fallback, ...props }) {
  const { t } = useTranslation();
  const [attempt, setAttempt] = useState(0);
  const Dialog = useMemo(() => lazy(load), [load, attempt]);
  const shellWide = Fallback ? false : wide;
  const pending = Fallback
    ? <Fallback title={title} onClose={onClose} themeStyle={themeStyle} />
    : <FeatureDialog title={title} onClose={onClose} style={themeStyle} wide={shellWide}><div className="feature-skeleton" role="status" aria-label={t('manage.loading')} /></FeatureDialog>;
  return <DialogBoundary key={attempt} fallback={(error) => <FeatureDialog title={title} onClose={onClose} style={themeStyle} wide={shellWide}>
    <ErrorNotice error={error} onRetry={() => setAttempt((value) => value + 1)} />
  </FeatureDialog>}>
    <Suspense fallback={pending}>
      <Dialog {...props} themeStyle={themeStyle} onClose={onClose} />
    </Suspense>
  </DialogBoundary>;
}
