import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from 'react';
import { createPortal } from 'react-dom';

interface TooltipPosition {
  left: number;
  top: number;
}

/**
 * Truncated `last_error` value with its full text available on hover, keyboard
 * focus and as native `title`/accessible text.
 *
 * The visible tooltip is portalled to `document.body` with fixed positioning so
 * it never changes table layout or gets clipped by the table's scroll
 * container, and is clamped to the viewport on narrow screens.
 */
export function LastErrorValue({ error }: { error: string }) {
  const tooltipId = useId();
  const triggerRef = useRef<HTMLButtonElement>(null);
  const tooltipRef = useRef<HTMLSpanElement>(null);
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState<TooltipPosition | null>(null);

  const hide = useCallback(() => {
    setOpen(false);
    setPosition(null);
  }, []);

  const show = useCallback(() => {
    setOpen(true);
  }, []);

  const updatePosition = useCallback(() => {
    const trigger = triggerRef.current;
    const tooltip = tooltipRef.current;
    if (!trigger || !tooltip) return;
    const triggerRect = trigger.getBoundingClientRect();
    const tooltipRect = tooltip.getBoundingClientRect();
    const gap = 6;
    const margin = 8;
    const maxLeft = Math.max(
      margin,
      window.innerWidth - tooltipRect.width - margin,
    );
    const left = Math.min(
      Math.max(
        margin,
        triggerRect.left + triggerRect.width / 2 - tooltipRect.width / 2,
      ),
      maxLeft,
    );
    let top = triggerRect.top - tooltipRect.height - gap;
    if (top < margin) top = triggerRect.bottom + gap;
    const maxTop = Math.max(
      margin,
      window.innerHeight - tooltipRect.height - margin,
    );
    if (top > maxTop) top = maxTop;
    if (top < margin) top = margin;
    setPosition({ left, top });
  }, []);

  useLayoutEffect(() => {
    if (!open) return;
    updatePosition();
  }, [open, updatePosition]);

  useEffect(() => {
    if (!open) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      hide();
    };
    const handleViewportChange = () => updatePosition();
    window.addEventListener('keydown', handleKeyDown);
    window.addEventListener('scroll', handleViewportChange, true);
    window.addEventListener('resize', handleViewportChange);
    return () => {
      window.removeEventListener('keydown', handleKeyDown);
      window.removeEventListener('scroll', handleViewportChange, true);
      window.removeEventListener('resize', handleViewportChange);
    };
  }, [open, hide, updatePosition]);

  return (
    <>
      <button
        aria-describedby={open ? tooltipId : undefined}
        className="block max-w-60 cursor-help truncate rounded-sm border-0 bg-transparent p-0 text-left text-sm text-destructive outline-none focus-visible:ring-2 focus-visible:ring-ring/60"
        onBlur={hide}
        onFocus={show}
        onMouseEnter={show}
        onMouseLeave={hide}
        ref={triggerRef}
        tabIndex={0}
        title={error}
        type="button"
      >
        {error}
      </button>
      {open && typeof document !== 'undefined'
        ? createPortal(
            <span
              className="pointer-events-none fixed z-50 max-w-[min(24rem,calc(100vw-1rem))] rounded-md border border-border bg-popover px-2 py-1 text-xs wrap-anywhere text-popover-foreground shadow-md"
              id={tooltipId}
              ref={tooltipRef}
              role="tooltip"
              style={
                position === null
                  ? undefined
                  : { left: position.left, top: position.top }
              }
            >
              {error}
            </span>,
            document.body,
          )
        : null}
    </>
  );
}
