/** Links to a place on a slide (SRS SYS-LNK-001, SYS-LNK-002) */
import { describe, expect, it } from 'vitest';
import { parseRegion, regionTouchesSlide } from '../region-link';

describe('parseRegion', () => {
  it('reads four numbers', () => {
    expect(parseRegion('4352,42241,512,256')).toEqual({ x: 4352, y: 42241, width: 512, height: 256 });
    expect(parseRegion(' 1.5, -20 ,512,512')).toEqual({ x: 1.5, y: -20, width: 512, height: 512 });
  });

  it.each(['', '1,2,3', '1,2,3,4,5', '1,2,,4', 'a,2,3,4', '1,2,0,4', '1,2,3,-4', '1e3,2,3,4', 'NaN,1,1,1', '0x10,1,1,1'])(
    'refuses %j',
    (text) => expect(parseRegion(text)).toBeNull()
  );
});

describe('regionTouchesSlide', () => {
  const slide = { width: 1000, height: 500 };
  const at = (x: number, y: number) => regionTouchesSlide({ x, y, width: 100, height: 100 }, slide);

  it('accepts a region on the slide or across its edge', () => {
    expect([at(0, 0), at(-50, -50), at(950, 450)]).toEqual([true, true, true]);
  });

  it('refuses a region beside it', () => {
    expect([at(1000, 0), at(0, 500), at(-100, 0), at(0, -100)]).toEqual([false, false, false, false]);
  });
});
