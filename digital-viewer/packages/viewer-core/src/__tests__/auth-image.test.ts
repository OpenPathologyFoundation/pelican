/**
 * Images that need the sign-in token (SRS SYS-INT-002)
 *
 * An <img> cannot send a request header, so with sign-in on the tile server
 * answered 401 to every thumbnail, label and macro image.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { authImage, fetchImageObjectUrl } from '../auth-image';
import { authToken } from '../stores';

const URL_A = 'http://localhost:8000/slides/S26-0001_A1_S1/thumbnail?width=140&height=100';
const URL_B = 'http://localhost:8000/slides/S26-0001_A1_S2/thumbnail?width=140&height=100';

/** Let the promise chain of a mocked fetch run to its end */
async function settle(): Promise<void> {
  for (let i = 0; i < 5; i++) await Promise.resolve();
}

describe('authImage', () => {
  let created: string[];
  let revoked: string[];
  // Every attachment started in a test, so afterEach can end it: one left
  // running would answer the next test's token.
  let started: Array<() => void>;

  /** Attach to an element, as {@attach authImage(url)} does. Returns what Svelte calls to end it. */
  function use(img: HTMLImageElement, url: string): () => void {
    const end = authImage(url)(img) as () => void;
    started.push(end);
    return end;
  }

  beforeEach(() => {
    created = [];
    revoked = [];
    started = [];
    global.fetch = vi.fn(async () => ({ ok: true, status: 200, blob: async () => new Blob(['x']) })) as any;
    URL.createObjectURL = vi.fn(() => {
      const url = `blob:test/${created.length + 1}`;
      created.push(url);
      return url;
    });
    URL.revokeObjectURL = vi.fn((url: string) => {
      revoked.push(url);
    });
    authToken.set(null);
  });

  afterEach(() => {
    for (const end of started) end();
    authToken.set(null);
    vi.unstubAllGlobals();
  });

  function image(attributes: Record<string, string> = {}): HTMLImageElement {
    const img = document.createElement('img');
    for (const [name, value] of Object.entries(attributes)) img.setAttribute(name, value);
    return img;
  }

  it('without a token is a plain image: sets src and fetches nothing', () => {
    const img = image();
    use(img, URL_A);

    expect(img.getAttribute('src')).toBe(URL_A);
    expect(global.fetch).not.toHaveBeenCalled();
  });

  it('with a token fetches the image with the token and shows the result', async () => {
    authToken.set('the-token');
    const img = image();
    use(img, URL_A);
    await settle();

    const [requested, init] = (global.fetch as any).mock.calls[0];
    expect(requested).toBe(URL_A);
    expect(init.headers.Authorization).toBe('Bearer the-token');
    expect(img.getAttribute('src')).toBe('blob:test/1');
  });

  it('with a token never puts the address itself in src', async () => {
    authToken.set('the-token');
    const img = image();
    const seen: Array<string | null> = [];
    new MutationObserver(() => seen.push(img.getAttribute('src'))).observe(img, { attributes: true });
    use(img, URL_A);
    await settle();

    expect(seen).not.toContain(URL_A);
  });

  it('is hidden while it is fetched, so it is not drawn as a broken image', async () => {
    let answer: (value: unknown) => void = () => {};
    (global.fetch as any).mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
    authToken.set('the-token');
    const img = image({ alt: 'Slide label' });
    use(img, URL_A);
    await settle();
    expect(img.style.visibility).toBe('hidden');

    answer({ ok: true, status: 200, blob: async () => new Blob(['x']) });
    await settle();
    expect(img.style.visibility).toBe('');
    expect(img.getAttribute('src')).toBe('blob:test/1');
  });

  it('is shown again when the fetch fails, for the onerror handler to deal with', async () => {
    (global.fetch as any).mockResolvedValueOnce({ ok: false, status: 404 });
    authToken.set('the-token');
    const img = image();
    use(img, URL_A);
    await settle();

    expect(img.style.visibility).toBe('');
  });

  it('raises an error event when the server refuses, so onerror handlers still work', async () => {
    (global.fetch as any).mockResolvedValueOnce({ ok: false, status: 401 });
    authToken.set('expired');
    const img = image();
    const onerror = vi.fn();
    img.addEventListener('error', onerror);
    use(img, URL_A);
    await settle();

    expect(onerror).toHaveBeenCalledTimes(1);
    expect(onerror.mock.calls[0][0].target).toBe(img);
    expect(img.hasAttribute('src')).toBe(false);
  });

  it('loads the new image when the address changes, and frees the old one', async () => {
    authToken.set('the-token');
    const img = image();
    const end = use(img, URL_A);
    await settle();
    // What Svelte does when the address in {@attach authImage(url)} changes.
    end();
    use(img, URL_B);
    await settle();

    expect((global.fetch as any).mock.calls.map((call: unknown[]) => call[0])).toEqual([URL_A, URL_B]);
    expect(img.getAttribute('src')).toBe('blob:test/2');
    expect(revoked).toEqual(['blob:test/1']);
  });

  it('frees the image when the element goes away', async () => {
    authToken.set('the-token');
    const img = image();
    const end = use(img, URL_A);
    await settle();
    end();

    expect(revoked).toEqual(['blob:test/1']);
  });

  it('drops an answer that arrives after the element has gone', async () => {
    let answer: (value: unknown) => void = () => {};
    (global.fetch as any).mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
    authToken.set('the-token');
    const img = image();
    const end = use(img, URL_A);
    end();
    answer({ ok: true, status: 200, blob: async () => new Blob(['x']) });
    await settle();

    expect(img.hasAttribute('src')).toBe(false);
    expect(revoked).toEqual(created);
  });

  it('fetches again when a token arrives after a failure, but not after a success', async () => {
    (global.fetch as any).mockResolvedValueOnce({ ok: false, status: 401 });
    authToken.set('expired');
    const failed = image();
    use(failed, URL_A);
    await settle();

    const shown = image();
    authToken.set('first');
    await settle();
    use(shown, URL_B);
    await settle();
    const before = (global.fetch as any).mock.calls.length;

    authToken.set('refreshed');
    await settle();

    const after = (global.fetch as any).mock.calls.slice(before).map((call: unknown[]) => call[0]);
    // The failed image was fetched again when the token 'first' arrived; nothing is fetched now.
    expect(after).toEqual([]);
    expect(failed.getAttribute('src')).toMatch(/^blob:/);
    expect(shown.getAttribute('src')).toMatch(/^blob:/);
  });

  it('switches from a plain image to a fetched one when a token arrives', async () => {
    const img = image();
    use(img, URL_A);
    expect(img.getAttribute('src')).toBe(URL_A);

    authToken.set('the-token');
    await settle();

    expect(img.getAttribute('src')).toBe('blob:test/1');
  });

  it('with loading="lazy" waits until the image is near the screen', async () => {
    let onIntersect: (entries: Array<{ isIntersecting: boolean }>) => void = () => {};
    const disconnect = vi.fn();
    vi.stubGlobal('IntersectionObserver', class {
      constructor(callback: typeof onIntersect) {
        onIntersect = callback;
      }
      observe(): void {}
      disconnect = disconnect;
    });
    authToken.set('the-token');
    const img = image({ loading: 'lazy' });
    use(img, URL_A);
    await settle();
    expect(global.fetch).not.toHaveBeenCalled();

    onIntersect([{ isIntersecting: false }]);
    await settle();
    expect(global.fetch).not.toHaveBeenCalled();

    onIntersect([{ isIntersecting: true }]);
    await settle();
    expect(global.fetch).toHaveBeenCalledTimes(1);
    expect(img.getAttribute('src')).toBe('blob:test/1');
    expect(disconnect).toHaveBeenCalled();
  });
});

describe('fetchImageObjectUrl', () => {
  it('rejects with the status when the server refuses', async () => {
    global.fetch = vi.fn(async () => ({ ok: false, status: 403 })) as any;
    await expect(fetchImageObjectUrl(URL_A, 'token')).rejects.toThrow('HTTP 403');
  });
});
