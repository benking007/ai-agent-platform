import React, { useMemo, useRef } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { isMailtoHref, markdownLinkLabel, remarkMailtoEmails, splitEmailSegments } from './markdownLinks.js';
import { headingIdsInOrder } from './markdownHeadings.js';
import { repairCjkEmphasisFlanking } from './markdownFlanking.js';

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

function MarkdownAnchor({ href, children, node: _node, ...rest }) {
  const label = markdownLinkLabel(href, children);
  const mailto = isMailtoHref(href);
  const external = /^https?:\/\//i.test(String(href || ''));
  return (
    <a
      href={href}
      className={mailto ? 'md-link md-link-mail' : 'md-link'}
      {...(external ? { target: '_blank', rel: 'noopener noreferrer' } : {})}
      {...rest}
    >
      {mailto ? null : <GlobeIcon />}
      <span className="md-link-text">{label}</span>
    </a>
  );
}

export function PlainTextWithEmails({ text }) {
  const parts = splitEmailSegments(text);
  if (parts.length === 1 && parts[0].type === 'text') return parts[0].value;
  return parts.map((part, index) => (
    part.type === 'email'
      ? (
        <a key={`mail-${index}`} className="md-link md-link-mail" href={`mailto:${part.value}`}>
          {part.value}
        </a>
      )
      : <span key={`text-${index}`}>{part.value}</span>
  ));
}

function MarkdownTable({ children, node: _node, ...rest }) {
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
  return function AnchoredHeading({ children, node: _node, ...rest }) {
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
  const source = useMemo(() => repairCjkEmphasisFlanking(text), [text]);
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
      <ReactMarkdown remarkPlugins={[remarkGfm, remarkMailtoEmails]} components={components}>
        {source}
      </ReactMarkdown>
    </div>
  );
}
