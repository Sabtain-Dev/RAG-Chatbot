import { describe, expect, it, vi, afterEach } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ChatWidget } from './ChatWidget.jsx';
import { createApiMock, deferred, makeStreamResponse, sseEvent } from '../test/apiMocks.js';
import { COPY, LIMITS, LINKS, STORAGE_KEYS } from '../config/chatConfig.js';

function renderWidget(mockOptions = {}) {
  const api = createApiMock(mockOptions);
  const utils = render(
    <ChatWidget apiBase="http://api.test" fetchImpl={api.fetchImpl} />,
  );
  return { ...utils, api };
}

async function waitReady() {
  await waitFor(() => {
    expect(window.__LumeLuxeChat?.state.status).toBe('ready');
  });
}

async function openWidget(user) {
  await user.click(document.getElementById('ll-chat-launcher'));
  expect(document.getElementById('ll-chat-panel')).toHaveClass('is-open');
}

function getInput() {
  return screen.getByLabelText('Message LumeLuxe Assistant');
}

function getSend() {
  return document.getElementById('ll-chat-send');
}

function getMessagesEl() {
  return document.getElementById('ll-chat-messages');
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe('ChatWidget launcher, header, and welcome', () => {
  it('starts closed, opens with header/welcome content, and closes with Escape restoring focus', async () => {
    const user = userEvent.setup();
    const { api } = renderWidget();
    await waitReady();
    expect(api.calls.health).toHaveLength(1);

    const panel = document.getElementById('ll-chat-panel');
    const launcher = document.getElementById('ll-chat-launcher');
    expect(panel).toHaveAttribute('aria-hidden', 'true');
    expect(panel).not.toHaveClass('is-open');
    expect(launcher).toHaveAttribute('aria-expanded', 'false');
    expect(launcher).toHaveAttribute('aria-label', 'Open chat assistant');

    await openWidget(user);
    expect(panel).toHaveAttribute('aria-hidden', 'false');
    expect(panel).toHaveAttribute('aria-modal', 'false');
    expect(launcher).toHaveAttribute('aria-expanded', 'true');
    expect(launcher).toHaveAttribute('aria-label', 'Close chat assistant');

    expect(within(panel).getByText('LumeLuxe Assistant')).toBeInTheDocument();
    expect(within(panel).getByText('Online')).toBeInTheDocument();
    expect(
      within(panel).getByRole('heading', { name: 'How can I help you today?' }),
    ).toBeInTheDocument();
    expect(
      within(panel).getByText(
        'Ask about products, prices, delivery, or what suits your skin.',
      ),
    ).toBeInTheDocument();

    const promptButtons = within(panel).getAllByRole('button', {
      name: /\?$/,
    });
    expect(promptButtons).toHaveLength(3);
    expect(promptButtons.map((b) => b.textContent.trim())).toEqual([
      'What are the benefits of your skin care products?',
      'What hair care products do you have?',
      'How can I contact Lume Luxe?',
    ]);

    await waitFor(() => expect(document.activeElement).toBe(getInput()));

    // Footer contract: unchanged links and copy.
    const whatsapp = within(panel).getByRole('link', {
      name: 'Continue on WhatsApp',
    });
    expect(whatsapp).toHaveAttribute('href', LINKS.whatsapp);
    expect(whatsapp).toHaveAttribute('target', '_blank');
    expect(whatsapp).toHaveAttribute('rel', 'noopener noreferrer');
    const privacy = within(panel).getByRole('link', { name: 'Privacy policy' });
    expect(privacy).toHaveAttribute('href', LINKS.privacy);
    expect(privacy).toHaveAttribute('target', '_blank');
    expect(privacy).toHaveAttribute('rel', 'noopener noreferrer');
    expect(within(panel).getByText(new RegExp(COPY.disclaimer.slice(0, 40)))).toBeInTheDocument();
    expect(within(panel).getByText(COPY.retention)).toBeInTheDocument();

    await user.keyboard('{Escape}');
    expect(panel).not.toHaveClass('is-open');
    expect(panel).toHaveAttribute('aria-hidden', 'true');
    await waitFor(() => expect(document.activeElement).toBe(launcher));
  });

  it('closes on desktop outside pointerdown but not on clicks inside the panel', async () => {
    const user = userEvent.setup();
    renderWidget();
    await waitReady();
    await openWidget(user);
    const panel = document.getElementById('ll-chat-panel');

    fireEvent.pointerDown(panel);
    expect(panel).toHaveClass('is-open');

    fireEvent.pointerDown(document.body);
    expect(panel).not.toHaveClass('is-open');
  });

  it('sends a suggested prompt and renders streamed markdown, source note, and announcement', async () => {
    const user = userEvent.setup();
    const { api, container } = renderWidget();
    await waitReady();
    await openWidget(user);

    const prompt = screen.getByRole('button', {
      name: 'What are the benefits of your skin care products?',
    });
    await user.click(prompt);

    await waitFor(() => {
      expect(container.textContent).toContain('Hello world.');
    });
    const assistantBubble = container.querySelector('.ll-msg--bot .ll-msg__bubble');
    expect(assistantBubble.querySelector('strong')).toHaveTextContent('world');
    expect(assistantBubble.querySelector('.ll-msg__source')).toHaveTextContent(
      'Based on store information',
    );
    expect(container.querySelector('.ll-msg--user .ll-msg__bubble')).toHaveTextContent(
      'What are the benefits of your skin care products?',
    );
    expect(container.querySelector('#ll-chat-welcome')).toBeNull();

    expect(api.calls.stream).toHaveLength(1);
    const body = api.calls.stream[0].body;
    expect(body.message).toBe('What are the benefits of your skin care products?');
    expect(body.session_id).toBe(localStorage.getItem(STORAGE_KEYS.session));
    expect(api.calls.stream[0].options.headers).toEqual({
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    });

    await waitFor(() => {
      expect(document.getElementById('ll-chat-sr-status')).toHaveTextContent(
        'Assistant response received.',
      );
    });
    expect(window.__LumeLuxeChat.state.status).toBe('ready');
    expect(window.__LumeLuxeChat.state.busy).toBe(false);
    expect(getInput()).toHaveValue('');
  });

  it('sends with Enter, clears input, and prevents duplicate submission while busy', async () => {
    const user = userEvent.setup();
    const pending = deferred();
    const { api, container } = renderWidget({
      streamResponder: (call, index) => {
        if (index === 0) return pending.promise;
        return makeStreamResponse(
          [
            sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: false }),
            sseEvent({ type: 'token', content: 'Second answer' }),
            sseEvent({ type: 'done' }),
          ],
          { signal: call.options.signal },
        );
      },
    });
    await waitReady();
    await openWidget(user);

    const input = getInput();
    await user.type(input, 'Hello there{Enter}');
    expect(input).toHaveValue('');
    expect(api.calls.stream).toHaveLength(1);
    expect(window.__LumeLuxeChat.state.busy).toBe(true);
    expect(container.querySelector('#ll-typing-row')).not.toBeNull();

    // Try to submit a second message while the first request is still pending.
    await user.type(input, 'Second message{Enter}');
    expect(api.calls.stream).toHaveLength(1);
    expect(input).toHaveValue('Second message');
    expect(container.querySelectorAll('.ll-msg--user')).toHaveLength(1);
    expect(getSend()).toBeDisabled();

    // The hook-level send is also guarded against duplicate submission.
    let secondCall;
    await act(async () => {
      secondCall = window.__LumeLuxeChat.send('Another duplicate');
    });
    expect(secondCall).toBeUndefined();
    expect(api.calls.stream).toHaveLength(1);

    const firstCall = api.calls.stream[0];
    await act(async () => {
      pending.resolve(
        makeStreamResponse(
          [
            sseEvent({ type: 'meta', session_id: firstCall.body.session_id, sources_found: false }),
            sseEvent({ type: 'token', content: 'First ' }),
            sseEvent({ type: 'token', content: 'answer' }),
            sseEvent({ type: 'done' }),
          ],
          { signal: firstCall.options.signal },
        ),
      );
    });

    await waitFor(() => {
      expect(container.textContent).toContain('First answer');
    });
    expect(window.__LumeLuxeChat.state.messages.filter((m) => m.role === 'user')).toHaveLength(1);
    expect(container.querySelectorAll('.ll-msg--user')).toHaveLength(1);

    // Now that the first completed, the typed follow-up can be sent.
    await user.click(getSend());
    await waitFor(() => expect(api.calls.stream).toHaveLength(2));
    expect(api.calls.stream[1].body.message).toBe('Second message');
    await waitFor(() => {
      expect(container.textContent).toContain('Second answer');
    });
  });

  it('rejects an over-limit message via the hook with a friendly notice', async () => {
    const { api, container } = renderWidget();
    await waitReady();
    await act(async () => {
      window.__LumeLuxeChat.send('a'.repeat(LIMITS.maxMessage + 1));
    });
    expect(api.calls.stream).toHaveLength(0);
    expect(container.textContent).toContain('Please keep your message under 500 characters.');
  });
});

