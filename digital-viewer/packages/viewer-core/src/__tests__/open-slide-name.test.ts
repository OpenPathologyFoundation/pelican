/**
 * The open slide has one name (issue #48): clicking it again in the gallery must
 * not put away what was drawn on it, and the gallery marks it and no other.
 * The real PathologyViewer; OpenSeadragon and the tile server are stand-ins.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount, unmount } from 'svelte';
import { get } from 'svelte/store';

vi.mock('openseadragon', () => import('./openseadragon-stand-in'));

import { DZI, opened, screen, settle } from './openseadragon-stand-in';
import PathologyViewer from '../components/PathologyViewer.svelte';
import { currentFrameIndex, currentSlideId, resetViewerState, slideMetadata, textAnnotations, viewportState } from '../stores';
import { bookmarks, createBookmark, currentSlideBookmarks } from '../stores/bookmark';
import { measurements } from '../stores/measurement';
import { forgetKeptAnnotations } from '../stores/per-slide';
import type { Measurement } from '../types/measurement';

const slide = (id: string) => ({ slideId: id, filename: `${id}.svs`, partId: 'A', blockId: 'A1', stain: 'H&E' });
const CASE = { caseId: 'CASE-1', patientName: 'Test One', slides: [slide('one'), slide('two')] };
const json = (body: unknown) => new Response(JSON.stringify(body), { headers: { 'Content-Type': 'application/json' } });

let app: ReturnType<typeof mount>;

async function start(props: Record<string, unknown>): Promise<void> {
  app = mount(PathologyViewer, { target: document.body, props: { tileServerUrl: '/server', ...props } });
  await settle();
}
const items = () => [...document.querySelectorAll<HTMLElement>('.slide-item')];
/** Click a slide in the gallery, counted from 0 */
async function click(n: number): Promise<void> {
  items()[n].click();
  await settle();
}
const marked = () => items().map((item) => item.classList.contains('selected'));
const draw = (id: string) => measurements.update((all) => [...all, { id } as Measurement]);
const drawn = () => get(measurements).map((m) => m.id);
const labels = () => get(textAnnotations).map((label) => label.id);
const marks = () => get(currentSlideBookmarks).map((b) => b.label);

beforeEach(() => {
  opened.length = 0;
  resetViewerState();
  forgetKeptAnnotations();
  measurements.set([]);
  textAnnotations.set([]);
  bookmarks.set([]);
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  vi.stubGlobal('fetch', async (input: string) => {
    const url = decodeURIComponent(String(input));
    if (url.includes('.dzi')) return new Response(DZI);
    if (url.includes('/metadata/')) {
      const frames = Array.from({ length: 5 }, (_, i) => ({ Frame: i, IndexT: i }));
      return json({ sizeX: 1000, sizeY: 1000, tileWidth: 256, tileHeight: 256, levels: 3, mm_x: 0.00025, frames });
    }
    if (url.includes('/cases/search?q=')) return json([{ caseId: 'CASE-1', patientName: 'Test One' }]);
    return url.endsWith('/cases/CASE-1') ? json(CASE) : new Response('', { status: 404, statusText: 'Not Found' });
  });
});

afterEach(async () => {
  await unmount(app);
  vi.unstubAllGlobals();
});

describe('clicking the slide that is open', () => {
  beforeEach(() => start({ initialCaseId: 'CASE-1' }));

  it('keeps its measurements, labels and bookmarks', async () => {
    draw('m1');
    textAnnotations.set([{ id: 'l1', text: 'here', position: { x: 1, y: 1 }, color: 'red', createdAt: '' }]);
    viewportState.set({ center: { x: 0, y: 0 }, zoom: 1, rotation: 0 } as never);
    expect(createBookmark('b1')).not.toBeNull();
    const name = get(currentSlideId);

    await click(0);

    expect([drawn(), labels(), marks()]).toEqual([['m1'], ['l1'], ['b1']]);
    expect(get(currentSlideId)).toBe(name);
    expect(opened).toHaveLength(1); // nor is the image opened again
  });

  it('keeps what is drawn after the click with the rest', async () => {
    draw('m1');
    await click(0);
    draw('m2');
    await click(1);
    expect(drawn()).toEqual([]);
    await click(0);
    expect(drawn()).toEqual(['m1', 'm2']);
  });

  it('still lets the frame be changed', async () => {
    await click(0);
    currentFrameIndex.set(3);
    await settle();
    expect(decodeURIComponent(opened.at(-1)!)).toMatch(/CASE-1\/one\.svs.*frame=3/);
    await click(0);
    expect(get(currentFrameIndex)).toBe(3);
  });
});

describe('the gallery', () => {
  it('marks the open slide and only that one', async () => {
    await start({ initialCaseId: 'CASE-1' });
    expect(marked()).toEqual([true, false]);
    await click(0);
    expect(marked()).toEqual([true, false]);
    await click(1);
    expect(marked()).toEqual([false, true]);
    expect(items().map((item) => item.getAttribute('aria-current'))).toEqual([null, 'true']);
  });
});

it('a linked slide that is also the first of the case opened next keeps its name and image', async () => {
  await start({ directSlideId: 'CASE-1/one.svs' });
  const input = document.querySelector<HTMLInputElement>('.case-search__input')!;
  input.focus();
  input.value = 'CASE-1';
  input.dispatchEvent(new Event('input', { bubbles: true }));
  const result = () => document.querySelector<HTMLElement>('.case-search__item');
  await vi.waitFor(() => expect(result()).not.toBeNull());
  result()!.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
  await settle();

  expect(marked()).toEqual([true, false]);
  expect(get(currentSlideId)).toBe('CASE-1/one.svs');
  expect(get(slideMetadata)?.slideId).toBe('CASE-1/one.svs');
  expect(decodeURIComponent(screen.image!)).toContain('CASE-1/one.svs');
});
