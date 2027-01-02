import { cn } from 'cn';
import { STARTER_TEMPLATES, type StarterTemplate } from '../starter-templates';
import { ChevronRightIcon } from './Icons';

export interface StarterTemplateGridProps {
  variant: 'welcome' | 'chat';
  templates?: readonly StarterTemplate[];
  disabled?: boolean;
  ariaDisabled?: boolean;
  ariaDescribedBy?: string;
  onSelect: (template: StarterTemplate) => void;
}

export function StarterTemplateGrid({
  variant,
  templates = STARTER_TEMPLATES,
  disabled = false,
  ariaDisabled = false,
  ariaDescribedBy,
  onSelect,
}: StarterTemplateGridProps) {
  const heading =
    variant === 'welcome'
      ? 'Start from a curated template'
      : 'Or try a starter template';
  const subheading =
    variant === 'welcome'
      ? 'Pick a starting point to open a session with a structured prompt ready to edit or send.'
      : 'Click a template to fill the composer — tweak it or press Enter to start building.';

  return (
    <section
      aria-label="Starter site templates"
      className="flex w-full min-w-0 flex-col gap-3 text-left"
      data-starter-templates={variant}
    >
      <div className="flex min-w-0 flex-col gap-0.5 text-center sm:text-left">
        <h2 className="text-sm font-semibold tracking-tight text-foreground">
          {heading}
        </h2>
        <p className="text-xs leading-relaxed text-pretty text-muted-foreground">
          {subheading}
        </p>
      </div>
      <div
        className={cn(
          'grid w-full min-w-0 grid-cols-1 gap-2.5 sm:grid-cols-2',
          variant === 'chat' && 'gap-2',
        )}
      >
        {templates.map((template) => (
          <button
            aria-describedby={ariaDescribedBy}
            aria-disabled={ariaDisabled ? 'true' : undefined}
            className={cn(
              'group flex w-full min-w-0 flex-col items-start gap-1.5 rounded-xl border border-border bg-card text-left shadow-xs transition-colors outline-none focus-visible:border-ring focus-visible:ring-2 focus-visible:ring-ring/60 disabled:cursor-not-allowed disabled:opacity-60',
              variant === 'welcome' ? 'p-3.5' : 'px-3.5 py-2.5',
              ariaDisabled
                ? 'cursor-not-allowed opacity-60'
                : 'hover:border-primary/40 hover:bg-muted/30',
            )}
            data-starter-template={template.id}
            disabled={disabled}
            key={template.id}
            onClick={() => onSelect(template)}
            type="button"
          >
            <div className="flex w-full min-w-0 items-center justify-between gap-2">
              <span className="inline-flex max-w-full items-center truncate rounded-full border border-border/80 bg-muted/70 px-2 py-0.5 text-[11px] font-medium text-muted-foreground">
                {template.category}
              </span>
              <ChevronRightIcon className="size-3.5 shrink-0 text-muted-foreground/70 transition-transform group-hover:translate-x-0.5 group-hover:text-foreground" />
            </div>
            <span className="w-full min-w-0 text-sm font-semibold wrap-break-word text-foreground">
              {template.title}
            </span>
            <span className="w-full min-w-0 text-xs leading-relaxed wrap-break-word text-muted-foreground">
              {template.summary}
            </span>
          </button>
        ))}
      </div>
    </section>
  );
}
