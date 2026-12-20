import { ConsoleApiError } from './errors';
import {
  buildNotificationsPutBody,
  CHAT_ID_DUPLICATE_MESSAGE,
  CHAT_ID_FORMAT_MESSAGE,
  CHAT_ID_REQUIRED_MESSAGE,
  EMAIL_ENABLED_REQUIRED_MESSAGE,
  EMAIL_RECIPIENT_PATTERN,
  isNotificationsDirty,
  MAX_CHAT_IDS_MESSAGE,
  MAX_RECIPIENTS_MESSAGE,
  MAX_WEBHOOKS_MESSAGE,
  mapNotificationSaveError,
  NOTIFICATION_CHANNEL_UNAVAILABLE_FALLBACK_MESSAGE,
  NOTIFICATION_DELETING_MESSAGE,
  NOTIFICATION_INVALID_REQUEST_FALLBACK_MESSAGE,
  NOTIFICATION_SAVE_GENERIC_MESSAGE,
  NOTIFICATION_SAVE_NETWORK_MESSAGE,
  NOTIFICATION_SESSION_UNAVAILABLE_MESSAGE,
  type NotificationForm,
  notificationsToDraft,
  parseSessionNotifications,
  RECIPIENT_DUPLICATE_MESSAGE,
  RECIPIENT_FORMAT_MESSAGE,
  RECIPIENT_MAX_LENGTH_MESSAGE,
  RECIPIENT_REQUIRED_MESSAGE,
  TELEGRAM_CHAT_ID_PATTERN,
  TELEGRAM_ENABLED_REQUIRED_MESSAGE,
  validateNotificationForm,
  WEBHOOK_CREDENTIALS_MESSAGE,
  WEBHOOK_DUPLICATE_MESSAGE,
  WEBHOOK_HTTPS_MESSAGE,
  WEBHOOK_MAX_LENGTH_MESSAGE,
  WEBHOOK_REQUIRED_MESSAGE,
} from './notifications';
import type { NotificationsPutBody, SessionNotifications } from './types';

const SESSION_ID = '11111111-1111-4111-8111-111111111111';

function emptyForm(): NotificationForm {
  return {
    webhooks: [],
    email: { enabled: false, recipients: [] },
    telegram: { enabled: false, chat_ids: [] },
  };
}

function webhookRow(id: string, url: string, enabled = true) {
  return { id, url, enabled };
}

function recipientRow(id: string, value: string) {
  return { id, value };
}

function chatRow(id: string, value: string) {
  return { id, value };
}

const savedNotifications: SessionNotifications = {
  session_id: SESSION_ID,
  webhooks: [
    { url: 'https://hooks.example.com/aether-submissions', enabled: true },
  ],
  email: { enabled: false, recipients: ['owner@example.com'] },
  telegram: { enabled: true, chat_ids: ['-100123456789'] },
  available: { webhook: true, email: false, telegram: true },
};

