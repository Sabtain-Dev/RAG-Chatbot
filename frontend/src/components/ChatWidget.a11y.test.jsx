import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import axe from 'axe-core';
import { ChatWidget } from './ChatWidget.jsx';
import { createApiMock, makeStreamResponse, sseEvent } from '../test/apiMocks.js';

async function runAxe(container) {
  const results = await axe.run(container, {
    rules: {
      // jsdom has no layout/canvas; contrast is verified separately with computed
      // styles and real-browser checks in the accessibility report.
      'color-contrast': { enabled: false },
    },
  });
  return results;
}

function expectNoViolations(results) {
  const summary = results.violations.map((v) => ({
    id: v.id,
    impact: v.impact,
    help: v.help,
    nodes: v.nodes.map((n) => n.target.join(' ') + ' :: ' + n.failureSummary),
  }));
  expect(summary).toEqual([]);
}

async function setup(mockOptions = {}) {
  const api = createApiMock(mockOptions);
  const utils = render(
    <ChatWidget apiBase="http://api.test" fetchImpl={api.fetchImpl} />,
  );
  await waitFor(() => expect(window.__LumeLuxeChat?.state.status).toBe('ready'));
  return { ...utils, api };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('ChatWidget accessibility (axe-core automated checks)', () => {
  it('has no axe violations when closed', async () => {
    const { container } = await setup();
    const results = await runAxe(container);
    expectNoViolations(results);
  });

  it('has no axe violations when open on the welcome state', async () => {
    const user = userEvent.setup();
    const { container } = await setup();
    await user.click(document.getElementById('ll-chat-launcher'));
    await waitFor(() =>
      expect(document.activeElement).toBe(
        screen.getByLabelText('Message LumeLuxe Assistant'),
      ),
    );
    const results = await runAxe(container);
    expectNoViolations(results);
  });

  it('has no axe violations with conversation messages, notices, and reset confirmation', async () => {
    const user = userEvent.setup();
    const { container } = await setup({
      streamResponder: (call) => {
        throw new TypeError('Failed to fetch');
      },
    });
    await user.click(document.getElementById('ll-chat-launcher'));
    await user.type(
      screen.getByLabelText('Message LumeLuxe Assistant'),
      'Hello{Enter}',
    );
    await waitFor(() =>
      expect(container.querySelector('.ll-notice')).not.toBeNull(),
    );
    let results = await runAxe(container);
    expectNoViolations(results);

    await user.click(document.getElementById('ll-chat-reset'));
    expect(document.getElementById('ll-chat-reset-confirm')).not.toHaveAttribute(
      'hidden',
    );
    results = await runAxe(container);
    expectNoViolations(results);
  });

  it('has no axe violations with a completed assistant answer including markdown links', async () => {
    const user = userEvent.setup();
    const { container } = await setup({
      streamResponder: (call) =>
        makeStreamResponse(
          [
            sseEvent({
              type: 'meta',
              session_id: call.body.session_id,
              sources_found: true,
            }),
            sseEvent({
              type: 'token',
              content:
                'See **our store** at [LumeLuxe](https://lumeluxe.vercel.app) for details.',
            }),
            sseEvent({ type: 'done' }),
          ],
          { signal: call.options.signal },
        ),
    });
    await user.click(document.getElementById('ll-chat-launcher'));
    await user.type(
      screen.getByLabelText('Message LumeLuxe Assistant'),
      'Where is the store?{Enter}',
    );
    await waitFor(() =>
      expect(container.textContent).toContain('See our store'),
    );
    const results = await runAxe(container);
    expectNoViolations(results);
  });

  it('has no axe violations in the offline state strip', async () => {
    const onLineSpy = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
    const api = createApiMock();
    const { container } = render(
      <ChatWidget apiBase="http://api.test" fetchImpl={api.fetchImpl} />,
    );
    await waitFor(() =>
      expect(window.__LumeLuxeChat?.state.status).toBe('offline'),
    );
    const results = await runAxe(container);
    expectNoViolations(results);
    onLineSpy.mockRestore();
  });

  it('has no axe violations on the mobile modal sheet', async () => {
    const originalMatchMedia = window.matchMedia;
    window.matchMedia = (query) => ({
      matches: query.includes('max-width: 639px'),
      media: query,
      onchange: null,
      addEventListener() {},
      removeEventListener() {},
      addListener() {},
      removeListener() {},
      dispatchEvent() {
        return false;
      },
    });
    try {
      const user = userEvent.setup();
      const { container } = await setup();
      await user.click(document.getElementById('ll-chat-launcher'));
      await waitFor(() =>
        expect(document.getElementById('ll-chat-panel')).toHaveAttribute(
          'aria-modal',
          'true',
        ),
      );
      const results = await runAxe(container);
      expectNoViolations(results);
    } finally {
      window.matchMedia = originalMatchMedia;
    }
  });
});
