import { useTranslation } from '../../components/PreferencesProvider.jsx';
import { useInstrumentDetails } from './InstrumentDetailsProvider.jsx';
import './product-mentions.css';

export default function ProductMention({ match, children }) {
  const details = useInstrumentDetails();
  const { language } = useTranslation();
  if (!details || !match?.targets?.length) return <>{children}</>;
  return <button type="button" className="product-mention" title={language === 'en' ? 'Open instrument details' : '查看产品详情'} onClick={() => details.openCandidates(match.targets, match.text)}>
    <span>{children || match.text}</span>
  </button>;
}
