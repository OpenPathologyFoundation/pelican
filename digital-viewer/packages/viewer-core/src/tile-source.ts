/**
 * Viewer Core - Tile Source Factory
 *
 * Creates OpenSeadragon tile sources for different backends
 */

import type OpenSeadragon from 'openseadragon';
import type { FrameInfo, FrameIndexRange, SlideMetadata, TileSourceConfig, ViewerConfig } from './types';

/** Fetch slide metadata from large_image server */
export async function fetchSlideMetadata(
  tileServerUrl: string,
  slideId: string,
  accessToken?: string | null
): Promise<SlideMetadata> {
  // URL-encode the slideId to handle paths with slashes
  const headers: HeadersInit = {};
  if (accessToken) {
    headers['Authorization'] = `Bearer ${accessToken}`;
  }
  const response = await fetch(`${tileServerUrl}/metadata/${encodeURIComponent(slideId)}`, { headers });
  if (!response.ok) {
    throw new Error(`Failed to fetch metadata: ${response.statusText}`);
  }

  const data = await response.json();

  // Determine MPP and calibration state from metadata
  // mm_x from server is in millimeters, convert to microns (μm)
  const mpp = data.mm_x ? data.mm_x * 1000 : undefined;

  // Determine calibration state based on available data
  // If mm_x is present from the scanner, it's factory calibrated
  // SVS files store MPP in TIFF tags from the scanner
  let calibrationState: 'site_calibrated' | 'factory' | 'unvalidated' | 'unknown' = 'unknown';
  let mppSource: 'scanner' | 'manual' | undefined;

  if (mpp !== undefined) {
    // MPP present - from scanner metadata
    calibrationState = 'factory';
    mppSource = 'scanner';
  }

  // Extract multi-frame info (e.g. Z-stack OME-TIFF)
  const serverFrames: Array<Record<string, unknown>> | undefined = data.frames;
  const frameCount = serverFrames?.length ?? 1;

  let frames: FrameInfo[] | undefined;
  let frameIndexRange: FrameIndexRange | undefined;
  let channels: string[] | undefined;

  if (frameCount > 1 && serverFrames) {
    frames = serverFrames.map((f) => ({
      index: f.Frame as number,
      indexC: f.IndexC as number | undefined,
      indexZ: f.IndexZ as number | undefined,
      indexT: f.IndexT as number | undefined,
      channel: f.Channel as string | undefined,
    }));
    frameIndexRange = data.IndexRange as FrameIndexRange | undefined;
    channels = data.channels as string[] | undefined;
  }

  return {
    slideId,
    width: data.sizeX,
    height: data.sizeY,
    tileWidth: data.tileWidth,
    tileHeight: data.tileHeight,
    levels: data.levels,
    magnification: data.magnification,
    mpp,
    mppSource,
    calibrationState,
    format: data.format,
    vendor: data.vendor,
    frameCount,
    frames,
    frameIndexRange,
    channels,
    properties: data,
  };
}

/** Create tile source for large_image server */
export function createLargeImageTileSource(
  config: ViewerConfig,
  slideId: string,
  metadata: SlideMetadata,
  getFrame?: () => number
): OpenSeadragon.TileSource {
  return {
    width: metadata.width,
    height: metadata.height,
    tileSize: metadata.tileWidth,
    tileOverlap: 0,
    minLevel: 0,
    maxLevel: metadata.levels - 1,

    getTileUrl(level: number, x: number, y: number): string {
      // The /tiles/ endpoint uses the same convention as OSD: z=0 is lowest resolution
      const frame = getFrame?.() ?? 0;
      const frameParam = frame > 0 ? `?frame=${frame}` : '';
      return `${config.tileServerUrl}/tiles/${slideId}/${level}/${x}/${y}.png${frameParam}`;
    },
  } as unknown as OpenSeadragon.TileSource;
}

/** Create tile source from DZI XML */
export function createDZITileSource(
  config: ViewerConfig,
  slideId: string,
  frame?: number
): string {
  // URL-encode the slideId to handle paths with slashes (e.g., S26-0001/S26-0001_A1_S1.svs)
  const frameParam = frame && frame > 0 ? `?frame=${frame}` : '';
  return `${config.tileServerUrl}/deepzoom/${encodeURIComponent(slideId)}.dzi${frameParam}`;
}

/** What a DeepZoom descriptor (.dzi) says, as the options OpenSeadragon.DziTileSource takes. */
export interface DziDescriptor {
  width: number;
  height: number;
  tileSize: number;
  tileOverlap: number;
  /** Address of the folder of tiles, ending in a slash */
  tilesUrl: string;
  /** Extension of the tile files, e.g. "jpeg" */
  fileFormat: string;
  /** Query string of the descriptor's address ("?frame=2" or ""), added to every tile address */
  queryParams: string;
}

/** Whether a tile source is the address of a DeepZoom descriptor */
export function isDziUrl(tileSource: unknown): tileSource is string {
  return typeof tileSource === 'string' && /\.dzi(\?.*)?$/.test(tileSource);
}

