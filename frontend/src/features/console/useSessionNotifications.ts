import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { type ConsoleApi, consoleApi } from './api';
import {
  describeConsoleError,
  isAbortError,
  isSessionNotFoundError,
  isUnauthorizedError,
} from './errors';
import {
  buildNotificationsPutBody,
  draftToPutBody,
  isNotificationsDirty,
  mapNotificationSaveError,
  NOTIFICATION_SAVED_MESSAGE,
  type NotificationDraft,
  type NotificationForm,
  type NotificationSavedEnabledWhileUnavailable,
  type NotificationSaveError,
  type NotificationValidation,
  type NotificationWebhookRow,
  notificationsToDraft,
  validateNotificationForm,
} from './notifications';
import {
  isDeletionStatus,
  type NotificationAvailability,
  type NotificationsPutBody,
  type SessionNotifications,
  type SessionStatus,
} from './types';

export type NotificationsLoadState =
  'idle' | 'loading' | 'ready' | 'error' | 'not_found';

const EMPTY_FORM: NotificationForm = {
  webhooks: [],
  email: { enabled: false, recipients: [] },
  telegram: { enabled: false, chat_ids: [] },
};

const DEFAULT_AVAILABILITY: NotificationAvailability = {
  webhook: true,
  email: false,
  telegram: false,
};

export interface UseSessionNotificationsParams {
  sessionId: string;
  open: boolean;
  sessionStatus?: SessionStatus | null;
  api?: ConsoleApi;
}

export interface UseSessionNotificationsResult {
  state: NotificationsLoadState;
  notifications: SessionNotifications | null;
  available: NotificationAvailability;
  form: NotificationForm;
  validation: NotificationValidation;
  dirty: boolean;
  saving: boolean;
  loadError: string | null;
  saveError: NotificationSaveError | null;
  savedNotice: string | null;
  deletionStatus: SessionStatus | null;
  deletionDisabled: boolean;
  savedEnabledWhileUnavailable: NotificationSavedEnabledWhileUnavailable;
  atMaxWebhooks: boolean;
  atMaxRecipients: boolean;
  atMaxChatIds: boolean;
  retry: () => void;
  save: () => Promise<void>;
  cancel: () => void;
  addWebhook: () => void;
  updateWebhook: (id: string, patch: Partial<NotificationWebhookRow>) => void;
  removeWebhook: (id: string) => void;
  addRecipient: () => void;
  updateRecipient: (id: string, value: string) => void;
  removeRecipient: (id: string) => void;
  setEmailEnabled: (enabled: boolean) => void;
  addChatId: () => void;
  updateChatId: (id: string, value: string) => void;
  removeChatId: (id: string) => void;
  setTelegramEnabled: (enabled: boolean) => void;
}