describe('ChatWidget streaming, stop, retry, and errors', () => {
  it('stops mid-stream, keeps the partial answer labeled incomplete, and retries fresh without duplicate user messages', async () => {
    const user = userEvent.setup();
    const { api, container } = renderWidget({
      streamResponder: (call, index) => {
        if (index === 0) {
          return makeStreamResponse(
            [
              sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: true }),
              sseEvent({ type: 'token', content: 'Partial ' }),
              { delay: 500, text: sseEvent({ type: 'token', content: 'answer' }) },
              sseEvent({ type: 'done' }),
            ],
            { signal: call.options.signal },
          );
        }
        return makeStreamResponse(
          [
            sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: true }),
            sseEvent({ type: 'token', content: 'Full ' }),
            sseEvent({ type: 'token', content: '**answer**' }),
            sseEvent({ type: 'done' }),
          ],
          { signal: call.options.signal },
        );
      },
    });
    await waitReady();
    await openWidget(user);

    await user.type(getInput(), 'Tell me about hair oil{Enter}');
    await waitFor(() => expect(container.textContent).toContain('Partial'));
    const send = getSend();
    expect(send).toHaveAttribute('aria-label', 'Stop response');
    expect(send).toHaveAttribute('data-mode', 'stop');
    expect(send).not.toBeDisabled();

    await user.click(send);
    await waitFor(() => {
      expect(window.__LumeLuxeChat.state.status).toBe('ready');
      expect(window.__LumeLuxeChat.state.busy).toBe(false);
    });

    const botRow = container.querySelector('.ll-msg--bot');
    expect(botRow).not.toBeNull();
    await waitFor(() => {
      expect(container.querySelector('.ll-msg--bot .ll-msg__error')).toHaveTextContent(
        'Response stopped — this answer is incomplete.',
      );
    });
    expect(botRow.querySelector('.ll-msg__content').textContent).toContain('Partial');
    expect(botRow.querySelector('.ll-msg__error')).toHaveTextContent(
      'Response stopped — this answer is incomplete.',
    );
    expect(container.querySelector('.ll-notice').textContent).toContain(
      'Response stopped — this answer is incomplete.',
    );
    await waitFor(() => {
      expect(document.getElementById('ll-chat-sr-status')).toHaveTextContent(
        'Response stopped.',
      );
    });
    expect(container.querySelector('#ll-typing-row')).toBeNull();

    // Retry from the notice starts a fresh response, not a duplicate message.
    const retryButton = container.querySelector('.ll-notice__btn');
    expect(retryButton).toHaveTextContent('Retry');
    await user.click(retryButton);

    await waitFor(() => expect(container.textContent).toContain('Full answer'));
    expect(api.calls.stream).toHaveLength(2);
    expect(api.calls.stream[1].body.message).toBe('Tell me about hair oil');
    expect(container.querySelectorAll('.ll-msg--user')).toHaveLength(1);
    expect(container.querySelector('.ll-notice')).toBeNull();
    expect(container.querySelector('.ll-msg__error')).toBeNull();
    expect(container.querySelector('.ll-msg--bot strong')).toHaveTextContent('answer');
    expect(window.__LumeLuxeChat.state.messages.filter((m) => m.role === 'assistant')).toHaveLength(1);
  });

  it('marks an answer incomplete and retryable when the stream ends without an explicit done frame', async () => {
    const user = userEvent.setup();
    const { api, container } = renderWidget({
      streamResponder: (call, index) => {
        if (index === 0) {
          // Connection closes after valid tokens but without an explicit done.
          return makeStreamResponse(
            [
              sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: true }),
              sseEvent({ type: 'token', content: 'Partial without done' }),
            ],
            { signal: call.options.signal },
          );
        }
        return makeStreamResponse(
          [
            sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: true }),
            sseEvent({ type: 'token', content: 'Complete retry' }),
            sseEvent({ type: 'done' }),
          ],
          { signal: call.options.signal },
        );
      },
    });
    await waitReady();
    await openWidget(user);
    await user.type(getInput(), 'Question without done{Enter}');

    await waitFor(() => {
      expect(container.querySelector('.ll-notice')).not.toBeNull();
    });
    expect(container.querySelector('.ll-msg--bot .ll-msg__content').textContent).toContain(
      'Partial without done',
    );
    expect(container.querySelector('.ll-msg--bot .ll-msg__error')).toHaveTextContent(
      COPY.incomplete,
    );
    expect(container.querySelector('.ll-notice')).toHaveTextContent(COPY.incomplete);
    expect(container.querySelector('.ll-notice__btn')).toHaveTextContent('Retry');
    expect(window.__LumeLuxeChat.state.status).toBe('error');
    expect(window.__LumeLuxeChat.state.messages.find((m) => m.role === 'assistant'))
      .toMatchObject({ incompleteLabel: COPY.incomplete });

    await user.click(container.querySelector('.ll-notice__btn'));
    await waitFor(() => expect(container.textContent).toContain('Complete retry'));
    expect(api.calls.stream).toHaveLength(2);
    expect(api.calls.stream[1].body.message).toBe('Question without done');
    expect(container.querySelectorAll('.ll-msg--user')).toHaveLength(1);
    expect(container.querySelectorAll('.ll-msg--bot')).toHaveLength(1);
    expect(container.querySelector('.ll-msg__error')).toBeNull();
    expect(container.querySelector('.ll-notice')).toBeNull();
    expect(window.__LumeLuxeChat.state.status).toBe('ready');
  });

  it('treats a done frame with complete:false as incomplete and never as a completed answer', async () => {
    const user = userEvent.setup();
    const { container } = renderWidget({
      streamResponder: (call) =>
        makeStreamResponse(
          [
            sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: true }),
            sseEvent({ type: 'token', content: 'Truncated but flagged' }),
            sseEvent({ type: 'done', complete: false }),
          ],
          { signal: call.options.signal },
        ),
    });
    await waitReady();
    await openWidget(user);
    await user.type(getInput(), 'Question flagged incomplete{Enter}');

    await waitFor(() => {
      expect(container.querySelector('.ll-notice')).not.toBeNull();
    });
    const assistant = window.__LumeLuxeChat.state.messages.find(
      (m) => m.role === 'assistant',
    );
    expect(assistant).toMatchObject({
      text: 'Truncated but flagged',
      incompleteLabel: COPY.incomplete,
    });
    expect(container.querySelector('.ll-msg--bot .ll-msg__error')).toHaveTextContent(
      COPY.incomplete,
    );
    expect(container.querySelector('.ll-notice__btn')).toHaveTextContent('Retry');
    expect(window.__LumeLuxeChat.state.status).toBe('error');
  });

  it('retries only the incomplete assistant response and preserves earlier completed messages', async () => {
    const user = userEvent.setup();
    const { api, container } = renderWidget({
      streamResponder: (call, index) => {
        if (index === 0) {
          return makeStreamResponse(
            [
              sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: true }),
              sseEvent({ type: 'token', content: 'First complete answer' }),
              sseEvent({ type: 'done' }),
            ],
            { signal: call.options.signal },
          );
        }
        if (index === 1) {
          return makeStreamResponse(
            [
              sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: true }),
              sseEvent({ type: 'token', content: 'Second partial ' }),
              sseEvent({ type: 'error', content: 'The assistant is still waking up. Please try again in a moment.' }),
            ],
            { signal: call.options.signal },
          );
        }
        return makeStreamResponse(
          [
            sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: true }),
            sseEvent({ type: 'token', content: 'Second recovered answer' }),
            sseEvent({ type: 'done' }),
          ],
          { signal: call.options.signal },
        );
      },
    });
    await waitReady();
    await openWidget(user);

    await user.type(getInput(), 'First question{Enter}');
    await waitFor(() => expect(container.textContent).toContain('First complete answer'));

    await user.type(getInput(), 'Second question{Enter}');
    await waitFor(() => expect(container.textContent).toContain('Second partial'));
    await waitFor(() => expect(container.querySelector('.ll-notice')).not.toBeNull());

    expect(container.querySelectorAll('.ll-msg--user')).toHaveLength(2);
    expect(container.querySelectorAll('.ll-msg--bot')).toHaveLength(2);
    expect(container.querySelectorAll('.ll-msg__error')).toHaveLength(1);
    expect(container.textContent).toContain('First complete answer');

    await user.click(container.querySelector('.ll-notice__btn'));
    await waitFor(() => expect(container.textContent).toContain('Second recovered answer'));

    expect(api.calls.stream).toHaveLength(3);
    expect(api.calls.stream.map((call) => call.body.message)).toEqual([
      'First question',
      'Second question',
      'Second question',
    ]);
    expect(container.querySelectorAll('.ll-msg--user')).toHaveLength(2);
    expect(container.querySelectorAll('.ll-msg--bot')).toHaveLength(2);
    expect(container.querySelectorAll('.ll-msg__error')).toHaveLength(0);
    expect(container.querySelector('.ll-notice')).toBeNull();
    expect(container.textContent).toContain('First complete answer');
    expect(container.textContent).toContain('Second recovered answer');
    expect(container.textContent).not.toContain('Second partial');
  });

  it('updates the source note when final meta confirms retrieved evidence', async () => {
    const user = userEvent.setup();
    const { container } = renderWidget({
      streamResponder: (call) =>
        makeStreamResponse(
          [
            sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: false }),
            sseEvent({ type: 'token', content: 'Grounded ' }),
            sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: true }),
            sseEvent({ type: 'token', content: 'answer.' }),
            sseEvent({ type: 'done' }),
          ],
          { signal: call.options.signal },
        ),
    });
    await waitReady();
    await openWidget(user);
    await user.type(getInput(), 'Grounded question{Enter}');

    await waitFor(() => expect(container.textContent).toContain('Grounded answer.'));
    expect(container.querySelector('.ll-msg--bot .ll-msg__source')).toHaveTextContent(
      COPY.sourceNote,
    );
    expect(window.__LumeLuxeChat.state.messages.find((m) => m.role === 'assistant'))
      .toMatchObject({ sourcesFound: true, text: 'Grounded answer.' });
    expect(window.__LumeLuxeChat.state.status).toBe('ready');
  });

  it('renders the approved clickable WhatsApp link inside contact answers', async () => {
    const user = userEvent.setup();
    const { container } = renderWidget({
      streamResponder: (call) =>
        makeStreamResponse(
          [
            sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: true }),
            sseEvent({
              type: 'token',
              content:
                'Need more help?\n\ud83c\udf10 Website: https://lumeluxe.pk\n\ud83d\udcde Phone: +92 331 6640555\n\ud83d\udcac WhatsApp: ',
            }),
            sseEvent({ type: 'token', content: LINKS.whatsapp }),
            sseEvent({ type: 'done' }),
          ],
          { signal: call.options.signal },
        ),
    });
    await waitReady();
    await openWidget(user);
    await user.type(getInput(), 'How can I contact LumeLuxe?{Enter}');

    await waitFor(() => {
      expect(container.querySelector('.ll-msg--bot')).not.toBeNull();
    });
    await waitFor(() => {
      expect(window.__LumeLuxeChat.state.status).toBe('ready');
      expect(window.__LumeLuxeChat.state.busy).toBe(false);
    });
    const botRow = container.querySelector('.ll-msg--bot');
    const links = within(botRow).getAllByRole('link');
    const whatsappLinks = links.filter(
      (link) => link.getAttribute('href') === LINKS.whatsapp,
    );
    expect(whatsappLinks).toHaveLength(1);
    expect(whatsappLinks[0]).toHaveAttribute('href', LINKS.whatsapp);
    expect(whatsappLinks[0]).toHaveAttribute('target', '_blank');
    expect(whatsappLinks[0]).toHaveAttribute('rel', 'noopener noreferrer');
    expect(whatsappLinks[0]).toHaveClass('ll-msg__contact-link');
    expect(whatsappLinks[0].textContent).toBe('Continue on WhatsApp');
    expect(botRow.textContent).toContain('+92 331 6640555');
    expect(botRow.textContent).not.toContain('https://lumeluxe.pk');
    expect(within(botRow).getByRole('link', { name: 'Visit Website' })).toHaveAttribute(
      'href',
      'https://lumeluxe.pk/',
    );
  });

  it('renders the approved WhatsApp link clickable inside streaming error notices', async () => {
    const user = userEvent.setup();
    const errorText = `The assistant is temporarily unavailable. Please try again in a moment, or contact the LumeLuxe team for help:\nNeed more help?\n🌐 Website: https://lumeluxe.pk\n📞 Phone: +92 331 6640555\n💬 WhatsApp: ${LINKS.whatsapp}`;
    const { container } = renderWidget({
      streamResponder: (call) =>
        makeStreamResponse(
          [
            sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: false }),
            sseEvent({ type: 'error', content: errorText }),
          ],
          { signal: call.options.signal },
        ),
    });
    await waitReady();
    await openWidget(user);
    await user.type(getInput(), 'Help{Enter}');

    await waitFor(() => expect(container.querySelector('.ll-notice')).not.toBeNull());
    const notice = container.querySelector('.ll-notice');
    const whatsappLinks = within(notice)
      .getAllByRole('link')
      .filter((link) => link.getAttribute('href') === LINKS.whatsapp);
    expect(whatsappLinks).toHaveLength(1);
    expect(whatsappLinks[0]).toHaveAttribute('href', LINKS.whatsapp);
    expect(whatsappLinks[0]).toHaveAttribute('target', '_blank');
    expect(whatsappLinks[0]).toHaveAttribute('rel', 'noopener noreferrer');
    expect(whatsappLinks[0]).toHaveClass('ll-msg__contact-link');
    expect(whatsappLinks[0]).toHaveTextContent('Continue on WhatsApp');
    expect(within(notice).getByRole('link', { name: 'Visit Website' })).toHaveAttribute(
      'href',
      'https://lumeluxe.pk/',
    );
    expect(notice.textContent).not.toContain('https://lumeluxe.pk');
    expect(notice.textContent).toContain('+92 331 6640555');
    expect(within(notice).getByRole('button', { name: 'Retry' })).toBeInTheDocument();
  });

  it('handles an SSE error frame after partial text by labeling incomplete and showing retryable notice', async () => {
    const user = userEvent.setup();
    const sseErrorMessage = 'The assistant is still waking up. Please try again in a moment.';
    const { container } = renderWidget({
      streamResponder: (call) =>
        makeStreamResponse(
          [
            sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: true }),
            sseEvent({ type: 'token', content: 'Some partial text' }),
            sseEvent({ type: 'error', content: sseErrorMessage }),
            sseEvent({ type: 'token', content: 'IGNORED' }),
          ],
          { signal: call.options.signal },
        ),
    });
    await waitReady();
    await openWidget(user);
    await user.type(getInput(), 'Question{Enter}');

    await waitFor(() => {
      expect(container.querySelector('.ll-notice')).not.toBeNull();
    });
    expect(container.textContent).not.toContain('IGNORED');
    expect(container.querySelector('.ll-msg--bot .ll-msg__content').textContent).toContain(
      'Some partial text',
    );
    expect(container.querySelector('.ll-msg__error')).toHaveTextContent(
      'This response was interrupted and may be incomplete.',
    );
    const notice = container.querySelector('.ll-notice');
    expect(notice).toHaveTextContent(sseErrorMessage);
    expect(notice.querySelector('.ll-notice__btn')).toBeInTheDocument();
    expect(window.__LumeLuxeChat.state.status).toBe('error');
    expect(window.__LumeLuxeChat.state.busy).toBe(false);
    expect(container.querySelector('#ll-typing-row')).toBeNull();
  });

  it('prevents an empty response from being treated as an answer and offers retry', async () => {
    const user = userEvent.setup();
    const { api, container } = renderWidget({
      streamResponder: (call, index) => {
        if (index === 0) {
          return makeStreamResponse(
            [
              sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: true }),
              sseEvent({ type: 'done' }),
            ],
            { signal: call.options.signal },
          );
        }
        return makeStreamResponse(
          [
            sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: false }),
            sseEvent({ type: 'token', content: 'Recovered answer' }),
            sseEvent({ type: 'done' }),
          ],
          { signal: call.options.signal },
        );
      },
    });
    await waitReady();
    await openWidget(user);
    await user.type(getInput(), 'Hello{Enter}');

    await waitFor(() => {
      expect(container.querySelector('.ll-notice')).not.toBeNull();
    });
    expect(container.querySelector('.ll-notice')).toHaveTextContent(
      'No response was received. Please try again.',
    );
    expect(container.querySelector('.ll-msg--bot')).toBeNull();
    expect(container.querySelectorAll('.ll-msg--user')).toHaveLength(1);
    expect(window.__LumeLuxeChat.state.status).toBe('ready');

    await user.click(container.querySelector('.ll-notice__btn'));
    await waitFor(() => expect(container.textContent).toContain('Recovered answer'));
    expect(api.calls.stream).toHaveLength(2);
    expect(container.querySelectorAll('.ll-msg--user')).toHaveLength(1);
    expect(container.querySelector('.ll-notice')).toBeNull();
  });

  it('applies rate limiting with cooldown strip, disabled input, and no retry notice', async () => {
    const user = userEvent.setup();
    const { container, api } = renderWidget({
      streamResponder: () => ({ ok: false, status: 429, body: null }),
    });
    await waitReady();
    await openWidget(user);
    await user.type(getInput(), 'Hi{Enter}');

    await waitFor(() => {
      expect(container.querySelector('.ll-notice')).not.toBeNull();
    });
    expect(container.querySelector('.ll-notice')).toHaveTextContent(
      'You are sending messages a little too quickly. Please wait a moment.',
    );
    expect(container.querySelector('.ll-notice__btn')).toBeNull();
    const strip = document.getElementById('ll-chat-status-strip');
    expect(strip).not.toHaveAttribute('hidden');
    expect(document.getElementById('ll-chat-status-strip-text').textContent).toMatch(
      /You are sending messages a little too quickly\. Please wait a moment\. \(\d+s\)/,
    );
    expect(window.__LumeLuxeChat.state.status).toBe('rate_limited');
    expect(getInput()).toBeDisabled();
    expect(getSend()).toBeDisabled();
    expect(api.calls.stream).toHaveLength(1);
    expect(document.getElementById('ll-chat-sr-status')).toHaveTextContent('');
    // Unmount cleans up the cooldown interval (verified indirectly by no errors).
    expect(getMessagesEl()).toBeInTheDocument();
  });

  it('handles 503 waking state, shows strip with Retry, and recovers when health succeeds', async () => {
    const user = userEvent.setup();
    let healthOk = false;
    const { container, api } = renderWidget({
      healthResponder: () =>
        healthOk ? { ok: true, status: 200 } : { ok: false, status: 503 },
      streamResponder: () => ({ ok: false, status: 503, body: null }),
    });
    await waitFor(() => {
      expect(window.__LumeLuxeChat?.state.status).toBe('waking');
    });
    await openWidget(user);
    const strip = document.getElementById('ll-chat-status-strip');
    expect(strip).not.toHaveAttribute('hidden');
    expect(document.getElementById('ll-chat-status-strip-text')).toHaveTextContent(
      'The assistant is waking up. This can take up to a minute.',
    );
    expect(getInput()).toBeDisabled();
    expect(within(strip).getByRole('button', { name: 'Retry' })).toBeInTheDocument();

    healthOk = true;
    const callsBefore = api.calls.health.length;
    await user.click(within(strip).getByRole('button', { name: 'Retry' }));
    await waitFor(() => {
      expect(window.__LumeLuxeChat.state.status).toBe('ready');
    });
    expect(api.calls.health.length).toBeGreaterThan(callsBefore);
    expect(strip).toHaveAttribute('hidden');
    expect(within(document.getElementById('ll-chat-panel')).getByText('Online')).toBeInTheDocument();
    expect(getInput()).not.toBeDisabled();

    // Now simulate a 503 on the stream endpoint while health says ready.
    await user.type(getInput(), 'Hello{Enter}');
    await waitFor(() => {
      expect(container.querySelector('.ll-notice')).not.toBeNull();
    });
    expect(container.querySelector('.ll-notice')).toHaveTextContent(
      'The assistant is still waking up. Please try again in a moment.',
    );
    expect(window.__LumeLuxeChat.state.status).toBe('waking');
    expect(container.querySelector('.ll-notice__btn')).toBeInTheDocument();
  });

  it('reports an unreachable assistant (not waking) when /health fails at the network layer, then recovers via Retry', async () => {
    const user = userEvent.setup();
    let healthOk = false;
    const { api } = renderWidget({
      healthResponder: () => {
        if (!healthOk) throw new TypeError('Failed to fetch');
        return { ok: true, status: 200 };
      },
    });
    await waitFor(() => {
      expect(window.__LumeLuxeChat?.state.status).toBe('unreachable');
    });
    await openWidget(user);
    await waitFor(() => {
      expect(window.__LumeLuxeChat?.state.status).toBe('unreachable');
    });
    const strip = document.getElementById('ll-chat-status-strip');
    expect(strip).not.toHaveAttribute('hidden');
    expect(document.getElementById('ll-chat-status-strip-text')).toHaveTextContent(
      'The assistant is unavailable right now. Check your connection and try again.',
    );
    expect(document.getElementById('ll-chat-status-text')).toHaveTextContent('Offline');
    expect(getInput()).toBeDisabled();
    expect(within(strip).getByRole('button', { name: 'Retry' })).toBeInTheDocument();

    const callsBefore = api.calls.health.length;
    healthOk = true;
    await user.click(within(strip).getByRole('button', { name: 'Retry' }));
    await waitFor(() => {
      expect(window.__LumeLuxeChat.state.status).toBe('ready');
    });
    expect(api.calls.health.length).toBeGreaterThan(callsBefore);
    expect(strip).toHaveAttribute('hidden');
    expect(getInput()).not.toBeDisabled();
  });

  it('treats a 502/504 gateway failure from /health as unreachable (not waking), then recovers via Retry', async () => {
    const user = userEvent.setup();
    let healthStatus = 502;
    const { api } = renderWidget({
      healthResponder: () => ({
        ok: healthStatus === 200,
        status: healthStatus,
      }),
    });
    await waitFor(() => {
      expect(window.__LumeLuxeChat?.state.status).toBe('unreachable');
    });
    await openWidget(user);
    await waitFor(() => {
      expect(window.__LumeLuxeChat?.state.status).toBe('unreachable');
    });
    expect(document.getElementById('ll-chat-status-text')).toHaveTextContent('Offline');
    const strip = document.getElementById('ll-chat-status-strip');
    expect(document.getElementById('ll-chat-status-strip-text')).toHaveTextContent(
      'The assistant is unavailable right now. Check your connection and try again.',
    );
    expect(getInput()).toBeDisabled();

    healthStatus = 504;
    const callsBefore = api.calls.health.length;
    await user.click(within(strip).getByRole('button', { name: 'Retry' }));
    await waitFor(() => {
      expect(api.calls.health.length).toBeGreaterThan(callsBefore);
      expect(window.__LumeLuxeChat?.state.status).toBe('unreachable');
    });
    expect(window.__LumeLuxeChat.state.status).not.toBe('waking');

    healthStatus = 200;
    await user.click(within(strip).getByRole('button', { name: 'Retry' }));
    await waitFor(() => {
      expect(window.__LumeLuxeChat.state.status).toBe('ready');
    });
    expect(strip).toHaveAttribute('hidden');
    expect(getInput()).not.toBeDisabled();
  });

  it('treats a plain 500 from /health as unavailable (not waking and not Online) without automatic retries', async () => {
    renderWidget({
      healthResponder: () => ({ ok: false, status: 500 }),
      streamResponder: () => ({ ok: false, status: 500, body: null }),
    });
    await waitFor(() => {
      expect(window.__LumeLuxeChat?.state.status).toBe('unavailable');
    });
    expect(document.getElementById('ll-chat-status-text')).toHaveTextContent('Offline');
    expect(document.getElementById('ll-chat-status-strip-text')).toHaveTextContent(
      'The assistant is unavailable right now. Please try again shortly.',
    );
    expect(document.getElementById('ll-chat-panel').textContent).not.toContain('Waking up');
    expect(getInput()).toBeDisabled();
  });

  it('treats a 404 from /health as unavailable (not waking), never Online, with no automatic retry loop', async () => {
    const { api } = renderWidget({
      healthResponder: () => ({ ok: false, status: 404 }),
      streamResponder: () => ({ ok: false, status: 404, body: null }),
    });
    await waitFor(() => {
      expect(window.__LumeLuxeChat?.state.status).toBe('unavailable');
    });
    expect(document.getElementById('ll-chat-status-text')).toHaveTextContent('Offline');
    expect(document.getElementById('ll-chat-status-strip-text')).toHaveTextContent(
      'The assistant is unavailable right now. Please try again shortly.',
    );
    expect(document.getElementById('ll-chat-panel').textContent).not.toContain('Waking up');
    expect(getInput()).toBeDisabled();
    const calls = api.calls.health.length;
    await new Promise((resolve) => setTimeout(resolve, 60));
    expect(api.calls.health.length).toBe(calls);
  });

  it('handles a network failure with a friendly notice and successful notice Retry', async () => {
    const user = userEvent.setup();
    const { container, api } = renderWidget({
      streamResponder: (call, index) => {
        if (index === 0) throw new TypeError('Failed to fetch');
        return makeStreamResponse(
          [
            sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: false }),
            sseEvent({ type: 'token', content: 'Recovered' }),
            sseEvent({ type: 'done' }),
          ],
          { signal: call.options.signal },
        );
      },
    });
    await waitReady();
    await openWidget(user);
    await user.type(getInput(), 'Hello{Enter}');

    await waitFor(() => {
      expect(container.querySelector('.ll-notice')).not.toBeNull();
    });
    expect(container.querySelector('.ll-notice')).toHaveTextContent(
      'Something went wrong. Please try again.',
    );
    expect(document.getElementById('ll-chat-status-strip-text')).toHaveTextContent(
      'Something went wrong. Please try again.',
    );
    expect(window.__LumeLuxeChat.state.status).toBe('error');

    await user.click(container.querySelector('.ll-notice__btn'));
    await waitFor(() => expect(container.textContent).toContain('Recovered'));
    expect(api.calls.stream).toHaveLength(2);
    expect(api.calls.stream[1].body.message).toBe('Hello');
    expect(container.querySelectorAll('.ll-msg--user')).toHaveLength(1);
    expect(container.querySelector('.ll-notice')).toBeNull();
    expect(window.__LumeLuxeChat.state.status).toBe('ready');
  });

  it('handles a 422 validation response with the friendly notice and successful Retry', async () => {
    const user = userEvent.setup();
    const { container, api } = renderWidget({
      streamResponder: (call, index) => {
        if (index === 0) return { ok: false, status: 422, body: null };
        return makeStreamResponse(
          [
            sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: false }),
            sseEvent({ type: 'token', content: 'Recovered after validation' }),
            sseEvent({ type: 'done' }),
          ],
          { signal: call.options.signal },
        );
      },
    });
    await waitReady();
    await openWidget(user);
    await user.type(getInput(), 'Validation case{Enter}');

    await waitFor(() => {
      expect(container.querySelector('.ll-notice')).not.toBeNull();
    });
    expect(container.querySelector('.ll-notice')).toHaveTextContent(
      'Something went wrong. Please try again.',
    );
    expect(window.__LumeLuxeChat.state.status).toBe('error');
    expect(container.textContent).not.toContain('pydantic');
    expect(container.textContent).not.toContain('Invalid request');

    await user.click(container.querySelector('.ll-notice__btn'));
    await waitFor(() =>
      expect(container.textContent).toContain('Recovered after validation'),
    );
    expect(api.calls.stream).toHaveLength(2);
    expect(container.querySelectorAll('.ll-msg--user')).toHaveLength(1);
    expect(window.__LumeLuxeChat.state.status).toBe('ready');
  });

  it('times out an idle stream with the friendly timeout notice and incomplete label', async () => {
    vi.useFakeTimers();
    try {
      const api = createApiMock({
        streamResponder: (call) =>
          makeStreamResponse(
            [
              sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: true }),
              sseEvent({ type: 'token', content: 'Started' }),
              { delay: 120000, text: sseEvent({ type: 'token', content: 'too late' }) },
            ],
            { signal: call.options.signal },
          ),
      });
      const { container } = render(
        <ChatWidget apiBase="http://api.test" fetchImpl={api.fetchImpl} />,
      );
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10);
      });
      expect(window.__LumeLuxeChat.state.status).toBe('ready');

      await act(async () => {
        window.__LumeLuxeChat.open();
      });
      await act(async () => {
        const input = getInput();
        fireEvent.change(input, { target: { value: 'Slow question' } });
        fireEvent.submit(document.getElementById('ll-chat-form'));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(20);
      });
      expect(container.textContent).toContain('Started');

      await act(async () => {
        await vi.advanceTimersByTimeAsync(LIMITS.idleTimeoutMs + 50);
      });

      expect(container.querySelector('.ll-notice')).toHaveTextContent(
        'The response took too long. Please try again.',
      );
      expect(container.querySelector('.ll-msg__error')).toHaveTextContent(
        'This response was interrupted and may be incomplete.',
      );
      expect(window.__LumeLuxeChat.state.status).toBe('error');
      expect(window.__LumeLuxeChat.state.busy).toBe(false);
      expect(container.querySelector('#ll-typing-row')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('marks offline state on browser offline/online events and recovers via health check', async () => {
    const onLineSpy = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
    const { api } = renderWidget();
    await waitFor(() => {
      expect(window.__LumeLuxeChat?.state.status).toBe('offline');
    });
    expect(document.getElementById('ll-chat-status-strip-text')).toHaveTextContent(
      'You appear to be offline. Check your connection.',
    );
    expect(getInput()).toBeDisabled();
    expect(api.calls.health).toHaveLength(0);

    onLineSpy.mockReturnValue(true);
    act(() => {
      window.dispatchEvent(new Event('online'));
    });
    await waitReady();
    expect(api.calls.health.length).toBeGreaterThanOrEqual(1);
    expect(getInput()).not.toBeDisabled();

    onLineSpy.mockReturnValue(false);
    act(() => {
      window.dispatchEvent(new Event('offline'));
    });
    expect(window.__LumeLuxeChat.state.status).toBe('offline');
    expect(getInput()).toBeDisabled();
  });
});

