import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { markdownLinkLabel } from './markdownLinks.js';

function GlobeIcon() {
  return (
    <svg
      className="md-link-icon"
      width="14"
      height="14"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      aria-hidden="true"
    >
      <circle cx="12" cy="12" r="9" />
      <path d="M3 12h18M12 3a15 15 0 0 1 0 18M12 3a15 15 0 0 0 0 18" />
    </svg>
  );
}

function MarkdownAnchor({ href, children, ...rest }) {
  const label = markdownLinkLabel(href, children);
  const external = /^https?:\/\//i.test(String(href || ''));
  return (
    <a
      href={href}
      className="md-link"
      {...(external ? { target: '_blank', rel: 'noopener noreferrer' } : {})}
      {...rest}
    >
      <GlobeIcon />
      <span className="md-link-text">{label}</span>
    </a>
  );
}

function MarkdownTable({ children, ...rest }) {
  return (
    <div className="md-table-wrap">
      <table {...rest}>{children}</table>
    </div>
  );
}

const markdownComponents = {
  a: MarkdownAnchor,
  table: MarkdownTable,
};

export function BotMarkdown({ text }) {
  if (!text) return null;
  return (
    <div className="markdown-body">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={markdownComponents}>
        {text}
      </ReactMarkdown>
    </div>
  );
}
