import {
  INVALID_CREDENTIALS_MESSAGE,
  INVALID_INVITE_CODE_MESSAGE,
  INVITE_REQUEST_INVALID_REQUEST_MESSAGE,
  INVITE_REQUEST_QUEUE_FULL_MESSAGE,
  INVITE_REQUEST_UNAVAILABLE_MESSAGE,
  inviteRequestRateLimitMessageFor,
  isAuthApiError,
  LOGIN_INVALID_REQUEST_MESSAGE,
  LOGIN_NETWORK_MESSAGE,
  LOGIN_UNAVAILABLE_MESSAGE,
  REGISTER_INVALID_REQUEST_MESSAGE,
  REGISTER_UNAVAILABLE_MESSAGE,
  REGISTRATION_CAPACITY_REACHED_MESSAGE,
  REGISTRATION_DISABLED_MESSAGE,
  rateLimitMessageFor,
  registerRateLimitMessageFor,
  USERNAME_ALREADY_EXISTS_MESSAGE,
} from './auth-api';

export const LOGIN_LOCALE_STORAGE_KEY = 'atoms.login.locale.v1';
export type LoginLocale = 'zh' | 'en';
export const DEFAULT_LOGIN_LOCALE: LoginLocale = 'zh';

export interface LoginError {
  kind:
    | 'invalid_credentials'
    | 'rate_limited'
    | 'invalid_request'
    | 'network'
    | 'unavailable';
  retryAfterSeconds: number | null;
}

export interface LoginCopy {
  htmlLang: 'zh-Hans' | 'en';
  title: string;
  headline: string;
  showCounterLine: boolean;
  counterLine: string;
  supportingCopy: string;
  capabilitiesAriaLabel: string;
  capabilities: readonly string[];
  footer: string;
  cardHeading: string;
  cardDescription: string;
  usernameLabel: string;
  passwordLabel: string;
  showPasswordLabel: string;
  hidePasswordLabel: string;
  submitLabel: string;
  submittingLabel: string;
  languageSwitcherLabel: string;
  zhOptionText: string;
  zhOptionAriaLabel: string;
  enOptionText: string;
  enOptionAriaLabel: string;
  registerPrompt: string;
  registerLinkText: string;
  requestInvitePrompt: string;
  requestInviteLinkText: string;
}

export interface RegisterCopy {
  htmlLang: 'zh-Hans' | 'en';
  title: string;
  cardHeading: string;
  cardDescription: string;
  inviteCodeLabel: string;
  inviteCodeHint: string;
  usernameLabel: string;
  usernameHint: string;
  usernameSavedAs: (normalized: string) => string;
  passwordLabel: string;
  passwordHint: string;
  confirmPasswordLabel: string;
  submitLabel: string;
  submittingLabel: string;
  signInPrompt: string;
  signInLinkText: string;
  requestInvitePrompt: string;
  requestInviteLinkText: string;
  disabledHeading: string;
  disabledDescription: string;
  backToLoginText: string;
  checkingConfigLabel: string;
  validationInviteRequired: string;
  validationInviteInvalid: string;
  validationUsernameRequired: string;
  validationUsernameInvalid: string;
  validationPasswordBlank: string;
  validationPasswordLength: string;
  validationConfirmMismatch: string;
}

export interface RequestInviteCopy {
  htmlLang: 'zh-Hans' | 'en';
  title: string;
  cardHeading: string;
  cardDescription: string;
  applicantNameLabel: string;
  applicantNamePlaceholder: string;
  applicantNameHint: string;
  emailLabel: string;
  emailPlaceholder: string;
  emailHint: string;
  reasonLabel: string;
  reasonPlaceholder: string;
  reasonHint: string;
  submitLabel: string;
  submittingLabel: string;
  submittedHeading: string;
  submittedDescription: string;
  haveInviteLinkText: string;
  backToLoginText: string;
  signInPrompt: string;
  signInLinkText: string;
  haveInvitePrompt: string;
  disabledHeading: string;
  disabledDescription: string;
  checkingConfigLabel: string;
  validationNameRequired: string;
  validationNameInvalid: string;
  validationEmailRequired: string;
  validationEmailInvalid: string;
  validationReasonRequired: string;
  validationReasonInvalid: string;
}

