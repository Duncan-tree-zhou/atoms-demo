import { Button } from '@/UI/Base/button';
import { AtomsMark } from './AtomsLogo';
import { PlusIcon, SparkleIcon } from './Icons';

const steps = [
  'Describe the site you want to build in chat.',
  'Watch Atoms write and update the project live.',
  'Publish when you are ready to get a public URL.',
];

export function WelcomeScreen({
  hasSessions,
  creating,
  onNewSession,
}: {
  hasSessions: boolean;
  creating: boolean;
  onNewSession: () => void;
}) {
  return (
    <div className="flex min-h-0 flex-1 items-center justify-center overflow-y-auto px-6 py-10">
      <div className="flex w-full max-w-xl flex-col items-center gap-6 text-center">
        <div className="flex size-14 items-center justify-center rounded-2xl bg-primary text-primary-foreground shadow-sm">
          <AtomsMark className="size-8" />
        </div>
        <div className="flex flex-col gap-2">
          <h1
            className="text-3xl font-semibold tracking-tight text-balance outline-none"
            data-welcome-heading="true"
            tabIndex={-1}
          >
            Build a site with Atoms
          </h1>
          <p className="text-base leading-relaxed text-pretty text-muted-foreground">
            Chat with the Atoms agent to build a Vite + React site, then publish
            it to a public URL. No account needed.
          </p>
        </div>
        <Button
          disabled={creating}
          onClick={onNewSession}
          size="lg"
          type="button"
        >
          <PlusIcon className="size-4" />
          {creating ? 'Creating…' : 'Start a new session'}
        </Button>
        {hasSessions && (
          <p className="text-sm text-muted-foreground">
            Or pick an existing session from the sessions list.
          </p>
        )}
        <ul className="mt-2 grid w-full gap-2 text-left text-sm text-muted-foreground">
          {steps.map((step, index) => (
            <li
              className="flex items-center gap-3 rounded-xl border border-border bg-card px-4 py-3 shadow-xs"
              key={step}
            >
              <span className="flex size-6 shrink-0 items-center justify-center rounded-full bg-muted text-xs font-semibold text-foreground">
                {index + 1}
              </span>
              <span>{step}</span>
            </li>
          ))}
        </ul>
        <p className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
          <SparkleIcon className="size-3.5" />
          Publish is always manual — your live site updates only when you press
          Publish.
        </p>
      </div>
    </div>
  );
}
