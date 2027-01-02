import { cn } from 'cn';
import { type ComponentPropsWithRef, useEffect, useRef, useState } from 'react';
import { EyeIcon, EyeOffIcon } from '@/features/console/components/Icons';

export interface PasswordInputProps
  extends Omit<ComponentPropsWithRef<'input'>, 'type'> {
  /** Optional controlled visibility state (defaults to hidden when omitted). */
  visible?: boolean;
  /** Callback fired when the user toggles visibility. */
  onVisibleChange?: (visible: boolean) => void;
  /** Accessible label when password is hidden (default: "Show password"). */
  showLabel?: string;
  /** Accessible label when password is visible (default: "Hide password"). */
  hideLabel?: string;
  /** Changing this value resets uncontrolled visibility back to hidden. */
  resetKey?: number | string;
  /** Optional className for the outer wrapper element. */
  containerClassName?: string;
  /** Optional className for the trailing show/hide button. */
  buttonClassName?: string;
}

/**
 * Accessible password input with an inline trailing show/hide eye button.
 *
 * - Always renders the toggle as `type="button"` (never submits enclosing forms).
 * - Defaults to hidden (`type="password"`) and resets to hidden when `resetKey`
 *   changes or when controlled visibility is reset by the parent form/modal.
 * - Preserves all native `<input>` attributes (`autoComplete`, `id`, `name`,
 *   `aria-invalid`, `aria-describedby`, `disabled`, `ref`, etc.).
 * - Provides a >=36x36px touch target and right input padding so typed text
 *   never overlaps the toggle button.
 */
export function PasswordInput({
  visible,
  onVisibleChange,
  showLabel = 'Show password',
  hideLabel = 'Hide password',
  resetKey,
  containerClassName,
  buttonClassName,
  className,
  disabled,
  value,
  ...inputProps
}: PasswordInputProps) {
  const [uncontrolledVisible, setUncontrolledVisible] = useState(false);
  const previousResetKeyRef = useRef(resetKey);
  const isControlled = visible !== undefined;
  const isVisible = isControlled ? visible : uncontrolledVisible;

  useEffect(() => {
    if (previousResetKeyRef.current === resetKey) return;
    previousResetKeyRef.current = resetKey;
    if (!isControlled) {
      setUncontrolledVisible(false);
    }
  }, [isControlled, resetKey]);

  const handleToggle = () => {
    const next = !isVisible;
    if (!isControlled) {
      setUncontrolledVisible(next);
    }
    onVisibleChange?.(next);
  };

  return (
    <div
      className={cn(
        'relative flex w-full min-w-0 items-center',
        containerClassName,
      )}
      data-password-input="true"
    >
      <input
        {...inputProps}
        className={cn(className, 'pr-11')}
        disabled={disabled}
        type={isVisible ? 'text' : 'password'}
        value={value}
      />
      <button
        aria-label={isVisible ? hideLabel : showLabel}
        aria-pressed={isVisible}
        className={cn(
          'absolute inset-y-0 right-0 inline-flex min-h-9 w-10 min-w-9 items-center justify-center rounded-r-md text-muted-foreground transition-colors outline-none hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:transition-none focus-visible:ring-inset disabled:pointer-events-none disabled:opacity-50',
          buttonClassName,
        )}
        data-password-toggle="true"
        disabled={disabled}
        onClick={handleToggle}
        type="button"
      >
        {isVisible ? (
          <EyeOffIcon className="size-4" />
        ) : (
          <EyeIcon className="size-4" />
        )}
      </button>
    </div>
  );
}
