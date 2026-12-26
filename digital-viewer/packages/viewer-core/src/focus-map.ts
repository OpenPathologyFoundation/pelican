/**
 * StrixQC focus maps: reading one, and how each cell is shown
 * (SRS SYS-FMP-003 to SYS-FMP-006).
 *
 * A map is a grid over the slide in full-resolution (level 0) pixels. Each
 * cell is one of three things, and they must not be confused:
 *   - a value: the focus error in micrometres
 *   - tissue without a value: it could not be measured, which is not "sharp"
 *   - no tissue
 * The format is described in StrixQC's docs/FOCUS_MAP.md.
 */

export interface FocusMap {
  slide: { id: string; width: number; height: number };
  grid: {
    origin_x: number;
    origin_y: number;
    step_px: number;
    window_px: number;
    rows: number;
    cols: number;
  };
  baseline: { um: number | null; lower_bound: boolean; gate: string | null };
  states: string[];
  cells: {
    state: number[][];
    focus_total_um: (number | null)[][];
    lower_bound: (number | null)[][];
  };
  /** Area of one cell in mm², when the map gives it. */
  cellAreaMm2: number | null;
}

export type FocusCell =
  | { kind: 'none' }
  | { kind: 'unmeasured'; reason: string }
  | { kind: 'value'; um: number; lowerBound: boolean };

export type Rgb = readonly [number, number, number];

/** Differences below this mean nothing (FOCUS_MAP.md), so they share one colour. */
export const FOCUS_NOISE_UM = 0.5;
/** Everything at or above this has the last colour. */
export const FOCUS_SCALE_MAX_UM = 3;

export const UNMEASURED_COLOUR: Rgb = [170, 170, 170];

const RAMP: readonly Rgb[] = [
  [255, 243, 232],
  [253, 217, 189],
  [251, 178, 127],
  [244, 114, 48],
  [184, 72, 15],
  [94, 31, 2],
];

/** Colour of a focus error. */
export function focusColour(um: number): Rgb {
  if (um < FOCUS_NOISE_UM) return RAMP[0];
  const at = Math.min(um / FOCUS_SCALE_MAX_UM, 1) * (RAMP.length - 1);
  const i = Math.min(Math.floor(at), RAMP.length - 2);
  const t = at - i;
  const mix = (k: 0 | 1 | 2): number => Math.round(RAMP[i][k] + t * (RAMP[i + 1][k] - RAMP[i][k]));
  return [mix(0), mix(1), mix(2)];
}

function isRecord(value: unknown): value is Record<string, any> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isGrid(value: unknown, rows: number, cols: number): value is unknown[][] {
  return (
    Array.isArray(value) &&
    value.length === rows &&
    value.every((row) => Array.isArray(row) && row.length === cols)
  );
}

const isCount = (value: unknown): value is number => Number.isInteger(value) && (value as number) > 0;
const isNumber = (value: unknown): value is number => Number.isFinite(value);

/**
 * Check a map file and return it. Throws, with a sentence for the user, when
 * it is not a map this viewer can show without guessing.
 */
export function parseFocusMap(doc: unknown): FocusMap {
  const bad = (what: string): never => {
    throw new Error(`The focus map cannot be shown: ${what}`);
  };
  if (!isRecord(doc) || doc.format !== 'strixqc-focusmap') return bad('it is not a StrixQC focus map');
  if (doc.version !== 1) return bad(`its format version is ${doc.version}, this viewer reads version 1`);

  const { slide, grid, baseline, states, cells, summary } = doc;
  if (!isRecord(slide) || !isCount(slide.width) || !isCount(slide.height)) return bad('it has no slide size');
  if (
    !isRecord(grid) || !isNumber(grid.origin_x) || !isNumber(grid.origin_y) ||
    !isCount(grid.step_px) || !isCount(grid.window_px) || !isCount(grid.rows) || !isCount(grid.cols)
  ) {
    return bad('its grid is incomplete');
  }
  if (!isRecord(baseline)) return bad('it has no baseline');
  if (!Array.isArray(states) || !states.includes('measured') || !states.includes('no_tissue')) {
    return bad('its cell states are missing');
  }
  if (
    !isRecord(cells) ||
    !isGrid(cells.state, grid.rows, grid.cols) ||
    !isGrid(cells.focus_total_um, grid.rows, grid.cols) ||
    !isGrid(cells.lower_bound, grid.rows, grid.cols)
  ) {
    return bad('its cells do not fill its grid');
  }

  const measured = states.indexOf('measured');
  for (let row = 0; row < grid.rows; row++) {
    for (let col = 0; col < grid.cols; col++) {
      const state = cells.state[row][col] as number;
      const value = cells.focus_total_um[row][col];
      if (typeof states[state] !== 'string') return bad('a cell has an unknown state');
      if (state === measured ? !isNumber(value) || value < 0 : value !== null) {
        return bad('a cell has a value that does not fit its state');
      }
    }
  }

  const area = isRecord(summary) ? summary.cell_area_mm2 : null;
  return {
    slide: { id: String(slide.id), width: slide.width, height: slide.height },
    grid: {
      origin_x: grid.origin_x,
      origin_y: grid.origin_y,
      step_px: grid.step_px,
      window_px: grid.window_px,
      rows: grid.rows,
      cols: grid.cols,
    },
    baseline: {
      um: isNumber(baseline.um) ? baseline.um : null,
      lower_bound: Boolean(baseline.lower_bound),
      gate: typeof baseline.gate === 'string' ? baseline.gate : null,
    },
    states,
    cells: {
      state: cells.state as number[][],
      focus_total_um: cells.focus_total_um as (number | null)[][],
      lower_bound: cells.lower_bound as (number | null)[][],
    },
    cellAreaMm2: isNumber(area) ? area : null,
  };
}

