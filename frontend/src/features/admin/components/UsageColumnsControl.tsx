import { useEffect, useId, useRef, useState } from 'react';
import { Button } from '@/UI/Base/button';
import {
  getToggleableUsageColumns,
  isUsageColumnLocked,
  USAGE_COLUMNS,
  type UsageColumnId,
} from '../usage-columns';

export interface UsageColumnsControlProps {
  visibleColumns: readonly UsageColumnId[];
  onToggle: (id: UsageColumnId) => void;
  onReset: () => void;
}

/**
 * Keyboard-accessible "Columns" popover for the Token usage table.
 *
 * Session is shown as a checked, disabled checkbox and cannot be hidden. The
 * panel stays in normal DOM order after the trigger so Tab moves into the
 * checkboxes, Escape closes it and returns focus to the trigger, and clicking
 * outside dismisses it.
 */
export function UsageColumnsControl({
  visibleColumns,
  onToggle,
  onReset,
}: UsageColumnsControlProps) {
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const wrapperRef = useRef<HTMLDivElement>(null);
  const baseId = useId();
  const panelId = `${baseId}-panel`;
  const headingId = `${baseId}-heading`;
  const lockedNoteId = `${baseId}-locked-note`;
  const toggleableColumns = getToggleableUsageColumns();

  useEffect(() => {
    if (!open) return;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      setOpen(false);
      triggerRef.current?.focus();
    };
    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target;
      if (!(target instanceof Node)) return;
      if (wrapperRef.current?.contains(target)) return;
      setOpen(false);
    };
    document.addEventListener('keydown', handleKeyDown);
    document.addEventListener('pointerdown', handlePointerDown);
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
      document.removeEventListener('pointerdown', handlePointerDown);
    };
  }, [open]);

  return (
    <div className="relative ml-auto" ref={wrapperRef}>
      <Button
        aria-controls={open ? panelId : undefined}
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={() => setOpen((current) => !current)}
        ref={triggerRef}
        size="sm"
        type="button"
        variant="outline"
      >
        Columns
      </Button>
      {open && (
        <div
          aria-labelledby={headingId}
          className="absolute top-full right-0 z-30 mt-2 w-64 max-w-[calc(100vw-2rem)] rounded-lg border border-border bg-popover p-3 text-popover-foreground shadow-lg"
          id={panelId}
          role="dialog"
        >
          <p
            className="text-xs font-semibold tracking-wide text-muted-foreground uppercase"
            id={headingId}
          >
            Show columns
          </p>
          <ul className="mt-2 flex flex-col gap-0.5">
            {USAGE_COLUMNS.map((column) => {
              const locked = isUsageColumnLocked(column.id);
              const checked = locked || visibleColumns.includes(column.id);
              const checkboxId = `${baseId}-column-${column.id}`;
              return (
                <li key={column.id}>
                  <label
                    className="flex cursor-pointer items-center gap-2 rounded-sm px-1 py-1 text-sm text-foreground select-none focus-within:bg-muted focus-within:ring-2 focus-within:ring-ring/60 hover:bg-muted"
                    htmlFor={checkboxId}
                  >
                    <input
                      aria-describedby={locked ? lockedNoteId : undefined}
                      checked={checked}
                      className="size-4 shrink-0 accent-primary outline-none focus-visible:ring-2 focus-visible:ring-ring/60"
                      disabled={locked}
                      id={checkboxId}
                      onChange={() => onToggle(column.id)}
                      type="checkbox"
                    />
                    <span className="min-w-0 flex-1">{column.label}</span>
                    {locked && (
                      <span className="shrink-0 text-xs text-muted-foreground">
                        Always shown
                      </span>
                    )}
                  </label>
                </li>
              );
            })}
          </ul>
          <div className="mt-2 flex flex-col gap-1 border-t border-border pt-2">
            <p
              className="text-xs leading-relaxed text-muted-foreground"
              id={lockedNoteId}
            >
              Session cannot be hidden.
            </p>
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs text-muted-foreground">
                {toggleableColumns.length} optional columns
              </span>
              <Button onClick={onReset} size="xs" type="button" variant="ghost">
                Reset to defaults
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
