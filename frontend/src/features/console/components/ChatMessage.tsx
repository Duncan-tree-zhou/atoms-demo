import { cn } from 'cn';
import type { Message } from '../types';

export function ChatMessage({ message }: { message: Message }) {
  const isUser = message.role === 'user';
  return (
    <article
      aria-label={isUser ? 'Your message' : 'Atoms message'}
      className={cn('flex w-full', isUser ? 'justify-end' : 'justify-start')}
    >
      <div
        className={cn(
          'flex max-w-[85%] min-w-0 flex-col gap-1 rounded-2xl px-4 py-2.5 text-sm shadow-xs ring-1 sm:max-w-[75%]',
          isUser
            ? 'rounded-br-sm bg-primary text-primary-foreground ring-primary/20'
            : 'rounded-bl-sm bg-card text-card-foreground ring-foreground/10',
        )}
      >
        <span
          className={cn(
            'text-xs font-medium',
            isUser ? 'text-primary-foreground/75' : 'text-muted-foreground',
          )}
        >
          {isUser ? 'You' : 'Atoms'}
        </span>
        <p className="leading-relaxed wrap-break-word whitespace-pre-wrap">
          {message.content}
        </p>
      </div>
    </article>
  );
}

export function StreamingMessage({ text }: { text: string }) {
  return (
    <article
      aria-label="Atoms is responding"
      className="flex w-full justify-start"
    >
      <div className="flex max-w-[85%] min-w-0 flex-col gap-1 rounded-2xl rounded-bl-sm bg-card px-4 py-2.5 text-sm text-card-foreground shadow-xs ring-1 ring-foreground/10 sm:max-w-[75%]">
        <span className="text-xs font-medium text-muted-foreground">Atoms</span>
        <p className="leading-relaxed wrap-break-word whitespace-pre-wrap">
          {text}
          <span
            aria-hidden="true"
            className="ml-0.5 inline-block h-4 w-1.5 translate-y-0.5 rounded-xs bg-primary motion-safe:animate-pulse"
          />
        </p>
      </div>
    </article>
  );
}

export function TypingIndicator() {
  return (
    <div
      aria-label="Atoms is working"
      className="flex w-full justify-start"
      role="status"
    >
      <div className="flex items-center gap-1.5 rounded-2xl rounded-bl-sm bg-card px-4 py-3 shadow-xs ring-1 ring-foreground/10">
        <span
          aria-hidden="true"
          className="size-1.5 rounded-full bg-muted-foreground motion-safe:animate-bounce"
        />
        <span
          aria-hidden="true"
          className="size-1.5 rounded-full bg-muted-foreground [animation-delay:120ms] motion-safe:animate-bounce"
        />
        <span
          aria-hidden="true"
          className="size-1.5 rounded-full bg-muted-foreground [animation-delay:240ms] motion-safe:animate-bounce"
        />
        <span className="sr-only">Atoms is working…</span>
      </div>
    </div>
  );
}
