import type { ConsoleTab } from './types';

export interface ConsoleDeepLink {
  sessionId: string | null;
  tab: ConsoleTab;
}

/**
 * Parses the optional console deep-link query (`?session=<id>&tab=site-config`
 * or `?tab=data`). Unknown/missing values fall back safely to the default
 * Welcome screen / Chat tab so legacy `/admin/sessions/:id` bookmarks land on
 * the session's Site config tab while ordinary console URLs keep working.
 */
export function parseConsoleDeepLink(search: string): ConsoleDeepLink {
  const params = new URLSearchParams(search);
  const rawSessionId = params.get('session');
  const sessionId =
    rawSessionId !== null && rawSessionId.trim() !== ''
      ? rawSessionId.trim()
      : null;
  const rawTab = params.get('tab');
  const tab: ConsoleTab =
    rawTab === 'site-config'
      ? 'site-config'
      : rawTab === 'data'
        ? 'data'
        : rawTab === 'assets'
          ? 'assets'
          : rawTab === 'preview'
            ? 'preview'
            : 'chat';
  return { sessionId, tab };
}

/** Canonical console URL for a session's Site config tab. */
export function sessionSiteConfigPath(sessionId: string): string {
  return `/?session=${encodeURIComponent(sessionId)}&tab=site-config`;
}