export interface RequestInviteError {
  kind:
    | 'registration_disabled'
    | 'rate_limited'
    | 'invite_request_queue_full'
    | 'invalid_request'
    | 'network'
    | 'unavailable';
  retryAfterSeconds: number | null;
}

export interface RegisterError {
  kind:
    | 'invalid_invite_code'
    | 'username_already_exists'
    | 'registration_disabled'
    | 'registration_capacity_reached'
    | 'rate_limited'
    | 'invalid_request'
    | 'network'
    | 'unavailable';
  retryAfterSeconds: number | null;
}

export const LOGIN_COPY: Record<LoginLocale, LoginCopy> = {
  zh: {
    htmlLang: 'zh-Hans',
    title: '登录 | Aether',
    headline: '好想法，值得一个真实的地址。',
    showCounterLine: true,
    counterLine: 'Every idea deserves a real address.',
    supportingCopy:
      '和 Aether 聊聊你想做的东西，它会一步步帮你把它变成可以访问的网站。',
    capabilitiesAriaLabel: 'Aether capabilities',
    capabilities: ['Plan first', 'Sandboxed agent', 'Publish in a click'],
    footer: 'Aether · AI app builder console',
    cardHeading: '登录 Aether',
    cardDescription: '使用你的 Aether 账号进入控制台。',
    usernameLabel: '用户名',
    passwordLabel: '密码',
    showPasswordLabel: '显示密码',
    hidePasswordLabel: '隐藏密码',
    submitLabel: '登录',
    submittingLabel: '正在登录…',
    languageSwitcherLabel: '切换语言',
    zhOptionText: '中文',
    zhOptionAriaLabel: '中文',
    enOptionText: 'EN',
    enOptionAriaLabel: 'English',
    registerPrompt: '有邀请码？',
    registerLinkText: '使用邀请码创建账号',
    requestInvitePrompt: '没有邀请码？',
    requestInviteLinkText: '申请邀请码',
  },
  en: {
    htmlLang: 'en',
    title: 'Sign in | Aether',
    headline: 'Every idea deserves a real address.',
    showCounterLine: false,
    counterLine: 'Every idea deserves a real address.',
    supportingCopy:
      'Tell Aether what you want to build — it will guide you, step by step, into a website the world can visit.',
    capabilitiesAriaLabel: 'Aether capabilities',
    capabilities: ['Plan first', 'Sandboxed agent', 'Publish in a click'],
    footer: 'Aether · AI app builder console',
    cardHeading: 'Sign in to Aether',
    cardDescription: 'Use your Aether account to open the console.',
    usernameLabel: 'Username',
    passwordLabel: 'Password',
    showPasswordLabel: 'Show password',
    hidePasswordLabel: 'Hide password',
    submitLabel: 'Sign in',
    submittingLabel: 'Signing in…',
    languageSwitcherLabel: 'Switch language',
    zhOptionText: 'ZH',
    zhOptionAriaLabel: 'Chinese',
    enOptionText: 'EN',
    enOptionAriaLabel: 'English',
    registerPrompt: 'Have an invite code?',
    registerLinkText: 'Create account with invite code',
    requestInvitePrompt: 'Need an invite code?',
    requestInviteLinkText: 'Request an invite',
  },
};

