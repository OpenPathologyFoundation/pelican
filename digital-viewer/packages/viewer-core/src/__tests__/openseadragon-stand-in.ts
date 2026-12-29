/**
 * For tests that mount a component: takes the place of OpenSeadragon and
 * records the address of each image it is told to open, and the one on screen.
 *
 *   vi.mock('openseadragon', () => import('./openseadragon-stand-in'));
 */

import { flushSync } from 'svelte';

/** Addresses of the images opened, in order */
export const opened: string[] = [];

/** Address of the image on screen, or null */
export const screen: { image: string | null } = { image: null };

/** What the tile server answers for a slide's descriptor */
export const DZI =
  '<?xml version="1.0"?><Image xmlns="http://schemas.microsoft.com/deepzoom/2008" Format="jpeg" Overlap="0" TileSize="256"><Size Width="1000" Height="1000"/></Image>';

/** Let requests finish and effects run */
export async function settle(): Promise<void> {
  for (let i = 0; i < 10; i++) {
    flushSync();
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
}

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
    screen.image = tileSource.url;
  }
  close() {
    screen.image = null;
  }
  destroy() {
    this.close();
  }
}

class DziTileSource {
  url: string;
  constructor(descriptor: { tilesUrl: string; queryParams?: string }) {
    this.url = descriptor.tilesUrl + (descriptor.queryParams ?? '');
  }
}

export default Object.assign(() => new Viewer(), { Viewer, DziTileSource, Point: class {}, Rect: class {} });
