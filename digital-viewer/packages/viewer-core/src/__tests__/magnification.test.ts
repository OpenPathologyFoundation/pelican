/**
 * Magnification: converting between OpenSeadragon's zoom and what a
 * pathologist calls 20x.
 */

import { describe, it, expect } from 'vitest';
import {
  canShowMagnification,
  formatMagnification,
  magnificationAt,
  viewportZoomFor,
  type ZoomSource,
} from '../magnification';

/**
 * A viewer `containerWidth` screen pixels wide showing an image `imageWidth`
 * pixels wide, the way OpenSeadragon relates the two: at viewport zoom 1 the
 * image is as wide as the viewer.
 */
function viewer(imageWidth: number, containerWidth: number, limits = { min: 0.8, max: 0 }, items = 1): ZoomSource {
  const perZoom = containerWidth / imageWidth; // image zoom at viewport zoom 1
  return {
    world: { getItemCount: () => items },
    viewport: {
      viewportToImageZoom: (zoom) => zoom * perZoom,
      imageToViewportZoom: (zoom) => zoom / perZoom,
      getMinZoom: () => limits.min,
      getMaxZoom: () => limits.max || 2 / perZoom, // two screen pixels per image pixel
    },
  };
}

// The slide the bug was seen on: 146607 px wide, scanned at 40x, in a 1120 px viewer.
const slide = viewer(146607, 1120);

describe('magnificationAt', () => {
  it('is far below the scan magnification when the whole slide is on screen', () => {
    // The whole slide fitting the screen used to be reported as 40x.
    expect(magnificationAt(slide, 40, 1)).toBeCloseTo(0.3056, 3);
  });

  it('is the scan magnification when one image pixel takes one screen pixel', () => {
    expect(magnificationAt(slide, 40, 146607 / 1120)).toBeCloseTo(40, 6);
  });

  it('is unknown without the slide magnification, a viewer, or an open image', () => {
    expect(magnificationAt(slide, null, 1)).toBeNull();
    expect(magnificationAt(slide, 0, 1)).toBeNull();
    expect(magnificationAt(null, 40, 1)).toBeNull();
    expect(magnificationAt(viewer(146607, 1120, undefined, 0), 40, 1)).toBeNull();
  });
});

describe('viewportZoomFor', () => {
  it('zooms in, not out, for 20x on a 40x slide', () => {
    // The 20x preset used to ask for viewport zoom 0.5: half the fitted size.
    expect(viewportZoomFor(slide, 40, 20)).toBeCloseTo(146607 / 1120 / 2, 6);
  });

  it('round-trips with magnificationAt', () => {
    for (const magnification of [1, 2, 5, 10, 20, 40]) {
      const zoom = viewportZoomFor(slide, 40, magnification)!;
      expect(magnificationAt(slide, 40, zoom)).toBeCloseTo(magnification, 6);
    }
  });

  it('depends on the slide: the same magnification is a different zoom on a 20x scan', () => {
    expect(viewportZoomFor(slide, 20, 20)).toBeCloseTo(146607 / 1120, 6);
  });

  it('is unknown without the slide magnification', () => {
    expect(viewportZoomFor(slide, undefined, 20)).toBeNull();
  });
});

describe('canShowMagnification', () => {
  it('accepts what lies between the whole slide and twice the scan resolution', () => {
    for (const magnification of [1, 2, 5, 10, 20, 40, 80]) {
      expect(canShowMagnification(slide, 40, magnification)).toBe(true);
    }
  });

  it('rejects further in than the viewer allows', () => {
    expect(canShowMagnification(slide, 40, 81)).toBe(false);
  });

  it('rejects smaller than the viewer allows', () => {
    // A small image: the whole of it on screen is already 16x.
    const small = viewer(2800, 1120);
    expect(magnificationAt(small, 40, 1)).toBeCloseTo(16, 6);
    expect(canShowMagnification(small, 40, 10)).toBe(false);
    expect(canShowMagnification(small, 40, 20)).toBe(true);
  });

  it('rejects everything when the slide magnification is not recorded', () => {
    expect(canShowMagnification(slide, null, 20)).toBe(false);
  });
});

describe('formatMagnification', () => {
  it('keeps a decimal below 10x and drops it from 10x', () => {
    expect(formatMagnification(0.3056)).toBe('0.3x');
    expect(formatMagnification(2.5)).toBe('2.5x');
    expect(formatMagnification(20.0004)).toBe('20x');
    expect(formatMagnification(40)).toBe('40x');
  });
});