describe('Notification contract parsing', () => {
  test('Should parse saved settings, availability and enforce webhook availability', () => {
    expect(
      parseSessionNotifications(savedNotifications, { sessionId: SESSION_ID }),
    ).toEqual(savedNotifications);
    expect(
      parseSessionNotifications(
        {
          ...savedNotifications,
          available: { webhook: false, email: true, telegram: false },
        },
        { sessionId: SESSION_ID },
      ),
    ).toMatchObject({
      available: { webhook: true, email: true, telegram: false },
    });
  });

  test('Should apply safe defaults and skip malformed entries', () => {
    expect(
      parseSessionNotifications(
        {
          session_id: SESSION_ID,
          webhooks: [
            null,
            { url: '   ', enabled: true },
            { url: ' https://hooks.example.com/a ', enabled: true },
            { url: 'https://hooks.example.com/b', enabled: 'yes' },
          ],
          email: {
            enabled: 'true',
            recipients: [' a@example.com ', '', 5, null],
          },
          telegram: {
            enabled: true,
            chat_ids: [' 12345 ', '', 12_345, null],
          },
          available: { webhook: false, email: 1, telegram: true },
        },
        { sessionId: SESSION_ID },
      ),
    ).toEqual({
      session_id: SESSION_ID,
      webhooks: [
        { url: 'https://hooks.example.com/a', enabled: true },
        { url: 'https://hooks.example.com/b', enabled: false },
      ],
      email: { enabled: false, recipients: ['a@example.com'] },
      telegram: { enabled: true, chat_ids: ['12345'] },
      available: { webhook: true, email: false, telegram: true },
    });

    expect(parseSessionNotifications({ session_id: SESSION_ID })).toEqual({
      session_id: SESSION_ID,
      webhooks: [],
      email: { enabled: false, recipients: [] },
      telegram: { enabled: false, chat_ids: [] },
      available: { webhook: true, email: false, telegram: false },
    });
  });

  test('Should reject non-object payloads, missing session ids and mismatches', () => {
    for (const payload of [null, [], 'text', 5, {}, { session_id: '  ' }]) {
      expect(parseSessionNotifications(payload)).toBeNull();
    }
    expect(
      parseSessionNotifications(
        {
          ...savedNotifications,
          session_id: '22222222-2222-4222-8222-222222222222',
        },
        { sessionId: SESSION_ID },
      ),
    ).toBeNull();
    expect(
      parseSessionNotifications(
        { ...savedNotifications, session_id: 5 },
        {
          sessionId: SESSION_ID,
        },
      ),
    ).toBeNull();
  });

  test('Should convert saved settings to drafts, coercing unavailable enabled channels safely', () => {
    const draft = notificationsToDraft(savedNotifications);
    expect(draft).toEqual({
      webhooks: [
        { url: 'https://hooks.example.com/aether-submissions', enabled: true },
      ],
      email: { enabled: false, recipients: ['owner@example.com'] },
      telegram: { enabled: true, chat_ids: ['-100123456789'] },
      savedEnabledWhileUnavailable: { email: false, telegram: false },
    });

    const savedEnabledUnavailable = notificationsToDraft({
      ...savedNotifications,
      email: { enabled: true, recipients: ['owner@example.com'] },
      telegram: { enabled: true, chat_ids: ['12345'] },
      available: { webhook: true, email: false, telegram: false },
    });
    expect(savedEnabledUnavailable.email).toEqual({
      enabled: false,
      recipients: ['owner@example.com'],
    });
    expect(savedEnabledUnavailable.telegram).toEqual({
      enabled: false,
      chat_ids: ['12345'],
    });
    expect(savedEnabledUnavailable.savedEnabledWhileUnavailable).toEqual({
      email: true,
      telegram: true,
    });
    expect(
      buildNotificationsPutBody({
        webhooks: [webhookRow('w1', '  https://hooks.example.com/x  ', true)],
        email: {
          enabled: true,
          recipients: [recipientRow('r1', ' owner@example.com ')],
        },
        telegram: {
          enabled: true,
          chat_ids: [chatRow('c1', ' 00012345 ')],
        },
      }),
    ).toEqual({
      webhooks: [{ url: 'https://hooks.example.com/x', enabled: true }],
      email: { enabled: true, recipients: ['owner@example.com'] },
      telegram: { enabled: true, chat_ids: ['00012345'] },
    });
  });
});

