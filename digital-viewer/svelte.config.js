import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';

export default {
  // script: true strips the TypeScript before Svelte compiles. Svelte's own stripping can
  // leave the ? of an optional parameter behind (`function f(x?)`), which fails the build.
  preprocess: vitePreprocess({ script: true }),
  compilerOptions: {
    // Enable runes mode for Svelte 5
    runes: true,
  },
};
