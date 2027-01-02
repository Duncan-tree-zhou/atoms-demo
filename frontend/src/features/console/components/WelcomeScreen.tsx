import { useId } from 'react';
import { Button } from '@/UI/Base/button';
import type { StarterTemplate } from '../starter-templates';
import { AtomsMark } from './AtomsLogo';
import { PlusIcon, SparkleIcon } from './Icons';
import { StarterTemplateGrid } from './StarterTemplateGrid';

const steps = [
  'Describe the site you want to build in chat.',
  'Watch Aether write and update the project live.',
  'Publish when you are ready to get a public URL.',
];

export function WelcomeScreen({
  hasSessions,
  creating,
  limit,
  limitReached,
  limitMessage,
  onNewSession,
  onSelectTemplate,
}: {
  hasSessions: boolean;
  creating: boolean;
  limit: number;
  limitReached: boolean;
  limitMessage: string | null;
  onNewSession: () => void;
  onSelectTemplate?: (template: StarterTemplate) => void;
}) {
  const limitHintId = useId();
  return (
    <div className="relative flex min-h-0 flex-1 flex-col overflow-y-auto overscroll-y-contain px-4 py-8 sm:px-6 sm:py-10">
      <div className="mx-auto my-auto flex w-full max-w-2xl min-w-0 flex-col items-center gap-6 text-center">
        <div className="flex size-14 items-center justify-center rounded-2xl bg-primary text-primary-foreground shadow-sm">
          <AtomsMark className="size-8" />
        </div>
        <div className="flex max-w-xl flex-col gap-2">
          <h1
            className="text-3xl font-semibold tracking-tight text-balance outline-none"
            data-welcome-heading="true"
            tabIndex={-1}
          >
            Build a site with Aether
          </h1>
          <p className="text-base leading-relaxed text-pretty text-muted-foreground">
            Chat with the Aether agent to build a Vite + React site, then
            publish it to a public URL. Signing in with an Aether account is
            required to use the console.
          </p>
        </div>
        <div className="flex w-full flex-col items-center gap-3">
          <Button
            aria-describedby={limitReached ? limitHintId : undefined}
            aria-disabled={limitReached ? 'true' : 'false'}
            disabled={creating}
            onClick={onNewSession}
            size="lg"
            type="button"
          >
            <PlusIcon className="size-4" />
            {creating ? 'Creating…' : 'Start a new session'}
          </Button>
          {limitReached && (
            <p
              className="max-w-sm text-xs leading-relaxed wrap-break-word text-muted-foreground"
              id={limitHintId}
            >
              {`Up to ${limit} sessions can be retained. Delete an existing session first.`}
            </p>
          )}
          {limitMessage && (
            <div
              aria-atomic="true"
              aria-live="polite"
              className="max-w-md rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-sm leading-relaxed wrap-break-word text-foreground"
              data-session-limit-message="true"
              role="status"
            >
              {limitMessage}
            </div>
          )}
        </div>
        {hasSessions && (
          <p className="text-sm text-muted-foreground">
            Or pick an existing session from the sessions list.
          </p>
        )}
        <StarterTemplateGrid
          ariaDescribedBy={limitReached ? limitHintId : undefined}
          ariaDisabled={limitReached}
          disabled={creating}
          onSelect={(template) => {
            if (onSelectTemplate) {
              onSelectTemplate(template);
            } else {
              onNewSession();
            }
          }}
          variant="welcome"
        />
        <ul className="grid w-full grid-cols-1 gap-2 text-left text-xs text-muted-foreground sm:grid-cols-3">
          {steps.map((step, index) => (
            <li
              className="flex items-start gap-2.5 rounded-xl border border-border/80 bg-muted/20 px-3.5 py-2.5"
              key={step}
            >
              <span className="flex size-5 shrink-0 items-center justify-center rounded-full bg-muted text-[11px] font-semibold text-foreground">
                {index + 1}
              </span>
              <span className="min-w-0 leading-relaxed">{step}</span>
            </li>
          ))}
        </ul>
        <p className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
          <SparkleIcon className="size-3.5 shrink-0" />
          Publish is always manual — your live site updates only when you press
          Publish.
        </p>
      </div>
    </div>
  );
}
