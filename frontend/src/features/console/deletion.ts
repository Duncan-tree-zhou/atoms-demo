import {
  type DeleteProgress,
  type DeleteProgressStatus,
  type DeleteStep,
  type DeleteStepId,
  DeleteStepIds,
  type ServerFrame,
  type Session,
} from './types';

export const DELETE_STEP_LABELS: Record<DeleteStepId, string> = {
  take_site_offline: 'Take website offline',
  clean_files: 'Clean session files',
  remove_config: 'Remove publication config',
};

export const DEFAULT_DELETE_FAILURE_MESSAGE =
  'Cleanup failed. Retry the deletion cleanup.';

export function pendingDeleteSteps(): DeleteStep[] {
  return DeleteStepIds.map((id) => ({
    id,
    label: DELETE_STEP_LABELS[id],
    status: 'pending' as const,
  }));
}

export function doneDeleteSteps(): DeleteStep[] {
  return DeleteStepIds.map((id) => ({
    id,
    label: DELETE_STEP_LABELS[id],
    status: 'done' as const,
  }));
}

export function isConsistentDeleteProgress(progress: DeleteProgress): boolean {
  const hasStepError = progress.steps.some(
    (step) => step.error !== undefined && step.status !== 'error',
  );
  if (hasStepError) return false;
  const errorSteps = progress.steps.filter((step) => step.status === 'error');

  if (progress.status === 'delete_ready') {
    return (
      progress.current_step === null &&
      progress.error === undefined &&
      errorSteps.length === 0 &&
      progress.steps.every((step) => step.status === 'done')
    );
  }

  if (progress.status === 'deleting') {
    if (progress.error !== undefined || errorSteps.length > 0) return false;
    if (progress.current_step === null) return false;
    const activeSteps = progress.steps.filter(
      (step) => step.status === 'active',
    );
    if (
      activeSteps.length !== 1 ||
      activeSteps[0]?.id !== progress.current_step
    ) {
      return false;
    }
    const activeIndex = progress.steps.findIndex(
      (step) => step.status === 'active',
    );
    if (activeIndex === -1) return false;
    for (const [index, step] of progress.steps.entries()) {
      if (index < activeIndex && step.status !== 'done') return false;
      if (index > activeIndex && step.status !== 'pending') return false;
    }
    return true;
  }

  // delete_failed: exactly one failing step matching current_step and the
  // top-level error, with completed prior steps and pending remaining steps.
  if (progress.current_step === null) return false;
  if (!progress.error) return false;
  if (progress.error.message.trim() === '') return false;
  if (progress.error.step !== progress.current_step) return false;
  if (errorSteps.length !== 1) return false;
  const failIndex = progress.steps.findIndex(
    (step) => step.id === progress.current_step,
  );
  if (failIndex === -1) return false;
  const failingStep = progress.steps[failIndex];
  if (
    failingStep?.status !== 'error' ||
    typeof failingStep.error !== 'string' ||
    failingStep.error.trim() === ''
  ) {
    return false;
  }
  for (const [index, step] of progress.steps.entries()) {
    if (index < failIndex && step.status !== 'done') return false;
    if (index > failIndex && step.status !== 'pending') return false;
  }
  return true;
}

export function deleteProgressFromFrame(
  frame: Extract<ServerFrame, { type: 'delete_progress' }>,
): DeleteProgress {
  return {
    status: frame.status,
    steps: frame.steps,
    current_step: frame.current_step,
    ...(frame.error ? { error: frame.error } : {}),
  };
}

export function deleteFailureMessage(
  session: Session | null,
  snapshot: DeleteProgress | null,
): string | null {
  if (snapshot) {
    const topLevel = snapshot.error?.message.trim();
    if (topLevel) return topLevel;
    const failingStep = snapshot.steps.find(
      (step) => step.status === 'error' && step.error?.trim(),
    );
    const stepMessage = failingStep?.error?.trim();
    if (stepMessage) return stepMessage;
    if (snapshot.error) {
      const byId = snapshot.steps.find(
        (step) => step.id === snapshot.error?.step && step.error?.trim(),
      );
      if (byId?.error?.trim()) return byId.error.trim();
    }
  }
  const lastError = session?.last_error?.trim();
  return lastError ? lastError : null;
}

export interface DeleteView {
  status: DeleteProgressStatus | null;
  steps: DeleteStep[];
  currentStep: DeleteStepId | null;
  failureMessage: string | null;
  fromSnapshot: boolean;
}

/**
 * Deterministic dialog view derived from the session status plus, when it
 * belongs to the current cleanup status, the transient delete_progress
 * snapshot. Without a matching snapshot the contract fallbacks apply:
 * delete_ready => all done; deleting => generic active with pending steps;
 * delete_failed => failure banner with pending/unknown steps.
 */
export function deriveDeleteView(
  session: Session | null,
  snapshot: DeleteProgress | null,
): DeleteView {
  const sessionStatus = session?.status;
  const status =
    session === null
      ? (snapshot?.status ?? null)
      : sessionStatus === 'deleting' ||
          sessionStatus === 'delete_ready' ||
          sessionStatus === 'delete_failed'
        ? sessionStatus
        : null;

  const fromSnapshot =
    status !== null &&
    snapshot !== null &&
    snapshot.status === status &&
    isConsistentDeleteProgress(snapshot);

  if (status === null) {
    return {
      status: null,
      steps: pendingDeleteSteps(),
      currentStep: null,
      failureMessage: null,
      fromSnapshot: false,
    };
  }

  if (status === 'delete_ready') {
    return {
      status,
      steps: fromSnapshot && snapshot ? snapshot.steps : doneDeleteSteps(),
      currentStep: null,
      failureMessage: null,
      fromSnapshot,
    };
  }

  if (status === 'deleting') {
    return {
      status,
      steps: fromSnapshot && snapshot ? snapshot.steps : pendingDeleteSteps(),
      currentStep: fromSnapshot && snapshot ? snapshot.current_step : null,
      failureMessage: null,
      fromSnapshot,
    };
  }

  return {
    status,
    steps: fromSnapshot && snapshot ? snapshot.steps : pendingDeleteSteps(),
    currentStep: fromSnapshot && snapshot ? snapshot.current_step : null,
    failureMessage: deleteFailureMessage(
      session,
      fromSnapshot ? snapshot : null,
    ),
    fromSnapshot,
  };
}
