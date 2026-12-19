import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@/UI/Layout/global.css';
import { makePlan, PLAN_ID } from '@/test/fixtures';
import { PlanCard } from './PlanCard';

describe('PlanCard component', () => {
  test('Should render title, summary, numbered steps, status badge and pending actions', async () => {
    const user = userEvent.setup();
    const onApprove = vi.fn();
    const onModify = vi.fn();
    const plan = makePlan({
      plan_id: PLAN_ID,
      turn_id: 't1',
      title: 'Cozy tea shop landing page',
      summary: 'A single responsive page with hero, menu and hours.',
      steps: [
        { id: 'inspect', title: 'Review template', detail: null },
        {
          id: 'design',
          title: 'Design page',
          detail: 'Warm palette, hero, menu.',
        },
        { id: 'build', title: 'Build page', detail: null },
      ],
      status: 'pending',
    });
    render(
      <PlanCard
        approvePending={false}
        canApprove
        onApprove={onApprove}
        onModify={onModify}
        plan={plan}
      />,
    );

    const card = screen.getByRole('region', {
      name: 'Plan: Cozy tea shop landing page',
    });
    expect(card).toHaveAttribute('data-plan-status', 'pending');
    expect(within(card).getByText('Plan')).toBeInTheDocument();
    expect(
      within(card).getByRole('heading', { level: 2, name: plan.title }),
    ).toBeInTheDocument();
    expect(within(card).getByText(plan.summary)).toBeInTheDocument();
    expect(within(card).getByText('Pending')).toBeInTheDocument();

    const list = within(card).getByRole('list', { name: 'Plan steps' });
    const items = within(list).getAllByRole('listitem');
    expect(items).toHaveLength(3);
    expect(items[0]).toMatchTextContent(/1/);
    expect(items[0]).toMatchTextContent('Review template');
    expect(items[1]).toMatchTextContent(/2/);
    expect(items[1]).toMatchTextContent('Design page');
    expect(items[1]).toMatchTextContent('Warm palette, hero, menu.');
    expect(items[2]).toMatchTextContent(/3/);
    expect(items[2]).toMatchTextContent('Build page');

    const startButton = within(card).getByRole('button', {
      name: 'Start implementation',
    });
    const modifyButton = within(card).getByRole('button', {
      name: 'Modify plan',
    });
    expect(startButton).toBeEnabled();
    expect(modifyButton).toBeEnabled();
    expect(startButton).toHaveAttribute('type', 'button');
    expect(modifyButton).toHaveAttribute('type', 'button');

    await user.click(startButton);
    expect(onApprove).toHaveBeenCalledExactlyOnceWith(PLAN_ID);
    await user.click(modifyButton);
    expect(onModify).toHaveBeenCalledTimes(1);
    expect(onApprove).toHaveBeenCalledTimes(1);
  });

  test('Should disable actions and show pending feedback while approval is in flight', () => {
    const onApprove = vi.fn();
    const onModify = vi.fn();
    render(
      <PlanCard
        approvePending
        canApprove
        onApprove={onApprove}
        onModify={onModify}
        plan={makePlan()}
      />,
    );
    const startButton = screen.getByRole('button', {
      name: 'Start implementation',
    });
    const modifyButton = screen.getByRole('button', { name: 'Modify plan' });
    expect(startButton).toBeDisabled();
    expect(startButton).toHaveAttribute('aria-busy', 'true');
    expect(modifyButton).toBeDisabled();
    expect(screen.getByText('Starting implementation…')).toBeInTheDocument();
    expect(onApprove).not.toHaveBeenCalled();
    expect(onModify).not.toHaveBeenCalled();
  });

  test('Should hide pending actions and show historical states for approved, superseded and inactive pending plans', () => {
    const { rerender } = render(
      <PlanCard
        approvePending={false}
        canApprove={false}
        onApprove={() => {}}
        onModify={() => {}}
        plan={makePlan({ status: 'pending' })}
      />,
    );
    expect(
      screen.queryByRole('button', { name: 'Start implementation' }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Modify plan' }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByText('This plan is not awaiting approval right now.'),
    ).toBeInTheDocument();

    for (const status of ['approved', 'superseded'] as const) {
      rerender(
        <PlanCard
          approvePending={false}
          canApprove={false}
          onApprove={() => {}}
          onModify={() => {}}
          plan={makePlan({ status })}
        />,
      );
      const card = screen.getByRole('region', {
        name: /Plan: /,
      });
      expect(card).toHaveAttribute('data-plan-status', status);
      expect(
        screen.queryByRole('button', { name: 'Start implementation' }),
      ).not.toBeInTheDocument();
      expect(
        screen.queryByRole('button', { name: 'Modify plan' }),
      ).not.toBeInTheDocument();
      expect(
        screen.queryByText('This plan is not awaiting approval right now.'),
      ).not.toBeInTheDocument();
    }
  });

  test('Should render untrusted strings as plain text and wrap long content without overflow', () => {
    const dangerousTitle = '<img src=x onerror="alert(1)"> Plan';
    const dangerousSummary = '<script>alert(1)</script> Summary';
    const dangerousDetail = '<b>detail</b>';
    const longTitle = `${dangerousTitle} ${'W'.repeat(120)}`.slice(0, 120);
    const longSummary = `${dangerousSummary} ${'S'.repeat(400)}`.slice(0, 400);
    const longStep = 'L'.repeat(80);
    const longDetail = 'D'.repeat(240);
    render(
      <div style={{ width: '390px' }}>
        <PlanCard
          approvePending={false}
          canApprove
          onApprove={() => {}}
          onModify={() => {}}
          plan={makePlan({
            title: longTitle,
            summary: longSummary,
            steps: [
              { id: 'one', title: longStep, detail: longDetail },
              {
                id: 'two',
                title: dangerousTitle,
                detail: dangerousDetail,
              },
            ],
          })}
        />
      </div>,
    );

    const card = screen.getByRole('region', { name: `Plan: ${longTitle}` });
    expect(card).toMatchTextContent(dangerousSummary);
    expect(card).toMatchTextContent(dangerousDetail);
    expect(card.querySelector('script')).toBeNull();
    expect(card.querySelector('img')).toBeNull();
    expect(card.querySelector('b')).toBeNull();
    const heading = within(card).getByRole('heading', { level: 2 });
    expect(heading.className).toContain('wrap-break-word');
    const item = within(card).getAllByRole('listitem')[0];
    const stepTitle = item ? within(item).getByText(longStep) : null;
    expect(stepTitle?.className).toContain('wrap-break-word');
    const detail = within(card).getByText(longDetail);
    expect(detail.className).toContain('wrap-break-word');
    expect(card.scrollWidth).toBeLessThanOrEqual(card.clientWidth + 1);
    expect(
      within(card).getByRole('button', { name: 'Start implementation' }),
    ).toBeEnabled();
  });

  test('Should keep plan actions keyboard focusable with accessible names', async () => {
    const user = userEvent.setup();
    const onModify = vi.fn();
    render(
      <PlanCard
        approvePending={false}
        canApprove
        onApprove={() => {}}
        onModify={onModify}
        plan={makePlan()}
      />,
    );
    const startButton = screen.getByRole('button', {
      name: 'Start implementation',
    });
    startButton.focus();
    expect(document.activeElement).toBe(startButton);
    await user.tab();
    const modifyButton = screen.getByRole('button', { name: 'Modify plan' });
    expect(document.activeElement).toBe(modifyButton);
    await user.keyboard('{Enter}');
    expect(onModify).toHaveBeenCalledTimes(1);
  });
});
