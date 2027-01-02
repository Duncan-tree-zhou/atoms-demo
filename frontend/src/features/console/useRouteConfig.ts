import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { SessionRouteConfig } from '@/features/console/admin-types';
import { type ConsoleApi, consoleApi } from '@/features/console/api';
import {
  ConsoleApiError,
  describeConsoleError,
  isAbortError,
  isSessionNotFoundError,
  isUnauthorizedError,
} from '@/features/console/errors';
import {
  isDeletionStatus,
  type Session,
  type SessionStatus,
} from '@/features/console/types';
import {
  cleanBaselineNames,
  isRouteConfigDirty,
  limitRouteConfig,
  MAX_CUSTOM_ROUTE_NAMES,
  orderedRouteNames,
  ROUTE_CONFLICT_MESSAGE,
  ROUTE_DELETING_MESSAGE,
  ROUTE_INVALID_REQUEST_FALLBACK_MESSAGE,
  ROUTE_SAVE_GENERIC_MESSAGE,
  ROUTE_SAVE_NETWORK_MESSAGE,
  ROUTE_SAVED_MESSAGE,
  ROUTE_SESSION_UNAVAILABLE_MESSAGE,
  type RouteNameRow,
  type RouteValidationResult,
  validateRouteRows,
} from './route-config';

export type RouteConfigLoadState = 'loading' | 'ready' | 'error' | 'not_found';

export interface RouteSaveError {
  code: string | null;
  message: string;
}

export interface UseRouteConfigOptions {
  /**
   * Live session metadata from the console (selected session/chat state).
   * When provided it takes precedence over the best-effort metadata fetch so
   * title/status stay in sync with the open session (e.g. deletion status).
   */
  session?: Session | null;
  /** Called with the normalized route config whenever a save succeeds. */
  onConfigSaved?: (config: SessionRouteConfig) => void;
}

export interface UseRouteConfigResult {
  state: RouteConfigLoadState;
  config: SessionRouteConfig | null;
  session: Session | null;
  loadError: string | null;
  rows: RouteNameRow[];
  savedNames: string[];
  validation: RouteValidationResult;
  dirty: boolean;
  saving: boolean;
  saveError: RouteSaveError | null;
  savedNotice: string | null;
  deletionStatus: SessionStatus | null;
  deletionDisabled: boolean;
  atMaxRoutes: boolean;
  legacyTruncated: boolean;
  retry: () => void;
  addRow: () => void;
  updateRow: (id: string, value: string) => void;
  removeRow: (id: string) => void;
  cancel: () => void;
  save: () => Promise<void>;
}

export function mapRouteSaveError(error: unknown): RouteSaveError {
  if (!(error instanceof ConsoleApiError)) {
    return { code: null, message: ROUTE_SAVE_GENERIC_MESSAGE };
  }
  const code = error.code;
  if (code === 'route_name_conflict') {
    return { code, message: ROUTE_CONFLICT_MESSAGE };
  }
  if (code === 'invalid_request' || error.status === 400) {
    const serverMessage = error.serverMessage?.trim() ?? '';
    return {
      code: 'invalid_request',
      message:
        serverMessage === ''
          ? ROUTE_INVALID_REQUEST_FALLBACK_MESSAGE
          : serverMessage,
    };
  }
  if (code === 'session_not_found' || error.status === 404) {
    return {
      code: 'session_not_found',
      message: ROUTE_SESSION_UNAVAILABLE_MESSAGE,
    };
  }
  if (code === 'session_deleting') {
    return { code, message: ROUTE_DELETING_MESSAGE };
  }
  if (code === 'network_error' || error.status === 0) {
    return { code: 'network_error', message: ROUTE_SAVE_NETWORK_MESSAGE };
  }
  return { code, message: ROUTE_SAVE_GENERIC_MESSAGE };
}

