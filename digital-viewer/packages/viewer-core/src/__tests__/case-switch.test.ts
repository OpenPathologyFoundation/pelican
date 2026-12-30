/**
 * The "Switch Case?" box in the real PathologyViewer: it must name one case, the
 * latest picked, whatever order the server answers in (issue #45). Once confirmed,
 * the switch depends on no further answer, and until then the old case stays open
 * for review (issue #49).
 * OpenSeadragon and the tile server are stand-ins; each test decides when a case is answered.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount, unmount } from 'svelte';
import { get } from 'svelte/store';

vi.mock('openseadragon', () => import('./openseadragon-stand-in'));

import { DZI, settle } from './openseadragon-stand-in';
import PathologyViewer from '../components/PathologyViewer.svelte';
import { currentCase as reviewedCase, reviewSession } from '@pathology/review-state';
import { caseContext, currentSlideId, resetViewerState } from '../stores';

const NAMES: Record<string, string> = { 'CASE-1': 'Test One', 'CASE-B': 'Test Bee', 'CASE-C': 'Test Cee' };
const json = (body: unknown) => new Response(JSON.stringify(body), { headers: { 'Content-Type': 'application/json' } });

let app: ReturnType<typeof mount>;
/** Case requests not yet answered, oldest first */
let waiting: { id: string; answer: (response: Response) => void }[];

/** Answer the oldest open request for a case */
async function answer(id: string, ok = true): Promise<void> {
  const at = waiting.findIndex((request) => request.id === id);
  expect(at, `a request for ${id}`).toBeGreaterThanOrEqual(0);
  const slides = [{ slideId: `${id}-slide`, filename: `${id}.svs`, partId: 'A', blockId: 'A1', stain: 'H&E' }];
  waiting
    .splice(at, 1)[0]
    .answer(ok ? json({ caseId: id, patientName: NAMES[id], slides }) : new Response('', { status: 404, statusText: 'Not Found' }));
  await settle();
}

/** Pick a case as a user does: search, then click the result */
async function pick(id: string): Promise<void> {
  const input = document.querySelector<HTMLInputElement>('.case-search__input')!;
  input.dispatchEvent(new FocusEvent('focus')); // opens the list again if it already has the focus
  input.value = id;
  input.dispatchEvent(new Event('input', { bubbles: true }));
  const result = () => document.querySelector<HTMLElement>('.case-search__item');
  await vi.waitFor(() => expect(result()?.textContent).toContain(id));
  result()!.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
  await settle();
}

/** The new case as the box names it, or null when there is no box */
function box(): string[] | null {
  const item = document.querySelector('.case-comparison__item--new');
  return item && ['id', 'patient'].map((part) => item.querySelector(`.case-comparison__${part}`)!.textContent!);
}
const message = () => document.querySelector('.case-notice')?.textContent ?? null;
const click = async (selector: string) => {
  document.querySelector<HTMLElement>(selector)!.click();
  await settle();
};
const escape = async () => {
  window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
  await settle();
};

/** What is open for review: case, slides, and the buttons in the Review tab to declare it */
async function review() {
  if (!document.querySelector('.tools-panel')) await click('[aria-label="Show tools panel"]');
  [...document.querySelectorAll<HTMLElement>('.tab-btn')].find((tab) => tab.textContent!.trim() === 'Review')!.click();
  await settle();
  return {
    case: get(reviewSession)?.currentCaseId,
    slides: get(reviewedCase)?.slides.map((slide) => slide.status),
    buttons: document.querySelectorAll('.review-btn').length,
  };
}

beforeEach(async () => {
  waiting = [];
  resetViewerState();
  vi.spyOn(console, 'error').mockImplementation(() => {});
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  vi.stubGlobal('fetch', async (input: string) => {
    const url = decodeURIComponent(String(input));
    if (url.includes('.dzi')) return new Response(DZI);
    if (url.includes('/metadata/')) {
      return json({ sizeX: 1000, sizeY: 1000, tileWidth: 256, tileHeight: 256, levels: 3, mm_x: 0.00025, frames: null });
    }
    if (url.includes('/cases/search?q=')) return json([{ caseId: url.split('q=')[1], patientName: 'Test' }]);
    const id = url.split('/cases/')[1];
    if (!NAMES[id]) return new Response('', { status: 404, statusText: 'Not Found' });
    return new Promise<Response>((resolve) => waiting.push({ id, answer: resolve }));
  });
  app = mount(PathologyViewer, { target: document.body, props: { tileServerUrl: '/server' } });
  await settle();
  await pick('CASE-1');
  await answer('CASE-1');
  expect(get(caseContext)?.patientName).toBe('Test One');
});

