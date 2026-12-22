import {
  INVALID_CREDENTIALS_MESSAGE,
  isAuthApiError,
  LOGIN_INVALID_REQUEST_MESSAGE,
  LOGIN_NETWORK_MESSAGE,
  LOGIN_UNAVAILABLE_MESSAGE,
  rateLimitMessageFor,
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
  submitLabel: string;
  submittingLabel: string;
  languageSwitcherLabel: string;
  zhOptionText: string;
  zhOptionAriaLabel: string;
  enOptionText: string;
  enOptionAriaLabel: string;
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
    submitLabel: '登录',
    submittingLabel: '正在登录…',
    languageSwitcherLabel: '切换语言',
    zhOptionText: '中文',
    zhOptionAriaLabel: '中文',
    enOptionText: 'EN',
    enOptionAriaLabel: 'English',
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
    submitLabel: 'Sign in',
    submittingLabel: 'Signing in…',
    languageSwitcherLabel: 'Switch language',
    zhOptionText: 'ZH',
    zhOptionAriaLabel: 'Chinese',
    enOptionText: 'EN',
    enOptionAriaLabel: 'English',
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
