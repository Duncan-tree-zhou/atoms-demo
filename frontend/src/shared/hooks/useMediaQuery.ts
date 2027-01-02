import { useEffect, useState } from 'react';

/**
 * Subscribes to a CSS media query via `window.matchMedia`.
 * Defaults to `true` when `matchMedia` is unavailable (SSR / non-browser).
 */
export function useMediaQuery(query: string): boolean {
  const [matches, setMatches] = useState(() => {
    if (
      typeof window === 'undefined' ||
      typeof window.matchMedia !== 'function'
    ) {
      return true;
    }
    return window.matchMedia(query).matches;
  });

  useEffect(() => {
    if (
      typeof window === 'undefined' ||
      typeof window.matchMedia !== 'function'
    ) {
      setMatches(true);
      return;
    }
    const media = window.matchMedia(query);
    const update = () => setMatches(media.matches);
    update();
    if (typeof media.addEventListener === 'function') {
      media.addEventListener('change', update);
      return () => {
        media.removeEventListener('change', update);
      };
    }
    media.addListener(update);
    return () => {
      media.removeListener(update);
    };
  }, [query]);

  return matches;
}
