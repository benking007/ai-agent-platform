import { useEffect } from 'react';
import { useParams } from 'react-router-dom';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import { installPublicShareRobots } from '../../lib/publicSharePresentation.js';
import { MicroRuntime } from './MicroResearch.jsx';
import { microCopy } from './copy.js';

export default function PublicMicroShare() {
  const { token } = useParams();
  const { language } = useTranslation();
  const copy = microCopy(language);
  useEffect(() => installPublicShareRobots(document), []);
  useEffect(() => {
    const previous = document.title;
    document.title = `${copy.title} · InvstBot`;
    return () => { document.title = previous; };
  }, [copy.title]);
  return <main className="micro-public-page">
    <header className="micro-public-header"><a href="/" className="micro-public-brand" rel="noreferrer" referrerPolicy="no-referrer"><img src="/favicon.svg" alt="" width="27" height="27" />InvstBot</a><span>{copy.sharePublic}</span></header>
    <MicroRuntime key={token} publicToken={token} copy={copy} standalone />
  </main>;
}