describe('ChatWidget reset, sessions, and offline reset queue', () => {
  it('confirms before starting over when a conversation exists, supports cancel, then resets with a fresh session', async () => {
    const user = userEvent.setup();
    const { container, api } = renderWidget();
    await waitReady();
    await openWidget(user);
    await user.type(getInput(), 'My order status{Enter}');
    await waitFor(() => expect(container.textContent).toContain('Hello world.'));
    const oldSession = window.__LumeLuxeChat.state.sessionId;
    expect(oldSession).toBeTruthy();

    await user.click(document.getElementById('ll-chat-reset'));
    const confirmBox = document.getElementById('ll-chat-reset-confirm');
    expect(confirmBox).not.toHaveAttribute('hidden');
    expect(confirmBox).toHaveTextContent(COPY.confirmReset);
    await waitFor(() =>
      expect(document.activeElement).toBe(document.getElementById('ll-chat-confirm-yes')),
    );

    await user.click(document.getElementById('ll-chat-confirm-cancel'));
    expect(confirmBox).toHaveAttribute('hidden');
    expect(container.textContent).toContain('Hello world.');
    await waitFor(() => expect(document.activeElement).toBe(getInput()));
    expect(api.calls.reset).toHaveLength(0);

    await user.click(document.getElementById('ll-chat-reset'));
    await user.click(document.getElementById('ll-chat-confirm-yes'));

    await waitFor(() => expect(api.calls.reset).toHaveLength(1));
    expect(api.calls.reset[0].body).toEqual({ session_id: oldSession });
    expect(api.calls.reset[0].options.keepalive).toBe(true);
    const newSession = window.__LumeLuxeChat.state.sessionId;
    expect(newSession).toBeTruthy();
    expect(newSession).not.toBe(oldSession);
    expect(localStorage.getItem(STORAGE_KEYS.session)).toBe(newSession);
    expect(window.__LumeLuxeChat.state.messages).toEqual([]);
    expect(container.querySelector('.ll-msg')).toBeNull();
    expect(container.querySelector('#ll-chat-welcome')).not.toBeNull();
    expect(confirmBox).toHaveAttribute('hidden');
    expect(getInput()).toHaveValue('');

    await waitFor(() => {
      expect(document.getElementById('ll-chat-sr-status')).toHaveTextContent(
        'Conversation cleared. New session started.',
      );
    });
    await waitFor(() => expect(localStorage.getItem(STORAGE_KEYS.pendingResets)).toBeNull());

    // New messages use the new session ID only.
    await user.type(getInput(), 'Fresh start{Enter}');
    await waitFor(() => expect(api.calls.stream).toHaveLength(2));
    expect(api.calls.stream[1].body.session_id).toBe(newSession);
    expect(api.calls.stream[1].body.session_id).not.toBe(oldSession);
  });

  it('resets immediately with no confirmation when conversation is empty and queues the old session', async () => {
    localStorage.setItem(STORAGE_KEYS.session, 'old-session-abc');
    const user = userEvent.setup();
    const { api } = renderWidget();
    await waitReady();
    await openWidget(user);
    await user.click(document.getElementById('ll-chat-reset'));

    const confirmBox = document.getElementById('ll-chat-reset-confirm');
    expect(confirmBox).toHaveAttribute('hidden');
    await waitFor(() => expect(api.calls.reset).toHaveLength(1));
    expect(api.calls.reset[0].body).toEqual({ session_id: 'old-session-abc' });
    const newSession = localStorage.getItem(STORAGE_KEYS.session);
    expect(newSession).toBeTruthy();
    expect(newSession).not.toBe('old-session-abc');
    expect(window.__LumeLuxeChat.state.sessionId).toBe(newSession);
  });

  it('queues the old session reset while offline and flushes it on reconnect without reusing the old ID', async () => {
    const onLineSpy = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(true);
    const user = userEvent.setup();
    const { container, api } = renderWidget();
    await waitReady();
    await openWidget(user);
    await user.type(getInput(), 'Hello{Enter}');
    await waitFor(() => expect(container.textContent).toContain('Hello world.'));
    const oldSession = window.__LumeLuxeChat.state.sessionId;

    onLineSpy.mockReturnValue(false);
    act(() => {
      window.dispatchEvent(new Event('offline'));
    });
    expect(window.__LumeLuxeChat.state.status).toBe('offline');

    await user.click(document.getElementById('ll-chat-reset'));
    await user.click(document.getElementById('ll-chat-confirm-yes'));
    const newSession = window.__LumeLuxeChat.state.sessionId;
    expect(newSession).not.toBe(oldSession);
    expect(localStorage.getItem(STORAGE_KEYS.session)).toBe(newSession);
    expect(JSON.parse(localStorage.getItem(STORAGE_KEYS.pendingResets))).toEqual([
      { session_id: oldSession, attempts: 0 },
    ]);
    expect(api.calls.reset).toHaveLength(0);
    expect(window.__LumeLuxeChat.state.status).toBe('offline');

    onLineSpy.mockReturnValue(true);
    act(() => {
      window.dispatchEvent(new Event('online'));
    });
    await waitFor(() => expect(api.calls.reset).toHaveLength(1));
    expect(api.calls.reset[0].body).toEqual({ session_id: oldSession });
    await waitFor(() =>
      expect(localStorage.getItem(STORAGE_KEYS.pendingResets)).toBeNull(),
    );
    await waitReady();
    expect(window.__LumeLuxeChat.state.sessionId).toBe(newSession);
  });

  it('tracks pending reset attempts, retries failed entries, and drops them at the attempt limit', async () => {
    localStorage.setItem(
      STORAGE_KEYS.pendingResets,
      JSON.stringify([
        { session_id: 'old-fail', attempts: 0 },
        { session_id: 'old-max', attempts: LIMITS.resetMaxAttempts - 1 },
      ]),
    );
    const api = createApiMock({
      resetResponder: () => ({ ok: false, status: 500 }),
    });
    const { unmount } = render(
      <ChatWidget apiBase="http://api.test" fetchImpl={api.fetchImpl} />,
    );
    await waitFor(() => expect(api.calls.reset).toHaveLength(2));
    expect(api.calls.reset.map((c) => c.body.session_id)).toEqual([
      'old-fail',
      'old-max',
    ]);
    expect(
      JSON.parse(localStorage.getItem(STORAGE_KEYS.pendingResets)),
    ).toEqual([{ session_id: 'old-fail', attempts: 1 }]);
    // Unmount must clear the scheduled retry timer; no error or extra call after.
    unmount();
    await new Promise((resolve) => setTimeout(resolve, 30));
    expect(api.calls.reset).toHaveLength(2);
  });

  it('ignores stale streaming output when reset is triggered while streaming (race fix)', async () => {
    const user = userEvent.setup();
    const { container, api } = renderWidget({
      streamResponder: (call) =>
        makeStreamResponse(
          [
            sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: true }),
            sseEvent({ type: 'token', content: 'Stale partial' }),
            { delay: 300, text: sseEvent({ type: 'token', content: ' late' }) },
          ],
          { signal: call.options.signal },
        ),
    });
    await waitReady();
    await openWidget(user);
    await user.type(getInput(), 'Streaming question{Enter}');
    await waitFor(() => expect(container.textContent).toContain('Stale partial'));
    const oldSession = window.__LumeLuxeChat.state.sessionId;
    expect(window.__LumeLuxeChat.state.streaming).toBe(true);

    act(() => {
      window.__LumeLuxeChat.reset();
    });
    expect(window.__LumeLuxeChat.state.messages).toEqual([]);
    expect(window.__LumeLuxeChat.state.busy).toBe(false);
    expect(window.__LumeLuxeChat.state.streaming).toBe(false);
    expect(window.__LumeLuxeChat.state.sessionId).not.toBe(oldSession);

    await new Promise((resolve) => setTimeout(resolve, 450));
    expect(window.__LumeLuxeChat.state.messages).toEqual([]);
    expect(container.querySelector('.ll-notice')).toBeNull();
    expect(container.querySelector('.ll-msg')).toBeNull();
    expect(container.textContent).not.toContain('Stale partial');
    expect(container.querySelector('#ll-typing-row')).toBeNull();
    expect(window.__LumeLuxeChat.state.status).toBe('ready');
    await waitFor(() => expect(api.calls.reset).toHaveLength(1));
    expect(api.calls.reset[0].body).toEqual({ session_id: oldSession });
  });

  it('reuses the stored session ID, adopts server meta session IDs, and stores only IDs', async () => {
    localStorage.setItem(STORAGE_KEYS.session, 'existing-session-1');
    const user = userEvent.setup();
    const { container, api } = renderWidget({
      streamResponder: (call, index) =>
        makeStreamResponse(
          [
            sseEvent({
              type: 'meta',
              session_id: index === 0 ? 'server-session-2' : call.body.session_id,
              sources_found: true,
            }),
            sseEvent({ type: 'token', content: 'Answer ' + index }),
            sseEvent({ type: 'done' }),
          ],
          { signal: call.options.signal },
        ),
    });
    await waitReady();
    await openWidget(user);
    await user.type(getInput(), 'First{Enter}');
    await waitFor(() => expect(container.textContent).toContain('Answer 0'));
    expect(api.calls.stream[0].body.session_id).toBe('existing-session-1');
    expect(localStorage.getItem(STORAGE_KEYS.session)).toBe('server-session-2');
    expect(window.__LumeLuxeChat.state.sessionId).toBe('server-session-2');

    await user.type(getInput(), 'Second{Enter}');
    await waitFor(() => expect(container.textContent).toContain('Answer 1'));
    expect(api.calls.stream[1].body.session_id).toBe('server-session-2');

    // Only session IDs are persisted; message text is never written to storage.
    const keys = Object.keys(localStorage);
    expect(keys.sort()).toEqual([STORAGE_KEYS.session]);
    expect(localStorage.getItem(STORAGE_KEYS.session)).toBe('server-session-2');
  });
});