/**
 * Fetch a DeepZoom descriptor and read it (SRS SYS-INT-002).
 *
 * OpenSeadragon fetches the descriptor itself when it is given the address,
 * but version 5 sends that request without the viewer's ajaxHeaders. A tile
 * server with sign-in on then answers 401 and no slide opens. The viewer
 * fetches the descriptor here, with the token, and gives OpenSeadragon the
 * result: new OpenSeadragon.DziTileSource(descriptor).
 *
 * The tile addresses are the ones OpenSeadragon derives from a descriptor
 * address: "x.dzi?query" has its tiles at "x_files/{level}/{col}_{row}.{format}?query".
 */
export async function fetchDziDescriptor(
  url: string,
  accessToken?: string | null
): Promise<DziDescriptor> {
  const headers: HeadersInit = {};
  if (accessToken) {
    headers['Authorization'] = `Bearer ${accessToken}`;
  }
  const response = await fetch(url, { headers });
  if (!response.ok) {
    throw new Error(`Failed to load slide descriptor: HTTP ${response.status}`);
  }

  const doc = new DOMParser().parseFromString(await response.text(), 'application/xml');
  const image = doc.documentElement;
  const size = image?.getElementsByTagName('Size')[0];
  const width = Number(size?.getAttribute('Width'));
  const height = Number(size?.getAttribute('Height'));
  const tileSize = Number(image?.getAttribute('TileSize'));
  if (image?.localName !== 'Image' || !(width > 0) || !(height > 0) || !(tileSize > 0)) {
    throw new Error('Failed to load slide descriptor: not a DeepZoom image');
  }

  const queryStart = url.indexOf('?');
  const address = queryStart === -1 ? url : url.slice(0, queryStart);
  return {
    width,
    height,
    tileSize,
    tileOverlap: Number(image.getAttribute('Overlap')) || 0,
    tilesUrl: address.replace(/\.dzi$/, '_files/'),
    fileFormat: image.getAttribute('Format') || 'jpeg',
    queryParams: queryStart === -1 ? '' : url.slice(queryStart),
  };
}

/** Create XYZ tile source */
export function createXYZTileSource(
  config: ViewerConfig,
  slideId: string,
  metadata: SlideMetadata
): OpenSeadragon.TileSource {
  return {
    width: metadata.width,
    height: metadata.height,
    tileSize: metadata.tileWidth,
    tileOverlap: 0,
    minLevel: 0,
    maxLevel: metadata.levels - 1,

    getTileUrl(level: number, x: number, y: number): string {
      return `${config.tileServerUrl}/xyz/${slideId}/${level}/${x}/${y}.jpg`;
    },
  } as unknown as OpenSeadragon.TileSource;
}

/** Create IIIF tile source */
export function createIIIFTileSource(baseUrl: string): string {
  // Return the IIIF info.json URL
  return `${baseUrl}/info.json`;
}

/** Tile source factory */
export class TileSourceFactory {
  private config: ViewerConfig;
  private accessToken: string | null = null;
  private frameGetter: (() => number) | undefined;
  private metadataCache: Map<string, SlideMetadata> = new Map();

  constructor(config: ViewerConfig) {
    this.config = config;
  }

  /** Set the access token for authenticated requests (SRS SYS-INT-002) */
  setAccessToken(token: string | null): void {
    this.accessToken = token;
  }

  /** Get the current access token */
  getAccessToken(): string | null {
    return this.accessToken;
  }

  /** Set the frame getter for multi-frame tile URL construction */
  setFrameGetter(getter: () => number): void {
    this.frameGetter = getter;
  }

  /** Create tile source for a slide */
  async createTileSource(
    slideId: string,
    type: TileSourceConfig['type'] = 'dzi'
  ): Promise<{ tileSource: OpenSeadragon.TileSource | string; metadata: SlideMetadata }> {
    // Fetch metadata if not cached
    let metadata = this.metadataCache.get(slideId);
    if (!metadata) {
      metadata = await fetchSlideMetadata(this.config.tileServerUrl, slideId, this.accessToken);
      this.metadataCache.set(slideId, metadata);
    }

    const frame = this.frameGetter?.() ?? 0;

    let tileSource: OpenSeadragon.TileSource | string;

    switch (type) {
      case 'dzi':
        tileSource = createDZITileSource(this.config, slideId, frame);
        break;

      case 'xyz':
        tileSource = createXYZTileSource(this.config, slideId, metadata);
        break;

      case 'iiif':
        tileSource = createIIIFTileSource(
          `${this.config.tileServerUrl}/iiif/${slideId}`
        );
        break;

      case 'large-image':
      default:
        tileSource = createLargeImageTileSource(
          this.config, slideId, metadata, this.frameGetter
        );
        break;
    }

    return { tileSource, metadata };
  }

  /** Create DZI tile source synchronously using cached metadata (for frame switching) */
  createTileSourceSync(
    slideId: string,
    frame: number
  ): { tileSource: OpenSeadragon.TileSource | string } {
    const tileSource = createDZITileSource(this.config, slideId, frame);
    return { tileSource };
  }

  /** Get cached metadata */
  getMetadata(slideId: string): SlideMetadata | undefined {
    return this.metadataCache.get(slideId);
  }

  /** Clear metadata cache */
  clearCache(): void {
    this.metadataCache.clear();
  }

  /** Update configuration */
  updateConfig(config: Partial<ViewerConfig>): void {
    this.config = { ...this.config, ...config };
  }
}