export const REGISTER_COPY: Record<LoginLocale, RegisterCopy> = {
  zh: {
    htmlLang: 'zh-Hans',
    title: '创建账号 | Aether',
    cardHeading: '创建 Aether 账号',
    cardDescription: '输入管理员提供的邀请码，设置你的用户名和密码。',
    inviteCodeLabel: '邀请码',
    inviteCodeHint: '由管理员提供，不区分大小写。',
    usernameLabel: '用户名',
    usernameHint: '2–64 位小写字母、数字、“.”、“_”或“-”，需以字母或数字开头。',
    usernameSavedAs: (normalized) => `将以“${normalized}”保存。`,
    passwordLabel: '密码',
    passwordHint: '8–128 位字符，不可全为空格。',
    confirmPasswordLabel: '确认密码',
    submitLabel: '创建账号',
    submittingLabel: '正在创建账号…',
    signInPrompt: '已有账号？',
    signInLinkText: '前往登录',
    requestInvitePrompt: '没有邀请码？',
    requestInviteLinkText: '申请邀请码',
    disabledHeading: '当前暂未开放注册',
    disabledDescription:
      '管理员已暂时关闭邀请码注册。如需账号，请联系管理员获取支持。',
    backToLoginText: '返回登录',
    checkingConfigLabel: '正在检查注册状态…',
    validationInviteRequired: '请输入邀请码。',
    validationInviteInvalid: '邀请码格式无效（1–64 个可见字符）。',
    validationUsernameRequired: '请输入用户名。',
    validationUsernameInvalid:
      '用户名需为 2–64 位小写字母、数字、“.”、“_”或“-”，且以字母或数字开头。',
    validationPasswordBlank: '密码不能为空或全为空格。',
    validationPasswordLength: '密码长度需为 8–128 个字符。',
    validationConfirmMismatch: '两次输入的密码不一致。',
  },
  en: {
    htmlLang: 'en',
    title: 'Create account | Aether',
    cardHeading: 'Create an Aether account',
    cardDescription:
      'Enter your invite code and choose a username and password.',
    inviteCodeLabel: 'Invite code',
    inviteCodeHint: 'Provided by an administrator. Case-insensitive.',
    usernameLabel: 'Username',
    usernameHint:
      '2–64 lowercase letters, digits, ".", "_", or "-", starting with a letter or digit.',
    usernameSavedAs: (normalized) => `Saved as "${normalized}".`,
    passwordLabel: 'Password',
    passwordHint: '8–128 characters, cannot be blank.',
    confirmPasswordLabel: 'Confirm password',
    submitLabel: 'Create account',
    submittingLabel: 'Creating account…',
    signInPrompt: 'Already have an account?',
    signInLinkText: 'Sign in',
    requestInvitePrompt: 'Need an invite code?',
    requestInviteLinkText: 'Request an invite',
    disabledHeading: 'Registration is currently closed',
    disabledDescription:
      'Invite-code registration is currently disabled by the administrator. Please contact an administrator for access.',
    backToLoginText: 'Back to sign in',
    checkingConfigLabel: 'Checking registration status…',
    validationInviteRequired: 'Enter an invite code.',
    validationInviteInvalid: 'Invite code must be 1–64 printable characters.',
    validationUsernameRequired: 'Enter a username.',
    validationUsernameInvalid:
      'Use 2–64 lowercase letters, digits, ".", "_", or "-", starting with a letter or digit.',
    validationPasswordBlank: 'Password cannot be blank.',
    validationPasswordLength: 'Password must be 8–128 characters.',
    validationConfirmMismatch: 'Passwords do not match.',
  },
};

