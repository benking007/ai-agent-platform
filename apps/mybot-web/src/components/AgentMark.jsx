import { useEffect, useState } from 'react';
import expertFace from '../assets/expert-face.svg';
import { EXPERT_AGENT_ICON } from '../lib/thread.js';

export default function AgentMark({ icon, name, kind }) {
  const remote = String(icon || '').trim();
  const [src, setSrc] = useState(remote);
  const [failed, setFailed] = useState(false);
  const expert = kind === 'myfund_expert' || remote === EXPERT_AGENT_ICON;

  useEffect(() => {
    setSrc(remote);
    setFailed(false);
  }, [remote]);

  if (src && !failed) {
    return (
      <img
        src={src}
        alt=""
        className="delivery-icon"
        onError={() => {
          if (expert && src !== expertFace) {
            setSrc(expertFace);
            return;
          }
          setFailed(true);
        }}
      />
    );
  }
  const mark = String(name || '?').slice(0, 1);
  return <span className="delivery-icon fallback" aria-hidden="true">{mark}</span>;
}
