import React, { useMemo, useRef } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import BotFace from '../components/BotFace.jsx';
import { isMailtoHref, markdownLinkLabel, remarkMailtoEmails, splitEmailSegments } from './markdownLinks.js';
import { headingIdsInOrder } from './markdownHeadings.js';
import { repairCjkEmphasisFlanking } from './markdownFlanking.js';
import { botIdFromMentionHref, mentionBots, mentionHref, splitBotMentions } from './mentions.js';
import { publicShareUrlTransform } from './publicShareSafety.js';

function PublicShareAnchor({ href, children }) {
  if (!href) return <span>{children}</span>;
  return <a href={href} target={href.startsWith('#') ? undefined : '_blank'} rel="noopener noreferrer" referrerPolicy="no-referrer">{children}</a>;
}

function PublicShareImage({ alt }) {
  return alt ? <span className="public-share-image-note">{alt}</span> : null;
}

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

export function BotMention({ bot, onOpenBot }) {
  const id = bot?.id;
  const name = String(bot?.name || '').trim();
  if (!name) return null;
  return (
    <button
      type="button"
      className="bot-mention"
      onClick={() => onOpenBot?.(id)}
    >
      <BotFace bot={bot} name={name} size="sm" animated={false} />
      <span className="bot-mention-name">{name}</span>
    </button>
  );
}

function MarkdownAnchor({ href, children, node: _node, bots, onOpenBot, ...rest }) {
  const mentionId = botIdFromMentionHref(href);
  if (mentionId) {
    const bot = mentionBots(bots).find((item) => String(item.id) === mentionId);
    return (
      <BotMention
        bot={bot || { id: mentionId, name: markdownLinkLabel(href, children) }}
        onOpenBot={onOpenBot}
      />
    );
  }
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

function walkMarkdown(node, visit) {
  if (!node || typeof node !== 'object') return;
  visit(node);
  const children = node.children;
  if (!Array.isArray(children)) return;
  for (const child of children) walkMarkdown(child, visit);
}

export function remarkBotMentions(bots) {
  const catalog = mentionBots(bots);
  return function plugin() {
    return (tree) => {
      if (!catalog.length) return;
      const parents = [];
      walkMarkdown(tree, (node) => {
        if (Array.isArray(node.children) && node.type !== 'link' && node.type !== 'code' && node.type !== 'inlineCode') {
          parents.push(node);
        }
      });
      for (const parent of parents) {
        const next = [];
        for (const child of parent.children) {
          if (child?.type !== 'text' || !String(child.value || '').includes('@')) {
            next.push(child);
            continue;
          }
          const parts = splitBotMentions(child.value, catalog);
          if (parts.length === 1 && parts[0].type === 'text') {
            next.push(child);
            continue;
          }
          for (const part of parts) {
            if (part.type === 'mention') {
              next.push({
                type: 'link',
                url: mentionHref(part.bot.id),
                children: [{ type: 'text', value: part.bot.name }],
              });
            } else if (part.value) {
              next.push({ type: 'text', value: part.value });
            }
          }
        }
        parent.children = next;
      }
    };
  };
}

export function PlainTextWithEmails({ text, bots = null, onOpenBot = null }) {
  const mentions = splitBotMentions(text, bots);
  if (mentions.length === 1 && mentions[0].type === 'text') {
    return renderEmailParts(mentions[0].value, 'mail');
  }
  return mentions.map((part, index) => (
    part.type === 'mention'
      ? <BotMention key={`mention-${index}`} bot={part.bot} onOpenBot={onOpenBot} />
      : <span key={`chunk-${index}`}>{renderEmailParts(part.value, `mail-${index}`)}</span>
  ));
}

function renderEmailParts(text, keyPrefix) {
  const parts = splitEmailSegments(text);
  if (parts.length === 1 && parts[0].type === 'text') return parts[0].value;
  return parts.map((part, index) => (
    part.type === 'email'
      ? (
        <a key={`${keyPrefix}-${index}`} className="md-link md-link-mail" href={`mailto:${part.value}`}>
          {part.value}
        </a>
      )
      : <span key={`${keyPrefix}-text-${index}`}>{part.value}</span>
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

export function BotMarkdown({ text, withHeadingIds = false, bots = null, onOpenBot = null, publicShare = false }) {
  const source = useMemo(() => repairCjkEmphasisFlanking(text), [text]);
  const ids = useMemo(
    () => (withHeadingIds ? headingIdsInOrder(text) : []),
    [withHeadingIds, text],
  );
  const indexRef = useRef(0);
  indexRef.current = 0;
  const components = useMemo(() => {
    const anchor = function Anchor(props) {
      return <MarkdownAnchor {...props} bots={bots} onOpenBot={onOpenBot} />;
    };
    const base = withHeadingIds ? buildAnchoredComponents(ids, indexRef) : baseMarkdownComponents;
    if (publicShare) return { ...base, a: PublicShareAnchor, img: PublicShareImage };
    return { ...base, a: anchor };
  }, [withHeadingIds, ids, bots, onOpenBot, publicShare]);
  const remarkPlugins = useMemo(
    () => [remarkGfm, remarkMailtoEmails, remarkBotMentions(publicShare ? null : bots)],
    [bots, publicShare],
  );
  if (!text) return null;
  return (
    <div className="markdown-body">
      <ReactMarkdown remarkPlugins={remarkPlugins} components={components} skipHtml={publicShare} urlTransform={publicShare ? publicShareUrlTransform : undefined}>
        {source}
      </ReactMarkdown>
    </div>
  );
}