export const REQUEST_INVITE_COPY: Record<LoginLocale, RequestInviteCopy> = {
  zh: {
    htmlLang: 'zh-Hans',
    title: '申请邀请码 | Aether',
    cardHeading: '申请 Aether 邀请码',
    cardDescription:
      '提交你的基本信息和用途说明，管理员审核后会通过邮件发放邀请码。',
    applicantNameLabel: '姓名或称呼',
    applicantNamePlaceholder: '例如：林知行',
    applicantNameHint: '1–80 个字符。',
    emailLabel: '电子邮箱',
    emailPlaceholder: 'you@example.com',
    emailHint: '用于接收审核通过后的邀请码邮件。',
    reasonLabel: '申请说明',
    reasonPlaceholder: '简单介绍你想用 Aether 搭建的网站或使用场景…',
    reasonHint: '1–500 个字符。',
    submitLabel: '提交申请',
    submittingLabel: '正在提交…',
    submittedHeading: '已收到你的邀请码申请',
    submittedDescription:
      '我们会尽快人工审核你的申请。审核通过后，管理员会向你填写的邮箱发送单次邀请码。',
    haveInviteLinkText: '使用邀请码创建账号',
    backToLoginText: '返回登录',
    signInPrompt: '已有账号？',
    signInLinkText: '前往登录',
    haveInvitePrompt: '已经有邀请码？',
    disabledHeading: '当前暂未开放邀请码申请',
    disabledDescription:
      '管理员已暂时关闭邀请码注册与申请。如需账号，请联系管理员获取支持。',
    checkingConfigLabel: '正在检查申请状态…',
    validationNameRequired: '请输入你的姓名或称呼。',
    validationNameInvalid: '姓名需为 1–80 个可见字符。',
    validationEmailRequired: '请输入电子邮箱地址。',
    validationEmailInvalid:
      '请输入有效的电子邮箱地址（例如 name@example.com）。',
    validationReasonRequired: '请简要说明你的申请用途。',
    validationReasonInvalid: '申请说明需为 1–500 个字符。',
  },
  en: {
    htmlLang: 'en',
    title: 'Request an invite | Aether',
    cardHeading: 'Request an Aether invite',
    cardDescription:
      'Share your details and what you plan to build. An administrator will review your request and send an invite code if approved.',
    applicantNameLabel: 'Your name',
    applicantNamePlaceholder: 'e.g. Ada Lovelace',
    applicantNameHint: '1–80 characters.',
    emailLabel: 'Email address',
    emailPlaceholder: 'you@example.com',
    emailHint: 'Used to send your invite code if your request is approved.',
    reasonLabel: 'What would you like to build?',
    reasonPlaceholder:
      'Briefly describe your project or how you plan to use Aether…',
    reasonHint: '1–500 characters.',
    submitLabel: 'Submit request',
    submittingLabel: 'Submitting…',
    submittedHeading: 'Request received',
    submittedDescription:
      'Thanks for applying. An administrator will manually review your request and send a single-use invite code to your email if approved.',
    haveInviteLinkText: 'Create account with invite code',
    backToLoginText: 'Back to sign in',
    signInPrompt: 'Already have an account?',
    signInLinkText: 'Sign in',
    haveInvitePrompt: 'Already have an invite code?',
    disabledHeading: 'Invite requests are currently closed',
    disabledDescription:
      'Invite-code registration and requests are currently disabled by the administrator. Please contact an administrator for access.',
    checkingConfigLabel: 'Checking availability…',
    validationNameRequired: 'Enter your name.',
    validationNameInvalid: 'Name must be 1–80 printable characters.',
    validationEmailRequired: 'Enter your email address.',
    validationEmailInvalid:
      'Enter a valid email address (e.g. name@example.com).',
    validationReasonRequired: 'Tell us briefly what you plan to build.',
    validationReasonInvalid: 'Reason must be 1–500 characters.',
  },
};

function defaultStorage(): Storage | null {
  try {
    return globalThis.localStorage ?? null;
  } catch {
    return null;
  }
}

export function readStoredLoginLocale(
  storage: Storage | null = defaultStorage(),
): LoginLocale {
  if (storage === null) return DEFAULT_LOGIN_LOCALE;
  try {
    const stored = storage.getItem(LOGIN_LOCALE_STORAGE_KEY);
    return stored === 'zh' || stored === 'en' ? stored : DEFAULT_LOGIN_LOCALE;
  } catch {
    return DEFAULT_LOGIN_LOCALE;
  }
}