describe('Notification validation', () => {
  test('Should validate valid forms, trim values and keep chat ids as strings', () => {
    const form: NotificationForm = {
      webhooks: [
        webhookRow('w1', ' https://hooks.example.com/aether ', true),
        webhookRow('w2', 'https://hooks.example.com/disabled', false),
      ],
      email: {
        enabled: true,
        recipients: [recipientRow('r1', ' Owner@Example.com ')],
      },
      telegram: {
        enabled: true,
        chat_ids: [
          chatRow('c1', ' 00012345 '),
          chatRow('c2', '-10012345678901234567'),
        ],
      },
    };
    const validation = validateNotificationForm(form);
    expect(validation.hasErrors).toBe(false);
    expect(validation.summary).toBeNull();
    expect(validation.body).toEqual({
      webhooks: [
        { url: 'https://hooks.example.com/aether', enabled: true },
        { url: 'https://hooks.example.com/disabled', enabled: false },
      ],
      email: { enabled: true, recipients: ['Owner@Example.com'] },
      telegram: {
        enabled: true,
        chat_ids: ['00012345', '-10012345678901234567'],
      },
    });
    expect(validation.body.telegram.chat_ids[0]).toBe('00012345');
    expect(TELEGRAM_CHAT_ID_PATTERN.test('00012345')).toBe(true);
    expect(EMAIL_RECIPIENT_PATTERN.test('Owner@Example.com')).toBe(true);
  });

  test('Should enforce all webhook URL rules', () => {
    const form = emptyForm();
    form.webhooks = [
      webhookRow('blank', '   '),
      webhookRow('http', 'http://hooks.example.com/a'),
      webhookRow('nohost', 'https://'),
      webhookRow('creds', 'https://user:pass@hooks.example.com/a'),
      webhookRow('space', 'https://hooks.example.com/a b'),
      webhookRow('long', `https://hooks.example.com/${'a'.repeat(520)}`),
      webhookRow('relative', 'hooks.example.com/a'),
    ];
    const validation = validateNotificationForm(form);
    expect(validation.webhookErrors.blank).toContain(WEBHOOK_REQUIRED_MESSAGE);
    expect(validation.webhookErrors.http).toContain(WEBHOOK_HTTPS_MESSAGE);
    expect(validation.webhookErrors.nohost).toContain(WEBHOOK_HTTPS_MESSAGE);
    expect(validation.webhookErrors.creds).toContain(
      WEBHOOK_CREDENTIALS_MESSAGE,
    );
    expect(validation.webhookErrors.space).toContain(WEBHOOK_HTTPS_MESSAGE);
    expect(validation.webhookErrors.long).toContain(WEBHOOK_MAX_LENGTH_MESSAGE);
    expect(validation.webhookErrors.relative).toContain(WEBHOOK_HTTPS_MESSAGE);

    const duplicateForm = emptyForm();
    duplicateForm.webhooks = [
      webhookRow('a', ' https://hooks.example.com/x '),
      webhookRow('b', 'https://hooks.example.com/x'),
    ];
    const duplicateValidation = validateNotificationForm(duplicateForm);
    expect(duplicateValidation.webhookErrors.a).toContain(
      WEBHOOK_DUPLICATE_MESSAGE,
    );
    expect(duplicateValidation.webhookErrors.b).toContain(
      WEBHOOK_DUPLICATE_MESSAGE,
    );

    const overMax = emptyForm();
    overMax.webhooks = [
      webhookRow('1', 'https://hooks.example.com/1'),
      webhookRow('2', 'https://hooks.example.com/2'),
      webhookRow('3', 'https://hooks.example.com/3'),
      webhookRow('4', 'https://hooks.example.com/4'),
    ];
    const maxValidation = validateNotificationForm(overMax);
    expect(maxValidation.webhookCountError).toBe(MAX_WEBHOOKS_MESSAGE);
    expect(maxValidation.hasErrors).toBe(true);
  });

  test('Should enforce email recipient format, max, duplicates and required targets', () => {
    const form = emptyForm();
    form.email = {
      enabled: false,
      recipients: [
        recipientRow('blank', ' '),
        recipientRow('bad', 'not-an-email'),
        recipientRow('long', `${'a'.repeat(250)}@example.com`),
        recipientRow('dup1', 'Case@Example.com'),
        recipientRow('dup2', ' case@example.com '),
      ],
    };
    const validation = validateNotificationForm(form);
    expect(validation.recipientErrors.blank).toContain(
      RECIPIENT_REQUIRED_MESSAGE,
    );
    expect(validation.recipientErrors.bad).toContain(RECIPIENT_FORMAT_MESSAGE);
    expect(validation.recipientErrors.long).toContain(
      RECIPIENT_MAX_LENGTH_MESSAGE,
    );
    expect(validation.recipientErrors.dup1).toContain(
      RECIPIENT_DUPLICATE_MESSAGE,
    );
    expect(validation.recipientErrors.dup2).toContain(
      RECIPIENT_DUPLICATE_MESSAGE,
    );

    const enabledNoTargets = emptyForm();
    enabledNoTargets.email = {
      enabled: true,
      recipients: [recipientRow('blank', ' ')],
    };
    const enabledValidation = validateNotificationForm(enabledNoTargets);
    expect(enabledValidation.emailEnabledError).toBe(
      EMAIL_ENABLED_REQUIRED_MESSAGE,
    );
    expect(enabledValidation.recipientErrors.blank).toContain(
      RECIPIENT_REQUIRED_MESSAGE,
    );

    const disabledEmpty = emptyForm();
    expect(validateNotificationForm(disabledEmpty).hasErrors).toBe(false);

    const overMax = emptyForm();
    overMax.email = {
      enabled: false,
      recipients: [
        recipientRow('1', 'a@example.com'),
        recipientRow('2', 'b@example.com'),
        recipientRow('3', 'c@example.com'),
        recipientRow('4', 'd@example.com'),
      ],
    };
    expect(validateNotificationForm(overMax).recipientCountError).toBe(
      MAX_RECIPIENTS_MESSAGE,
    );
  });

  test('Should enforce Telegram chat id pattern, duplicates and required targets', () => {
    const form = emptyForm();
    form.telegram = {
      enabled: false,
      chat_ids: [
        chatRow('blank', ''),
        chatRow('short', '1234'),
        chatRow('long', '1'.repeat(21)),
        chatRow('alpha', '12345a'),
        chatRow('plus', '+12345'),
        chatRow('dup1', '123456'),
        chatRow('dup2', ' 123456 '),
        chatRow('validNeg', '-12345'),
      ],
    };
    const validation = validateNotificationForm(form);
    expect(validation.chatIdErrors.blank).toContain(CHAT_ID_REQUIRED_MESSAGE);
    for (const key of ['short', 'long', 'alpha', 'plus']) {
      expect(validation.chatIdErrors[key]).toContain(CHAT_ID_FORMAT_MESSAGE);
    }
    expect(validation.chatIdErrors.dup1).toContain(CHAT_ID_DUPLICATE_MESSAGE);
    expect(validation.chatIdErrors.dup2).toContain(CHAT_ID_DUPLICATE_MESSAGE);
    expect(validation.chatIdErrors.validNeg).toBeUndefined();

    const enabledNoTargets = emptyForm();
    enabledNoTargets.telegram = { enabled: true, chat_ids: [] };
    const enabledValidation = validateNotificationForm(enabledNoTargets);
    expect(enabledValidation.telegramEnabledError).toBe(
      TELEGRAM_ENABLED_REQUIRED_MESSAGE,
    );

    const overMax = emptyForm();
    overMax.telegram = {
      enabled: false,
      chat_ids: ['1', '2', '3', '4'].map((value, index) =>
        chatRow(`${index}`, value.padStart(5, '0')),
      ),
    };
    expect(validateNotificationForm(overMax).chatIdCountError).toBe(
      MAX_CHAT_IDS_MESSAGE,
    );
  });

  test('Should detect raw dirty tracking for whitespace edits while saving trimmed values', () => {
    const baseline: NotificationsPutBody = {
      webhooks: savedNotifications.webhooks,
      email: savedNotifications.email,
      telegram: savedNotifications.telegram,
    };
    const exactForm: NotificationForm = {
      webhooks: [
        webhookRow('w1', 'https://hooks.example.com/aether-submissions', true),
      ],
      email: {
        enabled: false,
        recipients: [recipientRow('r1', 'owner@example.com')],
      },
      telegram: {
        enabled: true,
        chat_ids: [chatRow('c1', '-100123456789')],
      },
    };
    expect(isNotificationsDirty(exactForm, baseline)).toBe(false);

    const whitespaceOnlyForm: NotificationForm = {
      webhooks: [
        webhookRow(
          'w1',
          '  https://hooks.example.com/aether-submissions  ',
          true,
        ),
      ],
      email: {
        enabled: false,
        recipients: [recipientRow('r1', ' owner@example.com ')],
      },
      telegram: {
        enabled: true,
        chat_ids: [chatRow('c1', ' -100123456789 ')],
      },
    };
    expect(isNotificationsDirty(whitespaceOnlyForm, baseline)).toBe(true);
    expect(buildNotificationsPutBody(whitespaceOnlyForm)).toEqual(baseline);

    const recipientSpaceOnly: NotificationForm = {
      ...exactForm,
      email: {
        enabled: false,
        recipients: [recipientRow('r1', 'owner@example.com ')],
      },
    };
    expect(isNotificationsDirty(recipientSpaceOnly, baseline)).toBe(true);

    const chatSpaceOnly: NotificationForm = {
      ...exactForm,
      telegram: {
        enabled: true,
        chat_ids: [chatRow('c1', '-100123456789 ')],
      },
    };
    expect(isNotificationsDirty(chatSpaceOnly, baseline)).toBe(true);

    const changedForm: NotificationForm = {
      webhooks: [webhookRow('w1', 'https://hooks.example.com/other', true)],
      email: {
        enabled: true,
        recipients: [recipientRow('r1', 'owner@example.com')],
      },
      telegram: { enabled: true, chat_ids: [chatRow('c1', '-100123456789')] },
    };
    expect(isNotificationsDirty(changedForm, baseline)).toBe(true);
  });
});

