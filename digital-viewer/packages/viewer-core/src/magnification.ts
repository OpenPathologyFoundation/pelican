/**
 * Magnification on screen.
 *
 * OpenSeadragon's zoom is a ratio to the viewer: at zoom 1 the image is as wide
 * as the viewer, whatever the image's size. A magnification is a ratio to the
 * scan: a slide scanned at 40x is seen at 40x when one pixel of it takes one
 * pixel of the screen, at 20x when it takes half of one. The two are converted
 * by the viewport, which knows both sizes.
 */

/** What these functions use of an OpenSeadragon viewer. */
export interface ZoomSource {
  world: { getItemCount(): number };
  viewport: {
    viewportToImageZoom(viewportZoom: number): number;
    imageToViewportZoom(imageZoom: number): number;
    getMinZoom(): number;
    getMaxZoom(): number;
  };
}

function ready(
  viewer: ZoomSource | null | undefined,
  nativeMagnification: number | null | undefined
): viewer is ZoomSource {
  return !!viewer?.viewport && viewer.world.getItemCount() > 0 && !!nativeMagnification && nativeMagnification > 0;
}

/** The magnification at a viewport zoom, or null when the slide does not record its own. */
export function magnificationAt(
  viewer: ZoomSource | null | undefined,
  nativeMagnification: number | null | undefined,
  viewportZoom: number
): number | null {
  if (!ready(viewer, nativeMagnification)) return null;
  return nativeMagnification! * viewer.viewport.viewportToImageZoom(viewportZoom);
}

/** The viewport zoom that shows the slide at a magnification, or null when it cannot be known. */
export function viewportZoomFor(
  viewer: ZoomSource | null | undefined,
  nativeMagnification: number | null | undefined,
  magnification: number
): number | null {
  if (!ready(viewer, nativeMagnification)) return null;
  return viewer.viewport.imageToViewportZoom(magnification / nativeMagnification!);
}

/** Whether the viewer can show the slide at a magnification: its zoom has a lower and an upper limit. */
export function canShowMagnification(
  viewer: ZoomSource | null | undefined,
  nativeMagnification: number | null | undefined,
  magnification: number
): boolean {
  const zoom = viewportZoomFor(viewer, nativeMagnification, magnification);
  if (zoom === null) return false;
  const slack = 1.001; // the limits are themselves the result of divisions
  return zoom >= viewer!.viewport.getMinZoom() / slack && zoom <= viewer!.viewport.getMaxZoom() * slack;
}

/** A magnification as the viewer writes it: 0.3x, 2.5x, 20x. */
export function formatMagnification(magnification: number): string {
  if (magnification < 10) return `${magnification.toFixed(1)}x`;
  return `${Math.round(magnification)}x`;
}
