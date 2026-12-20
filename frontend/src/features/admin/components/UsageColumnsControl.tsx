import { USAGE_COLUMNS, type UsageColumnId } from '../usage-columns';
import { ColumnsControl } from './ColumnsControl';

export interface UsageColumnsControlProps {
  visibleColumns: readonly UsageColumnId[];
  onToggle: (id: UsageColumnId) => void;
  onReset: () => void;
}

/**
 * Keyboard-accessible "Columns" popover for the Token usage table. Session is
 * shown as a checked, disabled checkbox and cannot be hidden.
 */
export function UsageColumnsControl({
  visibleColumns,
  onToggle,
  onReset,
}: UsageColumnsControlProps) {
  return (
    <ColumnsControl
      columns={USAGE_COLUMNS}
      dialogTitle="Show token usage columns"
      lockedNote="Session cannot be hidden."
      onReset={onReset}
      onToggle={onToggle}
      triggerLabel="Token usage columns"
      visibleColumns={visibleColumns}
    />
  );
}