export function writeStoredLoginLocale(
  locale: LoginLocale,
  storage: Storage | null = defaultStorage(),
): void {
  if (storage === null) return;
  try {
    storage.setItem(LOGIN_LOCALE_STORAGE_KEY, locale);
  } catch {
    // Private mode or blocked storage: keep the in-memory locale only.
  }
}

export function toLoginError(caught: unknown): LoginError {
  if (!isAuthApiError(caught)) {
    return { kind: 'unavailable', retryAfterSeconds: null };
  }
  if (caught.status === 401 || caught.code === 'invalid_credentials') {
    return { kind: 'invalid_credentials', retryAfterSeconds: null };
  }
  if (caught.status === 429 || caught.code === 'rate_limited') {
    return {
      kind: 'rate_limited',
      retryAfterSeconds: caught.retryAfterSeconds,
    };
  }
  if (caught.status === 0 || caught.code === 'network_error') {
    return { kind: 'network', retryAfterSeconds: null };
  }
  if (caught.status === 400 || caught.code === 'invalid_request') {
    return { kind: 'invalid_request', retryAfterSeconds: null };
  }
  return { kind: 'unavailable', retryAfterSeconds: null };
}

export function loginErrorMessage(
  error: LoginError | null,
  locale: LoginLocale,
): string | null {
  if (error === null) return null;
  if (locale === 'zh') {
    switch (error.kind) {
      case 'invalid_credentials':
        return '用户名或密码无效。';
      case 'rate_limited':
        return '登录尝试过于频繁，请稍后再试。';
      case 'invalid_request':
      case 'network':
      case 'unavailable':
        return '暂时无法登录，请稍后重试。';
    }
  }
  switch (error.kind) {
    case 'invalid_credentials':
      return INVALID_CREDENTIALS_MESSAGE;
    case 'rate_limited':
      return rateLimitMessageFor(error.retryAfterSeconds);
    case 'invalid_request':
      return LOGIN_INVALID_REQUEST_MESSAGE;
    case 'network':
      return LOGIN_NETWORK_MESSAGE;
    case 'unavailable':
      return LOGIN_UNAVAILABLE_MESSAGE;
  }
}

export function toRegisterError(caught: unknown): RegisterError {
  if (!isAuthApiError(caught)) {
    return { kind: 'unavailable', retryAfterSeconds: null };
  }
  if (caught.code === 'invalid_invite_code') {
    return { kind: 'invalid_invite_code', retryAfterSeconds: null };
  }
  if (caught.code === 'username_already_exists') {
    return { kind: 'username_already_exists', retryAfterSeconds: null };
  }
  if (caught.status === 403 || caught.code === 'registration_disabled') {
    return { kind: 'registration_disabled', retryAfterSeconds: null };
  }
  if (caught.code === 'registration_capacity_reached') {
    return { kind: 'registration_capacity_reached', retryAfterSeconds: null };
  }
  if (caught.status === 429 || caught.code === 'rate_limited') {
    return {
      kind: 'rate_limited',
      retryAfterSeconds: caught.retryAfterSeconds,
    };
  }
  if (caught.status === 0 || caught.code === 'network_error') {
    return { kind: 'network', retryAfterSeconds: null };
  }
  if (caught.status === 400 || caught.code === 'invalid_request') {
    return { kind: 'invalid_request', retryAfterSeconds: null };
  }
  return { kind: 'unavailable', retryAfterSeconds: null };
}

