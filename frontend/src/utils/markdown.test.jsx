import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import { LINKS } from '../config/chatConfig.js';
import MarkdownContent, { sanitizeUrl } from './markdown.jsx';

describe('safe markdown renderer', () => {
  it('renders paragraphs, line breaks, bold and inline code', () => {
    const { container } = render(
      <MarkdownContent text={'First line\nsecond **bold** and `code`'} />,
    );
    const paragraph = container.querySelector('p');
    expect(paragraph).not.toBeNull();
    expect(paragraph.querySelector('br')).not.toBeNull();
    expect(paragraph.querySelector('strong')).toHaveTextContent('bold');
    expect(paragraph.querySelector('code')).toHaveTextContent('code');
  });

  it('renders markdown links and bare https URLs safely in a new tab', () => {
    const { container } = render(
      <MarkdownContent
        text={
          'See [the store](https://lumeluxe.vercel.app/about) and https://example.com/path.'
        }
      />,
    );
    const links = Array.from(container.querySelectorAll('a'));
    expect(links.length).toBeGreaterThanOrEqual(2);
    for (const link of links) {
      expect(link).toHaveAttribute('target', '_blank');
      expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    }
    expect(links.find((a) => a.textContent === 'the store')).toHaveAttribute(
      'href',
      'https://lumeluxe.vercel.app/about',
    );
    expect(links.some((a) => a.textContent.startsWith('https://example.com/path'))).toBe(true);
  });

  it('allows same-origin http URLs and rejects external http / javascript URLs', () => {
    const sameOrigin = `${window.location.origin}/product/1`;
    expect(sanitizeUrl(sameOrigin)).toBe(sameOrigin);
    expect(sanitizeUrl('http://example.com/x')).toBeNull();
    expect(sanitizeUrl('javascript:alert(1)')).toBeNull();

    const { container } = render(
      <MarkdownContent
        text={`[same](${sameOrigin}) [external](http://example.com/x) [bad](javascript:alert(1))`}
      />,
    );
    const links = Array.from(container.querySelectorAll('a'));
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveAttribute('href', sameOrigin);
    expect(container.textContent).toContain('[bad](javascript:alert(1))');
  });

  it('never nests anchors when a markdown link label is itself a URL', () => {
    const { container } = render(
      <MarkdownContent text={'[https://example.com/](https://example.com/)'} />,
    );
    const links = container.querySelectorAll('a');
    expect(links).toHaveLength(1);
    expect(links[0].querySelector('a')).toBeNull();
    expect(links[0]).toHaveAttribute('href', 'https://example.com/');
    expect(links[0]).toHaveTextContent('https://example.com/');
  });

  it('renders verified contact URLs as labeled buttons', () => {
    const { container } = render(
      <MarkdownContent
        text={`Website: ${LINKS.website}\nWhatsApp: ${LINKS.whatsapp}`}
      />,
    );
    const links = container.querySelectorAll('a.ll-msg__contact-link');
    expect(links).toHaveLength(2);
    expect(links[0]).toHaveAttribute('href', 'https://lumeluxe.pk/');
    expect(links[0]).toHaveTextContent('Visit Website');
    expect(links[1]).toHaveAttribute('href', LINKS.whatsapp);
    expect(links[1]).toHaveTextContent('Continue on WhatsApp');
    expect(container.textContent).not.toContain('https://lumeluxe.pk');
    expect(container.textContent).not.toContain('https://wa.me/');
  });

  it('never injects raw HTML from assistant output', () => {
    const payload =
      '<img src=x onerror="window.__xss=1"> <script>window.__xss=2</script>';
    const { container } = render(<MarkdownContent text={payload} />);
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('script')).toBeNull();
    expect(container.textContent).toContain('<img src=x');
    expect(window.__xss).toBeUndefined();
  });

  it('renders unordered, ordered lists and pipe tables with wrappers', () => {
    const text = [
      '- one **bold**',
      '- two',
      '',
      '1. first',
      '2. second',
      '',
      '| Name | Price |',
      '| --- | --- |',
      '| Hair Oil | Rs.1,800 |',
    ].join('\n');
    const { container } = render(<MarkdownContent text={text} />);
    expect(container.querySelectorAll('ul li')).toHaveLength(2);
    expect(container.querySelectorAll('ol li')).toHaveLength(2);
    expect(container.querySelector('.ll-msg__table-wrap')).not.toBeNull();
    expect(container.querySelectorAll('thead th')).toHaveLength(2);
    expect(container.querySelectorAll('tbody td')).toHaveLength(2);
    expect(screen.getByText('Hair Oil')).toBeInTheDocument();
  });
});
