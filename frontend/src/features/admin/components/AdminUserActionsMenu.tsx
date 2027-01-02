import { cn } from 'cn';
import {
  Fragment,
  type KeyboardEvent as ReactKeyboardEvent,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from 'react';
import { createPortal } from 'react-dom';
import { MoreHorizontalIcon } from '@/features/console/components/Icons';
import { Button } from '@/UI/Base/button';

export interface AdminUserActionItem {
  id: string;
  label: string;
  ariaLabel: string;
  disabled: boolean;
  disabledReason?: string | null;
  destructive?: boolean;
  dividerBefore?: boolean;
  onSelect: () => void;
}

export interface AdminUserActionsMenuProps {
  username: string;
  open: boolean;
  disabled?: boolean;
  items: readonly AdminUserActionItem[];
  onOpenChange: (open: boolean) => void;
}

interface MenuPosition {
  left: number;
  top: number;
  placement: 'bottom' | 'top';
}

const VIEWPORT_MARGIN = 8;
const TRIGGER_GAP = 6;

/**
 * Accessible, overflow-safe `⋯` Actions dropdown menu for /admin/users rows
 * and mobile cards. Renders into `document.body` via `createPortal` with
 * `position: fixed` anchored to the trigger button so table/card borders and
 * scroll containers never clip the menu.
 */
export function AdminUserActionsMenu({
  username,
  open,
  disabled = false,
  items,
  onOpenChange,
}: AdminUserActionsMenuProps) {
  const baseId = useId();
  const menuId = `${baseId}-menu`;
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const itemRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const pendingFocusRef = useRef<'first' | 'last'>('first');
  const didFocusRef = useRef(false);
  const anchorRectRef = useRef<{ left: number; top: number } | null>(null);
  const openViewportRef = useRef<{ width: number; height: number } | null>(
    null,
  );
  const [position, setPosition] = useState<MenuPosition | null>(null);

  const updatePosition = useCallback(() => {
    const trigger = triggerRef.current;
    const menu = menuRef.current;
    if (!trigger || !menu) return;
    const triggerRect = trigger.getBoundingClientRect();
    const menuRect = menu.getBoundingClientRect();
    anchorRectRef.current = { left: triggerRect.left, top: triggerRect.top };
    openViewportRef.current = {
      width: window.innerWidth,
      height: window.innerHeight,
    };

    const maxLeft = Math.max(
      VIEWPORT_MARGIN,
      window.innerWidth - menuRect.width - VIEWPORT_MARGIN,
    );
    const left = Math.min(
      Math.max(VIEWPORT_MARGIN, triggerRect.right - menuRect.width),
      maxLeft,
    );

    const spaceBelow =
      window.innerHeight - triggerRect.bottom - TRIGGER_GAP - VIEWPORT_MARGIN;
    const spaceAbove = triggerRect.top - TRIGGER_GAP - VIEWPORT_MARGIN;

    let placement: 'bottom' | 'top' = 'bottom';
    let top = triggerRect.bottom + TRIGGER_GAP;
    if (menuRect.height > spaceBelow && spaceAbove > spaceBelow) {
      placement = 'top';
      top = triggerRect.top - menuRect.height - TRIGGER_GAP;
    }

    const maxTop = Math.max(
      VIEWPORT_MARGIN,
      window.innerHeight - menuRect.height - VIEWPORT_MARGIN,
    );
    top = Math.min(Math.max(VIEWPORT_MARGIN, top), maxTop);

    setPosition({ left, top, placement });
  }, []);

  useLayoutEffect(() => {
    if (!open) return;
    updatePosition();
  }, [open, updatePosition]);

  useEffect(() => {
    if (!open) {
      setPosition(null);
      didFocusRef.current = false;
      pendingFocusRef.current = 'first';
      anchorRectRef.current = null;
      openViewportRef.current = null;
      return;
    }
    if (position === null || didFocusRef.current) return;
    didFocusRef.current = true;
    const enabledNodes = itemRefs.current.filter(
      (node): node is HTMLButtonElement => node !== null && !node.disabled,
    );
    if (enabledNodes.length > 0) {
      const target =
        pendingFocusRef.current === 'last'
          ? enabledNodes[enabledNodes.length - 1]
          : enabledNodes[0];
      target?.focus({ preventScroll: true });
    } else {
      menuRef.current?.focus({ preventScroll: true });
    }
  }, [open, position]);

  useEffect(() => {
    if (!open) return;

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      onOpenChange(false);
      triggerRef.current?.focus({ preventScroll: true });
    };

    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target;
      if (!(target instanceof Node)) return;
      if (triggerRef.current?.contains(target)) return;
      if (menuRef.current?.contains(target)) return;
      onOpenChange(false);
    };

    const handleScroll = (event: Event) => {
      const target = event.target;
      if (target instanceof Node && menuRef.current?.contains(target)) {
        return;
      }
      // Ignore stale browser vsync scroll events when the anchor button did not
      // actually move after opening, while still closing on real or synthetic scrolls.
      if (event.isTrusted && anchorRectRef.current && triggerRef.current) {
        const current = triggerRef.current.getBoundingClientRect();
        if (
          Math.abs(current.top - anchorRectRef.current.top) < 2 &&
          Math.abs(current.left - anchorRectRef.current.left) < 2
        ) {
          return;
        }
      }
      onOpenChange(false);
    };

    const handleResize = (event: Event) => {
      if (
        event.isTrusted &&
        openViewportRef.current &&
        window.innerWidth === openViewportRef.current.width &&
        window.innerHeight === openViewportRef.current.height
      ) {
        return;
      }
      onOpenChange(false);
    };

    document.addEventListener('keydown', handleKeyDown);
    document.addEventListener('pointerdown', handlePointerDown);
    window.addEventListener('scroll', handleScroll, true);
    window.addEventListener('resize', handleResize);
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
      document.removeEventListener('pointerdown', handlePointerDown);
      window.removeEventListener('scroll', handleScroll, true);
      window.removeEventListener('resize', handleResize);
    };
  }, [open, onOpenChange]);

  const handleTriggerKeyDown = (
    event: ReactKeyboardEvent<HTMLButtonElement>,
  ) => {
    if (open) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      pendingFocusRef.current = event.key === 'ArrowUp' ? 'last' : 'first';
      onOpenChange(true);
    }
  };

  const handleMenuKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      onOpenChange(false);
      triggerRef.current?.focus({ preventScroll: true });
      return;
    }
    if (event.key === 'Tab') {
      onOpenChange(false);
      return;
    }
    if (
      event.key !== 'ArrowDown' &&
      event.key !== 'ArrowUp' &&
      event.key !== 'Home' &&
      event.key !== 'End'
    ) {
      return;
    }
    event.preventDefault();
    const enabledNodes = itemRefs.current.filter(
      (node): node is HTMLButtonElement => node !== null && !node.disabled,
    );
    if (enabledNodes.length === 0) return;

    const activeElement = document.activeElement;
    const currentIndex =
      activeElement instanceof HTMLButtonElement
        ? enabledNodes.indexOf(activeElement)
        : -1;
    if (event.key === 'Home') {
      enabledNodes[0]?.focus();
      return;
    }
    if (event.key === 'End') {
      enabledNodes[enabledNodes.length - 1]?.focus();
      return;
    }
    if (event.key === 'ArrowDown') {
      const nextIndex =
        currentIndex < 0 ? 0 : (currentIndex + 1) % enabledNodes.length;
      enabledNodes[nextIndex]?.focus();
      return;
    }
    const prevIndex =
      currentIndex < 0
        ? enabledNodes.length - 1
        : (currentIndex - 1 + enabledNodes.length) % enabledNodes.length;
    enabledNodes[prevIndex]?.focus();
  };

  itemRefs.current.length = items.length;

  return (
    <>
      <Button
        aria-controls={open ? menuId : undefined}
        aria-expanded={open}
        aria-haspopup="menu"
        aria-label={`More actions for ${username}`}
        data-admin-user-actions-trigger={username}
        disabled={disabled}
        onClick={() => {
          pendingFocusRef.current = 'first';
          onOpenChange(!open);
        }}
        onKeyDown={handleTriggerKeyDown}
        ref={triggerRef}
        size="icon-sm"
        type="button"
        variant="outline"
      >
        <MoreHorizontalIcon className="size-4" />
      </Button>
      {open && typeof document !== 'undefined'
        ? createPortal(
            <div
              aria-label={`Actions for ${username}`}
              className="fixed z-50 max-h-[calc(100dvh-16px)] w-64 max-w-[calc(100vw-16px)] overflow-y-auto rounded-lg border border-border bg-popover p-1 text-popover-foreground shadow-lg outline-none"
              data-admin-user-actions-menu={username}
              data-menu-placement={position?.placement ?? 'bottom'}
              id={menuId}
              onKeyDown={handleMenuKeyDown}
              ref={menuRef}
              role="menu"
              style={{
                left: position?.left ?? 0,
                top: position?.top ?? 0,
                visibility: position === null ? 'hidden' : 'visible',
              }}
              tabIndex={-1}
            >
              {items.map((item, index) => {
                const reasonId =
                  item.disabled && item.disabledReason
                    ? `${baseId}-${item.id}-reason`
                    : undefined;
                return (
                  <Fragment key={item.id}>
                    {item.dividerBefore && (
                      <hr className="my-1 border-0 border-t border-border" />
                    )}
                    <button
                      aria-describedby={reasonId}
                      aria-label={item.ariaLabel}
                      className={cn(
                        'flex w-full flex-col items-start gap-0.5 rounded-md px-2.5 py-2 text-left text-sm transition-colors outline-none',
                        item.disabled
                          ? 'cursor-not-allowed text-muted-foreground opacity-65'
                          : item.destructive
                            ? 'cursor-pointer text-destructive hover:bg-destructive/10 focus-visible:bg-destructive/10 focus-visible:ring-2 focus-visible:ring-destructive/40'
                            : 'cursor-pointer text-popover-foreground hover:bg-muted focus-visible:bg-muted focus-visible:ring-2 focus-visible:ring-ring/60',
                      )}
                      data-admin-user-action={item.id}
                      disabled={item.disabled}
                      onClick={() => {
                        if (item.disabled) return;
                        triggerRef.current?.focus({ preventScroll: true });
                        onOpenChange(false);
                        item.onSelect();
                      }}
                      ref={(node) => {
                        itemRefs.current[index] = node;
                      }}
                      role="menuitem"
                      type="button"
                    >
                      <span className="leading-snug font-medium">
                        {item.label}
                      </span>
                      {item.disabled && item.disabledReason && (
                        <span
                          className="text-xs leading-snug font-normal wrap-break-word whitespace-normal text-muted-foreground"
                          id={reasonId}
                        >
                          {item.disabledReason}
                        </span>
                      )}
                    </button>
                  </Fragment>
                );
              })}
            </div>,
            document.body,
          )
        : null}
    </>
  );
}
