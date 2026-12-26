/** StrixQC focus maps (SRS SYS-FMP-003 to SYS-FMP-006) */
import { describe, expect, it } from 'vitest';
import {
  cellAt,
  describeCell,
  focusColour,
  focusMapPixels,
  parseFocusMap,
  summarise,
  UNMEASURED_COLOUR,
} from '../focus-map';

/** 2 rows of 3 cells: no tissue, 0 µm, 1.2 µm / margin, 3.4 µm or more, no tissue */
function doc(): any {
  return {
    format: 'strixqc-focusmap',
    version: 1,
    slide: { id: 'S1', width: 3500, height: 2300 },
    grid: { origin_x: 100, origin_y: 200, step_px: 1024, window_px: 512, rows: 2, cols: 3 },
    baseline: { um: 0.3, low_um: 0, high_um: 0.5, lower_bound: false, gate: 'in_focus' },
    summary: { cell_area_mm2: 0.5 },
    states: ['no_tissue', 'measured', 'tissue_margin'],
    cells: {
      state: [[0, 1, 1], [2, 1, 0]],
      focus_total_um: [[null, 0, 1.2], [null, 3.4, null]],
      lower_bound: [[null, 0, 0], [null, 1, null]],
    },
  };
}

const changed = (change: (d: any) => void): any => {
  const d = doc();
  change(d);
  return d;
};

describe('parseFocusMap', () => {
  it('reads a map', () => {
    const map = parseFocusMap(doc());
    expect(map.slide).toEqual({ id: 'S1', width: 3500, height: 2300 });
    expect(map.cellAreaMm2).toBe(0.5);
  });

  it.each<[string, unknown]>([
    ['nothing', null],
    ['another format', changed((d) => (d.format = 'other'))],
    ['a newer version', changed((d) => (d.version = 2))],
    ['no slide size', changed((d) => delete d.slide.width)],
    ['a missing row', changed((d) => d.cells.state.pop())],
    ['a short row', changed((d) => d.cells.focus_total_um[1].pop())],
    ['a grid step of zero', changed((d) => (d.grid.step_px = 0))],
    ['an unknown state', changed((d) => (d.cells.state[0][0] = 9))],
    ['a value in a cell that was not measured', changed((d) => (d.cells.focus_total_um[1][0] = 0))],
    ['a measured cell without a value', changed((d) => (d.cells.focus_total_um[0][1] = null))],
  ])('refuses %s', (_, bad) => {
    expect(() => parseFocusMap(bad)).toThrow(/focus map cannot be shown/);
  });
});

describe('what a cell is shown as', () => {
  const map = parseFocusMap(doc());
  const pixels = focusMapPixels(map);
  const pixel = (row: number, col: number) => [...pixels.slice((row * 3 + col) * 4, (row * 3 + col) * 4 + 4)];

  it('leaves cells without tissue clear', () => {
    expect(pixel(0, 0)[3]).toBe(0);
  });

  it('draws tissue without a value in grey, never in the colour of 0 µm', () => {
    expect(pixel(1, 0)).toEqual([...UNMEASURED_COLOUR, 255]);
    expect(pixel(1, 0)).not.toEqual(pixel(0, 1));
  });

  it('gives everything below 0.5 µm one colour, and 3 µm and above one colour', () => {
    expect(focusColour(0.49)).toEqual(focusColour(0));
    expect(focusColour(0.5)).not.toEqual(focusColour(0));
    expect(focusColour(8)).toEqual(focusColour(3));
  });

  it('gets darker as the error grows', () => {
    const light = [0, 0.5, 1, 1.5, 2, 2.5, 3].map((um) => focusColour(um).reduce((a, b) => a + b));
    expect(light).toEqual([...light].sort((a, b) => b - a));
  });
});

describe('cellAt', () => {
  const map = parseFocusMap(doc());
  const say = (x: number, y: number) => describeCell(cellAt(map, x, y));

  it('counts from the origin of the grid', () => {
    expect(say(99, 200)).toBe('Outside the map');
    expect(say(100, 200)).toBe('No tissue found');
    expect(say(1123, 200)).toBe('No tissue found');
    expect(say(1124, 200)).toBe('Focus error under 0.5 µm');
    expect(say(2148, 1223)).toBe('Focus error 1.2 µm');
    expect(say(3172, 200)).toBe('Outside the map');
    expect(say(100, 2248)).toBe('Outside the map');
  });

  it('says why there is no value, and when a value is only a lower bound', () => {
    expect(say(100, 1224)).toBe('Not measured: tissue margin');
    expect(say(1124, 1224)).toBe('Focus error 3.4 µm or more');
  });
});

describe('summarise', () => {
  it('counts blurred cells among measured ones and keeps the unmeasured apart', () => {
    expect(summarise(parseFocusMap(doc()))).toEqual({ measured: 3, tissue: 4, blurred: 2, blurredMm2: 1 });
  });
});