export function useRouteConfig(
  sessionId: string,
  api: ConsoleApi = consoleApi,
  options: UseRouteConfigOptions = {},
): UseRouteConfigResult {
  const providedSession = options.session ?? null;
  const onConfigSavedRef = useRef(options.onConfigSaved);
  useEffect(() => {
    onConfigSavedRef.current = options.onConfigSaved;
  }, [options.onConfigSaved]);
  const [state, setState] = useState<RouteConfigLoadState>('loading');
  const [config, setConfig] = useState<SessionRouteConfig | null>(null);
  const [fetchedSession, setFetchedSession] = useState<Session | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [rows, setRows] = useState<RouteNameRow[]>([]);
  const [savedNames, setSavedNames] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<RouteSaveError | null>(null);
  const [savedNotice, setSavedNotice] = useState<string | null>(null);
  const [serverDeleting, setServerDeleting] = useState(false);
  const [legacyTruncated, setLegacyTruncated] = useState(false);

  const mountedRef = useRef(true);
  const loadCycleRef = useRef(0);
  const loadAbortRef = useRef<AbortController | null>(null);
  const saveAbortRef = useRef<AbortController | null>(null);
  const savingRef = useRef(false);
  const rowCounterRef = useRef(0);

  const nextRowId = useCallback((): string => {
    rowCounterRef.current += 1;
    return `route-name-${rowCounterRef.current}`;
  }, []);

  const rowsFromNames = useCallback(
    (names: string[]): RouteNameRow[] =>
      names.map((value) => ({ id: nextRowId(), value })),
    [nextRowId],
  );

  const load = useCallback(async (): Promise<void> => {
    loadAbortRef.current?.abort();
    saveAbortRef.current?.abort();
    savingRef.current = false;
    const controller = new AbortController();
    loadAbortRef.current = controller;
    const cycle = loadCycleRef.current + 1;
    loadCycleRef.current = cycle;
    const requestedSessionId = sessionId;

    setState('loading');
    setLoadError(null);
    setConfig(null);
    setFetchedSession(null);
    setRows([]);
    setSavedNames([]);
    setSaving(false);
    setSaveError(null);
    setSavedNotice(null);
    setServerDeleting(false);
    setLegacyTruncated(false);

    void api.getSession(requestedSessionId, controller.signal).then(
      (fetched) => {
        if (!mountedRef.current || cycle !== loadCycleRef.current) {
          return;
        }
        setFetchedSession(fetched);
      },
      () => {
        // Session metadata (title/status) is best-effort and non-blocking.
      },
    );

    try {
      const fetchedConfig = await api.getSessionConfig(
        requestedSessionId,
        controller.signal,
      );
      if (!mountedRef.current || cycle !== loadCycleRef.current) {
        return;
      }
      const limited = limitRouteConfig(fetchedConfig);
      setConfig(limited.config);
      const baseline = cleanBaselineNames(limited.config.route_names);
      setSavedNames(baseline);
      setRows(rowsFromNames(limited.config.route_names));
      setLegacyTruncated(limited.legacyTruncated);
      setState('ready');
      setLoadError(null);
    } catch (caught) {
      if (
        !mountedRef.current ||
        cycle !== loadCycleRef.current ||
        controller.signal.aborted ||
        isAbortError(caught)
      ) {
        return;
      }
      if (isUnauthorizedError(caught)) return;
      if (
        isSessionNotFoundError(caught) ||
        (caught instanceof ConsoleApiError && caught.status === 404)
      ) {
        setState('not_found');
        setLoadError(null);
        return;
      }
      setState('error');
      setLoadError(describeConsoleError(caught));
    }
  }, [api, rowsFromNames, sessionId]);

  useEffect(() => {
    mountedRef.current = true;
    void load();
    return () => {
      mountedRef.current = false;
      loadCycleRef.current += 1;
      loadAbortRef.current?.abort();
      loadAbortRef.current = null;
      saveAbortRef.current?.abort();
      saveAbortRef.current = null;
      savingRef.current = false;
    };
  }, [load]);

  const session = providedSession ?? fetchedSession;
  const deletionStatus: SessionStatus | null =
    session && isDeletionStatus(session.status)
      ? session.status
      : serverDeleting
        ? 'deleting'
        : null;
  const deletionDisabled = deletionStatus !== null;

  const validation = useMemo(() => validateRouteRows(rows), [rows]);
  const dirty = useMemo(
    () => isRouteConfigDirty(rows, savedNames),
    [rows, savedNames],
  );
  const atMaxRoutes = rows.length >= MAX_CUSTOM_ROUTE_NAMES;

  const clearFeedback = useCallback(() => {
    setSavedNotice(null);
    setSaveError(null);
  }, []);

  const addRow = useCallback(() => {
    if (deletionDisabled || savingRef.current) return;
    if (rows.length >= MAX_CUSTOM_ROUTE_NAMES) return;
    clearFeedback();
    setRows((current) => {
      if (current.length >= MAX_CUSTOM_ROUTE_NAMES) return current;
      return [...current, { id: nextRowId(), value: '' }];
    });
  }, [clearFeedback, deletionDisabled, nextRowId, rows.length]);

  const updateRow = useCallback(
    (id: string, value: string) => {
      if (deletionDisabled || savingRef.current) return;
      clearFeedback();
      setRows((current) =>
        current.map((row) => (row.id === id ? { ...row, value } : row)),
      );
    },
    [clearFeedback, deletionDisabled],
  );

  const removeRow = useCallback(
    (id: string) => {
      if (deletionDisabled || savingRef.current) return;
      clearFeedback();
      setRows((current) => current.filter((row) => row.id !== id));
    },
    [clearFeedback, deletionDisabled],
  );

  const cancel = useCallback(() => {
    if (deletionDisabled || savingRef.current) return;
    setRows(rowsFromNames(savedNames));
    setSaveError(null);
    setSavedNotice(null);
    setSaving(false);
  }, [deletionDisabled, rowsFromNames, savedNames]);

  const save = useCallback(async (): Promise<void> => {
    if (state !== 'ready' || savingRef.current || deletionDisabled) return;
    if (validation.hasErrors) return;
    const normalizedNames = orderedRouteNames(rows);
    if (normalizedNames.length > MAX_CUSTOM_ROUTE_NAMES) return;
    savingRef.current = true;
    setSaving(true);
    setSaveError(null);
    setSavedNotice(null);
    saveAbortRef.current?.abort();
    const controller = new AbortController();
    saveAbortRef.current = controller;
    try {
      const updated = await api.updateSessionConfig(
        sessionId,
        normalizedNames,
        controller.signal,
      );
      if (!mountedRef.current || controller.signal.aborted) {
        return;
      }
      const limited = limitRouteConfig(updated);
      setConfig(limited.config);
      const baseline = cleanBaselineNames(limited.config.route_names);
      setSavedNames(baseline);
      setRows(rowsFromNames(limited.config.route_names));
      setLegacyTruncated(limited.legacyTruncated);
      setServerDeleting(false);
      setSaveError(null);
      setSavedNotice(ROUTE_SAVED_MESSAGE);
      setSaving(false);
      savingRef.current = false;
      onConfigSavedRef.current?.(limited.config);
    } catch (caught) {
      if (
        !mountedRef.current ||
        controller.signal.aborted ||
        isAbortError(caught)
      ) {
        return;
      }
      if (isUnauthorizedError(caught)) {
        setSaving(false);
        savingRef.current = false;
        return;
      }
      const mapped = mapRouteSaveError(caught);
      if (mapped.code === 'session_deleting') {
        setServerDeleting(true);
      }
      setSaveError(mapped);
      setSaving(false);
      savingRef.current = false;
    }
  }, [
    api,
    deletionDisabled,
    rows,
    rowsFromNames,
    sessionId,
    state,
    validation.hasErrors,
  ]);

  const retry = useCallback(() => {
    void load();
  }, [load]);

  return {
    state,
    config,
    session,
    loadError,
    rows,
    savedNames,
    validation,
    dirty,
    saving,
    saveError,
    savedNotice,
    deletionStatus,
    deletionDisabled,
    atMaxRoutes,
    legacyTruncated,
    retry,
    addRow,
    updateRow,
    removeRow,
    cancel,
    save,
  };
}
