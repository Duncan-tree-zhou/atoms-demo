import { type FormEvent, useEffect, useId, useRef, useState } from 'react';
import { Link, Navigate, useLocation } from 'react-router';
import { Button, buttonVariants } from '@/UI/Base/button';
import { Card } from '@/UI/Base/card';
import { Label } from '@/UI/Base/label';
import { useAuth } from '../AuthProvider';
import { authApi, type RegistrationMode } from '../auth-api';
import {
  INVITE_REQUEST_EMAIL_MAX_LENGTH,
  INVITE_REQUEST_NAME_MAX_LENGTH,
  INVITE_REQUEST_REASON_MAX_LENGTH,
  isValidInviteRequestEmail,
  isValidInviteRequestName,
  isValidInviteRequestReason,
  normalizeInviteRequestEmail,
  normalizeInviteRequestReason,
} from '../invite-request-utils';
import {
  type LoginLocale,
  REQUEST_INVITE_COPY,
  type RequestInviteError,
  readStoredLoginLocale,
  requestInviteErrorMessage,
  toRequestInviteError,
  writeStoredLoginLocale,
} from '../login-i18n';
import { nextParamForRoleFromSearch } from '../next';
import { codePointLength } from '../password-utils';
import { AuthCheckErrorScreen, AuthCheckingScreen } from './AuthGate';
import {
  AuthPageShell,
  authInputClassName,
  useAuthDocumentMetadata,
} from './AuthPageLayout';
import { AuthSpinner } from './AuthSpinner';

type FieldValidationKey =
  | 'name_required'
  | 'name_invalid'
  | 'email_required'
  | 'email_invalid'
  | 'reason_required'
  | 'reason_invalid';

interface RequestInviteFieldErrors {
  applicantName: FieldValidationKey | null;
  email: FieldValidationKey | null;
  reason: FieldValidationKey | null;
}

const EMPTY_FIELD_ERRORS: RequestInviteFieldErrors = {
  applicantName: null,
  email: null,
  reason: null,
};

function fieldErrorText(
  key: FieldValidationKey | null,
  locale: LoginLocale,
): string | null {
  if (key === null) return null;
  const copy = REQUEST_INVITE_COPY[locale];
  switch (key) {
    case 'name_required':
      return copy.validationNameRequired;
    case 'name_invalid':
      return copy.validationNameInvalid;
    case 'email_required':
      return copy.validationEmailRequired;
    case 'email_invalid':
      return copy.validationEmailInvalid;
    case 'reason_required':
      return copy.validationReasonRequired;
    case 'reason_invalid':
      return copy.validationReasonInvalid;
  }
}

function validateRequestInviteForm(values: {
  applicantName: string;
  email: string;
  reason: string;
}): RequestInviteFieldErrors {
  let applicantName: FieldValidationKey | null = null;
  if (values.applicantName.trim() === '') {
    applicantName = 'name_required';
  } else if (!isValidInviteRequestName(values.applicantName)) {
    applicantName = 'name_invalid';
  }

  let email: FieldValidationKey | null = null;
  if (values.email.trim() === '') {
    email = 'email_required';
  } else if (!isValidInviteRequestEmail(values.email)) {
    email = 'email_invalid';
  }

  let reason: FieldValidationKey | null = null;
  if (normalizeInviteRequestReason(values.reason) === '') {
    reason = 'reason_required';
  } else if (!isValidInviteRequestReason(values.reason)) {
    reason = 'reason_invalid';
  }

  return { applicantName, email, reason };
}

