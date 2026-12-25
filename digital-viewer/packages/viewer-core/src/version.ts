/**
 * The viewer's version: the one in digital-viewer/package.json, which is also
 * the release tag without its "v" (see RELEASING.md).
 *
 * The application's build puts it in place of __PELICAN_VERSION__ (the
 * "define" entry of vite.config.ts). Where nothing has, in a unit test for
 * instance, the version is not known.
 */

declare const __PELICAN_VERSION__: string | undefined;

export const VIEWER_VERSION: string | null =
  typeof __PELICAN_VERSION__ === 'string' && __PELICAN_VERSION__ !== '' ? __PELICAN_VERSION__ : null;