afterEach(async () => {
  await unmount(app);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('the box that confirms a case switch', () => {
  it('names the case picked, and opens it when confirmed', async () => {
    await pick('CASE-B');
    expect(box()).toBeNull(); // no name yet
    await answer('CASE-B');
    expect(box()).toEqual(['CASE-B', 'Test Bee']);
    await click('.dialog__btn--confirm');
    expect(get(caseContext)).toMatchObject({ caseId: 'CASE-B', patientName: 'Test Bee' });
    expect(box()).toBeNull();
  });

  it.each([
    ['first', ['CASE-B', 'CASE-C']],
    ['last', ['CASE-C', 'CASE-B']],
  ])('names the latest pick when the earlier one is answered %s', async (_, order) => {
    await pick('CASE-B');
    await pick('CASE-C');
    for (const id of order) {
      await answer(id);
      expect(box()).toEqual(id === 'CASE-B' && order[0] === 'CASE-B' ? null : ['CASE-C', 'Test Cee']);
    }
    await click('.dialog__btn--confirm');
    expect(get(caseContext)).toMatchObject({ caseId: 'CASE-C', patientName: 'Test Cee' });
  });

  it('does not keep the old name when another case is picked behind the open box', async () => {
    await pick('CASE-B');
    await answer('CASE-B');
    await pick('CASE-C');
    expect(box()).toBeNull();
    await answer('CASE-C');
    expect(box()).toEqual(['CASE-C', 'Test Cee']);
  });

  it('stays closed when the answer comes after a cancel', async () => {
    await pick('CASE-B');
    await escape();
    await answer('CASE-B');
    expect(box()).toBeNull();
    expect(message()).toBeNull();
    expect(get(caseContext)?.caseId).toBe('CASE-1');
  });

  it('stays closed when the open case is picked again before the answer', async () => {
    await pick('CASE-B');
    await pick('CASE-1');
    await answer('CASE-1');
    await answer('CASE-B');
    expect(box()).toBeNull();
    expect(get(caseContext)?.caseId).toBe('CASE-1');
  });
});

describe('a case that cannot be loaded while another is open', () => {
  it('gives a message instead of the box, until the next pick', async () => {
    await pick('CASE-B');
    await answer('CASE-B', false);
    expect(box()).toBeNull();
    expect(message()).toContain('CASE-B could not be loaded');
    expect(message()).toContain('CASE-1 is still open');
    expect(get(caseContext)?.caseId).toBe('CASE-1');

    await pick('CASE-C');
    expect(message()).toBeNull();
    await answer('CASE-C');
    expect(box()).toEqual(['CASE-C', 'Test Cee']);
  });

  it('gives no message for a pick that another has replaced', async () => {
    await pick('CASE-B');
    await pick('CASE-C');
    await answer('CASE-C');
    await answer('CASE-B', false);
    expect(message()).toBeNull();
    expect(box()).toEqual(['CASE-C', 'Test Cee']);
  });

  it('leaves the open case open for review', async () => {
    await pick('CASE-B');
    await answer('CASE-B', false);
    expect(message()).toContain('CASE-1 is still open');
    expect(await review()).toEqual({ case: 'CASE-1', slides: ['in-progress'], buttons: 3 });
    expect(get(currentSlideId)).toBe('CASE-1/CASE-1.svs');
  });

  it('lets the message be closed', async () => {
    await pick('CASE-B');
    await answer('CASE-B', false);
    await click('.case-notice button');
    expect(message()).toBeNull();
  });
});

describe('a confirmed switch', () => {
  it('asks the server for nothing more, so it cannot fail halfway', async () => {
    await pick('CASE-B');
    await answer('CASE-B');
    await click('.dialog__btn--confirm');
    expect(waiting).toEqual([]);
    expect(message()).toBeNull();
    expect(get(currentSlideId)).toBe('CASE-B/CASE-B.svs');
    expect(await review()).toEqual({ case: 'CASE-B', slides: ['in-progress'], buttons: 3 });
  });

  it('is not undone by a late answer for the old case', async () => {
    await pick('CASE-1'); // opens the same case again: no box, one request
    await pick('CASE-B');
    await answer('CASE-B');
    await click('.dialog__btn--confirm');
    await answer('CASE-1');
    expect(get(caseContext)?.caseId).toBe('CASE-B');
    expect((await review()).case).toBe('CASE-B');
  });
});
