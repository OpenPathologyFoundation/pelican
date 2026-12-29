<script lang="ts">
  /**
   * Viewer Component - Main OpenSeadragon Viewer
   *
   * Based on Pathology Portal Platform Specification v2.1
   * Updated for Svelte 5 with runes
   */

  import { onMount, onDestroy, untrack } from 'svelte';
  import OpenSeadragon from 'openseadragon';
  import { TileSourceFactory, fetchDziDescriptor, isDziUrl } from '../tile-source';
  import { createTilePrefetcher, type TilePrefetchConfig } from '../tile-prefetcher';
  import { createTileFailureTracker, type TileFailureConfig } from '../tile-failure-tracker';
  import { get } from 'svelte/store';
  import { keepAnnotationsWithTheirSlide } from '../stores/per-slide';
  import {
    viewerConfig,
    slideMetadata,
    currentSlideId,
    currentFrameIndex,
    viewportState,
    viewerReady,
    isLoading,
    viewerError,
    osdViewer,
    viewerSize,
    tileFailureState,
    authToken,
    authExpired,
    orchestratorState,
  } from '../stores';
  import { regionTouchesSlide, type SlideRegion } from '../region-link';
  import ErrorOverlay from './ErrorOverlay.svelte';
  import type {
    ViewerConfig,
    ViewportState,
    SlideMetadata,
  } from '../types';

  /** Props */
  interface Props {
    slideId?: string | null;
    config?: Partial<ViewerConfig>;
    /** Where to look when the first slide opens; later slides open at the home view (SRS SYS-LNK-001) */
    initialRegion?: SlideRegion | null;
    /** Called when initialRegion lies outside the slide; the home view is shown */
    onregionoutside?: () => void;
    onready?: () => void;
    onopen?: (data: { metadata: SlideMetadata }) => void;
    onopenfailed?: (data: { error: string }) => void;
    onclose?: () => void;
    onviewportchange?: (data: { viewport: ViewportState }) => void;
    onzoom?: (data: { zoom: number }) => void;
    onpan?: (data: { center: { x: number; y: number } }) => void;
    onrotate?: (data: { rotation: number }) => void;
    oncanvasclick?: (data: { point: { x: number; y: number } }) => void;
    oncanvasdoubleclick?: (data: { point: { x: number; y: number } }) => void;
  }

  let {
    slideId = null,
    config = {},
    initialRegion = null,
    onregionoutside,
    onready,
    onopen,
    onopenfailed,
    onclose,
    onviewportchange,
    onzoom,
    onpan,
    onrotate,
    oncanvasclick,
    oncanvasdoubleclick,
  }: Props = $props();

  /** Internal state */
  let containerEl: HTMLDivElement | undefined = $state();
  let viewer: OpenSeadragon.Viewer | null = $state(null);
  let stopKeepingAnnotations: (() => void) | null = null;
  let tileSourceFactory: TileSourceFactory | null = $state(null);
  let resizeObserver: ResizeObserver | null = null;
  let tilePrefetcher: ReturnType<typeof createTilePrefetcher> | null = null;
  let tileFailureTracker: ReturnType<typeof createTileFailureTracker> | null = null;

  /** Update viewport state from OSD */
  function updateViewportState(): void {
    if (!viewer || !viewer.viewport) return;

    const vp = viewer.viewport;
    const center = vp.getCenter(true);
    const bounds = vp.getBounds(true);

    const state: ViewportState = {
      center: { x: center.x, y: center.y },
      zoom: vp.getZoom(true),
      rotation: vp.getRotation(),
      bounds: {
        x: bounds.x,
        y: bounds.y,
        width: bounds.width,
        height: bounds.height,
      },
    };

    viewportState.set(state);
    onviewportchange?.({ viewport: state });
  }

  let regionDone = false;

  /** Show the region the viewer was opened for, once */
  function showInitialRegion(): void {
    if (regionDone || !viewer) return;
    regionDone = true;
    const image = viewer.world.getItemAt(0);
    if (!initialRegion || !image) return;
    const size = image.getContentSize();
    if (!regionTouchesSlide(initialRegion, { width: size.x, height: size.y })) {
      onregionoutside?.();
      return;
    }
    const { x, y, width, height } = initialRegion;
    viewer.viewport.fitBounds(image.imageToViewportRectangle(x, y, width, height), true);
  }

  /** Initialize OpenSeadragon viewer */
  function initViewer(): void {
    if (!containerEl) return;

    const currentConfig = { ...$viewerConfig, ...config };

    // Build initial ajax headers if we have an auth token (SRS SYS-INT-002)
    const currentToken = get(authToken);
    const initialAjaxHeaders: Record<string, string> = {};
    if (currentToken) {
      initialAjaxHeaders['Authorization'] = `Bearer ${currentToken}`;
    }

    viewer = OpenSeadragon({
      element: containerEl,
      prefixUrl: 'https://cdn.jsdelivr.net/npm/openseadragon@5.0/build/openseadragon/images/',

      // Authentication: Use XHR for tile requests so we can attach Bearer token
      loadTilesWithAjax: true,
      ajaxHeaders: initialAjaxHeaders,

      // Navigator
      showNavigator: currentConfig.showNavigator,
      navigatorPosition: currentConfig.navigatorPosition,

      // Controls
      showNavigationControl: currentConfig.showNavigationControl,
      showZoomControl: currentConfig.showZoomControl,
      showHomeControl: currentConfig.showHomeControl,
      showFullPageControl: currentConfig.showFullPageControl,
      showRotationControl: currentConfig.showRotationControl,

      // Behavior
      // Limits relative to the slide, so that they mean the same on every
      // slide: how far out past the whole slide, and how far in past one
      // pixel of the scan per pixel of the screen.
      minZoomImageRatio: currentConfig.minZoomImageRatio,
      maxZoomPixelRatio: currentConfig.maxZoomPixelRatio,
      // Absolute limits, only when a host sets them: they replace the two above.
      ...(currentConfig.minZoomLevel !== undefined && { minZoomLevel: currentConfig.minZoomLevel }),
      ...(currentConfig.maxZoomLevel !== undefined && { maxZoomLevel: currentConfig.maxZoomLevel }),
      defaultZoomLevel: currentConfig.defaultZoomLevel,
      visibilityRatio: currentConfig.visibilityRatio,
      constrainDuringPan: currentConfig.constrainDuringPan,

      // Animation
      animationTime: currentConfig.animationTime,
      springStiffness: currentConfig.springStiffness,

      // Tile retry — automatically retry failed tiles instead of permanently
      // marking them as non-existent (fixes blurry-stays-forever on transient 502s)
      tileRetryMax: 2,
      tileRetryDelay: 2500,

      // Appearance
      debugMode: currentConfig.debugMode,
      crossOriginPolicy: currentConfig.crossOriginPolicy,

      // Gesture settings
      gestureSettingsMouse: {
        clickToZoom: false,
        dblClickToZoom: true,
        pinchToZoom: true,
      },
      gestureSettingsTouch: {
        clickToZoom: false,
        dblClickToZoom: true,
        pinchToZoom: true,
      },
      // Cast: tileRetryMax/tileRetryDelay are OSD v5 options that
      // OpenSeadragon's type definitions don't declare.
    } as OpenSeadragon.Options);

    // Create tile source factory and sync auth token
    tileSourceFactory = new TileSourceFactory(currentConfig);
    tileSourceFactory.setFrameGetter(() => get(currentFrameIndex));
    if (currentToken) {
      tileSourceFactory.setAccessToken(currentToken);
    }

    // The viewer's own shortcuts zoom on + and -. OpenSeadragon does too when
    // its canvas has the focus, and one key press then zoomed twice.
    viewer.addHandler('canvas-key', (event: OpenSeadragon.CanvasKeyEvent) => {
      const key = (event.originalEvent as KeyboardEvent).key;
      if (key === '+' || key === '=' || key === '-' || key === '_') {
        event.preventDefaultAction = true;
      }
    });

    // Set up event handlers
    viewer.addHandler('open', () => {
      viewerReady.set(true);
      isLoading.set(false);
      showInitialRegion();
      updateViewportState();

      const metadata = $slideMetadata;
      if (metadata) {
        onopen?.({ metadata });
      }
    });

    viewer.addHandler('open-failed', (event: OpenSeadragon.OpenFailedEvent) => {
      const errorMsg = event.message || 'Failed to open slide';
      viewerError.set(errorMsg);
      isLoading.set(false);
      onopenfailed?.({ error: errorMsg });
    });

    viewer.addHandler('close', () => {
      viewerReady.set(false);
      onclose?.();
    });

    viewer.addHandler('animation-finish', () => {
      updateViewportState();
    });

    viewer.addHandler('zoom', (event: OpenSeadragon.ZoomEvent) => {
      updateViewportState();
      onzoom?.({ zoom: event.zoom });
    });

    viewer.addHandler('pan', () => {
      updateViewportState();
      const center = viewer!.viewport.getCenter(true);
      onpan?.({ center: { x: center.x, y: center.y } });
    });

    viewer.addHandler('rotate', (event: OpenSeadragon.RotateEvent) => {
      updateViewportState();
      onrotate?.({ rotation: event.degrees });
    });

    viewer.addHandler('canvas-click', (event: OpenSeadragon.CanvasClickEvent) => {
      if (event.quick) {
        const webPoint = event.position;
        const viewportPoint = viewer!.viewport.pointFromPixel(webPoint);
        oncanvasclick?.({
          point: { x: viewportPoint.x, y: viewportPoint.y },
        });
      }
    });

    viewer.addHandler('canvas-double-click', (event: OpenSeadragon.CanvasDoubleClickEvent) => {
      const webPoint = event.position;
      const viewportPoint = viewer!.viewport.pointFromPixel(webPoint);
      oncanvasdoubleclick?.({
        point: { x: viewportPoint.x, y: viewportPoint.y },
      });
    });

    // Initialize tile failure tracker (SYS-ERR-001)
    tileFailureTracker = createTileFailureTracker({
      failureThreshold: 0.5, // 50% failure rate triggers error
      timeWindowMs: 30000,   // 30 second window
      minRequestsForEvaluation: 10,
      onThresholdExceeded: (state) => {
        tileFailureState.set({
          thresholdExceeded: true,
          failureRate: state.failureRate,
          lastError: state.lastError,
        });
      },
      onThresholdRecovered: () => {
        tileFailureState.set({
          thresholdExceeded: false,
          failureRate: 0,
        });
      },
    });

    // Wire tile events to failure tracker
    viewer.addHandler('tile-loaded', (event: OpenSeadragon.TileEvent) => {
      if (event.tile && tileFailureTracker) {
        tileFailureTracker.recordRequest(
          event.tile.level,
          event.tile.x,
          event.tile.y,
          true
        );
      }
    });

    viewer.addHandler('tile-load-failed', (event: OpenSeadragon.TileEvent) => {
      if (event.tile && tileFailureTracker) {
        tileFailureTracker.recordRequest(
          event.tile.level,
          event.tile.x,
          event.tile.y,
          false,
          'Tile load failed'
        );
      }
    });

    // Initialize tile prefetcher (SYS-VWR-005)
    tilePrefetcher = createTilePrefetcher(viewer, {
      enabled: true,
      prefetchRadius: 1,
      prefetchAdjacentLevels: true,
      settleTime: 300,
      maxConcurrentRequests: 4,
    });

    // Publish viewer instance to store
    osdViewer.set(viewer);

    onready?.();
  }

  /** Counts requests to open a slide or frame; a result that arrives for an older one is dropped */
  let openRequest = 0;

  /**
   * Hand a tile source to OpenSeadragon (SRS SYS-INT-002).
   *
   * A DeepZoom descriptor is fetched here, with the token, and not by
   * OpenSeadragon: see fetchDziDescriptor. Returns false when a newer request
   * has replaced this one.
   */
  async function openTileSource(
    tileSource: OpenSeadragon.TileSource | string,
    request: number
  ): Promise<boolean> {
    let source: OpenSeadragon.TileSource | string = tileSource;
    if (isDziUrl(tileSource)) {
      const descriptor = await fetchDziDescriptor(tileSource, get(authToken));
      // Cast: OpenSeadragon's type definitions declare only the positional constructor.
      source = new (OpenSeadragon as any).DziTileSource(descriptor) as OpenSeadragon.TileSource;
    }
    if (!viewer || request !== openRequest) return false;
    // As a specifier ({ tileSource }): the form OpenSeadragon's types declare for open().
    viewer.open({ tileSource: source });
    return true;
  }

  /** Open a slide */
  async function openSlide(id: string): Promise<void> {
    if (!viewer || !tileSourceFactory) return;

    isLoading.set(true);
    viewerError.set(null);
    // The old image must not stay under the new slide's name: OpenSeadragon drops
    // it only on open(), which a slide that cannot be fetched never reaches (issue #44).
    // Untracked: this runs in an effect, and onclose is the host's code.
    const osd = viewer;
    untrack(() => osd.close());
    // Before the new ID is set: with the old slide's metadata still in place, the
    // frame effect would open frame 0 of the new slide, which cancels this
    // request before the new metadata is stored (issue #38).
    slideMetadata.set(null);
    lastOpenedFrame = 0;
    currentSlideId.set(id);
    currentFrameIndex.set(0);

    const request = ++openRequest;
    try {
      const { tileSource, metadata } = await tileSourceFactory.createTileSource(id);
      if (request !== openRequest) return; // a newer slide or frame was asked for
      slideMetadata.set(metadata);
      lastOpenedFrame = 0; // prevent effect from re-opening frame 0

      await openTileSource(tileSource, request);
    } catch (error) {
      if (request !== openRequest) return;
      const errorMsg = error instanceof Error ? error.message : 'Failed to open slide';
      viewerError.set(errorMsg);
      isLoading.set(false);
      onopenfailed?.({ error: errorMsg });
    }
  }

  /** Close the current slide */
  function closeSlide(): void {
    if (!viewer) return;

    viewer.close();
    slideMetadata.set(null);
    currentSlideId.set(null);
    tileFailureTracker?.reset();
    tilePrefetcher?.clearCache();
    tileFailureState.set({ thresholdExceeded: false, failureRate: 0 });
  }

  /** Navigate to a specific point */
  export function panTo(x: number, y: number, immediately = false): void {
    if (!viewer) return;
    viewer.viewport.panTo(new OpenSeadragon.Point(x, y), immediately);
  }

  /** Zoom to a specific level */
  export function zoomTo(zoom: number, immediately = false): void {
    if (!viewer) return;
    viewer.viewport.zoomTo(zoom, undefined, immediately);
  }

  /** Set rotation */
  export function setRotation(degrees: number, immediately = false): void {
    if (!viewer) return;
    // OpenSeadragon's types declare Viewport.setRotation as 1-arg; it accepts (degrees, immediately).
    (viewer.viewport.setRotation as (degrees: number, immediately?: boolean) => void)(degrees, immediately);
  }

  /** Go to home position */
  export function goHome(immediately = false): void {
    if (!viewer) return;
    viewer.viewport.goHome(immediately);
  }

  /** Fit bounds */
  export function fitBounds(
    x: number,
    y: number,
    width: number,
    height: number,
    immediately = false
  ): void {
    if (!viewer) return;
    const rect = new OpenSeadragon.Rect(x, y, width, height);
    viewer.viewport.fitBounds(rect, immediately);
  }

  /** Get the OpenSeadragon viewer instance */
  export function getViewer(): OpenSeadragon.Viewer | null {
    return viewer;
  }

  /** Lifecycle */
  onMount(() => {
    stopKeepingAnnotations = keepAnnotationsWithTheirSlide();
    initViewer();
    document.addEventListener('keydown', handleFrameKeydown);

    // Track container size for overlays
    if (containerEl) {
      resizeObserver = new ResizeObserver((entries) => {
        for (const entry of entries) {
          viewerSize.set({
            width: entry.contentRect.width,
            height: entry.contentRect.height,
          });
        }
      });
      resizeObserver.observe(containerEl);

      // Initial size
      viewerSize.set({
        width: containerEl.clientWidth,
        height: containerEl.clientHeight,
      });
    }
  });

  onDestroy(() => {
    stopKeepingAnnotations?.();
    document.removeEventListener('keydown', handleFrameKeydown);
    resizeObserver?.disconnect();
    tilePrefetcher?.destroy();
    tilePrefetcher = null;
    tileFailureTracker?.reset();
    tileFailureTracker = null;
    if (viewer) {
      osdViewer.set(null);
      viewer.destroy();
      viewer = null;
    }
  });

  /** Effect: Open slide when slideId changes */
  $effect(() => {
    if (slideId && viewer) {
      openSlide(slideId);
    }
  });

  /** Effect: Update config */
  $effect(() => {
    if (config) {
      viewerConfig.update((c) => ({ ...c, ...config }));
    }
  });

  /** Effect: Update OSD ajax headers when auth token changes (SRS SYS-INT-002) */
  $effect(() => {
    const token = $authToken;
    if (viewer) {
      // setAjaxHeaders, not an assignment to viewer.ajaxHeaders: an open slide
      // keeps its own copy of the headers, so after an assignment its tiles
      // went on being requested with the old token. setAjaxHeaders also
      // updates the open slide, its queued tiles and the navigator.
      (viewer as any).setAjaxHeaders(token ? { Authorization: `Bearer ${token}` } : {});
      if (token) {
        // Clear auth expired state since we have a fresh token
        authExpired.set(false);
      }
    }
    // Also update the tile source factory for metadata fetches
    if (tileSourceFactory) {
      tileSourceFactory.setAccessToken(token);
    }
  });

  /** Effect: Re-open DZI with new frame when frame index changes, preserving viewport */
  let lastOpenedFrame = -1;
  $effect(() => {
    const frame = $currentFrameIndex;
    const metadata = $slideMetadata;
    const id = $currentSlideId;
    // Only act on multi-frame images after the viewer is ready
    if (!viewer || !tileSourceFactory || !metadata || !id || (metadata.frameCount ?? 1) <= 1) return;
    // Skip if this frame was already opened (e.g. initial load opens frame 0)
    if (frame === lastOpenedFrame) return;
    lastOpenedFrame = frame;

    // Save current viewport state before re-opening
    const savedBounds = viewer.viewport.getBounds(true);
    const savedRotation = viewer.viewport.getRotation();

    // Re-open the tile source with the new frame parameter
    const { tileSource } = tileSourceFactory.createTileSourceSync(id, frame);

    // Restore viewport after the new frame loads
    const restoreHandler = () => {
      viewer!.viewport.fitBounds(savedBounds, true);
      viewer!.viewport.setRotation(savedRotation);
      viewer!.removeHandler('open', restoreHandler);
    };
    viewer.addHandler('open', restoreHandler);

    const request = ++openRequest;
    openTileSource(tileSource, request).then(
      (opened) => {
        if (!opened) viewer?.removeHandler('open', restoreHandler);
      },
      (error) => {
        viewer?.removeHandler('open', restoreHandler);
        if (request !== openRequest) return;
        const errorMsg = error instanceof Error ? error.message : 'Failed to open frame';
        viewerError.set(errorMsg);
        onopenfailed?.({ error: errorMsg });
      }
    );
  });

  /** Keyboard handler for frame navigation */
  function handleFrameKeydown(e: KeyboardEvent): void {
    const metadata = $slideMetadata;
    if (!metadata || (metadata.frameCount ?? 1) <= 1) return;
    // Ignore when typing in inputs
    if ((e.target as HTMLElement)?.tagName === 'INPUT' ||
        (e.target as HTMLElement)?.tagName === 'TEXTAREA') return;
    const frame = get(currentFrameIndex);
    if (e.key === '[' && frame > 0) {
      e.preventDefault();
      currentFrameIndex.set(frame - 1);
    } else if (e.key === ']' && frame < (metadata.frameCount ?? 1) - 1) {
      e.preventDefault();
      currentFrameIndex.set(frame + 1);
    }
  }


