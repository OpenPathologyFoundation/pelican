<script lang="ts">
  /**
   * FocusMapLayer - a StrixQC focus map drawn over the slide
   * (SRS SYS-FMP-003 to SYS-FMP-007).
   *
   * Off until the user turns it on; the map is only asked for then. The
   * drawing sits in OpenSeadragon's own canvas element, below its navigator
   * and buttons, and is redrawn with every frame the slide is drawn in, so
   * that it stays on the tissue while the slide moves.
   */

  import { onDestroy } from 'svelte';
  import OpenSeadragon from 'openseadragon';
  import { currentFrameIndex, isLoading, osdViewer } from '../stores';
  import {
    cellAt,
    describeCell,
    focusColour,
    focusMapPixels,
    formatFocus,
    parseFocusMap,
    summarise,
    UNMEASURED_COLOUR,
    FOCUS_SCALE_MAX_UM,
    type FocusMap,
    type Rgb,
  } from '../focus-map';

  interface Props {
    /** The slide on screen */
    slideId: string;
    /** Gets the map file of a slide; rejects with a sentence for the user */
    load: (slideId: string) => Promise<unknown>;
  }

  let { slideId, load }: Props = $props();

  let on = $state(false);
  let opacity = $state(0.6);
  let map = $state.raw<FocusMap | null>(null);
  let problem = $state<string | null>(null);
  let underPointer = $state<string | null>(null);

  let summary = $derived(map ? summarise(map) : null);
  // Maps are measured on the first plane of a slide.
  let otherFrame = $derived($currentFrameIndex !== 0);
  let shown = $derived(on && map !== null && !otherFrame && !$isLoading ? map : null);

  /** Get the map of the slide on screen; an answer for an earlier slide is dropped. */
  $effect(() => {
    map = null;
    problem = null;
    if (!on) return;
    let current = true;
    load(slideId)
      .then(parseFocusMap)
      .then(
        (loaded) => {
          if (current) map = loaded;
        },
        (error) => {
          if (!current) return;
          const reason = error instanceof Error ? error.message : '';
          // "Not Found" and nothing else is a tile server from before focus maps.
          problem =
            reason === 'Not Found'
              ? 'This tile server does not serve focus maps. It may need an update.'
              : reason || 'The focus map could not be loaded';
        }
      );
    return () => {
      current = false;
    };
  });

  const canvas = document.createElement('canvas');
  canvas.className = 'focus-map-canvas';
  canvas.setAttribute('aria-hidden', 'true');
  canvas.style.cssText = 'position:absolute;top:0;left:0;width:100%;height:100%;pointer-events:none';

  /** The map as an image with one pixel per cell */
  function toBitmap(source: FocusMap): HTMLCanvasElement {
    const bitmap = document.createElement('canvas');
    bitmap.width = source.grid.cols;
    bitmap.height = source.grid.rows;
    bitmap
      .getContext('2d')!
      .putImageData(new ImageData(focusMapPixels(source), bitmap.width, bitmap.height), 0, 0);
    return bitmap;
  }

  /** The slide on screen, if it has the size the map was measured on */
  function matchingSlide(viewer: OpenSeadragon.Viewer, source: FocusMap): OpenSeadragon.TiledImage | null {
    const item = viewer.world.getItemAt(0);
    if (!item) return null;
    const size = item.getContentSize();
    return size.x === source.slide.width && size.y === source.slide.height ? item : null;
  }

  function draw(viewer: OpenSeadragon.Viewer, source: FocusMap, bitmap: HTMLCanvasElement): void {
    const ctx = canvas.getContext('2d')!;
    const ratio = window.devicePixelRatio || 1;
    const width = Math.round(viewer.canvas.clientWidth * ratio);
    const height = Math.round(viewer.canvas.clientHeight * ratio);
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, width, height);

    const item = matchingSlide(viewer, source);
    if (!item) return;

    // Three corners of the grid on screen give the whole transform, rotation included.
    const { origin_x: x, origin_y: y, step_px: step, rows, cols } = source.grid;
    const onScreen = (px: number, py: number): OpenSeadragon.Point =>
      viewer.viewport.pixelFromPoint(item.imageToViewportCoordinates(px, py, true), true);
    const corner = onScreen(x, y);
    const right = onScreen(x + cols * step, y);
    const below = onScreen(x, y + rows * step);
    ctx.setTransform(
      ((right.x - corner.x) / cols) * ratio,
      ((right.y - corner.y) / cols) * ratio,
      ((below.x - corner.x) / rows) * ratio,
      ((below.y - corner.y) / rows) * ratio,
      corner.x * ratio,
      corner.y * ratio
    );
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(bitmap, 0, 0);

    // A stroke across each lower bound, once a cell is large enough to carry one.
    const cellSize = Math.hypot(right.x - corner.x, right.y - corner.y) / cols;
    if (cellSize < 5) return;
    ctx.beginPath();
    source.cells.lower_bound.forEach((line, row) =>
      line.forEach((flag, col) => {
        if (!flag) return;
        ctx.moveTo(col + 0.15, row + 0.85);
        ctx.lineTo(col + 0.85, row + 0.15);
      })
    );
    ctx.lineWidth = 1.5 / cellSize;
    ctx.strokeStyle = '#fff';
    ctx.stroke();
  }

  $effect(() => {
    const viewer = $osdViewer as OpenSeadragon.Viewer | null;
    const source = shown;
    if (!viewer || !source) return;

    if (!matchingSlide(viewer, source)) {
      problem = 'The focus map was measured on an image of a different size, so it is not shown';
      return;
    }

    const bitmap = toBitmap(source);
    const redraw = (): void => draw(viewer, source, bitmap);
    const track = (event: PointerEvent): void => {
      const item = matchingSlide(viewer, source);
      if (!item) return;
      const box = viewer.canvas.getBoundingClientRect();
      const pixel = new OpenSeadragon.Point(event.clientX - box.left, event.clientY - box.top);
      const at = item.viewportToImageCoordinates(viewer.viewport.pointFromPixel(pixel, true), true);
      underPointer = describeCell(cellAt(source, at.x, at.y));
    };
    const leave = (): void => {
      underPointer = null;
    };

    viewer.canvas.appendChild(canvas);
    viewer.addHandler('update-viewport', redraw);
    viewer.canvas.addEventListener('pointermove', track);
    viewer.canvas.addEventListener('pointerleave', leave);
    redraw();

    return () => {
      viewer.removeHandler('update-viewport', redraw);
      viewer.canvas?.removeEventListener('pointermove', track);
      viewer.canvas?.removeEventListener('pointerleave', leave);
      canvas.remove();
      underPointer = null;
    };
  });

  $effect(() => {
    canvas.style.opacity = String(opacity);
  });

  onDestroy(() => canvas.remove());

  const css = (colour: Rgb): string => `rgb(${colour.join(',')})`;
  const legend = [0, 0.5, 1, 1.5, 2, 2.5, FOCUS_SCALE_MAX_UM];
