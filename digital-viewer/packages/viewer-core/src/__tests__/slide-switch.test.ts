/**
 * Switching slides in the real Viewer component: the metadata (µm per pixel,
 * slide ID) must be that of the slide on screen (issue #38), and the image must
 * be that of the slide named (issue #44).
 * OpenSeadragon and the tile server are replaced by stand-ins.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { mount, unmount } from 'svelte';
import { get } from 'svelte/store';

vi.mock('openseadragon', () => import('./openseadragon-stand-in'));

import { DZI, opened, screen, settle } from './openseadragon-stand-in';
import Host from './SlideSwitchHost.svelte';
import { currentFrameIndex, currentSlideId, resetViewerState, slideMetadata, viewerError } from '../stores';

const frames = (n: number) => Array.from({ length: n }, (_, i) => ({ Frame: i, IndexT: i }));
const SLIDES: Record<string, { mm_x: number; frames: unknown[] | null }> = {
  'single-A': { mm_x: 0.0005, frames: null },
  'multi-A': { mm_x: 0.00025, frames: frames(5) },
  'multi-B': { mm_x: 0.001, frames: frames(4) },
  'no-descriptor': { mm_x: 0.0005, frames: null },
};
let host: { show: (id: string) => void };

async function show(id: string, frame = 0): Promise<void> {
  host.show(id);
  await settle();
  if (frame) {
    currentFrameIndex.set(frame);
    await settle();
  }
}

beforeEach(() => {
  opened.length = 0;
  resetViewerState();
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  vi.stubGlobal('fetch', async (url: string) => {
    if (url.includes('no-descriptor.dzi')) return new Response('', { status: 500, statusText: 'Server Error' });
    if (!url.includes('/metadata/')) return new Response(DZI);
    const slide = SLIDES[url.split('/metadata/')[1]];
    if (!slide) return new Response('', { status: 404, statusText: 'Not Found' });
    return new Response(JSON.stringify({ sizeX: 1000, sizeY: 1000, tileWidth: 256, tileHeight: 256, levels: 3, ...slide }));
  });
  host = mount(Host, { target: document.body }) as typeof host;
});

afterEach(async () => {
  await unmount(host);
  vi.unstubAllGlobals();
});

describe('switching slides', () => {
  it.each([
    ['single-A', 0, 'multi-A'],
    ['multi-A', 0, 'single-A'],
    ['multi-A', 3, 'single-A'],
    ['multi-A', 3, 'multi-B'],
  ])('from %s on frame %i to %s', async (from, frame, to) => {
    await show(from, frame);
    expect(get(slideMetadata)?.slideId).toBe(from);
    expect(get(currentFrameIndex)).toBe(frame);
    const before = opened.length;

    await show(to);

    expect(get(currentSlideId)).toBe(to);
    expect(get(currentFrameIndex)).toBe(0);
    expect(get(slideMetadata)?.slideId).toBe(to);
    expect(get(slideMetadata)?.mpp).toBeCloseTo(SLIDES[to].mm_x * 1000);
    expect(opened.length).toBe(before + 1); // opened once, not once more as a frame
    expect(opened.at(-1)).toContain(to);
  });

  it('still changes frames after a switch', async () => {
    await show('multi-A', 3);
    await show('multi-B', 3);
    expect(opened.at(-1)).toMatch(/multi-B.*frame=3/);
    currentFrameIndex.set(0);
    await settle();
    expect(opened.at(-1)).toMatch(/multi-B_files\/$/); // frame 0 has no query
  });

  it('keeps no metadata of the old slide when the new one cannot be opened', async () => {
    await show('multi-A', 3);
    await show('missing');
    expect(get(currentSlideId)).toBe('missing');
    expect(get(slideMetadata)).toBeNull();
  });

  it.each(['missing', 'no-descriptor'])('shows no image when the new slide cannot be opened: %s', async (to) => {
    await show('single-A');
    expect(screen.image).toContain('single-A');

    await show(to);

    expect(get(currentSlideId)).toBe(to);
    expect(get(viewerError)).not.toBeNull();
    expect(screen.image).toBeNull();

    await show('multi-A'); // and the next one opens as usual
    expect(get(viewerError)).toBeNull();
    expect(screen.image).toContain('multi-A');
  });

  it('shows no image of the old slide while the new one is on its way', async () => {
    await show('single-A');
    let answer = () => {};
    const server = fetch;
    vi.stubGlobal('fetch', async (url: string) => {
      await new Promise<void>((resolve) => (answer = resolve));
      return server(url);
    });
    await show('multi-A');
    expect(get(currentSlideId)).toBe('multi-A');
    expect(screen.image).toBeNull();

    vi.stubGlobal('fetch', server);
    answer();
    await settle();
    expect(screen.image).toContain('multi-A');
  });
});
