/**
 * Viewer Core - Images that need the sign-in token (SRS SYS-INT-002)
 *
 * An <img> element cannot send a request header. With sign-in on, the tile
 * server answers 401 to a thumbnail, label or macro image that is requested
 * through a plain src, and the image stays empty.
 *
 * The authImage attachment takes the place of src:
 *
 *   <img {@attach authImage(url)} alt="" onerror={handleError} />
 *
 * With a token it fetches the image with the token and shows it from an
 * object URL. Without a token it sets src, as before. When the image cannot be
 * fetched, the element gets an "error" event, so an existing onerror handler
 * works for both cases.
 */

import type { Attachment } from 'svelte/attachments';
import { authToken } from './stores';

/** Fetch an image with the token and return an object URL for it. The caller revokes the URL. */
export async function fetchImageObjectUrl(
  url: string,
  accessToken: string,
  signal?: AbortSignal
): Promise<string> {
  const response = await fetch(url, {
    headers: { Authorization: `Bearer ${accessToken}` },
    signal,
  });
  if (!response.ok) {
    throw new Error(`Failed to load image: HTTP ${response.status}`);
  }
  return URL.createObjectURL(await response.blob());
}

/**
 * Svelte attachment: load an image from the tile server, with the token when there is one.
 *
 * Svelte ends the attachment and starts a new one when the address changes.
 */
export function authImage(url: string | null | undefined): Attachment<HTMLImageElement> {
  return (node) => attach(node, url);
}

function attach(node: HTMLImageElement, url: string | null | undefined): () => void {
  let token: string | null = null;
  let objectUrl: string | null = null;
  let controller: AbortController | null = null;
  let observer: IntersectionObserver | null = null;
  // 'fetched' is the only state a new token leaves alone.
  let state: 'idle' | 'plain' | 'waiting' | 'fetched' | 'failed' = 'idle';
  // The element's own visibility while this code hides it; null when it does not.
  let visibilityBefore: string | null = null;

  // An <img> without src is drawn as a broken image with its alt text. Hide
  // the element until there is something to show, as a plain image is while
  // it loads.
  function hide(): void {
    if (visibilityBefore === null) {
      visibilityBefore = node.style.visibility;
      node.style.visibility = 'hidden';
    }
  }

  function show(): void {
    if (visibilityBefore !== null) {
      node.style.visibility = visibilityBefore;
      visibilityBefore = null;
    }
  }

  function release(): void {
    controller?.abort();
    controller = null;
    observer?.disconnect();
    observer = null;
    show();
    if (objectUrl) {
      URL.revokeObjectURL(objectUrl);
      objectUrl = null;
    }
    state = 'idle';
  }

  function fetchNow(address: string, accessToken: string): void {
    const request = new AbortController();
    controller = request;
    fetchImageObjectUrl(address, accessToken, request.signal).then(
      (result) => {
        if (request.signal.aborted) {
          URL.revokeObjectURL(result);
          return;
        }
        objectUrl = result;
        state = 'fetched';
        node.src = result;
        show();
      },
      () => {
        if (request.signal.aborted) return;
        state = 'failed';
        node.removeAttribute('src');
        show();
        node.dispatchEvent(new Event('error'));
      }
    );
  }

  function load(): void {
    release();
    if (!url) {
      node.removeAttribute('src');
      return;
    }
    if (!token) {
      state = 'plain';
      node.src = url;
      return;
    }
    state = 'waiting';
    node.removeAttribute('src');
    hide();
    const address = url;
    const accessToken = token;
    // loading="lazy" on a plain image defers the request until the image is
    // near the screen. Keep that: a case can have many slides, and each
    // thumbnail makes the server open a slide.
    if (node.getAttribute('loading') === 'lazy' && typeof IntersectionObserver !== 'undefined') {
      observer = new IntersectionObserver((entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          observer?.disconnect();
          observer = null;
          fetchNow(address, accessToken);
        }
      });
      observer.observe(node);
    } else {
      fetchNow(address, accessToken);
    }
  }

  let subscribed = false;
  const unsubscribe = authToken.subscribe((value) => {
    const changed = value !== token;
    token = value;
    // The first call loads the image. A later token (sign-in, refresh) loads
    // it again unless it has already been fetched.
    if (!subscribed || (changed && state !== 'fetched')) {
      load();
    }
  });
  subscribed = true;

  return () => {
    unsubscribe();
    release();
  };
}