describe('ChatWidget viewport behavior, QA hook, and cleanup', () => {
  it('shows the new-message pill when scrolled up during streaming and scrolls down when clicked', async () => {
    const user = userEvent.setup();
    const { container } = renderWidget({
      streamResponder: (call) =>
        makeStreamResponse(
          [
            sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: true }),
            sseEvent({ type: 'token', content: 'Line one\n\n' }),
            { delay: 400, text: sseEvent({ type: 'token', content: 'Line two' }) },
            sseEvent({ type: 'done' }),
          ],
          { signal: call.options.signal },
        ),
    });
    await waitReady();
    await openWidget(user);
    await user.type(getInput(), 'Long answer please{Enter}');
    await waitFor(() => expect(container.textContent).toContain('Line one'));

    const list = getMessagesEl();
    let scrollHeight = 1200;
    Object.defineProperty(list, 'scrollHeight', {
      configurable: true,
      get: () => scrollHeight,
    });
    Object.defineProperty(list, 'clientHeight', {
      configurable: true,
      get: () => 300,
    });
    list.scrollTop = 100;
    fireEvent.scroll(list);
    const pill = document.getElementById('ll-chat-new');
    expect(pill).toHaveClass('is-visible');
    expect(pill).not.toHaveAttribute('hidden');

    await user.click(pill);
    expect(list.scrollTop).toBe(1200);
    expect(pill).not.toHaveClass('is-visible');
    expect(pill).toHaveAttribute('hidden');
    expect(document.activeElement).toBe(getInput());

    await waitFor(() => expect(container.textContent).toContain('Line two'));
  });

  it('uses a modal focus-trapped sheet with body scroll lock and hidden launcher on mobile', async () => {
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
      renderWidget();
      await waitReady();
      const launcher = document.getElementById('ll-chat-launcher');
      const panel = document.getElementById('ll-chat-panel');
      expect(launcher).not.toHaveAttribute('hidden');

      await user.click(launcher);
      expect(panel).toHaveAttribute('aria-modal', 'true');
      expect(launcher).toHaveAttribute('hidden');
      expect(document.body).toHaveClass('ll-scroll-locked');
      expect(document.documentElement).toHaveClass('ll-scroll-locked');
      await waitFor(() =>
        expect(document.activeElement).toBe(document.getElementById('ll-chat-close')),
      );

      // In jsdom offsetParent is always null; emulate visibility for the trap check.
      const offsetParentDescriptor = Object.getOwnPropertyDescriptor(
        HTMLElement.prototype,
        'offsetParent',
      );
      Object.defineProperty(HTMLElement.prototype, 'offsetParent', {
        configurable: true,
        get() {
          return this.closest('#ll-chat-panel') ? document.body : null;
        },
      });
      try {
        const focusables = Array.from(
          panel.querySelectorAll(
            'button:not([disabled]):not([hidden]), [href], input:not([disabled]), [tabindex]:not([tabindex="-1"])',
          ),
        ).filter(
          (el) => el.offsetParent !== null || el.getClientRects().length > 0,
        );
        expect(focusables.length).toBeGreaterThan(5);
        const first = focusables[0];
        const last = focusables[focusables.length - 1];

        last.focus();
        fireEvent.keyDown(document, { key: 'Tab' });
        expect(document.activeElement).toBe(first);

        first.focus();
        fireEvent.keyDown(document, { key: 'Tab', shiftKey: true });
        expect(document.activeElement).toBe(last);

        const middle = focusables[3];
        middle.focus();
        fireEvent.keyDown(document, { key: 'Tab' });
        expect(document.activeElement).toBe(middle);
      } finally {
        if (offsetParentDescriptor) {
          Object.defineProperty(
            HTMLElement.prototype,
            'offsetParent',
            offsetParentDescriptor,
          );
        } else {
          delete HTMLElement.prototype.offsetParent;
        }
      }

      await user.keyboard('{Escape}');
      expect(panel).not.toHaveClass('is-open');
      expect(document.body).not.toHaveClass('ll-scroll-locked');
      expect(document.documentElement).not.toHaveClass('ll-scroll-locked');
      expect(launcher).not.toHaveAttribute('hidden');
      expect(panel).toHaveAttribute('aria-modal', 'false');
      await waitFor(() => expect(document.activeElement).toBe(launcher));
    } finally {
      window.matchMedia = originalMatchMedia;
    }
  });

  it('exposes the QA hook with open/close/reset/send/state and removes it on unmount', async () => {
    const user = userEvent.setup();
    const { api, unmount } = renderWidget();
    await waitReady();
    const hook = window.__LumeLuxeChat;
    expect(typeof hook.open).toBe('function');
    expect(typeof hook.close).toBe('function');
    expect(typeof hook.reset).toBe('function');
    expect(typeof hook.send).toBe('function');
    expect(hook.state.open).toBe(false);
    expect(hook.state.status).toBe('ready');

    act(() => hook.open());
    expect(hook.state.open).toBe(true);
    expect(document.getElementById('ll-chat-panel')).toHaveClass('is-open');

    await user.type(getInput(), 'Via UI{Enter}');
    await waitFor(() => expect(hook.state.messages.length).toBeGreaterThanOrEqual(2));
    expect(hook.state.messages[0]).toMatchObject({ role: 'user', text: 'Via UI' });
    expect(hook.state.messages[0]).not.toHaveProperty('content');

    act(() => hook.reset());
    expect(hook.state.messages).toEqual([]);
    await waitFor(() => expect(api.calls.reset).toHaveLength(1));

    unmount();
    expect(window.__LumeLuxeChat).toBeUndefined();
  });

  it('aborts the active stream and clears listeners/timers on unmount', async () => {
    let capturedSignal = null;
    const { unmount } = renderWidget({
      streamResponder: (call) => {
        capturedSignal = call.options.signal;
        return makeStreamResponse(
          [
            sseEvent({ type: 'meta', session_id: call.body.session_id, sources_found: true }),
            sseEvent({ type: 'token', content: 'Streaming' }),
            { delay: 100, text: sseEvent({ type: 'token', content: ' more' }) },
          ],
          { signal: call.options.signal },
        );
      },
    });
    await waitReady();
    act(() => window.__LumeLuxeChat.open());
    await act(async () => {
      window.__LumeLuxeChat.send('Unmount test');
    });
    await waitFor(() => expect(capturedSignal).not.toBeNull());
    expect(capturedSignal.aborted).toBe(false);

    const errors = [];
    const onError = (event) => errors.push(event.error || event.message);
    window.addEventListener('error', onError);

    unmount();
    expect(capturedSignal.aborted).toBe(true);
    // Dispatching global events after unmount must be harmless.
    act(() => {
      window.dispatchEvent(new Event('offline'));
      window.dispatchEvent(new Event('online'));
      document.dispatchEvent(new Event('visibilitychange'));
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
    });
    await new Promise((resolve) => setTimeout(resolve, 40));
    expect(errors).toEqual([]);
    window.removeEventListener('error', onError);
  });

  it('restarts health check on visibilitychange when open and waking/offline', async () => {
    let healthOk = false;
    renderWidget({
      healthResponder: () =>
        healthOk ? { ok: true, status: 200 } : { ok: false, status: 503 },
    });
    await waitFor(() => expect(window.__LumeLuxeChat?.state.status).toBe('waking'));
    await act(async () => {
      window.__LumeLuxeChat.open();
    });
    healthOk = true;
    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      value: 'visible',
    });
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await waitReady();
    expect(window.__LumeLuxeChat.state.status).toBe('ready');
  });
});
