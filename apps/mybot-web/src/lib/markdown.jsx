import React, { useMemo, useRef } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { markdownLinkLabel } from './markdownLinks.js';
import { headingIdsInOrder } from './markdownHeadings.js';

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

const baseMarkdownComponents = {
  a: MarkdownAnchor,
  table: MarkdownTable,
};

function makeAnchoredHeading(Tag, idsRef, indexRef) {
  return function AnchoredHeading({ children, ...rest }) {
    const id = idsRef[indexRef.current];
    indexRef.current += 1;
    return (
      <Tag {...rest} id={id || undefined} className={id ? 'md-heading-anchor' : undefined}>
        {children}
      </Tag>
    );
  };
}

function buildAnchoredComponents(ids, indexRef) {
  return {
    ...baseMarkdownComponents,
    h1: makeAnchoredHeading('h1', ids, indexRef),
    h2: makeAnchoredHeading('h2', ids, indexRef),
    h3: makeAnchoredHeading('h3', ids, indexRef),
    h4: makeAnchoredHeading('h4', ids, indexRef),
    h5: makeAnchoredHeading('h5', ids, indexRef),
    h6: makeAnchoredHeading('h6', ids, indexRef),
  };
}

export function BotMarkdown({ text, withHeadingIds = false }) {
  const ids = useMemo(
    () => (withHeadingIds ? headingIdsInOrder(text) : []),
    [withHeadingIds, text],
  );
  const indexRef = useRef(0);
  indexRef.current = 0;
  const components = useMemo(
    () => (withHeadingIds ? buildAnchoredComponents(ids, indexRef) : baseMarkdownComponents),
    [withHeadingIds, ids],
  );
  if (!text) return null;
  return (
    <div className="markdown-body">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>
        {text}
      </ReactMarkdown>
    </div>
  );
}