export function registerErrorMessage(
  error: RegisterError | null,
  locale: LoginLocale,
): string | null {
  if (error === null) return null;
  if (locale === 'zh') {
    switch (error.kind) {
      case 'invalid_invite_code':
        return '邀请码无效、已过期、已被撤销或已用完。';
      case 'username_already_exists':
        return '该用户名已被使用，请换一个用户名。';
      case 'registration_disabled':
        return '当前已关闭注册，请联系管理员。';
      case 'registration_capacity_reached':
        return '当前注册人数已达上限，请联系管理员。';
      case 'rate_limited':
        return error.retryAfterSeconds !== null
          ? `注册尝试过于频繁，请在 ${error.retryAfterSeconds} 秒后重试。`
          : '注册尝试过于频繁，请稍后再试。';
      case 'invalid_request':
        return '请检查用户名、密码和邀请码后重试。';
      case 'network':
        return '无法连接服务器，请检查网络后重试。';
      case 'unavailable':
        return '暂时无法完成注册，请稍后重试。';
    }
  }
  switch (error.kind) {
    case 'invalid_invite_code':
      return INVALID_INVITE_CODE_MESSAGE;
    case 'username_already_exists':
      return USERNAME_ALREADY_EXISTS_MESSAGE;
    case 'registration_disabled':
      return REGISTRATION_DISABLED_MESSAGE;
    case 'registration_capacity_reached':
      return REGISTRATION_CAPACITY_REACHED_MESSAGE;
    case 'rate_limited':
      return registerRateLimitMessageFor(error.retryAfterSeconds);
    case 'invalid_request':
      return REGISTER_INVALID_REQUEST_MESSAGE;
    case 'network':
      return LOGIN_NETWORK_MESSAGE;
    case 'unavailable':
      return REGISTER_UNAVAILABLE_MESSAGE;
  }
}

export function toRequestInviteError(caught: unknown): RequestInviteError {
  if (!isAuthApiError(caught)) {
    return { kind: 'unavailable', retryAfterSeconds: null };
  }
  if (caught.status === 403 || caught.code === 'registration_disabled') {
    return { kind: 'registration_disabled', retryAfterSeconds: null };
  }
  if (caught.status === 429 || caught.code === 'rate_limited') {
    return {
      kind: 'rate_limited',
      retryAfterSeconds: caught.retryAfterSeconds,
    };
  }
  if (caught.code === 'invite_request_queue_full') {
    return { kind: 'invite_request_queue_full', retryAfterSeconds: null };
  }
  if (caught.status === 0 || caught.code === 'network_error') {
    return { kind: 'network', retryAfterSeconds: null };
  }
  if (caught.status === 400 || caught.code === 'invalid_request') {
    return { kind: 'invalid_request', retryAfterSeconds: null };
  }
  return { kind: 'unavailable', retryAfterSeconds: null };
}

export function requestInviteErrorMessage(
  error: RequestInviteError | null,
  locale: LoginLocale,
): string | null {
  if (error === null) return null;
  if (locale === 'zh') {
    switch (error.kind) {
      case 'registration_disabled':
        return '当前已关闭邀请码注册与申请，请联系管理员。';
      case 'rate_limited':
        return error.retryAfterSeconds !== null
          ? `申请过于频繁，请在 ${error.retryAfterSeconds} 秒后重试。`
          : '申请过于频繁，请稍后再试。';
      case 'invite_request_queue_full':
        return '当前待审核申请队列已满，请稍后再试。';
      case 'invalid_request':
        return '请检查姓名、电子邮箱和申请说明后重试。';
      case 'network':
        return '无法连接服务器，请检查网络后重试。';
      case 'unavailable':
        return '暂时无法提交申请，请稍后重试。';
    }
  }
  switch (error.kind) {
    case 'registration_disabled':
      return REGISTRATION_DISABLED_MESSAGE;
    case 'rate_limited':
      return inviteRequestRateLimitMessageFor(error.retryAfterSeconds);
    case 'invite_request_queue_full':
      return INVITE_REQUEST_QUEUE_FULL_MESSAGE;
    case 'invalid_request':
      return INVITE_REQUEST_INVALID_REQUEST_MESSAGE;
    case 'network':
      return LOGIN_NETWORK_MESSAGE;
    case 'unavailable':
      return INVITE_REQUEST_UNAVAILABLE_MESSAGE;
  }
}