</script>

<div class="viewer-container" bind:this={containerEl}>
  {#if $isLoading}
    <div class="viewer-loading">
      <div class="spinner"></div>
      <span>Loading slide...</span>
    </div>
  {/if}

  {#if $viewerError}
    <div class="viewer-error">
      <span class="error-icon">⚠</span>
      <span>{$viewerError}</span>
    </div>
  {/if}

  <!-- Lifecycle & error overlays (priority order) -->
  {#if $orchestratorState === 'ended'}
    <ErrorOverlay type="auth-expired" message="Session ended by workstation" />
  {:else if $orchestratorState === 'lost'}
    <div class="reconnecting-banner lost" role="alert">
      Not connected to Starling. It may be showing another case.
      {#if $authExpired}Access has expired: parts not yet loaded stay blank.{/if}
    </div>
  {:else if $orchestratorState === 'disconnected'}
    <div class="reconnecting-banner">
      <span class="reconnecting-dot"></span>
      Reconnecting to workstation...
    </div>
  {:else if $authExpired}
    <ErrorOverlay type="auth-expired" />
  {:else if $tileFailureState.thresholdExceeded}
    <ErrorOverlay type="tile-failure" onretry={() => {
      // Reset failure tracker and clear error state
      tileFailureTracker?.reset();
      tileFailureState.set({ thresholdExceeded: false, failureRate: 0 });
      // Force OSD to re-request tiles
      if (viewer) {
        const tiledImage = viewer.world.getItemAt(0);
        if (tiledImage) {
          (tiledImage as any).reset();
        }
      }
    }} />
  {/if}
</div>

<style>
  .viewer-container {
    width: 100%;
    height: 100%;
    position: relative;
    background-color: var(--viewer-bg, #000);
  }

  .viewer-loading {
    position: absolute;
    top: 50%;
    left: 50%;
    transform: translate(-50%, -50%);
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 1rem;
    color: #fff;
    z-index: 100;
  }

  .spinner {
    width: 40px;
    height: 40px;
    border: 3px solid rgba(255, 255, 255, 0.3);
    border-top-color: #fff;
    border-radius: 50%;
    animation: spin 1s linear infinite;
  }

  @keyframes spin {
    to {
      transform: rotate(360deg);
    }
  }

  .viewer-error {
    position: absolute;
    top: 50%;
    left: 50%;
    transform: translate(-50%, -50%);
    display: flex;
    align-items: center;
    gap: 0.5rem;
    padding: 1rem 2rem;
    background-color: rgba(220, 53, 69, 0.9);
    color: #fff;
    border-radius: 4px;
    z-index: 100;
  }

  .error-icon {
    font-size: 1.5rem;
  }

  /* Reconnecting banner (orchestrator temporarily disconnected) */
  .reconnecting-banner {
    position: absolute;
    top: 0;
    left: 0;
    right: 0;
    z-index: 200;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 8px;
    padding: 8px 16px;
    background: rgba(234, 179, 8, 0.15);
    border-bottom: 1px solid rgba(234, 179, 8, 0.3);
    color: #eab308;
    font-size: 0.85rem;
    font-weight: 500;
    backdrop-filter: blur(4px);
  }

  .reconnecting-banner.lost {
    background: rgba(127, 29, 29, 0.9);
    border-bottom-color: #ef4444;
    color: #fff;
  }

  .reconnecting-dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: #eab308;
    animation: pulse-dot 1.5s ease-in-out infinite;
  }

  @keyframes pulse-dot {
    0%, 100% { opacity: 1; }
    50% { opacity: 0.3; }
  }

  /* OpenSeadragon navigator styling */
  :global(.navigator) {
    border: 2px solid rgba(255, 255, 255, 0.5) !important;
    background-color: rgba(0, 0, 0, 0.7) !important;
  }

  :global(.displayregion) {
    border: 2px solid #007bff !important;
  }
</style>
