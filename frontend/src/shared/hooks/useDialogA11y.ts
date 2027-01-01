import { type RefObject, useEffect } from 'react';

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

function getFocusableElements(container: HTMLElement): HTMLElement[] {
  return Array.from(
    container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
  ).filter((element) => element.getAttribute('aria-hidden') !== 'true');
}

export interface UseDialogA11yOptions {
  open: boolean;
  pending: boolean;
  dialogRef: RefObject<HTMLElement | null>;
  initialFocusRef?: RefObject<HTMLElement | null>;
  onClose: () => void;
}

/**
 * Shared accessible modal behavior:
 * - Captures previously focused element and restores it on close.
 * - Moves focus into the dialog (preferred element, first focusable, or container).
 * - Traps Tab / Shift+Tab inside the dialog.
 * - Closes on Escape unless a request is pending.
 */
export function useDialogA11y({
  open,
  pending,
  dialogRef,
  initialFocusRef,
  onClose,
}: UseDialogA11yOptions): void {
  useEffect(() => {
    if (!open) return;
    const dialog = dialogRef.current;
    if (!dialog) return;

    const previouslyFocused =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;

    const preferred = initialFocusRef?.current;
    if (preferred && !preferred.hasAttribute('disabled')) {
      preferred.focus();
    } else {
      const focusable = getFocusableElements(dialog);
      (focusable[0] ?? dialog).focus();
    }

    return () => {
      if (previouslyFocused?.isConnected) {
        previouslyFocused.focus();
      }
    };
  }, [dialogRef, initialFocusRef, open]);

  useEffect(() => {
    if (!open) return;
    const dialog = dialogRef.current;
    if (!dialog) return;

    const handleKeyDown = (event: KeyboardEvent) => {
      if (!dialog.isConnected) return;
      if (event.key === 'Escape') {
        if (!pending) {
          event.preventDefault();
          onClose();
        }
        return;
      }
      if (event.key !== 'Tab') return;
      const focusable = getFocusableElements(dialog);
      if (focusable.length === 0) {
        event.preventDefault();
        dialog.focus();
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (!first || !last) return;
      const active = document.activeElement;
      if (event.shiftKey) {
        if (active === first || !dialog.contains(active)) {
          event.preventDefault();
          last.focus();
        }
        return;
      }
      if (active === last || !dialog.contains(active)) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [dialogRef, onClose, open, pending]);
}
