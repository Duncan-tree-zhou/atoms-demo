import { SESSION_COLUMNS, type SessionColumnId } from '../session-columns';
import { ColumnsControl } from './ColumnsControl';

export interface SessionColumnsControlProps {
  visibleColumns: readonly SessionColumnId[];
  onToggle: (id: SessionColumnId) => void;
  onReset: () => void;
}

/**
 * Keyboard-accessible "Columns" popover for the Sessions table. Session and
 * Manage are shown as checked, disabled checkboxes and cannot be hidden.
 */
export function SessionColumnsControl({
  visibleColumns,
  onToggle,
  onReset,
}: SessionColumnsControlProps) {
  return (
    <ColumnsControl
      columns={SESSION_COLUMNS}
      dialogTitle="Show session columns"
      lockedNote="Session and Manage cannot be hidden."
      onReset={onReset}
      onToggle={onToggle}
      triggerLabel="Session columns"
      visibleColumns={visibleColumns}
    />
  );
}
