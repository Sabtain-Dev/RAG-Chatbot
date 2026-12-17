import { useEffect, useRef } from 'react';

/**
 * Lock page scrolling while the mobile modal sheet is open and restore the
 * exact scroll position when unlocked. Matches the baseline body-position
 * technique so the page behind the sheet does not jump.
 */
export function useBodyScrollLock(locked) {
  const savedScrollYRef = useRef(0);

  useEffect(() => {
    if (!locked) return undefined;

    const scrollY =
      window.scrollY ||
      window.pageYOffset ||
      document.documentElement.scrollTop ||
      0;
    savedScrollYRef.current = scrollY;

    document.documentElement.classList.add('ll-scroll-locked');
    document.body.classList.add('ll-scroll-locked');
    document.body.style.top = '-' + scrollY + 'px';

    return () => {
      document.documentElement.classList.remove('ll-scroll-locked');
      document.body.classList.remove('ll-scroll-locked');
      document.body.style.top = '';
      if (typeof window.scrollTo === 'function') {
        window.scrollTo(0, savedScrollYRef.current);
      }
    };
  }, [locked]);
}
