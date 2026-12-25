/**
 * Measurements and text labels stay with the slide they were drawn on.
 */

import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import { get } from 'svelte/store';
import {
  currentSlideId,
  pendingTextPosition,
  textAnnotationMode,
  textAnnotations,
  type TextAnnotation,
} from '../stores';
import { activeMeasurementTool, measurements } from '../stores/measurement';
import { forgetKeptAnnotations, keepAnnotationsWithTheirSlide } from '../stores/per-slide';
import type { Measurement } from '../types/measurement';

const label = (text: string): TextAnnotation => ({
  id: `txt-${text}`,
  text,
  position: { x: 100, y: 200 },
  color: '#ffff00',
  createdAt: '2026-12-24T00:00:00.000Z',
});

const ruler = (id: string) => ({ id, type: 'line' }) as unknown as Measurement;

describe('keepAnnotationsWithTheirSlide', () => {
  let stop: () => void;

  beforeEach(() => {
    forgetKeptAnnotations();
    currentSlideId.set(null);
    measurements.set([]);
    textAnnotations.set([]);
    stop = keepAnnotationsWithTheirSlide();
  });

  afterEach(() => {
    stop();
    currentSlideId.set(null);
    measurements.set([]);
    textAnnotations.set([]);
  });

  it('does not show one slide\'s label and measurement on the next slide', () => {
    currentSlideId.set('S26-0001_A1_S1');
    textAnnotations.set([label('On slide 1')]);
    measurements.set([ruler('m1')]);

    currentSlideId.set('S26-0001_A1_S2');

    expect(get(textAnnotations)).toEqual([]);
    expect(get(measurements)).toEqual([]);
  });

  it('brings them back when their slide is opened again', () => {
    currentSlideId.set('S26-0001_A1_S1');
    textAnnotations.set([label('On slide 1')]);
    measurements.set([ruler('m1')]);
    currentSlideId.set('S26-0001_A1_S2');
    textAnnotations.set([label('On slide 2')]);

    currentSlideId.set('S26-0001_A1_S1');

    expect(get(textAnnotations).map((a) => a.text)).toEqual(['On slide 1']);
    expect(get(measurements).map((m) => m.id)).toEqual(['m1']);

    currentSlideId.set('S26-0001_A1_S2');

    expect(get(textAnnotations).map((a) => a.text)).toEqual(['On slide 2']);
    expect(get(measurements)).toEqual([]);
  });

  it('keeps them across the slide being closed', () => {
    currentSlideId.set('S26-0001_A1_S1');
    measurements.set([ruler('m1')]);

    currentSlideId.set(null);
    expect(get(measurements)).toEqual([]);

    currentSlideId.set('S26-0001_A1_S1');
    expect(get(measurements).map((m) => m.id)).toEqual(['m1']);
  });

  it('does not bring back what was cleared', () => {
    currentSlideId.set('S26-0001_A1_S1');
    measurements.set([ruler('m1')]);
    measurements.set([]);
    currentSlideId.set('S26-0001_A1_S2');

    currentSlideId.set('S26-0001_A1_S1');

    expect(get(measurements)).toEqual([]);
  });

  it('abandons a drawing in progress when the slide changes', () => {
    currentSlideId.set('S26-0001_A1_S1');
    activeMeasurementTool.set('line');
    textAnnotationMode.set(true);
    pendingTextPosition.set({ x: 1, y: 2 });

    currentSlideId.set('S26-0001_A1_S2');

    expect(get(activeMeasurementTool)).toBeNull();
    expect(get(textAnnotationMode)).toBe(false);
    expect(get(pendingTextPosition)).toBeNull();
  });

  it('leaves everything alone once stopped', () => {
    currentSlideId.set('S26-0001_A1_S1');
    measurements.set([ruler('m1')]);
    stop();

    currentSlideId.set('S26-0001_A1_S2');

    expect(get(measurements).map((m) => m.id)).toEqual(['m1']);
  });
});
