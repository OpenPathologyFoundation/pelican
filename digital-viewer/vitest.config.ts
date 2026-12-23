import { defineConfig } from 'vitest/config';

// Each package keeps its own vitest config (environment, setup files, includes); this lists them.
// Vitest 4 dropped vitest.workspace.ts for test.projects.
export default defineConfig({
  test: {
    projects: [
      'packages/fdp-lib/vitest.config.ts',
      'packages/session-service/vitest.config.ts',
      'packages/viewer-core/vitest.config.ts',
      'packages/annotations/vitest.config.ts',
      'packages/review-state/vitest.config.ts',
      'packages/telemetry/vitest.config.ts',
      'packages/voice/vitest.config.ts',
    ],
  },
});
