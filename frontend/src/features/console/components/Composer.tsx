import { cn } from 'cn';
import {
  type FormEvent,
  type KeyboardEvent,
  type RefObject,
  useId,
  useState,
} from 'react';
import { Button } from '@/UI/Base/button';
import { Label } from '@/UI/Base/label';
import { SendIcon, StopIcon } from './Icons';

type ComposerProps = {
  disabled: boolean;
  isTurnActive: boolean;
  cancelDisabled: boolean;
  cancelRequested: boolean;
  hint: string;
  placeholder?: string;
  textareaRef?: RefObject<HTMLTextAreaElement | null>;
  onSend: (text: string) => boolean;
  onCancel: () => void;
};

export function Composer({
  disabled,
  isTurnActive,
  cancelDisabled,
  cancelRequested,
  hint,
  placeholder = 'Describe the site you want to build…',
  textareaRef,
  onSend,
  onCancel,
}: ComposerProps) {
  const id = useId();
  const [draft, setDraft] = useState('');
  const canSend = !disabled && draft.trim() !== '';

  const submit = () => {
    if (!canSend) return;
    const trimmed = draft.trim();
    if (trimmed === '') return;
    if (onSend(trimmed)) setDraft('');
  };

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    submit();
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key !== 'Enter' || event.shiftKey) return;
    if (event.nativeEvent.isComposing) return;
    event.preventDefault();
    submit();
  };

  return (
    <form
      className="border-t border-border bg-background px-4 py-3 sm:px-6"
      onSubmit={handleSubmit}
    >
      <div className="mx-auto flex max-w-3xl flex-col gap-2">
        <Label className="sr-only" htmlFor={id}>
          Message
        </Label>
        <div
          className={cn(
            'flex flex-col gap-2 rounded-xl border border-input bg-card p-2 shadow-xs transition-shadow focus-within:border-ring focus-within:ring-3 focus-within:ring-ring/30',
            disabled && 'bg-muted/40',
          )}
        >
          <textarea
            aria-describedby={`${id}-hint`}
            className="max-h-40 min-h-16 w-full resize-none bg-transparent px-1.5 py-1.5 text-sm leading-relaxed text-foreground outline-none placeholder:text-muted-foreground disabled:cursor-not-allowed disabled:opacity-60"
            disabled={disabled}
            id={id}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={handleKeyDown}
            placeholder={placeholder}
            ref={textareaRef}
            rows={2}
            value={draft}
          />
          <div className="flex items-center justify-between gap-2">
            <p
              className="px-1.5 text-xs text-muted-foreground"
              id={`${id}-hint`}
            >
              {hint}
            </p>
            <div className="flex shrink-0 items-center gap-2">
              {isTurnActive && (
                <Button
                  disabled={cancelDisabled}
                  onClick={onCancel}
                  size="sm"
                  type="button"
                  variant="outline"
                >
                  <StopIcon className="size-3.5" />
                  {cancelRequested ? 'Cancelling…' : 'Cancel'}
                </Button>
              )}
              <Button disabled={!canSend} size="sm" type="submit">
                <SendIcon className="size-3.5" />
                Send
              </Button>
            </div>
          </div>
        </div>
      </div>
    </form>
  );
}
