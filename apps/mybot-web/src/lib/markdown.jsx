import React, { useMemo } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import BotFace from '../components/BotFace.jsx';
import { isMailtoHref, markdownLinkLabel, remarkMailtoEmails, splitEmailSegments } from './markdownLinks.js';
import { headingIdsInOrder, remarkHeadingIds } from './markdownHeadings.js';
import { repairCjkEmphasisFlanking } from './markdownFlanking.js';
import { botIdFromMentionHref, mentionBots, mentionHref, splitBotMentions } from './mentions.js';
import { publicShareUrlTransform } from './publicShareSafety.js';
import { useInstrumentDetails } from '../features/investment/InstrumentDetailsProvider.jsx';
import ProductMention from '../features/investment/ProductMention.jsx';
import useInstrumentMentions from '../features/investment/useInstrumentMentions.js';
import { remarkInstrumentMentions, splitProductMentions } from './instrumentMentions.js';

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

function MarkdownAnchor({ href, children, node: _node, bots, onOpenBot, products = [], ...rest }) {
  const productIndex = _node?.properties?.['data-instrument-mention'];
  if (productIndex != null && products[Number(productIndex)]) return <ProductMention match={products[Number(productIndex)]}>{children}</ProductMention>;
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

export function PlainTextWithEmails({ text, bots = null, onOpenBot = null, resolveProducts = true }) {
  const details = useInstrumentDetails();
  const products = useInstrumentMentions(text, resolveProducts && Boolean(details));
  const mentions = splitBotMentions(text, bots);
  if (mentions.length === 1 && mentions[0].type === 'text') {
    return renderEmailParts(mentions[0].value, 'mail', products);
  }
  return mentions.map((part, index) => (
    part.type === 'mention'
      ? <BotMention key={`mention-${index}`} bot={part.bot} onOpenBot={onOpenBot} />
      : <span key={`chunk-${index}`}>{renderEmailParts(part.value, `mail-${index}`, products)}</span>
  ));
}

function renderEmailParts(text, keyPrefix, products = []) {
  const parts = splitEmailSegments(text);
  function productParts(value) {
    return splitProductMentions(value, products).map((part, index) => part.type === 'product'
      ? <ProductMention key={index} match={{ text: part.value, targets: part.targets }}>{part.value}</ProductMention>
      : part.value);
  }
  if (parts.length === 1 && parts[0].type === 'text') return productParts(parts[0].value);
  return parts.map((part, index) => (
    part.type === 'email'
      ? (
        <a key={`${keyPrefix}-${index}`} className="md-link md-link-mail" href={`mailto:${part.value}`}>
          {part.value}
        </a>
      )
      : <span key={`${keyPrefix}-text-${index}`}>{productParts(part.value)}</span>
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

function makeAnchoredHeading(Tag) {
  return function AnchoredHeading({ children, node: _node, id, ...rest }) {
    return (
      <Tag {...rest} id={id || undefined} className={id ? 'md-heading-anchor' : undefined}>
        {children}
      </Tag>
    );
  };
}

function buildAnchoredComponents() {
  return {
    ...baseMarkdownComponents,
    h1: makeAnchoredHeading('h1'),
    h2: makeAnchoredHeading('h2'),
    h3: makeAnchoredHeading('h3'),
    h4: makeAnchoredHeading('h4'),
    h5: makeAnchoredHeading('h5'),
    h6: makeAnchoredHeading('h6'),
  };
}

export function BotMarkdown({ text, withHeadingIds = false, bots = null, onOpenBot = null, publicShare = false, resolveProducts = true }) {
  const details = useInstrumentDetails();
  const products = useInstrumentMentions(text, !publicShare && resolveProducts && Boolean(details));
  const source = useMemo(() => repairCjkEmphasisFlanking(text), [text]);
  const ids = useMemo(
    () => (withHeadingIds ? headingIdsInOrder(text) : []),
    [withHeadingIds, text],
  );
  const components = useMemo(() => {
    const anchor = function Anchor(props) {
      return <MarkdownAnchor {...props} bots={bots} onOpenBot={onOpenBot} products={products} />;
    };
    const base = withHeadingIds ? buildAnchoredComponents() : baseMarkdownComponents;
    if (publicShare) return { ...base, a: PublicShareAnchor, img: PublicShareImage };
    return { ...base, a: anchor };
  }, [withHeadingIds, ids, bots, onOpenBot, publicShare, products]);
  const remarkPlugins = useMemo(
    () => [remarkGfm, remarkMailtoEmails, remarkBotMentions(publicShare ? null : bots), remarkInstrumentMentions(products), ...(withHeadingIds ? [remarkHeadingIds(ids)] : [])],
    [bots, publicShare, products, withHeadingIds, ids],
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