describe('Notification save error mapping', () => {
  test('Should surface exact server channel-unavailable messages with safe fallbacks', () => {
    expect(
      mapNotificationSaveError(
        new ConsoleApiError(
          'notification_channel_unavailable',
          'Email notifications are not configured on this deployment.',
          409,
          'Email notifications are not configured on this deployment.',
        ),
      ),
    ).toEqual({
      code: 'notification_channel_unavailable',
      message: 'Email notifications are not configured on this deployment.',
    });
    expect(
      mapNotificationSaveError(
        new ConsoleApiError(
          'notification_channel_unavailable',
          'ignored',
          409,
          null,
        ),
      ),
    ).toEqual({
      code: 'notification_channel_unavailable',
      message: NOTIFICATION_CHANNEL_UNAVAILABLE_FALLBACK_MESSAGE,
    });
  });

  test('Should map 400, 409 deleting, 404, network and other failures', () => {
    expect(
      mapNotificationSaveError(
        new ConsoleApiError(
          'invalid_request',
          'ignored',
          400,
          'Bad webhook URL.',
        ),
      ),
    ).toEqual({ code: 'invalid_request', message: 'Bad webhook URL.' });
    expect(
      mapNotificationSaveError(
        new ConsoleApiError('invalid_request', 'ignored', 400, ''),
      ),
    ).toEqual({
      code: 'invalid_request',
      message: NOTIFICATION_INVALID_REQUEST_FALLBACK_MESSAGE,
    });
    expect(
      mapNotificationSaveError(
        new ConsoleApiError('session_deleting', 'ignored', 409, 'nope'),
      ),
    ).toEqual({
      code: 'session_deleting',
      message: NOTIFICATION_DELETING_MESSAGE,
    });
    expect(
      mapNotificationSaveError(
        new ConsoleApiError('session_not_found', 'ignored', 404, 'nope'),
      ),
    ).toEqual({
      code: 'session_not_found',
      message: NOTIFICATION_SESSION_UNAVAILABLE_MESSAGE,
    });
    expect(
      mapNotificationSaveError(new ConsoleApiError('network_error', 'nope', 0)),
    ).toEqual({
      code: 'network_error',
      message: NOTIFICATION_SAVE_NETWORK_MESSAGE,
    });
    expect(
      mapNotificationSaveError(
        new ConsoleApiError('internal_error', 'nope', 500, 'nope'),
      ),
    ).toEqual({
      code: 'internal_error',
      message: NOTIFICATION_SAVE_GENERIC_MESSAGE,
    });
    expect(mapNotificationSaveError(new Error('boom'))).toEqual({
      code: null,
      message: NOTIFICATION_SAVE_GENERIC_MESSAGE,
    });
  });
});
