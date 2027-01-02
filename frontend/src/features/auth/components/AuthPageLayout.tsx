import { cn } from 'cn';
import { type ReactNode, useLayoutEffect } from 'react';
import { AtomsWordmark } from '@/features/console/components/AtomsLogo';
import { LOGIN_COPY, type LoginLocale } from '../login-i18n';

export const authInputClassName =
  'h-11 w-full min-w-0 rounded-md border border-input bg-background px-3 py-2 text-base text-foreground shadow-xs transition-shadow outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:transition-none disabled:cursor-not-allowed disabled:opacity-60 aria-invalid:border-destructive md:text-sm';

const localeOptionClassName =
  'inline-flex h-11 w-12 items-center justify-center rounded-full text-xs font-semibold tracking-[0.02em] transition-colors outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background focus-visible:transition-none';

export function AuthLanguageToggle({
  locale,
  onChange,
}: {
  locale: LoginLocale;
  onChange: (locale: LoginLocale) => void;
}) {
  const copy = LOGIN_COPY[locale];
  return (
    <fieldset
      aria-label={copy.languageSwitcherLabel}
      className="m-0 inline-flex shrink-0 items-center rounded-full border border-border bg-card/70 p-0.5 shadow-xs"
      data-login-locale-toggle="true"
    >
      <button
        aria-label={copy.zhOptionAriaLabel}
        aria-pressed={locale === 'zh'}
        className={cn(
          localeOptionClassName,
          locale === 'zh'
            ? 'bg-primary text-primary-foreground shadow-xs'
            : 'text-muted-foreground hover:bg-muted hover:text-foreground',
        )}
        onClick={() => onChange('zh')}
        type="button"
      >
        {copy.zhOptionText}
      </button>
      <button
        aria-label={copy.enOptionAriaLabel}
        aria-pressed={locale === 'en'}
        className={cn(
          localeOptionClassName,
          locale === 'en'
            ? 'bg-primary text-primary-foreground shadow-xs'
            : 'text-muted-foreground hover:bg-muted hover:text-foreground',
        )}
        onClick={() => onChange('en')}
        type="button"
      >
        {copy.enOptionText}
      </button>
    </fieldset>
  );
}

export function useAuthDocumentMetadata(
  htmlLang: 'zh-Hans' | 'en',
  title: string,
): void {
  useLayoutEffect(() => {
    const root = document.documentElement;
    const previousTitle = document.title;
    root.lang = htmlLang;
    document.title = title;
    return () => {
      // Only restore values that still belong to this mount/locale so a newer
      // auth mount or console/Admin route title never gets clobbered.
      if (root.lang === htmlLang) root.lang = 'en';
      if (document.title === title) document.title = previousTitle;
    };
  }, [htmlLang, title]);
}

export function AuthPageShell({
  locale,
  onLocaleChange,
  children,
}: {
  locale: LoginLocale;
  onLocaleChange: (locale: LoginLocale) => void;
  children: ReactNode;
}) {
  const copy = LOGIN_COPY[locale];
  const headlineLang = locale === 'zh' ? 'zh-Hans' : undefined;

  return (
    <main className="login-shell relative isolate flex min-h-dvh w-full min-w-0 flex-col text-foreground">
      <div className="relative z-10 mx-auto flex w-full max-w-[75rem] flex-1 flex-col justify-center px-6 py-7 sm:px-8 sm:py-10 lg:grid lg:grid-cols-[minmax(0,1fr)_minmax(22rem,24.5rem)] lg:items-center lg:gap-16 lg:px-12 lg:py-12 xl:gap-20 xl:px-16">
        <div
          className="flex min-w-0 flex-col gap-7 sm:gap-8 lg:gap-11"
          data-login-hero="true"
        >
          <div className="flex items-center justify-between gap-4">
            <AtomsWordmark labelClassName="text-xl" markClassName="size-8" />
            <AuthLanguageToggle locale={locale} onChange={onLocaleChange} />
          </div>

          <div className="flex min-w-0 flex-col gap-4 sm:gap-5">
            <h1
              aria-label={copy.headline}
              className="text-[2rem] leading-[1.18] font-semibold tracking-[-0.02em] text-balance text-foreground sm:text-[2.5rem] lg:text-[clamp(2.75rem,4.6vw,3.6rem)] lg:leading-[1.12]"
              lang={headlineLang}
            >
              <span>
                {locale === 'zh' ? (
                  <>
                    {'好想法，'}
                    <br className="hidden lg:inline" />
                    {'值得'}
                    <br className="lg:hidden" />
                    {'一个真实的地址。'}
                  </>
                ) : (
                  <>
                    {'Every idea deserves '}
                    <br />
                    {'a real address.'}
                  </>
                )}
              </span>
            </h1>
            {copy.showCounterLine ? (
              <div className="flex items-center gap-3">
                <span
                  aria-hidden="true"
                  className="login-accent h-px w-8 shrink-0"
                />
                <p className="text-sm font-medium tracking-[0.04em] text-foreground/75">
                  {copy.counterLine}
                </p>
              </div>
            ) : (
              <div aria-hidden="true" className="flex items-center">
                <span className="login-accent h-px w-8 shrink-0" />
              </div>
            )}
            <p
              className="max-w-[30rem] text-[0.9375rem] leading-[1.85] text-muted-foreground sm:text-base"
              lang={headlineLang}
            >
              {copy.supportingCopy}
            </p>
          </div>

          <ul
            aria-label={copy.capabilitiesAriaLabel}
            className="flex flex-wrap gap-2"
          >
            {copy.capabilities.map((capability) => (
              <li
                className="inline-flex items-center gap-2 rounded-full border border-border bg-card/70 px-3 py-1.5 text-xs font-medium tracking-[0.01em] text-foreground/80 shadow-xs"
                key={capability}
              >
                <span
                  aria-hidden="true"
                  className="login-accent size-1.5 shrink-0 rounded-full"
                />
                {capability}
              </li>
            ))}
          </ul>

          <div
            className="hidden items-center gap-2.5 border-t border-border/70 pt-5 text-xs tracking-[0.02em] text-muted-foreground lg:flex"
            data-login-footer="true"
          >
            <span
              aria-hidden="true"
              className="login-accent size-1.5 rounded-full"
            />
            <span>{copy.footer}</span>
          </div>
        </div>

        {children}
      </div>
    </main>
  );
}
