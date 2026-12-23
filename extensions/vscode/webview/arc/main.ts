/**
 * The script of the ARC view (`src/arc/arcView.ts`): channels, the messages of the channel in
 * view, its members, and an input line for text and IRC commands (`/help` lists them).
 *
 * It draws what the host sends (`ArcToView`) and posts what the person does (`ArcToHost`).
 * Every text of a channel goes into the page with `textContent`: a message is never markup.
 */
import { memberDetail, messageParts, type ArcSnapshot, type ArcToHost, type ArcToView } from '../../src/shared/arc';

declare function acquireVsCodeApi(): { postMessage(message: ArcToHost): void };

const vscode = acquireVsCodeApi();
let snapshot: ArcSnapshot | undefined;

/**
 * Make an element with a class and a text.
 *
 * @param tag The tag name.
 * @param className The class, or "".
 * @param text The text, put in as text.
 * @returns The element.
 */
function node<K extends keyof HTMLElementTagNameMap>(tag: K, className = '', text?: string): HTMLElementTagNameMap[K] {
  const made = document.createElement(tag);
  if (className) made.className = className;
  if (text !== undefined) made.textContent = text;
  return made;
}

/**
 * Format a message's time as the locale writes hours and minutes.
 *
 * @param iso An ISO 8601 time.
 * @returns E.g. "10:02".
 */
function timeOf(iso: string): string {
  return new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

const app = document.getElementById('app') as HTMLElement;
const head = node('div', 'arc-head');
const body = node('div', 'arc-body');
const channels = node('nav', 'arc-channels');
const chat = node('section', 'arc-chat');
const messages = node('ol', 'arc-messages');
const form = node('form', 'arc-form');
const input = node('input');
input.type = 'text';
input.maxLength = 2000;
input.placeholder = 'type a message, or /help';
input.setAttribute('aria-label', 'Message or command');
const answer = node('div', 'arc-answer');
answer.setAttribute('role', 'status');
// Shown while ARC is switched off, beside the answer: some commands work then too.
const switchedOff = node('div', 'arc-answer error', 'ARC is switched off (the setting arc.enabled): channels can be read, not written.');
switchedOff.setAttribute('role', 'status');
switchedOff.hidden = true;
const members = node('aside', 'arc-members');
form.append(input);
chat.append(messages, form, answer, switchedOff);
body.append(channels, chat, members);
app.append(head, body);

/**
 * Show the answer to the last line, or an error.
 *
 * @param text The text.
 * @param error True to show it as an error.
 */
function say(text: string, error: boolean): void {
  answer.textContent = text;
  answer.classList.toggle('error', error);
}

/**
 * Draw a snapshot into the view and keep it: the next typed line goes to its channel. The answer
 * to the last line stays.
 *
 * @param view The snapshot.
 */
function draw(view: ArcSnapshot): void {
  snapshot = view;
  head.replaceChildren(node('strong', '', view.channel ?? 'ARC'));
  if (view.topic) head.append(node('span', 'topic', ` ${view.topic}`));
  if (!view.channel) head.append(node('span', 'topic', ' no channel yet: /join #name opens one'));
  switchedOff.hidden = view.enabled;

  channels.replaceChildren();
  for (const row of view.channels) {
    const link = node('a');
    link.href = '#';
    link.dataset.channel = row.name;
    if (row.name === view.channel) link.setAttribute('aria-current', 'true');
    link.append(node('span', '', row.name));
    if (row.unread) link.append(node('span', 'unread', String(row.unread)));
    channels.append(link);
  }

  const atEnd = messages.scrollHeight - messages.scrollTop - messages.clientHeight < 30;
  messages.replaceChildren();
  for (const message of view.messages) {
    const parts = messageParts(message, timeOf);
    const item = node('li', parts.classes.join(' '));
    item.append(node('span', 'time', parts.time), ' ');
    if (parts.nick) item.append(node('span', 'nick', parts.nick), ' ');
    item.append(node('span', 'text', parts.text));
    messages.append(item);
  }
  if (atEnd) messages.scrollTop = messages.scrollHeight;

  members.replaceChildren();
  for (const member of view.members) {
    const row = node('div', 'member');
    row.append(node('span', 'nick', member.nick), ` ${member.state}`);
    const detail = memberDetail(member);
    if (detail) row.append(node('span', 'detail', detail));
    members.append(row);
  }
}

/** The line sent last, until its answer came: a refused one goes back into the input. */
let pending: string | undefined;

window.addEventListener('message', (event: MessageEvent<ArcToView>) => {
  const message = event.data;
  if (message.type === 'snapshot') {
    draw(message.snapshot);
  } else if (message.type === 'answer') {
    say(message.text, message.error);
    if (message.toLine) {
      if (pending !== undefined && message.error && !input.value) input.value = pending;
      pending = undefined;
    }
  }
});

form.addEventListener('submit', (event) => {
  event.preventDefault();
  const line = input.value;
  if (!line.trim()) return;
  pending = line;
  vscode.postMessage({ type: 'line', channel: snapshot?.channel ?? '', line });
  input.value = '';
});

channels.addEventListener('click', (event) => {
  const link = (event.target as HTMLElement).closest<HTMLAnchorElement>('a[data-channel]');
  if (!link?.dataset.channel) return;
  event.preventDefault();
  say('', false);
  vscode.postMessage({ type: 'channel', channel: link.dataset.channel });
});

vscode.postMessage({ type: 'ready' });
