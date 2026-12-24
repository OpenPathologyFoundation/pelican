/**
 * Tile Source Tests
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { TileSourceFactory, fetchSlideMetadata, fetchDziDescriptor, isDziUrl } from '../tile-source';
import type { ViewerConfig, SlideMetadata } from '../types';
import { DEFAULT_VIEWER_CONFIG } from '../types';

// Mock fetch
global.fetch = vi.fn();

describe('TileSourceFactory', () => {
  let factory: TileSourceFactory;
  const config: ViewerConfig = {
    ...DEFAULT_VIEWER_CONFIG,
    tileServerUrl: 'http://localhost:8000',
  };

  const mockMetadata: SlideMetadata = {
    slideId: 'test-slide',
    width: 50000,
    height: 40000,
    tileWidth: 256,
    tileHeight: 256,
    levels: 10,
    magnification: 40,
    mpp: 0.25,
    format: 'aperio',
    vendor: 'aperio',
  };

  beforeEach(() => {
    factory = new TileSourceFactory(config);
    vi.resetAllMocks();
  });

  describe('createTileSource', () => {
    it('should create large-image tile source', async () => {
      (global.fetch as any).mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          sizeX: 50000,
          sizeY: 40000,
          tileWidth: 256,
          tileHeight: 256,
          levels: 10,
          magnification: 40,
          mm_x: 0.00025,
        }),
      });

      const { tileSource, metadata } = await factory.createTileSource('test-slide', 'large-image');

      expect(metadata.width).toBe(50000);
      expect(metadata.height).toBe(40000);
      expect(tileSource).toBeDefined();
      expect(typeof (tileSource as any).getTileUrl).toBe('function');
    });

    it('should return DZI URL for dzi type', async () => {
      (global.fetch as any).mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          sizeX: 50000,
          sizeY: 40000,
          tileWidth: 256,
          tileHeight: 256,
          levels: 10,
        }),
      });

      const { tileSource } = await factory.createTileSource('test-slide', 'dzi');

      expect(typeof tileSource).toBe('string');
      expect(tileSource).toContain('.dzi');
    });

    it('should cache metadata', async () => {
      (global.fetch as any).mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          sizeX: 50000,
          sizeY: 40000,
          tileWidth: 256,
          tileHeight: 256,
          levels: 10,
        }),
      });

      await factory.createTileSource('test-slide');
      const cached = factory.getMetadata('test-slide');

      expect(cached).toBeDefined();
      expect(cached?.width).toBe(50000);
      expect(global.fetch).toHaveBeenCalledTimes(1);

      // Second call should use cache
      await factory.createTileSource('test-slide');
      expect(global.fetch).toHaveBeenCalledTimes(1);
    });

    it('should handle fetch errors', async () => {
      (global.fetch as any).mockResolvedValueOnce({
        ok: false,
        statusText: 'Not Found',
      });

      await expect(factory.createTileSource('missing-slide')).rejects.toThrow(
        'Failed to fetch metadata'
      );
    });
  });

  describe('clearCache', () => {
    it('should clear metadata cache', async () => {
      (global.fetch as any).mockResolvedValue({
        ok: true,
        json: async () => ({
          sizeX: 50000,
          sizeY: 40000,
          tileWidth: 256,
          tileHeight: 256,
          levels: 10,
        }),
      });

      await factory.createTileSource('test-slide');
      expect(factory.getMetadata('test-slide')).toBeDefined();

      factory.clearCache();
      expect(factory.getMetadata('test-slide')).toBeUndefined();
    });
  });

  describe('updateConfig', () => {
    it('should update configuration', () => {
      factory.updateConfig({ tileServerUrl: 'http://new-server:9000' });

      // Should not throw
      expect(true).toBe(true);
    });
  });
});

describe('fetchSlideMetadata', () => {
  beforeEach(() => {
    vi.resetAllMocks();
  });

  it('should fetch and transform metadata', async () => {
    (global.fetch as any).mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        sizeX: 50000,
        sizeY: 40000,
        tileWidth: 256,
        tileHeight: 256,
        levels: 10,
        magnification: 40,
        mm_x: 0.00025,
        format: 'aperio',
      }),
    });

    const metadata = await fetchSlideMetadata('http://localhost:8000', 'test');

    expect(metadata.slideId).toBe('test');
    expect(metadata.width).toBe(50000);
    expect(metadata.height).toBe(40000);
    expect(metadata.mpp).toBe(0.25); // mm_x * 1000
  });
});

describe('isDziUrl', () => {
  it('recognises the address of a DeepZoom descriptor, with or without a query', () => {
    expect(isDziUrl('/tiles/deepzoom/a.svs.dzi')).toBe(true);
    expect(isDziUrl('/tiles/deepzoom/a.ome.tif.dzi?frame=3')).toBe(true);
  });

  it('does not take other tile sources for one', () => {
    expect(isDziUrl('/tiles/iiif/a.svs/info.json')).toBe(false);
    expect(isDziUrl({ getTileUrl: () => '' })).toBe(false);
    expect(isDziUrl(undefined)).toBe(false);
  });
});

describe('fetchDziDescriptor (SRS SYS-INT-002)', () => {
  // The descriptor the tile server writes (routes/deepzoom.py).
  const dziXml = `<?xml version="1.0" encoding="UTF-8"?>
<Image xmlns="http://schemas.microsoft.com/deepzoom/2008"
       Format="jpeg"
       Overlap="0"
       TileSize="240">
    <Size Width="43791" Height="37350"/>
</Image>`;
  const url = 'http://localhost:8000/deepzoom/S26-0001%2FS26-0001_A1_S1.svs.dzi';

  beforeEach(() => {
    vi.resetAllMocks();
  });

  function respondWith(text: string, ok = true, status = 200): void {
    (global.fetch as any).mockResolvedValueOnce({ ok, status, text: async () => text });
  }

  it('sends the token with the request', async () => {
    respondWith(dziXml);
    await fetchDziDescriptor(url, 'the-token');

    const [requested, init] = (global.fetch as any).mock.calls[0];
    expect(requested).toBe(url);
    expect(init.headers.Authorization).toBe('Bearer the-token');
  });

  it('sends no Authorization header without a token', async () => {
    respondWith(dziXml);
    await fetchDziDescriptor(url, null);

    const [, init] = (global.fetch as any).mock.calls[0];
    expect(init.headers.Authorization).toBeUndefined();
  });

  it('reads the size, tile size, overlap and format', async () => {
    respondWith(dziXml);
    const descriptor = await fetchDziDescriptor(url);

    expect(descriptor).toEqual({
      width: 43791,
      height: 37350,
      tileSize: 240,
      tileOverlap: 0,
      tilesUrl: 'http://localhost:8000/deepzoom/S26-0001%2FS26-0001_A1_S1.svs_files/',
      fileFormat: 'jpeg',
      queryParams: '',
    });
  });

  it('carries the frame query over to the tiles', async () => {
    respondWith(dziXml);
    const descriptor = await fetchDziDescriptor('http://localhost:8000/deepzoom/z.ome.tif.dzi?frame=5');

    expect(descriptor.tilesUrl).toBe('http://localhost:8000/deepzoom/z.ome.tif_files/');
    expect(descriptor.queryParams).toBe('?frame=5');
  });

  it('gives OpenSeadragon the tile addresses it derives from a descriptor address', async () => {
    // OpenSeadragon looks for a canvas when it loads, and jsdom has none:
    // answer "no canvas" here, so jsdom does not report the call as not implemented.
    const noCanvas = vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);
    const { default: OpenSeadragon } = await import('openseadragon');
    noCanvas.mockRestore();
    respondWith(dziXml);
    const descriptor = await fetchDziDescriptor('http://localhost:8000/deepzoom/a.svs.dzi?frame=2');
    const source = new (OpenSeadragon as any).DziTileSource(descriptor);

    expect(source.getTileUrl(14, 10, 11)).toBe(
      'http://localhost:8000/deepzoom/a.svs_files/14/10_11.jpeg?frame=2'
    );
    // 43791 px wide: level 16 is full resolution, as for a descriptor OpenSeadragon fetched.
    expect(source.maxLevel).toBe(16);
    expect(source.getTileWidth(16)).toBe(240);
  });

  it('reports the status when the server refuses', async () => {
    respondWith('{"detail":"Not authenticated"}', false, 401);
    await expect(fetchDziDescriptor(url, 'expired')).rejects.toThrow('HTTP 401');
  });

  it('rejects an answer that is not a DeepZoom descriptor', async () => {
    respondWith('<html><body>Sign in</body></html>');
    await expect(fetchDziDescriptor(url)).rejects.toThrow('not a DeepZoom image');
  });
});
