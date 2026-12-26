/**
 * A place on a slide, given in a link: ?slide=<ID>&box=x,y,width,height
 * (SRS SYS-LNK-001, SYS-LNK-002).
 *
 * The four numbers are pixels of the scan at full resolution (level 0),
 * counted from the slide's top-left corner.
 */

export interface SlideRegion {
  x: number;
  y: number;
  width: number;
  height: number;
}

const NUMBER = /^-?\d+(\.\d+)?$/;

/** Read "x,y,width,height". Null when it is anything else, or has no area. */
export function parseRegion(text: string): SlideRegion | null {
  const parts = text.split(',').map((part) => part.trim());
  if (parts.length !== 4 || !parts.every((part) => NUMBER.test(part))) return null;
  const [x, y, width, height] = parts.map(Number);
  return width > 0 && height > 0 ? { x, y, width, height } : null;
}

/** Whether any part of the region lies on a slide of this size. */
export function regionTouchesSlide(
  region: SlideRegion,
  slide: { width: number; height: number }
): boolean {
  return (
    region.x < slide.width &&
    region.y < slide.height &&
    region.x + region.width > 0 &&
    region.y + region.height > 0
  );
}
