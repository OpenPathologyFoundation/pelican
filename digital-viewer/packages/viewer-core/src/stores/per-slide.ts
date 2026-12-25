/**
 * Measurements and text labels stay with the slide they were drawn on.
 *
 * Both are positions in the pixels of one image. Left on screen when another
 * slide is opened, they would mark tissue they were never drawn on, with a
 * length or an area that is not that tissue's. So they are put away when the
 * slide changes and brought back when it is opened again.
 *
 * They are kept for the browser session only: nothing is saved to the server.
 */

import { get } from 'svelte/store';
import {
  currentSlideId,
  pendingTextPosition,
  textAnnotationMode,
  textAnnotations,
  type TextAnnotation,
} from '../stores';
import { cancelMeasurement, measurements } from './measurement';
import type { Measurement } from '../types/measurement';

interface Kept {
  measurements: Measurement[];
  labels: TextAnnotation[];
}

const kept = new Map<string, Kept>();

/**
 * Start keeping measurements and labels with their slide.
 * Returns the function that stops it.
 */
export function keepAnnotationsWithTheirSlide(): () => void {
  let shown = get(currentSlideId);

  return currentSlideId.subscribe((slideId) => {
    if (slideId === shown) return;

    if (shown !== null) {
      kept.set(shown, { measurements: get(measurements), labels: get(textAnnotations) });
    }

    // A drawing in progress belongs to the slide that is leaving.
    cancelMeasurement();
    textAnnotationMode.set(false);
    pendingTextPosition.set(null);

    const next = slideId === null ? undefined : kept.get(slideId);
    measurements.set(next?.measurements ?? []);
    textAnnotations.set(next?.labels ?? []);
    shown = slideId;
  });
}

/** Forget what was put away for every slide (the ones on screen are not touched). */
export function forgetKeptAnnotations(): void {
  kept.clear();
}
