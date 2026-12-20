import { useCallback, useId, useState } from 'react';
import type { ConsoleApi } from '@/features/console/api';
import { ShareIcon } from '@/features/console/components/Icons';
import { isDeletionStatus, type SessionStatus } from '@/features/console/types';
import { Button } from '@/UI/Base/button';
import { ShareKitDialog } from './ShareKitDialog';

export interface ShareKitSectionProps {
  sessionId: string;
  sessionTitle?: string | null;
  sessionStatus?: SessionStatus | null;
  api?: ConsoleApi;
  refreshKey?: string | number;
}

const sectionClassName =
  'flex min-w-0 flex-col gap-4 rounded-xl border border-border bg-card p-4 shadow-xs';

/**
 * Session Site config Share & QR section: exposes the reusable Share & QR
 * dialog so custom route aliases can be shared right after configuring them.
 */
export function ShareKitSection({
  sessionId,
  sessionTitle = null,
  sessionStatus = null,
  api,
  refreshKey,
}: ShareKitSectionProps) {
  const headingId = useId();
  const [open, setOpen] = useState(false);
  const openDialog = useCallback(() => setOpen(true), []);
  const closeDialog = useCallback(() => setOpen(false), []);
  const unavailable = isDeletionStatus(sessionStatus ?? undefined);

  return (
    <section aria-labelledby={headingId} className={sectionClassName}>
      <div className="flex min-w-0 flex-col gap-1">
        <h2 className="text-lg font-semibold tracking-tight" id={headingId}>
          Share &amp; QR
        </h2>
        <p className="text-sm leading-relaxed text-muted-foreground">
          Share the default route or a saved custom alias with a copyable link,
          share text, and a downloadable QR code.
        </p>
      </div>
      {unavailable ? (
        <p
          className="rounded-lg border border-warning/40 bg-warning/10 px-3 py-2 text-sm leading-relaxed wrap-break-word text-foreground"
          data-share-deletion-note="true"
        >
          Share kit is unavailable while this session is in deletion.
        </p>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <Button
            aria-haspopup="dialog"
            data-share-kit-trigger="true"
            onClick={openDialog}
            size="sm"
            type="button"
            variant="outline"
          >
            <ShareIcon className="size-3.5" />
            Share &amp; QR
          </Button>
        </div>
      )}
      {open && !unavailable && (
        <ShareKitDialog
          api={api}
          onClose={closeDialog}
          refreshKey={refreshKey}
          sessionId={sessionId}
          sessionStatus={sessionStatus}
          sessionTitle={sessionTitle}
        />
      )}
    </section>
  );
}
