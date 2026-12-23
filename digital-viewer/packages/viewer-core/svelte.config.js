import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';

/** @type {import('@sveltejs/kit').Config} */
const config = {
  // script: true strips the TypeScript before Svelte compiles. Svelte's own stripping can
  // leave the ? of an optional parameter behind (`function f(x?)`), which fails the build.
  preprocess: vitePreprocess({ script: true }),
  compilerOptions: {
    runes: false,
  },
};

export default config;
