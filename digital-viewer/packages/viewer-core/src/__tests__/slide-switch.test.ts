/**
 * Switching slides in the real Viewer component: the metadata (µm per pixel,
 * slide ID) must be that of the slide on screen (issue #38).
 * OpenSeadragon and the tile server are replaced by stand-ins.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';

const opened: string[] = [];

vi.mock('openseadragon', () => {
  class Viewer {
    viewport = {
      getBounds: () => ({}),
      getRotation: () => 0,
      getZoom: () => 1,
      getCenter: () => ({ x: 0, y: 0 }),
      fitBounds: () => {},
      setRotation: () => {},
    };
    world = { getItemAt: () => null, getItemCount: () => 0, addHandler: () => {}, removeHandler: () => {} };
    addHandler() {}
    removeHandler() {}
    setAjaxHeaders() {}
    open({ tileSource }: { tileSource: { url: string } }) {
      opened.push(tileSource.url);
    }
    close() {}
    destroy() {}
  }
  class DziTileSource {
    url: string;
    constructor(descriptor: { tilesUrl: string; queryParams?: string }) {
      this.url = descriptor.tilesUrl + (descriptor.queryParams ?? '');
    }
  }
  return { default: Object.assign((options: unknown) => new Viewer(), { Viewer, DziTileSource, Point: class {}, Rect: class {} }) };
});

import Host from './SlideSwitchHost.svelte';
import { currentFrameIndex, currentSlideId, resetViewerState, slideMetadata } from '../stores';

const frames = (n: number) => Array.from({ length: n }, (_, i) => ({ Frame: i, IndexT: i }));
const SLIDES: Record<string, { mm_x: number; frames: unknown[] | null }> = {
  'single-A': { mm_x: 0.0005, frames: null },
  'multi-A': { mm_x: 0.00025, frames: frames(5) },
  'multi-B': { mm_x: 0.001, frames: frames(4) },
};
const DZI =
  '<?xml version="1.0"?><Image xmlns="http://schemas.microsoft.com/deepzoom/2008" Format="jpeg" Overlap="0" TileSize="256"><Size Width="1000" Height="1000"/></Image>';

let host: { show: (id: string) => void };

/** Let requests finish and effects run */
async function settle(): Promise<void> {
  for (let i = 0; i < 10; i++) {
    flushSync();
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
}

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
});
