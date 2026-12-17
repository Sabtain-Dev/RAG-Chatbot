import React from 'react';

/**
 * Safe markdown renderer for assistant messages.
 *
 * Supported subset mirrors the baseline frontend:
 *   paragraphs + line breaks, **bold**, `inline code`, [label](https://...)
 *   links, bare https/http URLs, ordered/unordered lists, pipe tables.
 *
 * Rendering is done with React elements (no dangerouslySetInnerHTML), so HTML in
 * model output is always displayed as text. Links are limited to https URLs or
 * same-origin http URLs and open in a new tab with noopener noreferrer.
 */
export function sanitizeUrl(url) {
  const raw = String(url || '').trim();
  if (!raw) return null;
  try {
    const origin =
      typeof window !== 'undefined' &&
      window.location &&
      window.location.origin &&
      window.location.origin !== 'null'
        ? window.location.origin
        : 'http://localhost';
    const parsed = new URL(raw, origin);
    if (parsed.protocol === 'https:') return parsed.href;
    if (parsed.protocol === 'http:' && parsed.origin === origin) {
      return parsed.href;
    }
  } catch {
    // invalid URL
  }
  return null;
}

const INLINE_PATTERNS = [
  { type: 'bold', regex: /\*\*(.+?)\*\*/ },
  { type: 'code', regex: /`([^`]+?)`/ },
  { type: 'link', regex: /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/ },
  { type: 'bare', regex: /(^|[\s(])(https?:\/\/[^\s<)]+)/ },
];

function renderInline(text, keyPrefix, allowLinks = true) {
  const nodes = [];
  let rest = String(text ?? '');
  let index = 0;
  const patterns = allowLinks
    ? INLINE_PATTERNS
    : INLINE_PATTERNS.filter((pattern) => pattern.type === 'bold' || pattern.type === 'code');

  while (rest.length) {
    let best = null;
    for (const pattern of patterns) {
      const match = pattern.regex.exec(rest);
      if (match && (!best || match.index < best.match.index)) {
        best = { type: pattern.type, match };
      }
    }
    if (!best) {
      nodes.push(rest);
      break;
    }

    const { type, match } = best;
    if (match.index > 0) nodes.push(rest.slice(0, match.index));
    const key = `${keyPrefix}-${index++}`;

    if (type === 'bold') {
      nodes.push(
        <strong key={key}>{renderInline(match[1], key + 's', allowLinks)}</strong>,
      );
    } else if (type === 'code') {
      nodes.push(<code key={key}>{match[1]}</code>);
    } else if (type === 'link') {
      const safe = sanitizeUrl(match[2]);
      if (safe) {
        nodes.push(
          <a
            key={key}
            href={safe}
            target="_blank"
            rel="noopener noreferrer"
          >
            {/* Link labels may contain bold/code but never nested anchors. */}
            {renderInline(match[1], key + 'a', false)}
          </a>,
        );
      } else {
        nodes.push(
          <React.Fragment key={key}>
            {renderInline(match[1], key + 'a', false)}
          </React.Fragment>,
        );
      }
    } else if (type === 'bare') {
      const prefix = match[1];
      const rawUrl = match[2];
      if (prefix) nodes.push(prefix);
      const safe = sanitizeUrl(rawUrl);
      if (safe) {
        nodes.push(
          <a
            key={key}
            href={safe}
            target="_blank"
            rel="noopener noreferrer"
          >
            {rawUrl}
          </a>,
        );
      } else {
        nodes.push(rawUrl);
      }
    }

    rest = rest.slice(match.index + match[0].length);
  }

  return nodes;
}

function isTableDivider(line) {
  return /^\s*\|?[\s:-]+\|[\s:|-]+\|?\s*$/.test(line);
}

function parseTableRow(line) {
  return line
    .trim()
    .replace(/^\|/, '')
    .replace(/\|$/, '')
    .split('|')
    .map((cell) => cell.trim());
}

/**
 * Convert markdown text into React elements. Exported for focused tests.
 */
export function renderMarkdown(text) {
  const lines = String(text ?? '').replace(/\r\n/g, '\n').split('\n');
  const blocks = [];
  let i = 0;
  let blockIndex = 0;

  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      i++;
      continue;
    }

    const blockKey = `md-${blockIndex++}`;

    if (
      line.includes('|') &&
      i + 1 < lines.length &&
      isTableDivider(lines[i + 1])
    ) {
      const tableLines = [];
      while (
        i < lines.length &&
        lines[i].includes('|') &&
        lines[i].trim()
      ) {
        tableLines.push(lines[i]);
        i++;
      }
      const headers = parseTableRow(tableLines[0]);
      const rows = tableLines.slice(2).map(parseTableRow);
      blocks.push(
        <div className="ll-msg__table-wrap" key={blockKey}>
          <table className="ll-msg__table">
            <thead>
              <tr>
                {headers.map((header, hi) => (
                  <th key={hi}>{renderInline(header, `${blockKey}-h${hi}`)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, ri) => (
                <tr key={ri}>
                  {row.map((cell, ci) => (
                    <td key={ci}>
                      {renderInline(cell, `${blockKey}-r${ri}c${ci}`)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      );
      continue;
    }

    if (/^\s*[-*]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*[-*]\s+/, ''));
        i++;
      }
      blocks.push(
        <ul key={blockKey}>
          {items.map((item, ii) => (
            <li key={ii}>{renderInline(item, `${blockKey}-li${ii}`)}</li>
          ))}
        </ul>,
      );
      continue;
    }

    if (/^\s*\d+\.\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*\d+\.\s+/, ''));
        i++;
      }
      blocks.push(
        <ol key={blockKey}>
          {items.map((item, ii) => (
            <li key={ii}>{renderInline(item, `${blockKey}-oli${ii}`)}</li>
          ))}
        </ol>,
      );
      continue;
    }

    const paragraph = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^\s*[-*]\s+/.test(lines[i]) &&
      !/^\s*\d+\.\s+/.test(lines[i]) &&
      !(
        lines[i].includes('|') &&
        i + 1 < lines.length &&
        isTableDivider(lines[i + 1])
      )
    ) {
      paragraph.push(lines[i]);
      i++;
    }
    blocks.push(
      <p key={blockKey}>
        {paragraph.map((paraLine, pi) => (
          <React.Fragment key={pi}>
            {pi > 0 ? <br /> : null}
            {renderInline(paraLine, `${blockKey}-p${pi}`)}
          </React.Fragment>
        ))}
      </p>,
    );
  }

  return blocks;
}

export default function MarkdownContent({ text }) {
  return <>{renderMarkdown(text)}</>;
}