export function useSessionNotifications({
  sessionId,
  open,
  sessionStatus = null,
  api = consoleApi,
}: UseSessionNotificationsParams): UseSessionNotificationsResult {
  const [state, setState] = useState<NotificationsLoadState>('idle');
  const [notifications, setNotifications] =
    useState<SessionNotifications | null>(null);
  const [form, setForm] = useState<NotificationForm>(EMPTY_FORM);
  const [baseline, setBaseline] = useState<NotificationsPutBody | null>(null);
  const [savedEnabledWhileUnavailable, setSavedEnabledWhileUnavailable] =
    useState<NotificationSavedEnabledWhileUnavailable>({
      email: false,
      telegram: false,
    });
  const [saving, setSaving] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<NotificationSaveError | null>(
    null,
  );
  const [savedNotice, setSavedNotice] = useState<string | null>(null);
  const [serverDeleting, setServerDeleting] = useState(false);

  const mountedRef = useRef(true);
  const sessionIdRef = useRef(sessionId);
  const openRef = useRef(open);
  const apiRef = useRef(api);
  const formRef = useRef<NotificationForm>(EMPTY_FORM);
  const baselineRef = useRef<NotificationsPutBody | null>(null);
  const savingRef = useRef(false);
  const rowCounterRef = useRef(0);
  const loadGenerationRef = useRef(0);
  const loadAbortRef = useRef<AbortController | null>(null);
  const saveGenerationRef = useRef(0);
  const saveAbortRef = useRef<AbortController | null>(null);
  const backgroundGenerationRef = useRef(0);
  const backgroundAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    sessionIdRef.current = sessionId;
  }, [sessionId]);
  useEffect(() => {
    openRef.current = open;
  }, [open]);
  useEffect(() => {
    apiRef.current = api;
  }, [api]);

  const nextRowId = useCallback((prefix: string): string => {
    rowCounterRef.current += 1;
    return `${prefix}-${rowCounterRef.current}`;
  }, []);

  const formFromDraft = useCallback(
    (draft: NotificationDraft): NotificationForm => ({
      webhooks: draft.webhooks.map((webhook) => ({
        id: nextRowId('webhook'),
        url: webhook.url,
        enabled: webhook.enabled,
      })),
      email: {
        enabled: draft.email.enabled,
        recipients: draft.email.recipients.map((value) => ({
          id: nextRowId('recipient'),
          value,
        })),
      },
      telegram: {
        enabled: draft.telegram.enabled,
        chat_ids: draft.telegram.chat_ids.map((value) => ({
          id: nextRowId('chat'),
          value,
        })),
      },
    }),
    [nextRowId],
  );

  const formFromBaseline = useCallback(
    (saved: NotificationsPutBody): NotificationForm => ({
      webhooks: saved.webhooks.map((webhook) => ({
        id: nextRowId('webhook'),
        url: webhook.url,
        enabled: webhook.enabled,
      })),
      email: {
        enabled: saved.email.enabled,
        recipients: saved.email.recipients.map((value) => ({
          id: nextRowId('recipient'),
          value,
        })),
      },
      telegram: {
        enabled: saved.telegram.enabled,
        chat_ids: saved.telegram.chat_ids.map((value) => ({
          id: nextRowId('chat'),
          value,
        })),
      },
    }),
    [nextRowId],
  );

  const applyNotifications = useCallback(
    (payload: SessionNotifications) => {
      const draft = notificationsToDraft(payload);
      const nextForm = formFromDraft(draft);
      const nextBaseline = draftToPutBody(draft);
      formRef.current = nextForm;
      baselineRef.current = nextBaseline;
      setNotifications(payload);
      setForm(nextForm);
      setBaseline(nextBaseline);
      setSavedEnabledWhileUnavailable(draft.savedEnabledWhileUnavailable);
      setState('ready');
      setLoadError(null);
    },
    [formFromDraft],
  );

  const resetForSession = useCallback(() => {
    loadGenerationRef.current += 1;
    saveGenerationRef.current += 1;
    backgroundGenerationRef.current += 1;
    loadAbortRef.current?.abort();
    loadAbortRef.current = null;
    saveAbortRef.current?.abort();
    saveAbortRef.current = null;
    backgroundAbortRef.current?.abort();
    backgroundAbortRef.current = null;
    savingRef.current = false;
    formRef.current = EMPTY_FORM;
    baselineRef.current = null;
    setState('idle');
    setNotifications(null);
    setForm(EMPTY_FORM);
    setBaseline(null);
    setSavedEnabledWhileUnavailable({ email: false, telegram: false });
    setSaving(false);
    setLoadError(null);
    setSaveError(null);
    setSavedNotice(null);
    setServerDeleting(false);
  }, []);

  const load = useCallback(
    async (targetSessionId: string) => {
      if (!mountedRef.current) return;
      loadAbortRef.current?.abort();
      const controller = new AbortController();
      loadAbortRef.current = controller;
      const generation = loadGenerationRef.current + 1;
      loadGenerationRef.current = generation;
      setState('loading');
      setLoadError(null);
      setSaveError(null);
      setSavedNotice(null);
      setNotifications(null);
      setBaseline(null);
      baselineRef.current = null;
      setSavedEnabledWhileUnavailable({ email: false, telegram: false });
      setServerDeleting(false);
      try {
        const payload = await apiRef.current.getSessionNotifications(
          targetSessionId,
          controller.signal,
        );
        if (
          !mountedRef.current ||
          generation !== loadGenerationRef.current ||
          controller.signal.aborted ||
          sessionIdRef.current !== targetSessionId
        ) {
          return;
        }
        if (loadAbortRef.current === controller) loadAbortRef.current = null;
        applyNotifications(payload);
      } catch (caught) {
        if (
          !mountedRef.current ||
          generation !== loadGenerationRef.current ||
          controller.signal.aborted ||
          sessionIdRef.current !== targetSessionId
        ) {
          return;
        }
        if (loadAbortRef.current === controller) loadAbortRef.current = null;
        if (isAbortError(caught) || isUnauthorizedError(caught)) return;
        if (isSessionNotFoundError(caught)) {
          formRef.current = EMPTY_FORM;
          baselineRef.current = null;
          setState('not_found');
          setLoadError(null);
          return;
        }
        setState('error');
        setLoadError(describeConsoleError(caught));
      }
    },
    [applyNotifications],
  );

  // Reset all notification state when the selected session changes.
  const lastSessionRef = useRef(sessionId);
  useEffect(() => {
    if (lastSessionRef.current === sessionId) return;
    lastSessionRef.current = sessionId;
    resetForSession();
  }, [resetForSession, sessionId]);

  // Load once when the panel is first opened, or after a session switch while
  // the panel is open. Closing/reopening keeps state (and unsaved edits).
  useEffect(() => {
    if (open && state === 'idle') {
      void load(sessionId);
    }
  }, [load, open, sessionId, state]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      loadGenerationRef.current += 1;
      saveGenerationRef.current += 1;
      backgroundGenerationRef.current += 1;
      loadAbortRef.current?.abort();
      loadAbortRef.current = null;
      saveAbortRef.current?.abort();
      saveAbortRef.current = null;
      backgroundAbortRef.current?.abort();
      backgroundAbortRef.current = null;
      savingRef.current = false;
    };
  }, []);

  const deletionStatus: SessionStatus | null =
    sessionStatus && isDeletionStatus(sessionStatus)
      ? sessionStatus
      : serverDeleting
        ? 'deleting'
        : null;
  const deletionDisabled = deletionStatus !== null;

  const validation = useMemo(() => validateNotificationForm(form), [form]);
  const dirty = useMemo(
    () => (baseline !== null ? isNotificationsDirty(form, baseline) : false),
    [baseline, form],
  );
  const available: NotificationAvailability =
    notifications?.available ?? DEFAULT_AVAILABILITY;

  const clearFeedback = useCallback(() => {
    setSaveError(null);
    setSavedNotice(null);
  }, []);

  const updateForm = useCallback(
    (updater: (current: NotificationForm) => NotificationForm) => {
      setForm((current) => {
        const next = updater(current);
        formRef.current = next;
        return next;
      });
    },
    [],
  );

  const editingLocked = useCallback(
    () => deletionDisabled || savingRef.current,
    [deletionDisabled],
  );

  const addWebhook = useCallback(() => {
    if (editingLocked()) return;
    if (formRef.current.webhooks.length >= 3) return;
    clearFeedback();
    updateForm((current) =>
      current.webhooks.length >= 3
        ? current
        : {
            ...current,
            webhooks: [
              ...current.webhooks,
              { id: nextRowId('webhook'), url: '', enabled: true },
            ],
          },
    );
  }, [clearFeedback, editingLocked, nextRowId, updateForm]);

  const updateWebhook = useCallback(
    (id: string, patch: Partial<NotificationWebhookRow>) => {
      if (editingLocked()) return;
      clearFeedback();
      updateForm((current) => ({
        ...current,
        webhooks: current.webhooks.map((row) =>
          row.id === id ? { ...row, ...patch, id: row.id } : row,
        ),
      }));
    },
    [clearFeedback, editingLocked, updateForm],
  );

  const removeWebhook = useCallback(
    (id: string) => {
      if (editingLocked()) return;
      clearFeedback();
      updateForm((current) => ({
        ...current,
        webhooks: current.webhooks.filter((row) => row.id !== id),
      }));
    },
    [clearFeedback, editingLocked, updateForm],
  );

  const addRecipient = useCallback(() => {
    if (editingLocked()) return;
    if (formRef.current.email.recipients.length >= 3) return;
    clearFeedback();
    updateForm((current) =>
      current.email.recipients.length >= 3
        ? current
        : {
            ...current,
            email: {
              ...current.email,
              recipients: [
                ...current.email.recipients,
                { id: nextRowId('recipient'), value: '' },
              ],
            },
          },
    );
  }, [clearFeedback, editingLocked, nextRowId, updateForm]);

  const updateRecipient = useCallback(
    (id: string, value: string) => {
      if (editingLocked()) return;
      clearFeedback();
      updateForm((current) => ({
        ...current,
        email: {
          ...current.email,
          recipients: current.email.recipients.map((row) =>
            row.id === id ? { ...row, value } : row,
          ),
        },
      }));
    },
    [clearFeedback, editingLocked, updateForm],
  );

  const removeRecipient = useCallback(
    (id: string) => {
      if (editingLocked()) return;
      clearFeedback();
      updateForm((current) => ({
        ...current,
        email: {
          ...current.email,
          recipients: current.email.recipients.filter((row) => row.id !== id),
        },
      }));
    },
    [clearFeedback, editingLocked, updateForm],
  );

  const setEmailEnabled = useCallback(
    (enabled: boolean) => {
      if (editingLocked()) return;
      if (enabled && !available.email) return;
      clearFeedback();
      updateForm((current) => ({
        ...current,
        email: { ...current.email, enabled },
      }));
    },
    [available.email, clearFeedback, editingLocked, updateForm],
  );

  const addChatId = useCallback(() => {
    if (editingLocked()) return;
    if (formRef.current.telegram.chat_ids.length >= 3) return;
    clearFeedback();
    updateForm((current) =>
      current.telegram.chat_ids.length >= 3
        ? current
        : {
            ...current,
            telegram: {
              ...current.telegram,
              chat_ids: [
                ...current.telegram.chat_ids,
                { id: nextRowId('chat'), value: '' },
              ],
            },
          },
    );
  }, [clearFeedback, editingLocked, nextRowId, updateForm]);

  const updateChatId = useCallback(
    (id: string, value: string) => {
      if (editingLocked()) return;
      clearFeedback();
      updateForm((current) => ({
        ...current,
        telegram: {
          ...current.telegram,
          chat_ids: current.telegram.chat_ids.map((row) =>
            row.id === id ? { ...row, value } : row,
          ),
        },
      }));
    },
    [clearFeedback, editingLocked, updateForm],
  );

  const removeChatId = useCallback(
    (id: string) => {
      if (editingLocked()) return;
      clearFeedback();
      updateForm((current) => ({
        ...current,
        telegram: {
          ...current.telegram,
          chat_ids: current.telegram.chat_ids.filter((row) => row.id !== id),
        },
      }));
    },
    [clearFeedback, editingLocked, updateForm],
  );

  const setTelegramEnabled = useCallback(
    (enabled: boolean) => {
      if (editingLocked()) return;
      if (enabled && !available.telegram) return;
      clearFeedback();
      updateForm((current) => ({
        ...current,
        telegram: { ...current.telegram, enabled },
      }));
    },
    [available.telegram, clearFeedback, editingLocked, updateForm],
  );

  const cancel = useCallback(() => {
    if (editingLocked()) return;
    const saved = baselineRef.current;
    if (saved === null) return;
    const nextForm = formFromBaseline(saved);
    formRef.current = nextForm;
    setForm(nextForm);
    setSaveError(null);
    setSavedNotice(null);
  }, [editingLocked, formFromBaseline]);

  const backgroundRefresh = useCallback(
    async (targetSessionId: string) => {
      backgroundAbortRef.current?.abort();
      const controller = new AbortController();
      backgroundAbortRef.current = controller;
      const generation = backgroundGenerationRef.current + 1;
      backgroundGenerationRef.current = generation;
      try {
        const payload = await apiRef.current.getSessionNotifications(
          targetSessionId,
          controller.signal,
        );
        if (
          !mountedRef.current ||
          generation !== backgroundGenerationRef.current ||
          controller.signal.aborted ||
          sessionIdRef.current !== targetSessionId
        ) {
          return;
        }
        if (backgroundAbortRef.current === controller) {
          backgroundAbortRef.current = null;
        }
        const saved = baselineRef.current;
        if (saved === null || isNotificationsDirty(formRef.current, saved)) {
          return;
        }
        applyNotifications(payload);
      } catch {
        // A post-save refresh failure keeps the successful PUT response.
      }
    },
    [applyNotifications],
  );

  const save = useCallback(async (): Promise<void> => {
    if (state !== 'ready' || editingLocked()) return;
    if (validation.hasErrors || !dirty) return;
    if (baselineRef.current === null) return;
    savingRef.current = true;
    setSaving(true);
    setSaveError(null);
    setSavedNotice(null);
    saveGenerationRef.current += 1;
    const generation = saveGenerationRef.current;
    const controller = new AbortController();
    saveAbortRef.current?.abort();
    saveAbortRef.current = controller;
    const targetSessionId = sessionIdRef.current;
    const body = buildNotificationsPutBody(formRef.current);
    try {
      const updated = await apiRef.current.updateSessionNotifications(
        targetSessionId,
        body,
        controller.signal,
      );
      if (
        !mountedRef.current ||
        generation !== saveGenerationRef.current ||
        controller.signal.aborted ||
        sessionIdRef.current !== targetSessionId
      ) {
        return;
      }
      if (saveAbortRef.current === controller) saveAbortRef.current = null;
      savingRef.current = false;
      setSaving(false);
      applyNotifications(updated);
      setSaveError(null);
      setSavedNotice(NOTIFICATION_SAVED_MESSAGE);
      void backgroundRefresh(targetSessionId);
    } catch (caught) {
      if (
        !mountedRef.current ||
        generation !== saveGenerationRef.current ||
        controller.signal.aborted ||
        sessionIdRef.current !== targetSessionId
      ) {
        return;
      }
      if (saveAbortRef.current === controller) saveAbortRef.current = null;
      savingRef.current = false;
      setSaving(false);
      if (isAbortError(caught) || isUnauthorizedError(caught)) return;
      const mapped = mapNotificationSaveError(caught);
      if (mapped.code === 'session_deleting') {
        setServerDeleting(true);
      }
      setSaveError(mapped);
    }
  }, [
    applyNotifications,
    backgroundRefresh,
    dirty,
    editingLocked,
    state,
    validation.hasErrors,
  ]);

  const retry = useCallback(() => {
    void load(sessionId);
  }, [load, sessionId]);

  return {
    state,
    notifications,
    available,
    form,
    validation,
    dirty,
    saving,
    loadError,
    saveError,
    savedNotice,
    deletionStatus,
    deletionDisabled,
    savedEnabledWhileUnavailable,
    atMaxWebhooks: form.webhooks.length >= 3,
    atMaxRecipients: form.email.recipients.length >= 3,
    atMaxChatIds: form.telegram.chat_ids.length >= 3,
    retry,
    save,
    cancel,
    addWebhook,
    updateWebhook,
    removeWebhook,
    addRecipient,
    updateRecipient,
    removeRecipient,
    setEmailEnabled,
    addChatId,
    updateChatId,
    removeChatId,
    setTelegramEnabled,
  };
}
