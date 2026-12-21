import { cn } from 'cn';

export function AtomsMark({ className }: { className?: string }) {
  return (
    <svg
      aria-hidden="true"
      className={cn('shrink-0', className)}
      fill="none"
      focusable="false"
      viewBox="0 0 32 32"
      xmlns="http://www.w3.org/2000/svg"
    >
      <title>Aether</title>
      <circle cx="16" cy="16" r="2.4" fill="currentColor" />
      <ellipse
        cx="16"
        cy="16"
        rx="12"
        ry="4.5"
        stroke="currentColor"
        strokeWidth="1.6"
        transform="rotate(30 16 16)"
      />
      <ellipse
        cx="16"
        cy="16"
        rx="12"
        ry="4.5"
        stroke="currentColor"
        strokeWidth="1.6"
        transform="rotate(-30 16 16)"
      />
      <circle cx="25.06" cy="10.44" r="1.5" fill="currentColor" />
      <circle cx="6.94" cy="21.56" r="1.5" fill="currentColor" />
    </svg>
  );
}

export function AtomsWordmark({
  className,
  markClassName,
  labelClassName,
}: {
  className?: string;
  markClassName?: string;
  labelClassName?: string;
}) {
  return (
    <span className={cn('inline-flex items-center gap-2', className)}>
      <AtomsMark className={cn('size-6 text-primary', markClassName)} />
      <span
        className={cn('text-base font-semibold tracking-tight', labelClassName)}
      >
        Aether
      </span>
    </span>
  );
}
