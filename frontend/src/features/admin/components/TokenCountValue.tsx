import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from 'react';
import { createPortal } from 'react-dom';
import { formatExactTokenCount, formatTokenCount } from '../admin-utils';

export interface TokenCountValueProps {
  value: number | null | undefined;
  /** Accessible unit label appended to the exact value, e.g. `tokens`. */
  unitLabel?: string;
}

interface TooltipPosition {
  left: number;
  top: number;
}

/**
 * Renders a compact token count (`1.2M`) with its exact grouped value
 * (`1,250,000 tokens`) available in a single custom tooltip on hover or
 * keyboard focus.
 *
 * The trigger intentionally has no native `title` attribute: the exact value
 * is always present in its `aria-label` and screen-reader-only text
 * (`Exact value: 1,250,000 tokens`), so keyboard and assistive-technology users
 * still get the full value without a delayed native browser tooltip duplicating
 * or overlapping the custom portalled `role="tooltip"` (linked through
 * `aria-describedby` while open).
 *
 * Hover and focus are tracked separately (`hovered` and `focused`, open when
 * either is true). `mouseleave` only clears hover and `blur` only clears focus,
 * so a focus-opened tooltip survives leaving with the mouse and a hover-opened
 * tooltip survives blur, while hover+focus together keep the same single
 * tooltip instance without double-showing or flickering. Escape clears both and
 * suppresses the tooltip until the pointer re-enters or focus moves away and
 * back. The tooltip is portalled to `document.body` with fixed positioning so
 * it never changes table layout or gets clipped by the table's scroll
 * container, wraps unusually long exact values and is clamped to the viewport
 * on narrow screens. Non-abbreviated values (`< 1,000`) and missing values
 * render as plain text.
 */
export function TokenCountValue({
  value,
  unitLabel = 'tokens',
}: TokenCountValueProps) {
  const compact = formatTokenCount(value);
  const exact = formatExactTokenCount(value);
  const exactLabel = `${exact} ${unitLabel}`;
  const abbreviated = compact !== exact;
  const tooltipId = useId();
  const triggerRef = useRef<HTMLButtonElement>(null);
  const tooltipRef = useRef<HTMLSpanElement>(null);
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const [position, setPosition] = useState<TooltipPosition | null>(null);
  const open = abbreviated && (hovered || focused);

  const handleMouseEnter = useCallback(() => {
    setHovered(true);
  }, []);

  const handleMouseLeave = useCallback(() => {
    setHovered(false);
  }, []);

  const handleFocus = useCallback(() => {
    setFocused(true);
  }, []);

  const handleBlur = useCallback(() => {
    setFocused(false);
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
    if (open) return;
    setPosition(null);
  }, [open]);

  useEffect(() => {
    if (abbreviated) return;
    setHovered(false);
    setFocused(false);
  }, [abbreviated]);

  useEffect(() => {
    if (!open) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      // Escape clears both open flags while focus remains on the trigger, so
      // the tooltip stays suppressed until the pointer re-enters or focus moves
      // away and back.
      setHovered(false);
      setFocused(false);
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
  }, [open, updatePosition]);

  if (!abbreviated) {
    return <span data-token-count={compact}>{compact}</span>;
  }

  return (
    <>
      <button
        aria-describedby={open ? tooltipId : undefined}
        aria-label={`${compact} (${exactLabel})`}
        className="relative inline-flex cursor-help items-center rounded-sm border-0 bg-transparent p-0 whitespace-nowrap text-inherit outline-none focus-visible:ring-2 focus-visible:ring-ring/60"
        data-token-count={compact}
        data-token-exact={exactLabel}
        onBlur={handleBlur}
        onFocus={handleFocus}
        onMouseEnter={handleMouseEnter}
        onMouseLeave={handleMouseLeave}
        ref={triggerRef}
        tabIndex={0}
        type="button"
      >
        {compact}
        <span className="sr-only"> Exact value: {exactLabel}</span>
      </button>
      {open && typeof document !== 'undefined'
        ? createPortal(
            <span
              className="pointer-events-none fixed z-50 max-w-[calc(100vw-16px)] rounded-md border border-border bg-popover px-2 py-1 text-xs break-all whitespace-normal text-popover-foreground shadow-md"
              data-token-tooltip={exactLabel}
              id={tooltipId}
              ref={tooltipRef}
              role="tooltip"
              style={{
                left: position?.left ?? 0,
                top: position?.top ?? 0,
                visibility: position === null ? 'hidden' : 'visible',
              }}
            >
              {exactLabel}
            </span>,
            document.body,
          )
        : null}
    </>
  );
}
