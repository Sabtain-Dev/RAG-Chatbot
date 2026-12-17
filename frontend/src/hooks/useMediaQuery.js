import { useCallback, useEffect, useRef, useState } from 'react';

/**
 * Subscribe to a CSS media query with a safe fallback for environments
 * without matchMedia (SSR/tests). Also re-evaluates on window resize.
 */
export function useMediaQuery(query) {
  const readMatch = useCallback(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
      return false;
    }
    try {
      return window.matchMedia(query).matches;
    } catch {
      return false;
    }
  }, [query]);

  const [matches, setMatches] = useState(readMatch);

  useEffect(() => {
    if (typeof window === 'undefined') return undefined;
    const update = () => setMatches(readMatch());
    update();

    let mql;
    const onChange = () => update();
    if (typeof window.matchMedia === 'function') {
      mql = window.matchMedia(query);
      if (typeof mql.addEventListener === 'function') {
        mql.addEventListener('change', onChange);
      } else if (typeof mql.addListener === 'function') {
        mql.addListener(onChange);
      }
    }
    window.addEventListener('resize', onChange);
    window.addEventListener('orientationchange', onChange);

    return () => {
      if (mql) {
        if (typeof mql.removeEventListener === 'function') {
          mql.removeEventListener('change', onChange);
        } else if (typeof mql.removeListener === 'function') {
          mql.removeListener(onChange);
        }
      }
      window.removeEventListener('resize', onChange);
      window.removeEventListener('orientationchange', onChange);
    };
  }, [query, readMatch]);

  return matches;
}