</script>

<div class="focus-map">
  {#if on}
    <section class="focus-map__panel" aria-label="Focus map">
      <h3>Focus map</h3>
      {#if problem}
        <p role="status">{problem}</p>
      {:else if !map || !summary}
        <p role="status">Loading…</p>
      {:else if otherFrame}
        <p role="status">The map belongs to the first plane of this slide.</p>
      {:else}
        <p class="focus-map__readout">{underPointer ?? 'Point at the slide to read a value'}</p>

        <div class="focus-map__legend" aria-hidden="true">
          {#each legend as um (um)}
            <span><i style:background={css(focusColour(um))}></i>{um}{um === FOCUS_SCALE_MAX_UM ? '+' : ''}</span>
          {/each}
          <em>µm</em>
        </div>
        <div class="focus-map__key">
          <span><i style:background={css(UNMEASURED_COLOUR)}></i>tissue, not measured</span>
          <span><i class="focus-map__bound" style:background={css(focusColour(FOCUS_SCALE_MAX_UM))}></i>or more</span>
        </div>

        <label>
          Strength
          <input type="range" min="0" max="1" step="0.05" bind:value={opacity} />
        </label>

        <dl>
          <dt>1 µm or more</dt>
          <dd>
            {#if summary.measured === 0}
              nothing measured
            {:else}
              {((100 * summary.blurred) / summary.measured).toFixed(1)}% of measured tissue{summary.blurredMm2 === null
                ? ''
                : ` (${summary.blurredMm2.toFixed(1)} mm²)`}
            {/if}
          </dd>
          <dt>Measured</dt>
          <dd>{summary.measured} of {summary.tissue} tissue cells</dd>
          <dt>Typical tissue</dt>
          <dd>
            {map.baseline.um === null ? 'not known' : formatFocus(map.baseline.um, map.baseline.lower_bound)}
          </dd>
        </dl>

        {#if map.baseline.um !== null && map.baseline.gate !== 'in_focus'}
          <p class="focus-map__warning">
            Typical tissue of this slide is not in focus. Most cells then show that one value, so areas that are
            sharper or more blurred may not stand out.
          </p>
        {/if}
        {#if map.grid.window_px < map.grid.step_px}
          <p>Only the central {map.grid.window_px} px of each {map.grid.step_px} px cell were measured.</p>
        {/if}
        <p>
          An estimate, not validated on a scanner. Some tissue reads as blurred when it is sharp: judge by the image.
        </p>
      {/if}
    </section>
  {/if}

  <button
    type="button"
    class={['focus-map__toggle', { active: on }]}
    aria-pressed={on}
    title="Show or hide the focus map"
    onclick={() => (on = !on)}
  >
    Focus map
  </button>
</div>

<style>
  /* Beside the help button, below the bookmark and tools panels (z-index 140). */
  .focus-map {
    position: absolute;
    left: 72px;
    bottom: 20px;
    z-index: 110;
    pointer-events: none;
    color: #e5e7eb;
    font-size: 0.75rem;
  }

  .focus-map__toggle,
  .focus-map__panel {
    pointer-events: auto;
    background: rgba(31, 41, 55, 0.95);
    border: 1px solid #4b5563;
  }

  .focus-map__toggle {
    height: 40px;
    padding: 0 14px;
    border-radius: 20px;
    color: #d1d5db;
    font-weight: 600;
    cursor: pointer;
  }

  .focus-map__toggle:hover,
  .focus-map__toggle.active {
    border-color: #3b82f6;
    color: #93c5fd;
  }

  .focus-map__toggle:focus-visible {
    outline: 2px solid #60a5fa;
    outline-offset: 2px;
  }

  .focus-map__panel {
    width: 270px;
    margin-bottom: 8px;
    padding: 12px;
    border-radius: 6px;
    line-height: 1.4;
  }

  h3 {
    margin: 0 0 8px;
    font-size: 0.85rem;
  }

  p {
    margin: 8px 0 0;
    color: #cbd5e1;
  }

  .focus-map__readout {
    margin: 0 0 8px;
    color: #fff;
    font-size: 0.85rem;
  }

  .focus-map__warning {
    color: #fcd34d;
    font-weight: 600;
  }

  .focus-map__legend,
  .focus-map__key {
    display: flex;
    gap: 2px;
    margin-bottom: 8px;
  }

  .focus-map__legend span {
    flex: 1;
    text-align: center;
  }

  .focus-map__legend i {
    display: block;
    height: 12px;
  }

  .focus-map__legend em {
    align-self: flex-end;
    font-style: normal;
  }

  .focus-map__key {
    gap: 12px;
  }

  .focus-map__key i {
    display: inline-block;
    width: 12px;
    height: 12px;
    margin-right: 5px;
    vertical-align: -2px;
  }

  .focus-map__bound {
    background-image: linear-gradient(135deg, transparent 44%, #fff 44%, #fff 56%, transparent 56%) !important;
  }

  label {
    display: flex;
    align-items: center;
    gap: 8px;
  }

  input {
    flex: 1;
  }

  dl {
    display: grid;
    grid-template-columns: auto 1fr;
    gap: 2px 10px;
    margin: 8px 0 0;
  }

  dt {
    color: #9ca3af;
  }

  dd {
    margin: 0;
  }
</style>
