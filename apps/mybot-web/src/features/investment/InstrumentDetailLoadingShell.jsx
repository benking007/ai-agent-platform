import FeatureDialog from '../automations/components/FeatureDialog.jsx';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import './instrument-detail.css';
export function DetailSkeleton() {
  const { language } = useTranslation();
  return <div className="instrument-loading" role="status" aria-label={language === 'en' ? 'Loading instrument' : '正在加载单品资料'}><div /><div /><div /></div>;
}
export default function InstrumentDetailLoadingShell({ title, onClose }) {
  return <FeatureDialog title={title} onClose={onClose} wide className="instrument-detail-dialog"><DetailSkeleton /></FeatureDialog>;
}