/** What the map says about one cell of its grid. */
export function cellOf(map: FocusMap, row: number, col: number): FocusCell {
  const state = map.states[map.cells.state[row][col]];
  if (state === 'no_tissue') return { kind: 'none' };
  const um = map.cells.focus_total_um[row][col];
  if (state !== 'measured' || um === null) return { kind: 'unmeasured', reason: state };
  return { kind: 'value', um, lowerBound: Boolean(map.cells.lower_bound[row][col]) };
}

/** The cell under a full-resolution pixel of the slide, or null outside the grid. */
export function cellAt(map: FocusMap, x: number, y: number): FocusCell | null {
  const { origin_x, origin_y, step_px, rows, cols } = map.grid;
  const col = Math.floor((x - origin_x) / step_px);
  const row = Math.floor((y - origin_y) / step_px);
  if (row < 0 || col < 0 || row >= rows || col >= cols) return null;
  return cellOf(map, row, col);
}

/** One RGBA pixel per cell. A cell without tissue is transparent. */
export function focusMapPixels(map: FocusMap): Uint8ClampedArray<ArrayBuffer> {
  const { rows, cols } = map.grid;
  const pixels = new Uint8ClampedArray(rows * cols * 4);
  for (let row = 0; row < rows; row++) {
    for (let col = 0; col < cols; col++) {
      const cell = cellOf(map, row, col);
      if (cell.kind === 'none') continue;
      const colour = cell.kind === 'value' ? focusColour(cell.um) : UNMEASURED_COLOUR;
      pixels.set([...colour, 255], (row * cols + col) * 4);
    }
  }
  return pixels;
}

const REASONS: Record<string, string> = {
  tissue_margin: 'tissue margin',
  glass: 'mostly glass',
  dark: 'too dark',
  ink_or_blood: 'ink or blood',
  flat: 'no fine structure',
  no_reference: 'nothing to compare with',
  read_error: 'could not be read',
};

/** A focus error in words. Never more exact than the measurement is. */
export function formatFocus(um: number, lowerBound: boolean): string {
  if (lowerBound) return `${um.toFixed(1)} µm or more`;
  return um < FOCUS_NOISE_UM ? `under ${FOCUS_NOISE_UM} µm` : `${um.toFixed(1)} µm`;
}

/** The line shown for the place under the pointer. */
export function describeCell(cell: FocusCell | null): string {
  if (cell === null) return 'Outside the map';
  if (cell.kind === 'none') return 'No tissue found';
  if (cell.kind === 'unmeasured') return `Not measured: ${REASONS[cell.reason] ?? cell.reason}`;
  return `Focus error ${formatFocus(cell.um, cell.lowerBound)}`;
}

export interface FocusSummary {
  /** Cells with a value. */
  measured: number;
  /** Cells with tissue, with or without a value. */
  tissue: number;
  /** Cells at or above 1 µm. */
  blurred: number;
  /** Their area in mm², when the map gives the area of a cell. */
  blurredMm2: number | null;
}

/** Counts for the panel, taken from the cells that are drawn. */
export function summarise(map: FocusMap): FocusSummary {
  let measured = 0;
  let tissue = 0;
  let blurred = 0;
  for (let row = 0; row < map.grid.rows; row++) {
    for (let col = 0; col < map.grid.cols; col++) {
      const cell = cellOf(map, row, col);
      if (cell.kind === 'none') continue;
      tissue++;
      if (cell.kind !== 'value') continue;
      measured++;
      if (cell.um >= 1) blurred++;
    }
  }
  return {
    measured,
    tissue,
    blurred,
    blurredMm2: map.cellAreaMm2 === null ? null : blurred * map.cellAreaMm2,
  };
}
