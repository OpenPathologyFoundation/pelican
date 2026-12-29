/**
 * A slide opened from a link (directSlideId) must not stay on screen under the
 * name of a patient whose case is opened afterwards (issue #40), nor must any
 * other slide when the one named cannot be opened (issue #44).
 * The real PathologyViewer; OpenSeadragon and the tile server are stand-ins.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount, unmount } from 'svelte';
import { get } from 'svelte/store';

vi.mock('openseadragon', () => import('./openseadragon-stand-in'));

import { DZI, opened, screen, settle } from './openseadragon-stand-in';
import PathologyViewer from '../components/PathologyViewer.svelte';
import { caseContext, currentSlideId, resetViewerState, slideMetadata } from '../stores';

const slide = (id: string) => ({ slideId: id, filename: `${id}.svs`, partId: 'A', blockId: 'A1', stain: 'H&E' });
const CASES: Record<string, unknown> = {
  'CASE-1': { caseId: 'CASE-1', patientName: 'Test One', slides: [slide('one'), slide('two')] },
  'CASE-BAD': { caseId: 'CASE-BAD', patientName: 'Test Bad', slides: [slide('bad')] },
  'CASE-MIXED': { caseId: 'CASE-MIXED', patientName: 'Test Mixed', slides: [slide('one'), slide('bad')] },
  'CASE-EMPTY': { caseId: 'CASE-EMPTY', patientName: 'Test Empty', slides: [] },
};

let app: ReturnType<typeof mount>;
let requested: string[];

async function openLink(directRegion: string | null = null): Promise<void> {
  app = mount(PathologyViewer, {
    target: document.body,
    props: { tileServerUrl: '/server', directSlideId: 'linked.svs', directRegion, enableFocusMap: true },
  });
  await settle();
}

/** Open a case as a user does: search, then click the result */
async function openCase(id: string): Promise<void> {
  const input = document.querySelector<HTMLInputElement>('.case-search__input')!;
  input.focus();
  input.value = id;
  input.dispatchEvent(new Event('input', { bubbles: true }));
  const result = () => document.querySelector<HTMLElement>('.case-search__item');
  await vi.waitFor(() => expect(result()).not.toBeNull());
  result()!.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
  await settle();
}

beforeEach(() => {
  opened.length = 0;
  requested = [];
  resetViewerState();
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  vi.stubGlobal('fetch', async (input: string) => {
    const url = decodeURIComponent(String(input));
    requested.push(url);
    const json = (body: unknown) => new Response(JSON.stringify(body), { headers: { 'Content-Type': 'application/json' } });
    if (url.includes('/bad.svs')) return new Response('', { status: 404, statusText: 'Not Found' });
    if (url.includes('.dzi')) return new Response(DZI);
    if (url.includes('/metadata/')) {
      return json({ sizeX: 1000, sizeY: 1000, tileWidth: 256, tileHeight: 256, levels: 3, mm_x: 0.00025, frames: null });
    }
    if (url.includes('/cases/search?q=')) return json([{ caseId: url.split('q=')[1], patientName: 'Test' }]);
    const found = CASES[url.split('/cases/')[1]];
    return found ? json(found) : new Response('', { status: 404, statusText: 'Not Found' });
  });
});

afterEach(async () => {
  await unmount(app);
  vi.unstubAllGlobals();
});

describe('a slide opened from a link', () => {
  it('is shown while no case is open', async () => {
    await openLink();
    expect(opened).toEqual(['/server/deepzoom/linked.svs_files/']);
    expect(get(caseContext)).toBeNull();
  });

  it('is replaced by the first slide of a case opened afterwards', async () => {
    await openLink('not a place');
    expect(document.querySelector('.region-notice')).not.toBeNull();
    await openCase('CASE-1');

    expect(get(caseContext)?.patientName).toBe('Test One');
    expect(decodeURIComponent(opened.at(-1)!)).toContain('CASE-1/one.svs');
    expect(get(slideMetadata)?.slideId).toContain('CASE-1/one.svs');
    expect(document.querySelector('.region-notice')).toBeNull(); // it spoke of the linked slide
  });

  it('gives way to the case in the focus map too', async () => {
    await openLink();
    await openCase('CASE-1');
    document.querySelector<HTMLElement>('.focus-map__toggle')!.click();
    await settle();
    expect(requested.filter((url) => url.endsWith('/focusmap'))).toEqual(['/server/slides/one/focusmap']);
  });

  it('is replaced by a slide chosen in the gallery', async () => {
    await openLink();
    await openCase('CASE-1');
    document.querySelectorAll<HTMLElement>('.slide-item')[1].click();
    await settle();
    expect(decodeURIComponent(opened.at(-1)!)).toContain('CASE-1/two.svs');
  });

  it('does not stay when the case has no slides', async () => {
    await openLink();
    await openCase('CASE-EMPTY');
    expect(get(caseContext)?.patientName).toBe('Test Empty');
    expect(document.querySelector('.pathology-viewer__viewer-wrapper')).toBeNull();
    expect(get(currentSlideId)).toBeNull(); // the header names no slide
    expect(get(slideMetadata)).toBeNull();
  });

  it('stays when the case cannot be loaded: no patient is named then', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    await openLink();
    await openCase('CASE-GONE');
    expect(requested).toContain('/server/cases/CASE-GONE');
    expect(get(caseContext)).toBeNull();
    expect(opened).toHaveLength(1);
    expect(document.querySelector('.pathology-viewer__viewer-wrapper')).not.toBeNull();
  });
});

describe('a slide that cannot be opened', () => {
  it('leaves no linked image under the name of the patient', async () => {
    await openLink();
    expect(screen.image).toContain('linked.svs');
    await openCase('CASE-BAD');
    expect(get(caseContext)?.patientName).toBe('Test Bad');
    expect(document.querySelector('.viewer-error')?.textContent).toContain('Not Found');
    expect(screen.image).toBeNull();
  });

  it('leaves no image of the slide shown before in the same case', async () => {
    await openLink();
    await openCase('CASE-MIXED');
    expect(decodeURIComponent(screen.image!)).toContain('CASE-MIXED/one.svs');
    document.querySelectorAll<HTMLElement>('.slide-item')[1].click();
    await settle();
    expect(document.querySelector('.viewer-error')?.textContent).toContain('Not Found');
    expect(screen.image).toBeNull();
  });
});
