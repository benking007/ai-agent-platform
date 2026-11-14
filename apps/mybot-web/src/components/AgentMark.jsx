import { useEffect, useState } from 'react';

export default function AgentMark({ icon, name }) {
  const src = String(icon || '').trim();
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setFailed(false);
  }, [src]);

  if (src && !failed) {
    return (
      <img
        src={src}
        alt=""
        className="delivery-icon"
        onError={() => setFailed(true)}
      />
    );
  }
  const mark = String(name || '?').slice(0, 1);
  return <span className="delivery-icon fallback" aria-hidden="true">{mark}</span>;
}
