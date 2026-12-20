import { useEffect, useId, useRef } from 'react';
import type { ConsoleApi } from '@/features/console/api';
import { CloseIcon } from '@/features/console/components/Icons';
import type { SessionStatus } from '@/features/console/types';
import { Button } from '@/UI/Base/button';
import { ShareKitContent } from './ShareKitContent';

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

function getFocusableElements(container: HTMLElement): HTMLElement[] {
  return Array.from(
    container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
  ).filter((element) => element.getAttribute('aria-hidden') !== 'true');
}

export interface ShareKitDialogProps {
  sessionId: string;
  sessionTitle?: string | null;
  sessionStatus?: SessionStatus | null;
  api?: ConsoleApi;
  refreshKey?: string | number;
  onClose: () => void;
}

export function ShareKitDialog({
  sessionId,
  sessionTitle = null,
  sessionStatus = null,
  api,
  refreshKey,
  onClose,
}: ShareKitDialogProps) {
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const headingRef = useRef<HTMLHeadingElement | null>(null);
  const titleId = useId();
  const descriptionId = useId();
  const onCloseRef = useRef(onClose);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    const previouslyFocused =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    const initialHeading = headingRef.current;
    const initialFocusable = getFocusableElements(dialog);
    const initialTarget =
      initialHeading?.isConnected === true
        ? initialHeading
        : (initialFocusable[0] ?? dialog);
    initialTarget.focus();

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        onCloseRef.current();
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
      const active =
        document.activeElement instanceof HTMLElement
          ? document.activeElement
          : null;
      const activeIndex = active === null ? -1 : focusable.indexOf(active);
      if (event.shiftKey) {
        if (activeIndex <= 0) {
          event.preventDefault();
          last.focus();
        }
        return;
      }
      if (activeIndex === -1 || activeIndex === focusable.length - 1) {
        event.preventDefault();
        first.focus();
      }
    };

    const focusIfPossible = (element: HTMLElement | null): boolean => {
      if (!element?.isConnected) return false;
      element.focus();
      return document.activeElement === element;
    };

    const restoreFallback = (): boolean => {
      const selectors = [
        '[data-share-kit-trigger]',
        '[data-console-main]',
        'main',
      ];
      for (const selector of selectors) {
        for (const candidate of document.querySelectorAll<HTMLElement>(
          selector,
        )) {
          if (focusIfPossible(candidate)) return true;
        }
      }
      return false;
    };

    const restoreFocus = () => {
      if (previouslyFocused?.isConnected) {
        if (document.activeElement !== previouslyFocused) {
          previouslyFocused.focus();
        }
        return;
      }
      restoreFallback();
    };

    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
      restoreFocus();
      queueMicrotask(restoreFocus);
    };
  }, []);

  const subtitle =
    sessionTitle !== null && sessionTitle.trim() !== ''
      ? `${sessionTitle.trim()} · ${sessionId}`
      : sessionId;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-3 sm:p-6">
      <button
        aria-label="Close share dialog overlay"
        className="absolute inset-0 bg-foreground/40"
        onClick={onClose}
        type="button"
      />
      <div
        aria-describedby={descriptionId}
        aria-labelledby={titleId}
        aria-modal="true"
        className="relative z-10 flex max-h-[90dvh] w-full max-w-4xl min-w-0 flex-col overflow-hidden rounded-xl border border-border bg-background text-foreground shadow-xl outline-none"
        ref={dialogRef}
        role="dialog"
        tabIndex={-1}
      >
        <div className="flex items-start justify-between gap-3 border-b border-border px-4 py-2.5 sm:px-5">
          <div className="flex min-w-0 flex-col gap-0.5">
            <h2
              className="text-base font-semibold tracking-tight outline-none"
              id={titleId}
              ref={headingRef}
              tabIndex={-1}
            >
              Share &amp; QR
            </h2>
            <p
              className="min-w-0 truncate text-xs text-muted-foreground"
              id={descriptionId}
            >
              {subtitle}
            </p>
          </div>
          <Button
            aria-label="Close share dialog"
            onClick={onClose}
            size="icon-sm"
            type="button"
            variant="ghost"
          >
            <CloseIcon />
          </Button>
        </div>
        <div className="relative min-h-0 min-w-0 flex-1 overflow-y-auto overscroll-y-contain px-4 py-3.5 sm:px-5">
          <ShareKitContent
            api={api}
            refreshKey={refreshKey}
            sessionId={sessionId}
            sessionStatus={sessionStatus}
            sessionTitle={sessionTitle}
          />
        </div>
      </div>
    </div>
  );
}