function RequestInviteForm() {
  const id = useId();
  const nameId = `${id}-name`;
  const nameErrorId = `${id}-name-error`;
  const emailId = `${id}-email`;
  const emailErrorId = `${id}-email-error`;
  const reasonId = `${id}-reason`;
  const reasonErrorId = `${id}-reason-error`;
  const websiteId = `${id}-website`;
  const headingId = `${id}-request-invite-heading`;
  const descriptionId = `${id}-request-invite-description`;

  const [locale, setLocale] = useState<LoginLocale>(() =>
    readStoredLoginLocale(),
  );
  const [availability, setAvailability] = useState<
    RegistrationMode | 'checking'
  >('checking');
  const [applicantName, setApplicantName] = useState('');
  const [email, setEmail] = useState('');
  const [reason, setReason] = useState('');
  const [website, setWebsite] = useState('');
  const [fieldErrors, setFieldErrors] =
    useState<RequestInviteFieldErrors>(EMPTY_FIELD_ERRORS);
  const [pending, setPending] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const [error, setError] = useState<RequestInviteError | null>(null);

  const pendingRef = useRef(false);
  const mountedRef = useRef(true);
  const submitAbortRef = useRef<AbortController | null>(null);

  const copy = REQUEST_INVITE_COPY[locale];
  const errorMessage = requestInviteErrorMessage(error, locale);

  useAuthDocumentMetadata(copy.htmlLang, copy.title);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      submitAbortRef.current?.abort();
      submitAbortRef.current = null;
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void authApi.getRegistrationConfig(controller.signal).then(
      (config) => {
        if (!mountedRef.current || controller.signal.aborted) return;
        const enabled =
          config.invite_requests_enabled ?? config.mode === 'invite_only';
        setAvailability(enabled ? 'invite_only' : 'disabled');
      },
      () => {
        if (!mountedRef.current || controller.signal.aborted) return;
        // If config discovery transiently fails, keep the form accessible;
        // POST /api/auth/invite-requests remains authoritative server-side.
        setAvailability('invite_only');
      },
    );
    return () => {
      controller.abort();
    };
  }, []);

  const handleLocaleChange = (nextLocale: LoginLocale) => {
    setLocale(nextLocale);
    writeStoredLoginLocale(nextLocale);
  };

  const clearServerError = () => {
    if (error !== null) setError(null);
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (pendingRef.current) return;

    const validation = validateRequestInviteForm({
      applicantName,
      email,
      reason,
    });
    setFieldErrors(validation);
    setError(null);
    if (
      validation.applicantName !== null ||
      validation.email !== null ||
      validation.reason !== null
    ) {
      return;
    }

    pendingRef.current = true;
    setPending(true);
    submitAbortRef.current?.abort();
    const controller = new AbortController();
    submitAbortRef.current = controller;

    try {
      await authApi.submitInviteRequest(
        {
          applicant_name: applicantName.trim(),
          email: normalizeInviteRequestEmail(email),
          reason: normalizeInviteRequestReason(reason),
          website,
        },
        controller.signal,
      );
      if (!mountedRef.current) return;
      if (submitAbortRef.current === controller) submitAbortRef.current = null;
      setApplicantName('');
      setEmail('');
      setReason('');
      setWebsite('');
      setFieldErrors(EMPTY_FIELD_ERRORS);
      setError(null);
      setPending(false);
      pendingRef.current = false;
      setSubmitted(true);
    } catch (caught) {
      if (!mountedRef.current || controller.signal.aborted) return;
      if (submitAbortRef.current === controller) submitAbortRef.current = null;
      const mapped = toRequestInviteError(caught);
      setError(mapped);
      if (mapped.kind === 'registration_disabled') {
        setAvailability('disabled');
      }
      setPending(false);
      pendingRef.current = false;
    }
  };

  const nameErr = fieldErrorText(fieldErrors.applicantName, locale);
  const emailErr = fieldErrorText(fieldErrors.email, locale);
  const reasonErr = fieldErrorText(fieldErrors.reason, locale);
  const reasonLength = codePointLength(reason);

  return (
    <AuthPageShell locale={locale} onLocaleChange={handleLocaleChange}>
      <section
        aria-describedby={
          availability === 'checking' ? undefined : descriptionId
        }
        aria-label={availability === 'checking' ? copy.cardHeading : undefined}
        aria-labelledby={availability === 'checking' ? undefined : headingId}
        className="mt-9 w-full max-w-[25rem] min-w-0 lg:mt-0 lg:max-w-none"
        data-request-invite-card="true"
      >
        <Card className="login-card w-full gap-5 rounded-2xl border border-border bg-card p-6 ring-1 ring-foreground/5 sm:gap-6 sm:p-8">
          {availability === 'checking' ? (
            <div
              aria-live="polite"
              className="flex flex-col items-center gap-3 py-8 text-center"
              role="status"
            >
              <AuthSpinner className="size-6 text-primary" />
              <p className="text-sm text-muted-foreground">
                {copy.checkingConfigLabel}
              </p>
            </div>
          ) : availability === 'disabled' ? (
            <div
              className="flex min-w-0 flex-col gap-4"
              data-request-invite-disabled="true"
            >
              <div className="flex flex-col gap-2">
                <span
                  aria-hidden="true"
                  className="login-accent h-1 w-7 rounded-full"
                />
                <h2
                  className="text-2xl font-semibold tracking-tight text-card-foreground"
                  id={headingId}
                >
                  {copy.disabledHeading}
                </h2>
                <p
                  className="text-sm leading-relaxed text-muted-foreground"
                  id={descriptionId}
                >
                  {copy.disabledDescription}
                </p>
              </div>

              {errorMessage !== null && (
                <div
                  className="rounded-lg border border-destructive/40 bg-destructive/5 px-3 py-2 text-sm leading-relaxed wrap-break-word text-destructive"
                  role="alert"
                >
                  {errorMessage}
                </div>
              )}

              <Link
                className={buttonVariants({
                  variant: 'default',
                  size: 'lg',
                  className: 'h-11 w-full focus-visible:transition-none',
                })}
                to="/login"
              >
                {copy.backToLoginText}
              </Link>
            </div>
          ) : submitted ? (
            <div
              aria-live="polite"
              className="flex min-w-0 flex-col gap-4"
              data-request-invite-submitted="true"
              role="status"
            >
              <div className="flex flex-col gap-2">
                <span
                  aria-hidden="true"
                  className="login-accent h-1 w-7 rounded-full"
                />
                <h2
                  className="text-2xl font-semibold tracking-tight text-card-foreground"
                  id={headingId}
                >
                  {copy.submittedHeading}
                </h2>
                <p
                  className="text-sm leading-relaxed text-muted-foreground"
                  id={descriptionId}
                >
                  {copy.submittedDescription}
                </p>
              </div>

              <div className="flex flex-col gap-2 pt-1">
                <Link
                  className={buttonVariants({
                    variant: 'default',
                    size: 'lg',
                    className: 'h-11 w-full focus-visible:transition-none',
                  })}
                  to="/login"
                >
                  {copy.backToLoginText}
                </Link>
                <Link
                  className={buttonVariants({
                    variant: 'outline',
                    size: 'lg',
                    className: 'h-11 w-full focus-visible:transition-none',
                  })}
                  to="/register"
                >
                  {copy.haveInviteLinkText}
                </Link>
              </div>
            </div>
          ) : (
            <>
              <div className="flex flex-col gap-2">
                <span
                  aria-hidden="true"
                  className="login-accent h-1 w-7 rounded-full"
                />
                <h2
                  className="text-2xl font-semibold tracking-tight text-card-foreground"
                  id={headingId}
                >
                  {copy.cardHeading}
                </h2>
                <p
                  className="text-sm leading-relaxed text-muted-foreground"
                  id={descriptionId}
                >
                  {copy.cardDescription}
                </p>
              </div>

              <form
                aria-busy={pending}
                className="flex min-w-0 flex-col gap-3.5"
                noValidate
                onSubmit={handleSubmit}
              >
                <div className="flex min-w-0 flex-col gap-1.5">
                  <Label htmlFor={nameId}>{copy.applicantNameLabel}</Label>
                  <input
                    aria-describedby={
                      nameErr !== null ? nameErrorId : undefined
                    }
                    aria-invalid={nameErr !== null ? true : undefined}
                    autoComplete="name"
                    className={authInputClassName}
                    disabled={pending}
                    id={nameId}
                    maxLength={INVITE_REQUEST_NAME_MAX_LENGTH}
                    name="applicant_name"
                    onChange={(event) => {
                      setApplicantName(event.target.value);
                      if (fieldErrors.applicantName !== null) {
                        setFieldErrors((prev) => ({
                          ...prev,
                          applicantName: null,
                        }));
                      }
                      clearServerError();
                    }}
                    placeholder={copy.applicantNamePlaceholder}
                    required
                    type="text"
                    value={applicantName}
                  />
                  {nameErr !== null && (
                    <p
                      className="text-xs text-destructive"
                      id={nameErrorId}
                      role="alert"
                    >
                      {nameErr}
                    </p>
                  )}
                </div>

                <div className="flex min-w-0 flex-col gap-1.5">
                  <Label htmlFor={emailId}>{copy.emailLabel}</Label>
                  <input
                    aria-describedby={
                      emailErr !== null ? emailErrorId : undefined
                    }
                    aria-invalid={emailErr !== null ? true : undefined}
                    autoCapitalize="none"
                    autoComplete="email"
                    autoCorrect="off"
                    className={authInputClassName}
                    disabled={pending}
                    id={emailId}
                    maxLength={INVITE_REQUEST_EMAIL_MAX_LENGTH}
                    name="email"
                    onChange={(event) => {
                      setEmail(event.target.value);
                      if (fieldErrors.email !== null) {
                        setFieldErrors((prev) => ({ ...prev, email: null }));
                      }
                      clearServerError();
                    }}
                    placeholder={copy.emailPlaceholder}
                    required
                    spellCheck={false}
                    type="email"
                    value={email}
                  />
                  <p className="text-xs text-muted-foreground">
                    {copy.emailHint}
                  </p>
                  {emailErr !== null && (
                    <p
                      className="text-xs text-destructive"
                      id={emailErrorId}
                      role="alert"
                    >
                      {emailErr}
                    </p>
                  )}
                </div>

                <div className="flex min-w-0 flex-col gap-1.5">
                  <div className="flex items-baseline justify-between gap-2">
                    <Label htmlFor={reasonId}>{copy.reasonLabel}</Label>
                    <span className="text-xs text-muted-foreground tabular-nums">
                      {`${reasonLength}/${INVITE_REQUEST_REASON_MAX_LENGTH}`}
                    </span>
                  </div>
                  <textarea
                    aria-describedby={
                      reasonErr !== null ? reasonErrorId : undefined
                    }
                    aria-invalid={reasonErr !== null ? true : undefined}
                    className="min-h-24 w-full min-w-0 resize-y rounded-md border border-input bg-background px-3 py-2 text-base text-foreground shadow-xs transition-shadow outline-none placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 focus-visible:transition-none disabled:cursor-not-allowed disabled:opacity-60 aria-invalid:border-destructive md:text-sm"
                    disabled={pending}
                    id={reasonId}
                    maxLength={INVITE_REQUEST_REASON_MAX_LENGTH}
                    name="reason"
                    onChange={(event) => {
                      setReason(event.target.value);
                      if (fieldErrors.reason !== null) {
                        setFieldErrors((prev) => ({ ...prev, reason: null }));
                      }
                      clearServerError();
                    }}
                    placeholder={copy.reasonPlaceholder}
                    required
                    rows={4}
                    value={reason}
                  />
                  <p className="text-xs text-muted-foreground">
                    {copy.reasonHint}
                  </p>
                  {reasonErr !== null && (
                    <p
                      className="text-xs text-destructive"
                      id={reasonErrorId}
                      role="alert"
                    >
                      {reasonErr}
                    </p>
                  )}
                </div>

                {/* Offscreen anti-spam honeypot field — never shown or focusable by users. */}
                <div
                  aria-hidden="true"
                  className="pointer-events-none fixed top-0 -left-[9999px] h-px w-px overflow-hidden opacity-0"
                >
                  <label htmlFor={websiteId}>Website</label>
                  <input
                    aria-hidden="true"
                    autoComplete="off"
                    id={websiteId}
                    name="website"
                    onChange={(event) => setWebsite(event.target.value)}
                    tabIndex={-1}
                    type="text"
                    value={website}
                  />
                </div>

                {errorMessage !== null && (
                  <div
                    className="rounded-lg border border-destructive/40 bg-destructive/5 px-3 py-2 text-sm leading-relaxed wrap-break-word text-destructive"
                    role="alert"
                  >
                    {errorMessage}
                  </div>
                )}

                <Button
                  aria-busy={pending}
                  className="mt-1 h-11 w-full focus-visible:transition-none"
                  disabled={pending}
                  size="lg"
                  type="submit"
                >
                  {pending ? (
                    <>
                      <AuthSpinner className="size-4" />
                      {copy.submittingLabel}
                    </>
                  ) : (
                    copy.submitLabel
                  )}
                </Button>
              </form>

              <div className="flex flex-col gap-2 border-t border-border/70 pt-4 text-center text-sm text-muted-foreground">
                <p>
                  {`${copy.haveInvitePrompt} `}
                  <Link
                    className="font-medium text-primary underline-offset-4 outline-none hover:underline focus-visible:rounded-xs focus-visible:ring-2 focus-visible:ring-ring"
                    to="/register"
                  >
                    {copy.haveInviteLinkText}
                  </Link>
                </p>
                <p className="text-xs text-muted-foreground">
                  {`${copy.signInPrompt} `}
                  <Link
                    className="font-medium text-foreground/80 underline-offset-4 outline-none hover:text-foreground hover:underline focus-visible:rounded-xs focus-visible:ring-2 focus-visible:ring-ring"
                    to="/login"
                  >
                    {copy.signInLinkText}
                  </Link>
                </p>
              </div>
            </>
          )}
        </Card>
      </section>
    </AuthPageShell>
  );
}

export function RequestInvitePage() {
  const auth = useAuth();
  const location = useLocation();
  const {
    status,
    user,
    reason,
    errorMessage,
    retryCheck,
    clearSignedOutReason,
  } = auth;

  useEffect(() => {
    if (status === 'unauthenticated' && reason === 'signed_out') {
      clearSignedOutReason();
    }
  }, [status, reason, clearSignedOutReason]);

  if (status === 'checking') return <AuthCheckingScreen />;
  if (status === 'error') {
    return <AuthCheckErrorScreen message={errorMessage} onRetry={retryCheck} />;
  }
  if (status === 'authenticated' && user !== null) {
    return (
      <Navigate
        replace
        to={nextParamForRoleFromSearch(location.search, user.role)}
      />
    );
  }
  return <RequestInviteForm />;
}
